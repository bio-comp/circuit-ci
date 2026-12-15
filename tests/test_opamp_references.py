"""Reference binding, not electrical or physical decoupling qualification."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from circuit_ci.core.identity import canonical_state_bytes, state_identity
from circuit_ci.core.schemas import CircuitState, ComponentFact, OpampEvidence, RuleEvidence
from circuit_ci.packs.opamp.pack import check_missing_decoupling, lint

UNKNOWN = [("OPAMP_DECOUPLING_UNKNOWN", "MISSING_DATA")]
HARD = [("OPAMP_INPUT_BIAS_RETURN_MISSING", "HARD")]
GRAPH = [
    ("OPAMP_CONNECTIVITY_UNSUPPORTED", "MISSING_DATA"),
    ("OPAMP_CONNECTIVITY_UNSUPPORTED", "MISSING_DATA"),
    ("STATE_NETLIST_UNSUPPORTED", "MISSING_DATA"),
]
CAP_RES = {"C1": "capacitor", " C1 ": "resistor"}
# Pinned directly from the independently reviewed baseline reference.py inputs.
AMBIGUOUS_ID = "sha256:v1:a9860ea0b02221032c1a403fe0d2346a09605786fde10b27bb853f197837d61a"
PLAIN_ID = "sha256:v1:64f00da8c7ff7cb6636329c692b1d6815bba079f7edd1987196097609b2f0480"


def part(key, kind):
    return dict(
        part_id=key,
        kind=kind,
        value={"opamp": "synthetic", "resistor": 100, "capacitor": "100nF"}[kind],
    )


def raw(parts, refs, *, bias="present", graph=None, mismatch=None):
    components = {"U1": part("U1", "opamp"), **{k: part(k, v) for k, v in parts.items()}}
    if mismatch is not None:
        components["C1"]["part_id"] = mismatch
    data = dict(
        schema_version="v1",
        design_intent="synthetic reference check",
        version="same",
        components=components,
        rule_evidence=dict(
            opamps={
                "U1": dict(
                    source="  synthetic  ",
                    bias_return=bias,
                    decoupling="connected",
                    decoupling_capacitors=refs,
                )
            }
        ),
    )
    if graph is not None:
        data["netlist_graph"] = graph
    return data


CASES = [
    pytest.param(raw(CAP_RES, ["C1"]), UNKNOWN, AMBIGUOUS_ID, id="ambiguous-clean"),
    pytest.param(raw(CAP_RES, [" C1 "]), UNKNOWN, AMBIGUOUS_ID, id="ambiguous-padded"),
    pytest.param(
        raw(dict(reversed(list(CAP_RES.items()))), ["C1"]),
        UNKNOWN,
        AMBIGUOUS_ID,
        id="reverse-order",
    ),
    pytest.param(
        raw({"C1": "resistor", " C1 ": "capacitor"}, [" C1 "]), UNKNOWN, None, id="reverse-kinds"
    ),
    pytest.param(
        raw({"C1": "capacitor", " C1 ": "capacitor"}, ["C1"]), UNKNOWN, None, id="two-capacitors"
    ),
    pytest.param(
        raw({"C1": "capacitor", "\tC1\t": "resistor"}, ["\tC1"]), UNKNOWN, None, id="tab-collision"
    ),
    pytest.param(
        raw({"C1": "capacitor", "\u00a0C1\u2003": "resistor"}, ["\u0085C1\u00a0"]),
        UNKNOWN,
        None,
        id="unicode-collision",
    ),
    pytest.param(
        raw({" C2 ": "capacitor"}, [" C2 "]),
        UNKNOWN,
        "sha256:v1:5f82d24b70033d9f18df47fd2c2b7496b420f5da56ef62e985ac243a8761baff",
        id="lone-padded",
    ),
    pytest.param(raw({"C1": "capacitor"}, ["C1"]), [], PLAIN_ID, id="canonical-clean"),
    pytest.param(raw({"C1": "capacitor"}, [" \tC1\u2003"]), [], PLAIN_ID, id="canonical-padded"),
    pytest.param(
        raw({"C1": "capacitor"}, ["C3"]),
        UNKNOWN,
        "sha256:v1:d687796a1d62d31b6bc7ac1f1c631343381d7873df28b12d4ca34913871af05d",
        id="missing-target",
    ),
    pytest.param(raw({"": "capacitor"}, [" \t\u00a0"]), UNKNOWN, None, id="blank-target"),
    pytest.param(raw({"C1": "resistor"}, ["C1"]), UNKNOWN, None, id="not-capacitor"),
    pytest.param(
        raw({"C1": "capacitor"}, ["C1"], mismatch=" C1 "), UNKNOWN, None, id="mismatched-id"
    ),
    pytest.param(
        raw({**CAP_RES, "C2": "capacitor"}, ["C2", " C1 "]),
        UNKNOWN,
        None,
        id="multiple-one-ambiguous",
    ),
    pytest.param(raw(CAP_RES, ["C1"], bias="absent"), HARD + UNKNOWN, None, id="independent-hard"),
    pytest.param(
        raw({"C1": "capacitor", " R ": "resistor"}, ["C1"]), [], None, id="unrelated-padding"
    ),
    pytest.param(raw({"C1": "capacitor", "c1": "resistor"}, ["C1"]), [], None, id="case-sensitive"),
    pytest.param(
        raw({"C 1": "capacitor", "C1": "resistor"}, [" C 1 "]), [], None, id="internal-whitespace"
    ),
    # Pydantic's Unicode trim does not strip U+001C; Python str.strip does.
    pytest.param(
        raw({"C1": "capacitor", "\x1cC1\x1c": "resistor"}, ["C1"]),
        [],
        None,
        id="opaque-control-not-trimmed",
    ),
    pytest.param(
        raw({"\x1cC1\x1c": "capacitor", "C1": "resistor"}, ["\x1cC1\x1c"]),
        [],
        None,
        id="opaque-control-target",
    ),
    pytest.param(
        raw({"C1": "capacitor", "\u200bC1": "resistor"}, ["C1"]),
        [],
        None,
        id="zero-width-not-trimmed",
    ),
    pytest.param(raw(CAP_RES, ["C1"], graph={"U1": ["C1"]}), GRAPH, None, id="legacy-graph"),
]


@pytest.mark.parametrize("data, expected, pinned", CASES)
@pytest.mark.parametrize(
    "route", ["api", "cci-json", "circuitci-json", "cci-yaml", "circuitci-yaml"]
)
def test_reference_namespace(tmp_path, data, expected, pinned, route):
    state = CircuitState.model_validate(data)
    assert state.rule_evidence.opamps["U1"].source == "synthetic"
    before = state.model_dump_json()
    identity = state_identity(state)
    if pinned is not None:
        assert identity == pinned
    assert list(state.components) == list(data["components"])
    for key, component in state.components.items():
        assert component.part_id == data["components"][key]["part_id"]
    if route == "api":
        (tmp_path / "state.json").write_text(json.dumps(data), encoding="utf-8")
        report = lint(state).model_dump(mode="json")
        (tmp_path / "report.json").write_text(json.dumps(report), encoding="utf-8")
        assert state.model_dump_json() == before
        if expected == UNKNOWN or expected == HARD + UNKNOWN:
            assert not check_missing_decoupling(state).complete
    else:
        alias, fmt = route.split("-")
        source = tmp_path / f"state.{fmt}"
        source.write_text(
            json.dumps(data)
            if fmt == "json"
            else yaml.safe_dump(data, default_style='"', sort_keys=False, allow_unicode=False),
            encoding="utf-8",
        )
        input_bytes = source.read_bytes()
        proc = subprocess.run(
            [str(Path(sys.executable).with_name(alias)), str(source), "--pack", "opamp"],
            capture_output=True,
            check=False,
        )
        (tmp_path / "report.json").write_bytes(proc.stdout)
        (tmp_path / "stderr.txt").write_bytes(proc.stderr)
        (tmp_path / "exit.txt").write_text(str(proc.returncode))
        assert proc.returncode == 0 and not proc.stderr
        assert source.read_bytes() == input_bytes
        report = json.loads(proc.stdout)
    assert report["status"] == (
        "HARD_FAIL"
        if expected and expected[0] in HARD
        else "MISSING_DATA"
        if expected
        else "AUTO_PASS"
    )
    assert [(f["rule_id"], f["severity"]) for f in report["findings"]] == expected
    assert report["audit"]["state_version"] == identity
    assert report["audit"]["caller_version"] == "same"
    assert report["audit"]["pack_id"] == "electronics_opamp"


def test_nested_changes_are_revalidated_without_mutating_caller():
    state = CircuitState.model_validate(raw({"C1": "capacitor"}, ["C1"]))
    assert lint(state).status.value == "AUTO_PASS"
    identity = state_identity(state)
    # Mutate an inner list and dictionary without assignment validation.
    state.rule_evidence.opamps["U1"].decoupling_capacitors[0] = " C1 "
    assert state_identity(state) == identity
    assert lint(state).status.value == "AUTO_PASS"
    state.components[" C1 "] = ComponentFact(**part(" C1 ", "resistor"))
    before = state.model_dump_json()
    assert lint(state).status.value == "MISSING_DATA"
    assert state.model_dump_json() == before
    assert state.rule_evidence.opamps["U1"].decoupling_capacitors == [" C1 "]


def test_unchecked_evidence_is_revalidated_without_mutating_caller():
    state = CircuitState.model_validate(raw(CAP_RES, ["C1"]))
    state.rule_evidence = RuleEvidence.model_construct(
        opamps={
            "U1": OpampEvidence.model_construct(
                source="  synthetic  ",
                decoupling="connected",
                bias_return="present",
                decoupling_capacitors=[" C1 "],
            )
        }
    )
    before = state.model_dump_json()
    assert state_identity(state) == AMBIGUOUS_ID
    assert lint(state).status.value == "MISSING_DATA"
    assert state.model_dump_json() == before


def test_reference_projection_unchanged():
    for parts, expected in [(CAP_RES, AMBIGUOUS_ID), ({"C1": "capacitor"}, PLAIN_ID)]:
        plain = CircuitState.model_validate(raw(parts, ["C1"]))
        padded = CircuitState.model_validate(raw(parts, [" C1 "]))
        assert canonical_state_bytes(plain) == canonical_state_bytes(padded)
        assert state_identity(plain) == state_identity(padded) == expected


@pytest.mark.parametrize("ref", [True, 1, None])
@pytest.mark.parametrize(
    "route", ["api", "cci-json", "circuitci-json", "cci-yaml", "circuitci-yaml"]
)
def test_malformed_reference_keeps_invalid_input_path(tmp_path, ref, route):
    data = raw({"C1": "capacitor"}, [ref])
    if route == "api":
        with pytest.raises(ValidationError):
            CircuitState.model_validate(data)
        return
    alias, fmt = route.split("-")
    source = tmp_path / f"state.{fmt}"
    source.write_text(json.dumps(data) if fmt == "json" else yaml.safe_dump(data), encoding="utf-8")
    before = source.read_bytes()
    proc = subprocess.run(
        [str(Path(sys.executable).with_name(alias)), str(source), "--pack", "opamp"],
        capture_output=True,
        check=False,
    )
    (tmp_path / "stdout.txt").write_bytes(proc.stdout)
    (tmp_path / "stderr.txt").write_bytes(proc.stderr)
    (tmp_path / "exit.txt").write_text(str(proc.returncode))
    assert proc.returncode == 1 and not proc.stdout and proc.stderr
    assert source.read_bytes() == before
