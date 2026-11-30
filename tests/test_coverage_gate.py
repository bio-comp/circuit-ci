import json
import subprocess
import sys
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from circuit_ci.coverage_gate import (
    Citation,
    CollectorLog,
    Manifest,
    Policy,
    Receipt,
    Report,
    Requirement,
    main,
    validate_coverage,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "benchmarks" / "coverage"
INPUTS = ("policy", "manifest", "receipts")


def args(root: Path) -> list[str]:
    return [value for name in INPUTS for value in (f"--{name}", str(root / f"{name}.json"))]


def test_published_command() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "circuit_ci.coverage_gate", *args(EXAMPLES)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(result.stdout) == {"status": "COVERAGE_MET", "findings": []}


@pytest.fixture
def packet(tmp_path: Path) -> Path:
    for name in INPUTS:
        (tmp_path / f"{name}.json").write_bytes((EXAMPLES / f"{name}.json").read_bytes())
    return tmp_path


@pytest.mark.parametrize(
    ("file", "field", "value", "code", "reason"),
    [
        ("manifest", "receipt_id", "invented", 1, "no independent receipt"),
        ("manifest", "body_sha256", "0" * 64, 1, "body digest mismatch"),
        ("manifest", "passage", "unobserved field", 1, "passage absent from preserved text"),
        ("manifest", "passage", None, 1, "passage absent from preserved text"),
        (
            "receipts",
            "subject",
            "same-family board",
            1,
            "receipt run, subject, revision or source mismatch",
        ),
        ("receipts", "revision", "A", 1, "receipt run, subject, revision or source mismatch"),
        ("receipts", "run_id", "old run", 1, "receipt run, subject, revision or source mismatch"),
        (
            "receipts",
            "source",
            "marketing page",
            1,
            "receipt run, subject, revision or source mismatch",
        ),
        ("receipts", "body_text", "different bytes", 2, ""),
        ("receipts", "body_text", None, 2, ""),
        ("manifest", "extra", True, 2, ""),
    ],
)
def test_record_mutations(
    packet: Path,
    capsys: pytest.CaptureFixture[str],
    file: str,
    field: str,
    value: str | bool | None,
    code: int,
    reason: str,
) -> None:
    path = packet / f"{file}.json"
    document = json.loads(path.read_text())
    document["evidence" if file == "manifest" else "receipts"][0][field] = value
    path.write_text(json.dumps(document))
    assert main(args(packet)) == code
    report = json.loads(capsys.readouterr().out)
    if reason:
        assert [f["reason"] for f in report["findings"]] == [reason]
    else:
        assert report["status"] == "INVALID_INPUT"


@pytest.mark.parametrize(
    "outcome", ["blocked", "negative_search", "partial", "citation_only", "self_reported"]
)
@pytest.mark.parametrize("file", ["manifest", "receipts"])
def test_unqualified_observations(
    packet: Path, file: str, outcome: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = packet / f"{file}.json"
    document = json.loads(path.read_text())
    row = document["evidence" if file == "manifest" else "receipts"][0]
    row["outcome"] = outcome
    path.write_text(json.dumps(document))
    assert main(args(packet)) == 1
    finding = json.loads(capsys.readouterr().out)["findings"][0]
    prefix = "manifest" if file == "manifest" else "collector"
    assert finding["reason"] == f"{prefix} outcome: {outcome}"


@pytest.mark.parametrize(
    ("file", "rows"), [("manifest", "evidence"), ("receipts", "receipts"), ("policy", "required")]
)
def test_duplicates_fail(packet: Path, file: str, rows: str) -> None:
    path = packet / f"{file}.json"
    doc = json.loads(path.read_text())
    doc[rows].append(doc[rows][0])
    path.write_text(json.dumps(doc))
    assert main(args(packet)) == 2


def test_supporting_eeprom_spec_cannot_replace_required_module_spec(
    packet: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = {"subject": "synthetic SO-DIMM", "revision": "J"}
    policy_path = packet / "policy.json"
    policy = json.loads(policy_path.read_text()) | run
    policy["required"] = [{"claim": "module supply", "source": "module sheet/J"}]
    policy_path.write_text(json.dumps(policy))
    manifest_path = packet / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) | run
    manifest["evidence"] = [
        manifest["evidence"][0] | {"claim": "module supply", "source": "EEPROM sheet/A"}
    ]
    manifest_path.write_text(json.dumps(manifest))
    receipt_path = packet / "receipts.json"
    receipts = json.loads(receipt_path.read_text())
    receipts["receipts"] = [receipts["receipts"][0] | run | {"source": "EEPROM sheet/A"}]
    receipt_path.write_text(json.dumps(receipts))
    assert main(args(packet)) == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [(f["source"], f["reason"]) for f in findings] == [
        ("EEPROM sheet/A", "outside policy"),
        ("module sheet/J", "missing claim/source"),
    ]


def test_manifest_cannot_drop_claims(packet: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = packet / "manifest.json"
    doc = json.loads(path.read_text())
    doc["evidence"] = []
    path.write_text(json.dumps(doc))
    assert main(args(packet)) == 1
    assert len(json.loads(capsys.readouterr().out)["findings"]) == 2


def test_empty_policy_rejected(packet: Path) -> None:
    path = packet / "policy.json"
    doc = json.loads(path.read_text())
    doc["required"] = []
    path.write_text(json.dumps(doc))
    assert main(args(packet)) == 2


def test_stale_manifest_rejected(packet: Path) -> None:
    path = packet / "manifest.json"
    doc = json.loads(path.read_text())
    doc["run_id"] = "earlier"
    path.write_text(json.dumps(doc))
    assert main(args(packet)) == 2


@pytest.mark.parametrize("raw", [b'{"evidence":[],"evidence":[]}', b"{", b"\xff"])
def test_invalid_json(packet: Path, raw: bytes) -> None:
    (packet / "manifest.json").write_bytes(raw)
    assert main(args(packet)) == 2


def test_missing_file(packet: Path) -> None:
    (packet / "receipts.json").unlink()
    assert main(args(packet)) == 2


# Construct a witness for each independently chosen obligation. Receipts are
# keyed by source rather than claim, so shared-source obligations are possible.
RUN = {"run_id": "run-α", "subject": "synthetic board", "revision": "B"}
PAIRS = st.sets(st.tuples(st.integers(0, 5), st.integers(0, 4)), min_size=1, max_size=8)


def capture(source: str, receipt_id: str, body: str) -> Receipt:
    return Receipt(
        **RUN,
        source=source,
        receipt_id=receipt_id,
        outcome="body_read",
        body_text=body,
        body_sha256=sha256(body.encode("utf-8")).hexdigest(),
    )


def witness(
    pairs: set[tuple[int, int]], passage: str = "測定 α café"
) -> tuple[Policy, Manifest, CollectorLog]:
    requirements = [
        Requirement(claim=f"claim-{claim}", source=f"source-{source}")
        for claim, source in sorted(pairs)
    ]
    by_source = {
        source: capture(source, f"capture-{source}", f"Observed: {passage}.")
        for source in sorted({item.source for item in requirements})
    }
    evidence = [
        Citation(
            claim=item.claim,
            source=item.source,
            outcome="body_read",
            receipt_id=by_source[item.source].receipt_id,
            body_sha256=by_source[item.source].body_sha256,
            passage=passage,
        )
        for item in requirements
    ]
    return (
        Policy(**RUN, schema_id="policy/v1", required=requirements),
        Manifest(**RUN, schema_id="manifest/v1", evidence=evidence),
        CollectorLog(schema_id="receipts/v1", receipts=list(by_source.values())),
    )


def findings(report: Report) -> set[tuple[str, str, str]]:
    return {(item.claim, item.source, item.reason) for item in report.findings}


@given(pairs=PAIRS)
@settings(max_examples=60)
def test_mandatory_set_cannot_be_weakened(pairs: set[tuple[int, int]]) -> None:
    policy, manifest, log = witness(pairs)
    assert validate_coverage(policy, manifest, log) == Report(status="COVERAGE_MET", findings=[])
    unrelated = capture("unrelated-source", "unrelated-id", "Observed: 測定 α café.")
    with_extra = CollectorLog(schema_id="receipts/v1", receipts=[*log.receipts, unrelated])
    # Each obligation independently necessary, even if its source remains in
    # the collector log or is also used by another claim.
    for index, obligation in enumerate(policy.required):
        missing = Manifest(
            **RUN,
            schema_id="manifest/v1",
            evidence=manifest.evidence[:index] + manifest.evidence[index + 1 :],
        )
        for receipts in (log, with_extra):
            report = validate_coverage(policy, missing, receipts)
            assert report.status == "COVERAGE_INCOMPLETE"
            assert findings(report) == {
                (obligation.claim, obligation.source, "missing claim/source")
            }
    for receipt in log.receipts:
        without = CollectorLog(
            schema_id="receipts/v1",
            receipts=[
                other for other in with_extra.receipts if other.receipt_id != receipt.receipt_id
            ],
        )
        report = validate_coverage(policy, manifest, without)
        assert report.status == "COVERAGE_INCOMPLETE"
        assert findings(report) == {
            (item.claim, item.source, "no independent receipt")
            for item in policy.required
            if item.source == receipt.source
        }


def test_shared_receipt_can_support_distinct_claims() -> None:
    policy, manifest, log = witness({(0, 0), (1, 0)})
    assert len(log.receipts) == 1
    assert manifest.evidence[0].receipt_id == manifest.evidence[1].receipt_id
    assert validate_coverage(policy, manifest, log).status == "COVERAGE_MET"


IDENTITY_FIELDS = (
    "run_id",
    "subject",
    "revision",
    "source",
    "receipt_id",
    "body_sha256",
    "passage",
)


def assert_selected_receipt_rejected(fields: set[str]) -> None:
    policy, manifest, log = witness({(0, 0), (1, 1)})
    selected = log.receipts[0]
    selected_data = selected.model_dump()
    citation_data = manifest.evidence[0].model_dump()
    for field in fields:
        if field == "body_sha256":
            citation_data[field] = "0" * 64
        elif field == "passage":
            citation_data[field] = "never observed"
        else:
            selected_data[field] = f"wrong-{field}"
    altered = Receipt.model_validate(selected_data)
    citation = Citation.model_validate(citation_data)
    changed_manifest = Manifest(
        **RUN, schema_id="manifest/v1", evidence=[citation, manifest.evidence[1]]
    )
    # A genuine alternative for the same source, with a different receipt ID,
    # must not be substituted for the selected but invalid receipt.
    competitor = capture(selected.source, "competitor", selected.body_text or "")
    changed_log = CollectorLog(
        schema_id="receipts/v1", receipts=[competitor, altered, log.receipts[1]]
    )
    report = validate_coverage(policy, changed_manifest, changed_log)
    assert report.status == "COVERAGE_INCOMPLETE"
    assert {(item.claim, item.source) for item in report.findings} == {
        (citation.claim, citation.source)
    }
    # Explicitly select the competing receipt with the original valid citation:
    # it must succeed even alongside the damaged, unselected receipt.
    alternative = Citation.model_validate(
        manifest.evidence[0].model_dump() | {"receipt_id": competitor.receipt_id}
    )
    alternative_manifest = Manifest(
        **RUN, schema_id="manifest/v1", evidence=[alternative, manifest.evidence[1]]
    )
    assert validate_coverage(policy, alternative_manifest, changed_log).status == "COVERAGE_MET"


@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_independent_receipt_identity_fields(field: str) -> None:
    assert_selected_receipt_rejected({field})


@given(fields=st.sets(st.sampled_from(IDENTITY_FIELDS), min_size=2))
@settings(max_examples=60)
def test_combined_identity_mismatches(fields: set[str]) -> None:
    assert_selected_receipt_rejected(fields)


@given(pairs=PAIRS, data=st.data())
@settings(max_examples=60)
def test_independent_record_order_is_irrelevant(
    pairs: set[tuple[int, int]], data: st.DataObject
) -> None:
    policy, manifest, log = witness(pairs)
    extra = Citation(claim="unrelated-claim", source="unrelated-source", outcome="citation_only")
    for evidence, status, expected in (
        (manifest.evidence, "COVERAGE_MET", set()),
        (
            [],
            "COVERAGE_INCOMPLETE",
            {(item.claim, item.source, "missing claim/source") for item in policy.required},
        ),
        (
            manifest.evidence[1:],
            "COVERAGE_INCOMPLETE",
            {(policy.required[0].claim, policy.required[0].source, "missing claim/source")},
        ),
        (
            [extra, *manifest.evidence[1:]],
            "COVERAGE_INCOMPLETE",
            {
                (extra.claim, extra.source, "outside policy"),
                (policy.required[0].claim, policy.required[0].source, "missing claim/source"),
            },
        ),
    ):
        shuffled_policy = Policy(
            **RUN, schema_id="policy/v1", required=list(data.draw(st.permutations(policy.required)))
        )
        shuffled_manifest = Manifest(
            **RUN, schema_id="manifest/v1", evidence=list(data.draw(st.permutations(evidence)))
        )
        shuffled_log = CollectorLog(
            schema_id="receipts/v1", receipts=list(data.draw(st.permutations(log.receipts)))
        )
        report = validate_coverage(shuffled_policy, shuffled_manifest, shuffled_log)
        assert report.status == status
        assert findings(report) == expected


def write_witness(root: Path, passage: str) -> None:
    for name, document in zip(INPUTS, witness({(0, 0), (1, 1)}, passage), strict=True):
        (root / f"{name}.json").write_text(document.model_dump_json(), encoding="utf-8")


def invoke(root: Path) -> tuple[int, dict[str, object]]:
    output = StringIO()
    with redirect_stdout(output):
        code = main(args(root))
    return code, json.loads(output.getvalue())


@pytest.mark.parametrize("file", INPUTS)
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("escaped", [False, True])
@given(suffix=st.text(alphabet="αé測定😀", min_size=1, max_size=8))
@settings(max_examples=8)
def test_duplicate_json_properties_in_every_document(
    file: str, nested: bool, escaped: bool, suffix: str
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        write_witness(root, f"測定 {suffix}")
        # The unmodified Unicode witness must succeed before introducing
        # ambiguity. The LAST property is valid, so last-wins is known bad.
        assert invoke(root) == (0, {"status": "COVERAGE_MET", "findings": []})
        path = root / f"{file}.json"
        raw = path.read_text(encoding="utf-8")
        key = (
            {"policy": "claim", "manifest": "claim", "receipts": "receipt_id"}[file]
            if nested
            else "schema_id"
        )
        marker = f'"{key}":'
        duplicate = f'"\\u{ord(key[0]):04x}{key[1:]}"' if escaped else f'"{key}"'
        assert marker in raw
        # A single escaped spelling of a property and escaped Unicode values
        # are valid JSON; reject ambiguity, not escaping or Unicode itself.
        path.write_text(raw.replace(marker, f"{duplicate}:", 1), encoding="utf-8")
        assert invoke(root) == (0, {"status": "COVERAGE_MET", "findings": []})
        path.write_text(json.dumps(json.loads(raw), ensure_ascii=True), encoding="utf-8")
        assert invoke(root) == (0, {"status": "COVERAGE_MET", "findings": []})
        ambiguous = raw.replace(marker, f'{duplicate}:"wrong",{marker}', 1)
        path.write_text(ambiguous, encoding="utf-8")
        assert invoke(root) == (2, {"status": "INVALID_INPUT", "findings": []})


@pytest.mark.parametrize("failure", ["missing", "identity", "duplicate"])
def test_public_command_negative_controls(packet: Path, failure: str) -> None:
    path = packet / ("receipts.json" if failure == "identity" else "manifest.json")
    raw = path.read_text()
    doc = json.loads(raw)
    if failure == "missing":
        del doc["evidence"][0]
    elif failure == "identity":
        doc["receipts"][0]["revision"] = "wrong revision"
    if failure == "duplicate":
        path.write_text(raw.replace('"schema_id":', '"schema\\u005fid":"wrong","schema_id":', 1))
        expected = (2, "INVALID_INPUT", [])
    else:
        path.write_text(json.dumps(doc))
        reason = (
            "missing claim/source"
            if failure == "missing"
            else "receipt run, subject, revision or source mismatch"
        )
        expected = (
            1,
            "COVERAGE_INCOMPLETE",
            [
                {
                    "claim": "display-interface",
                    "source": "example:design-drawing/rev-B",
                    "reason": reason,
                }
            ],
        )
    result = subprocess.run(
        [sys.executable, "-m", "circuit_ci.coverage_gate", *args(packet)],
        check=False,
        capture_output=True,
        text=True,
    )
    report = json.loads(result.stdout)
    assert (result.returncode, report["status"], report["findings"]) == expected


def test_scope_limits_are_not_semantic_qualification() -> None:
    policy, manifest, log = witness({(0, 0), (1, 1)}, "SPI")
    original = log.receipts[0]
    negated = capture(original.source, original.receipt_id, "display bus is NOT SPI")
    selected = Citation.model_validate(
        manifest.evidence[0].model_dump() | {"body_sha256": negated.body_sha256}
    )
    contradictory = capture(original.source, "contradictory", "display bus is SPI")
    scoped_manifest = Manifest(
        **RUN, schema_id="manifest/v1", evidence=[selected, manifest.evidence[1]]
    )
    # Literal inclusion is not entailment; an additional conflicting capture
    # does not authorize the offline validator to adjudicate meaning.
    for receipts in ([negated, log.receipts[1]], [negated, log.receipts[1], contradictory]):
        report = validate_coverage(
            policy, scoped_manifest, CollectorLog(schema_id="receipts/v1", receipts=receipts)
        )
        assert report == Report(status="COVERAGE_MET", findings=[])
    # A trusted independently narrowed policy changes the packet obligation,
    # not the completeness of the underlying research investigation.
    narrowed = Policy(**RUN, schema_id="policy/v1", required=policy.required[1:])
    reduced = Manifest(**RUN, schema_id="manifest/v1", evidence=manifest.evidence[1:])
    assert validate_coverage(narrowed, reduced, log).status == "COVERAGE_MET"


def test_additional_source_for_required_claim_is_outside_closed_projection() -> None:
    policy, manifest, log = witness({(0, 0)})
    _, supplementary, additional = witness({(0, 1)})
    expanded = Manifest(
        **RUN, schema_id="manifest/v1", evidence=[*manifest.evidence, *supplementary.evidence]
    )
    report = validate_coverage(
        policy,
        expanded,
        CollectorLog(schema_id="receipts/v1", receipts=[*log.receipts, *additional.receipts]),
    )
    assert report.status == "COVERAGE_INCOMPLETE"
    assert findings(report) == {("claim-0", "source-1", "outside policy")}
