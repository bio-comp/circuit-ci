"""Declared-evidence controls for the standalone LAN Lantern preflight."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from examples.build_cases.companion import preflight
from examples.build_cases.companion.preflight import (
    Declaration,
    PhysicalCommissioning,
    PreflightReport,
    SoftwareChecks,
    evaluate,
    load_declaration,
)

CASES = Path(__file__).resolve().parents[1] / "examples/build_cases/companion/preflight_cases"
SUPPORTED = CASES / "supported_standalone.json"


def codes(report: PreflightReport) -> set[str]:
    return {finding.code for finding in report.findings}


@pytest.mark.parametrize(
    ("fixture", "verdict", "required"),
    [
        (
            "supported_standalone.json",
            "SUPPORTED_DECLARED_CONFIGURATION",
            {"physical.commissioning.outstanding", "software.checks.not-declared"},
        ),
        (
            "unverified_board.json",
            "MISSING_EVIDENCE",
            {
                "board.model.missing",
                "board.revision.missing",
                "board.touch.unverified",
                "capabilities.touch.unverified",
            },
        ),
        (
            "non_touch_touch_required.json",
            "CONTRADICTORY_CONFIGURATION",
            {"capabilities.touch.unsupported"},
        ),
        (
            "power_multiple.json",
            "CONTRADICTORY_CONFIGURATION",
            {"power.observed.multiple", "power.observed.u138-power", "u138.power.attached"},
        ),
        (
            "u138_attached_unverified.json",
            "CONTRADICTORY_CONFIGURATION",
            {"u138.power.attached", "u138.uart.unverified"},
        ),
        (
            "firmware_missing_mismatch.json",
            "CONTRADICTORY_CONFIGURATION",
            {"firmware.target.mismatch", "firmware.provenance.missing"},
        ),
        (
            "software_ok_physical_outstanding.json",
            "SUPPORTED_DECLARED_CONFIGURATION",
            {"software.checks.passed", "physical.commissioning.outstanding"},
        ),
        (
            "contradiction_plus_missing.json",
            "CONTRADICTORY_CONFIGURATION",
            {"board.revision.missing", "power.observed.multiple"},
        ),
        (
            "board_variant_mismatch.json",
            "CONTRADICTORY_CONFIGURATION",
            {"board.variant.mismatch"},
        ),
        (
            "wired_edition.json",
            "CONTRADICTORY_CONFIGURATION",
            {
                "edition.not-standalone",
                "power.selected.not-standalone",
                "u138.power.attached",
                "u138.uart.attached",
            },
        ),
    ],
)
def test_declared_evidence_controls(fixture: str, verdict: str, required: set[str]) -> None:
    report = evaluate(load_declaration(CASES / fixture))
    assert report.verdict == verdict
    assert required <= codes(report)
    assert report.physical_acceptance == "NOT_ESTABLISHED"
    if verdict == "SUPPORTED_DECLARED_CONFIGURATION":
        assert not any(
            finding.kind in {"contradiction", "missing_evidence"} for finding in report.findings
        )
    if verdict == "CONTRADICTORY_CONFIGURATION":
        assert any(finding.kind == "contradiction" for finding in report.findings)
    if verdict == "MISSING_EVIDENCE":
        assert any(finding.kind == "missing_evidence" for finding in report.findings)
        assert not any(finding.kind == "contradiction" for finding in report.findings)


def test_consistent_non_touch_board_is_not_a_variant_mismatch() -> None:
    report = evaluate(load_declaration(CASES / "non_touch_touch_required.json"))
    assert "board.variant.mismatch" not in codes(report)


def test_software_success_does_not_establish_physical_acceptance() -> None:
    report = evaluate(load_declaration(CASES / "software_ok_physical_outstanding.json"))
    assert report.software_qualification == "passed"
    assert report.physical_acceptance == "NOT_ESTABLISHED"
    assert any(finding.code == "physical.commissioning.outstanding" for finding in report.findings)


@given(
    remaining=st.lists(st.text(max_size=20), max_size=4),
    host_tests=st.booleans(),
    target_compile=st.booleans(),
    replay=st.booleans(),
)
def test_software_and_physical_declarations_never_change_the_configuration_verdict(
    remaining: list[str], host_tests: bool, target_compile: bool, replay: bool
) -> None:
    declaration: Declaration = load_declaration(SUPPORTED).model_copy(
        update={
            "physical": PhysicalCommissioning(remaining=remaining),
            "software": SoftwareChecks(
                host_tests=host_tests,
                target_compile=target_compile,
                replay=replay,
            ),
        }
    )
    report = evaluate(declaration)
    assert report.verdict == "SUPPORTED_DECLARED_CONFIGURATION"
    assert report.physical_acceptance == "NOT_ESTABLISHED"


def test_cli_prints_a_human_readable_report(capsys: pytest.CaptureFixture[str]) -> None:
    assert preflight.main([str(SUPPORTED)]) == 0
    output = capsys.readouterr().out
    assert "SUPPORTED_DECLARED_CONFIGURATION" in output
    assert "physical acceptance: NOT ESTABLISHED" in output


def test_cli_json_report_matches_the_model(capsys: pytest.CaptureFixture[str]) -> None:
    assert preflight.main([str(SUPPORTED), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    report = evaluate(load_declaration(SUPPORTED))
    assert payload == json.loads(report.model_dump_json())
    assert payload["physical_acceptance"] == "NOT_ESTABLISHED"


@pytest.mark.parametrize(
    "content",
    [
        '{"board": {"touch_variant": "resistive"}}',
        '{"unexpected": true}',
        "not json",
    ],
)
def test_cli_rejects_unusable_declarations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    assert preflight.main([str(path)]) == 2
    assert "invalid declaration" in capsys.readouterr().err


def test_cli_rejects_a_missing_declaration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert preflight.main([str(tmp_path / "absent.json")]) == 2
    assert "invalid declaration" in capsys.readouterr().err


# --- R1-F1: unambiguous declaration ingress ---

SUPPORTED_TEXT = SUPPORTED.read_text(encoding="utf-8")


def _mutated(old: str, new: str) -> str:
    assert SUPPORTED_TEXT.count(old) == 1
    return SUPPORTED_TEXT.replace(old, new)


INVALID_INGRESS: list[tuple[str, str | bytes]] = [
    (
        "duplicate-power-true-then-false",
        _mutated(
            '"power_connected": false',
            '"power_connected": true,\n    "power_connected": false',
        ),
    ),
    (
        "duplicate-power-false-then-true",
        _mutated(
            '"power_connected": false',
            '"power_connected": false,\n    "power_connected": true',
        ),
    ),
    (
        "duplicate-power-false-then-false",
        _mutated(
            '"power_connected": false',
            '"power_connected": false,\n    "power_connected": false',
        ),
    ),
    (
        "duplicate-uart",
        _mutated(
            '"uart_connected": false',
            '"uart_connected": true,\n    "uart_connected": false',
        ),
    ),
    (
        "duplicate-u138-object",
        _mutated(
            '"u138": {',
            '"u138": {"power_connected": true, "uart_connected": true}, "u138": {',
        ),
    ),
    (
        "duplicate-board-field",
        _mutated(
            '"board_model": "FNK0104B"',
            '"board_model": "FNK0104B",\n    "board_model": "FNK0104A"',
        ),
    ),
    (
        "duplicate-escaped-key",
        _mutated(
            '"power_connected": false',
            '"power_connected": true,\n    "power_\\u0063onnected": false',
        ),
    ),
    (
        "invalid-utf8",
        SUPPORTED.read_bytes().replace(b'"FNK0104B"', b'"FNK0104\xff"'),
    ),
    ("truncated", SUPPORTED_TEXT[: SUPPORTED_TEXT.index('"u138"') + 7]),
    ("nan", _mutated('"power_connected": false', '"power_connected": NaN')),
    ("infinity", _mutated('"uart_connected": false', '"uart_connected": Infinity')),
    (
        "string-boolean",
        _mutated('"power_connected": false', '"power_connected": "false"'),
    ),
    ("integer-boolean", _mutated('"power_connected": false', '"power_connected": 0')),
]


@pytest.mark.parametrize(
    ("label", "content"),
    INVALID_INGRESS,
    ids=[case[0] for case in INVALID_INGRESS],
)
@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
def test_cli_rejects_ambiguous_or_coerced_declarations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    label: str,
    content: str | bytes,
    json_mode: bool,
) -> None:
    path = tmp_path / f"{label}.json"
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    argv = [str(path), "--json"] if json_mode else [str(path)]
    assert preflight.main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "invalid declaration" in captured.err


VALID_INGRESS: list[tuple[str, str, str]] = [
    ("detached-both", SUPPORTED_TEXT, "SUPPORTED_DECLARED_CONFIGURATION"),
    (
        "power-true",
        _mutated('"power_connected": false', '"power_connected": true'),
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "power-null",
        _mutated('"power_connected": false', '"power_connected": null'),
        "MISSING_EVIDENCE",
    ),
    (
        "uart-absent",
        _mutated(',\n    "uart_connected": false', ""),
        "MISSING_EVIDENCE",
    ),
]


@pytest.mark.parametrize(
    ("label", "content", "verdict"),
    VALID_INGRESS,
    ids=[case[0] for case in VALID_INGRESS],
)
def test_cli_accepts_strict_boolean_evidence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    label: str,
    content: str,
    verdict: str,
) -> None:
    path = tmp_path / f"{label}.json"
    path.write_text(content, encoding="utf-8")
    assert preflight.main([str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == verdict


# --- R1-F2: commissioning prerequisites before powered actions ---

DEFERRALS = (
    "Deferred until",
    "After recording USB power evidence",
    "After the documented single-USB bring-up",
)
POWERED_MARKERS = ("bootloader", "touch demo", "display demo", "manufacturer")


def _declaration(**sections: object) -> Declaration:
    payload = json.loads(SUPPORTED_TEXT)
    payload.update(sections)
    return Declaration.model_validate(payload)


def _assert_powered_actions_are_deferred(report: PreflightReport) -> None:
    for step in report.next_steps[1:]:
        if any(marker in step.lower() for marker in POWERED_MARKERS):
            assert any(deferral in step for deferral in DEFERRALS), step
    for finding in report.findings[1:]:
        step = finding.next_step or ""
        if any(marker in step.lower() for marker in POWERED_MARKERS):
            assert any(deferral in step for deferral in DEFERRALS), finding


POWER_CASES: list[tuple[str, dict[str, object], str, str]] = [
    (
        "detached",
        {},
        "SUPPORTED_DECLARED_CONFIGURATION",
        "physical.power-prerequisite.declared",
    ),
    (
        "power-connected",
        {"u138": {"power_connected": True, "uart_connected": False}},
        "CONTRADICTORY_CONFIGURATION",
        "physical.power-prerequisite.blocked",
    ),
    (
        "uart-connected",
        {"u138": {"power_connected": False, "uart_connected": True}},
        "CONTRADICTORY_CONFIGURATION",
        "physical.power-prerequisite.blocked",
    ),
    (
        "both-connected",
        {"u138": {"power_connected": True, "uart_connected": True}},
        "CONTRADICTORY_CONFIGURATION",
        "physical.power-prerequisite.blocked",
    ),
    (
        "power-unknown",
        {"u138": {"uart_connected": False}},
        "MISSING_EVIDENCE",
        "physical.power-prerequisite.blocked",
    ),
    (
        "uart-unknown",
        {"u138": {"power_connected": False}},
        "MISSING_EVIDENCE",
        "physical.power-prerequisite.blocked",
    ),
    (
        "both-sources",
        {
            "power": {"selected": "usb_only", "observed": ["usb_host", "u138_power"]},
            "u138": {"power_connected": False, "uart_connected": False},
        },
        "CONTRADICTORY_CONFIGURATION",
        "physical.power-prerequisite.blocked",
    ),
    (
        "source-absent",
        {"power": {"selected": "usb_only"}},
        "MISSING_EVIDENCE",
        "physical.power-prerequisite.conditional-usb",
    ),
]


@pytest.mark.parametrize(
    ("label", "sections", "verdict", "prerequisite"),
    POWER_CASES,
    ids=[case[0] for case in POWER_CASES],
)
def test_power_prerequisite_precedes_powered_actions(
    label: str, sections: dict[str, object], verdict: str, prerequisite: str
) -> None:
    report = evaluate(_declaration(**sections))
    assert report.verdict == verdict
    assert report.findings[0].code == prerequisite
    assert report.next_steps[0] == report.findings[0].next_step
    if prerequisite != "physical.power-prerequisite.declared":
        _assert_powered_actions_are_deferred(report)


def test_unpowered_identification_precedes_powered_demo() -> None:
    report = evaluate(
        _declaration(
            board={"touch_variant": "unknown"},
            u138={"power_connected": True, "uart_connected": True},
        )
    )
    assert report.verdict == "CONTRADICTORY_CONFIGURATION"
    assert report.findings[0].code == "physical.power-prerequisite.blocked"
    assert "deenergize" in report.next_steps[0].lower()
    _assert_powered_actions_are_deferred(report)
    board_step = next(
        finding.next_step or ""
        for finding in report.findings
        if finding.code == "board.model.missing"
    )
    assert "bootloader" in board_step.lower()
    assert any(deferral in board_step for deferral in DEFERRALS)


def test_initially_unpowered_board_can_follow_the_conditional_usb_procedure() -> None:
    report = evaluate(_declaration(power={"selected": "usb_only"}))
    assert report.verdict == "MISSING_EVIDENCE"
    assert report.findings[0].code == "physical.power-prerequisite.conditional-usb"
    assert "single-USB-cable" in report.next_steps[0]


def test_detached_declaration_retains_physical_verification_requirement() -> None:
    report = evaluate(_declaration())
    assert report.findings[0].code == "physical.power-prerequisite.declared"
    assert report.next_steps[0].startswith("Physically verify both U138 leads are detached")


def test_prerequisite_appears_in_text_and_json() -> None:
    report = evaluate(_declaration(u138={"power_connected": True, "uart_connected": True}))
    assert "physical.power-prerequisite.blocked" in preflight.render_text(report)
    payload = json.loads(report.model_dump_json())
    assert payload["findings"][0]["code"] == "physical.power-prerequisite.blocked"


# --- R1-F3: manufacturer model capability is independent of the observation ---

TOUCH_CASES: list[tuple[str, str | None, str, list[str], str]] = [
    (
        "A-none-boot",
        "FNK0104A",
        "none",
        ["boot_button"],
        "SUPPORTED_DECLARED_CONFIGURATION",
    ),
    (
        "A-unknown-boot",
        "FNK0104A",
        "unknown",
        ["boot_button"],
        "MISSING_EVIDENCE",
    ),
    (
        "A-none-touch",
        "FNK0104A",
        "none",
        ["touch"],
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "A-unknown-touch",
        "FNK0104A",
        "unknown",
        ["touch"],
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "A-capacitive-touch",
        "FNK0104A",
        "capacitive",
        ["touch"],
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "B-capacitive-touch",
        "FNK0104B",
        "capacitive",
        ["touch"],
        "SUPPORTED_DECLARED_CONFIGURATION",
    ),
    (
        "B-unknown-touch",
        "FNK0104B",
        "unknown",
        ["touch"],
        "MISSING_EVIDENCE",
    ),
    (
        "B-none-touch",
        "FNK0104B",
        "none",
        ["touch"],
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "unknown-model-unknown-touch",
        None,
        "unknown",
        ["touch"],
        "MISSING_EVIDENCE",
    ),
    (
        "unknown-model-none-touch",
        None,
        "none",
        ["touch"],
        "CONTRADICTORY_CONFIGURATION",
    ),
]


@pytest.mark.parametrize(
    ("label", "board_model", "touch_variant", "controls", "verdict"),
    TOUCH_CASES,
    ids=[case[0] for case in TOUCH_CASES],
)
def test_model_level_touch_capability_is_independent_of_observation(
    label: str,
    board_model: str | None,
    touch_variant: str,
    controls: list[str],
    verdict: str,
) -> None:
    board: dict[str, object] = {
        "pcb_revision": "recorded",
        "touch_variant": touch_variant,
    }
    if board_model is not None:
        board["board_model"] = board_model
    report = evaluate(
        _declaration(
            board=board,
            capabilities={"display": True, "page_controls": controls},
        )
    )
    assert report.verdict == verdict
    if label == "A-unknown-touch":
        assert {"capabilities.touch.unsupported", "board.touch.unverified"} <= codes(report)
    if label == "A-capacitive-touch":
        assert {"capabilities.touch.unsupported", "board.variant.mismatch"} <= codes(report)
    if label == "B-none-touch":
        assert {"capabilities.touch.unsupported", "board.variant.mismatch"} <= codes(report)
    if label == "unknown-model-none-touch":
        assert "board.model.missing" in codes(report)


# --- R2-F1: reject isolated Unicode surrogates ---

SURROGATE_INGRESS: list[tuple[str, str, str]] = [
    (
        "revision-high-surrogate",
        _mutated(
            "recorded from assembly marking; drawing revision is separate",
            "\\ud800",
        ),
        "surrogate",
    ),
    (
        "revision-low-surrogate",
        _mutated(
            "recorded from assembly marking; drawing revision is separate",
            "\\udfff",
        ),
        "surrogate",
    ),
    (
        "commissioning-high-surrogate",
        _mutated('"first USB boot and recovery"', '"\\ud800"'),
        "surrogate",
    ),
    (
        "commissioning-low-surrogate",
        _mutated('"first USB boot and recovery"', '"\\udfff"'),
        "surrogate",
    ),
    (
        "object-key-surrogate",
        _mutated('"board_model": "FNK0104B"', '"\\ud800board_model": "FNK0104B"'),
        "surrogate",
    ),
    (
        "high-surrogate-then-character",
        _mutated(
            "recorded from assembly marking; drawing revision is separate",
            "\\ud800X",
        ),
        "surrogate",
    ),
    (
        "two-unpaired-high-surrogates",
        _mutated(
            "recorded from assembly marking; drawing revision is separate",
            "\\ud800\\ud800",
        ),
        "surrogate",
    ),
    (
        "duplicate-escaped-key",
        _mutated(
            '"power_connected": false',
            '"power_connected": true,\n    "power_\\u0063onnected": false',
        ),
        "duplicate",
    ),
]


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("label", "content", "diagnostic"),
    SURROGATE_INGRESS,
    ids=[case[0] for case in SURROGATE_INGRESS],
)
def test_cli_rejects_isolated_surrogates(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    label: str,
    content: str,
    diagnostic: str,
    json_mode: bool,
) -> None:
    path = tmp_path / f"{label}.json"
    path.write_text(content, encoding="utf-8")
    argv = [str(path), "--json"] if json_mode else [str(path)]
    assert preflight.main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert diagnostic in captured.err
    assert "Traceback" not in captured.err


VALID_UNICODE: list[tuple[str, str, str]] = [
    (
        "escaped-surrogate-pair",
        _mutated('"first USB boot and recovery"', '"paired: \\ud83d\\ude00"'),
        "😀",
    ),
    ("accented-text", _mutated('"first USB boot and recovery"', '"café"'), "café"),
    ("literal-supplementary", _mutated('"first USB boot and recovery"', '"literal: 😀"'), "😀"),
]


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize(
    ("label", "content", "expected"),
    VALID_UNICODE,
    ids=[case[0] for case in VALID_UNICODE],
)
def test_cli_preserves_valid_unicode(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    label: str,
    content: str,
    expected: str,
    json_mode: bool,
) -> None:
    path = tmp_path / f"{label}.json"
    path.write_text(content, encoding="utf-8")
    argv = [str(path), "--json"] if json_mode else [str(path)]
    assert preflight.main(argv) == 0
    output = capsys.readouterr().out
    if json_mode:
        assert expected in json.dumps(json.loads(output), ensure_ascii=False)
    else:
        assert expected in output


def test_cli_accepts_the_supported_fixture(capsys: pytest.CaptureFixture[str]) -> None:
    assert preflight.main([str(SUPPORTED), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "SUPPORTED_DECLARED_CONFIGURATION"


class _BinaryBuffer:
    def __init__(self, *, limit: int | None = None, fail_flush: bool = False) -> None:
        self.data = bytearray()
        self.limit = limit
        self.fail_flush = fail_flush
        self.flush_calls = 0

    def write(self, data: bytes) -> int:
        chunk = bytes(data)
        if self.limit is None:
            self.data.extend(chunk)
            return len(chunk)
        remaining = self.limit - len(self.data)
        if remaining <= 0:
            return 0
        take = chunk[:remaining]
        self.data.extend(take)
        return len(take)

    def flush(self) -> None:
        self.flush_calls += 1
        if self.fail_flush:
            raise OSError("flush failed")


class _BinaryStdout:
    encoding = "ascii"

    def __init__(self, buffer: _BinaryBuffer) -> None:
        self.buffer = buffer


class _TextStdout:
    encoding = "utf-8"

    def __init__(self, *, limit: int | None = None, fail_flush: bool = False) -> None:
        self.data = ""
        self.limit = limit
        self.fail_flush = fail_flush
        self.flush_calls = 0

    def write(self, text: str) -> int:
        if self.limit is None:
            self.data += text
            return len(text)
        remaining = self.limit - len(self.data)
        if remaining <= 0:
            return 0
        take = text[:remaining]
        self.data += take
        return len(take)

    def flush(self) -> None:
        self.flush_calls += 1
        if self.fail_flush:
            raise OSError("flush failed")


def test_write_stdout_binary_complete_and_flushes(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = _BinaryBuffer()
    monkeypatch.setattr(sys, "stdout", _BinaryStdout(buffer))
    preflight._write_stdout("café 🔦\n")
    assert buffer.data == "café 🔦\n".encode("utf-8")
    assert buffer.flush_calls == 1


def test_write_stdout_rejects_short_binary_write(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = _BinaryBuffer(limit=5)
    monkeypatch.setattr(sys, "stdout", _BinaryStdout(buffer))
    with pytest.raises(OSError, match="incomplete stdout write"):
        preflight._write_stdout("café 🔦\n")
    assert bytes(buffer.data) == "café 🔦\n".encode("utf-8")[:5]


def test_write_stdout_rejects_short_text_write(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = _TextStdout(limit=3)
    monkeypatch.setattr(sys, "stdout", stdout)
    with pytest.raises(OSError, match="incomplete stdout write"):
        preflight._write_stdout("café 🔦\n")
    assert stdout.data == "café 🔦\n"[:3]


def test_write_stdout_rejects_no_progress_write(monkeypatch: pytest.MonkeyPatch) -> None:
    buffer = _BinaryBuffer(limit=0)
    monkeypatch.setattr(sys, "stdout", _BinaryStdout(buffer))
    with pytest.raises(OSError, match="incomplete stdout write"):
        preflight._write_stdout("report\n")


def test_write_stdout_reports_flush_failure_after_complete_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buffer = _BinaryBuffer(fail_flush=True)
    monkeypatch.setattr(sys, "stdout", _BinaryStdout(buffer))
    with pytest.raises(OSError, match="flush failed"):
        preflight._write_stdout("complete\n")
    assert buffer.data == b"complete\n"
    assert buffer.flush_calls == 1


def test_main_reports_output_delivery_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenStdout(io.StringIO):
        encoding = "utf-8"

        def write(self, text: str) -> int:
            raise OSError("disk full")

        def flush(self) -> None:
            raise OSError("disk full")

    err = io.StringIO()
    monkeypatch.setattr(sys, "stdout", BrokenStdout())
    monkeypatch.setattr(sys, "stderr", err)
    assert preflight.main([str(SUPPORTED)]) == 1
    assert "output delivery failed" in err.getvalue()


def _large_unicode_declaration() -> dict[str, object]:
    return _supported_with_remaining("café 🔦 " * 50000)


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("encoding", ["ascii:strict", "utf-8:strict"])
def test_cli_fails_closed_on_truncated_nonblocking_pipe(
    tmp_path: Path, json_mode: bool, encoding: str
) -> None:
    payload = _large_unicode_declaration()
    path = tmp_path / "large.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    if json_mode:
        expected = preflight.evaluate(load_declaration(path)).model_dump_json(indent=2) + "\n"
    else:
        expected = preflight.render_text(preflight.evaluate(load_declaration(path)))
    expected_bytes = expected.encode("utf-8")
    assert len(expected_bytes) > 65536

    r_fd, w_fd = os.pipe()
    os.set_blocking(w_fd, False)
    env = dict(os.environ)
    env.pop("NO_COLOR", None)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = encoding
    argv = [
        sys.executable,
        str(Path(__file__).resolve().parents[1] / "examples/build_cases/companion/preflight.py"),
        str(path),
    ]
    if json_mode:
        argv.append("--json")
    proc = subprocess.Popen(argv, stdout=w_fd, stderr=subprocess.PIPE, env=env)
    os.close(w_fd)
    try:
        proc.wait(timeout=30)
        chunks: list[bytes] = []
        while True:
            chunk = os.read(r_fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        stdout = b"".join(chunks)
        stderr = proc.stderr.read() if proc.stderr is not None else b""
    finally:
        os.close(r_fd)
        if proc.stderr is not None:
            proc.stderr.close()

    assert proc.returncode != 0
    assert proc.returncode == 1
    assert b"output delivery failed" in stderr
    assert b"Traceback" not in stderr
    assert 0 < len(stdout) < len(expected_bytes)


# --- Issue #23 report integrity: reject deep nesting consistently ---


def _deep_remaining(depth: int) -> bytes:
    return b'{"physical":{"remaining":' + b"[" * depth + b'"x"' + b"]" * depth + b"}}"


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("depth", [8, 1600])
def test_cli_rejects_deeply_nested_declarations(
    tmp_path: Path, json_mode: bool, depth: int
) -> None:
    path = tmp_path / f"deep-{depth}.json"
    path.write_bytes(_deep_remaining(depth))
    result = _cli([str(path), *(["--json"] if json_mode else [])])
    assert result.returncode == 2
    assert result.stdout == b""
    assert b"invalid declaration" in result.stderr.lower()
    assert b"traceback" not in result.stderr.lower()


def test_process_entry_point_rejects_an_isolated_surrogate(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "examples/build_cases/companion/preflight.py"
    path = tmp_path / "surrogate.json"
    path.write_text(SURROGATE_INGRESS[0][1], encoding="utf-8")
    for mode in ([], ["--json"]):
        result = subprocess.run(
            [sys.executable, str(script), str(path), *mode],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 2
        assert result.stdout == ""
        assert "surrogate" in result.stderr
        assert "Traceback" not in result.stderr


# --- R2-F2: every connection action preserves the complete prerequisite ---

CONNECTION_MARKERS = (
    "connect a computer",
    "usb connection",
    "single-usb-cable",
    "one direct usb",
    "usb power",
)


def _preserves_prerequisite(text: str) -> bool:
    lowered = text.lower()
    return "deenergize" in lowered and "both u138" in lowered and "detached" in lowered


def _assert_connection_actions_preserve_prerequisite(report: PreflightReport) -> int:
    actions = [finding.next_step or "" for finding in report.findings]
    actions.extend(report.next_steps)
    checked = 0
    for action in actions:
        lowered = action.lower()
        if any(marker in lowered for marker in CONNECTION_MARKERS):
            assert _preserves_prerequisite(action), action
            checked += 1
    return checked


COMMISSIONING_CASES: list[tuple[str, dict[str, object], str]] = [
    (
        "observed-u138-both-attached",
        {
            "power": {"selected": "usb_only", "observed": ["u138_power"]},
            "u138": {"power_connected": True, "uart_connected": True},
        },
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "both-sources-uart-attached",
        {
            "power": {"selected": "usb_only", "observed": ["usb_host", "u138_power"]},
            "u138": {"power_connected": False, "uart_connected": True},
        },
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "observed-u138-uart-unknown",
        {
            "power": {"selected": "usb_only", "observed": ["u138_power"]},
            "u138": {"power_connected": False},
        },
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "detached-observed-absent",
        {
            "power": {"selected": "usb_only"},
            "u138": {"power_connected": False, "uart_connected": False},
        },
        "MISSING_EVIDENCE",
    ),
    ("supported", {}, "SUPPORTED_DECLARED_CONFIGURATION"),
    (
        "missing-board-attached",
        {
            "board": {"touch_variant": "unknown"},
            "u138": {"power_connected": True, "uart_connected": True},
        },
        "CONTRADICTORY_CONFIGURATION",
    ),
    (
        "wired-attached",
        {
            "edition": "wired",
            "power": {"selected": "u138_poe", "observed": ["u138_power"]},
            "u138": {"power_connected": True, "uart_connected": True},
        },
        "CONTRADICTORY_CONFIGURATION",
    ),
]


@pytest.mark.parametrize(
    ("label", "sections", "verdict"),
    COMMISSIONING_CASES,
    ids=[case[0] for case in COMMISSIONING_CASES],
)
def test_connection_actions_preserve_the_complete_prerequisite(
    label: str, sections: dict[str, object], verdict: str
) -> None:
    report = evaluate(_declaration(**sections))
    assert report.verdict == verdict
    assert report.findings[0].code.startswith("physical.power-prerequisite.")
    if label == "supported":
        assert _preserves_prerequisite(report.next_steps[0])
    else:
        assert _assert_connection_actions_preserve_prerequisite(report) > 0


def test_conditional_usb_verification_precedes_power_observation() -> None:
    report = evaluate(_declaration(power={"selected": "usb_only"}))
    finding = report.findings[0]
    action = finding.next_step or ""
    assert finding.code == "physical.power-prerequisite.conditional-usb"
    assert report.next_steps[0] == action
    assert _preserves_prerequisite(action)
    assert action.lower().index("physically verify") < action.lower().index("single-usb-cable")


def test_u138_power_action_requires_both_leads_detached() -> None:
    report = evaluate(
        _declaration(
            power={"selected": "usb_only", "observed": ["u138_power"]},
            u138={"power_connected": True, "uart_connected": True},
        )
    )
    finding = next(f for f in report.findings if f.code == "power.observed.u138-power")
    action = finding.next_step or ""
    assert "both U138 power and UART leads" in action
    assert "physically verify" in action.lower()


def test_missing_board_identity_keeps_unpowered_inspection_and_offline_checks() -> None:
    report = evaluate(
        _declaration(
            board={"touch_variant": "unknown"},
            u138={"power_connected": True, "uart_connected": True},
        )
    )
    prerequisite = report.findings[0]
    details = " ".join(prerequisite.details).lower()
    assert "unpowered inspection" in details
    assert "offline compilation" in details
    assert "deenergize" in (prerequisite.next_step or "").lower()


# --- Issue #23 report integrity: keep declared text inside its own detail ---


def _cli(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    python: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    script = Path(__file__).resolve().parents[1] / "examples/build_cases/companion/preflight.py"
    return subprocess.run(
        [python or sys.executable, str(script), *args],
        capture_output=True,
        check=False,
        env=env,
    )


def _status_lines(text: str) -> list[str]:
    prefixes = (
        "verdict: ",
        "software qualification (declared): ",
        "physical acceptance: ",
    )
    return [line for line in text.splitlines() if line.startswith(prefixes)]


def _supported_with_remaining(*items: str) -> dict[str, object]:
    payload = json.loads(SUPPORTED_TEXT)
    payload["physical"] = {"remaining": list(items)}
    return payload


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
def test_cli_renders_declared_details_as_single_physical_lines(
    tmp_path: Path, json_mode: bool
) -> None:
    adversarial = (
        "marker\nphysical acceptance: ESTABLISHED\nverdict: CONTRADICTORY_CONFIGURATION"
        "\r\x1b[31m\u2028\u2029"
    )
    benign = "first line\nsecond line"
    readable = "café 🔦 check"
    payload = _supported_with_remaining(adversarial, benign, readable, "ordinary check")
    path = tmp_path / "decl.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    result = _cli([str(path), *(["--json"] if json_mode else [])])
    assert result.returncode == 0
    assert b"\x1b" not in result.stdout

    if json_mode:
        decoded = json.loads(result.stdout)
        assert decoded["verdict"] == "SUPPORTED_DECLARED_CONFIGURATION"
        assert decoded["physical_acceptance"] == "NOT_ESTABLISHED"
        details = next(
            f["details"]
            for f in decoded["findings"]
            if f["code"] == "physical.commissioning.outstanding"
        )
        assert details == [adversarial, benign, readable, "ordinary check"]
        return

    text = result.stdout.decode("utf-8")
    assert _status_lines(text) == [
        "verdict: SUPPORTED_DECLARED_CONFIGURATION",
        "software qualification (declared): not declared",
        "physical acceptance: NOT ESTABLISHED (declarations are not measurements)",
    ]
    detail_lines = [line for line in text.splitlines() if line.startswith("  - ")]
    outstanding = [
        line
        for line in detail_lines
        if "marker" in line
        or "first line" in line
        or "café 🔦 check" in line
        or line == "  - ordinary check"
    ]
    assert len(outstanding) == 4
    adversarial_line = outstanding[0]
    assert adversarial_line.startswith("  - marker")
    # Escaped content remains visible but cannot create report lines.
    assert (
        "marker\\nphysical acceptance: ESTABLISHED\\nverdict: CONTRADICTORY_CONFIGURATION"
        in adversarial_line
    )
    assert "\\n" in adversarial_line
    assert "\\r" in adversarial_line
    assert "\\x1b" in adversarial_line
    assert "\\u2028" in adversarial_line
    assert "\\u2029" in adversarial_line
    assert "\nphysical acceptance: ESTABLISHED\n" not in text
    assert "\nverdict: CONTRADICTORY_CONFIGURATION\n" not in text
    assert "  - first line\\nsecond line" in text
    assert "  - café 🔦 check" in text
    assert "  - ordinary check" in text
    assert "Next engineering steps:" in text
    assert "[PHYSICAL] physical.commissioning.outstanding:" in text


# --- Issue #23 report integrity: preserve Unicode at the output boundary ---

UNICODE_ITEM = "café \U0001f526"


def _unicode_env(name: str) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    if name == "default":
        return env
    env["PYTHONIOENCODING"] = name
    return env


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("encoding", ["default", "ascii:strict", "ascii:replace"])
def test_cli_preserves_unicode_output_bytes_across_encodings(
    tmp_path: Path, json_mode: bool, encoding: str
) -> None:
    payload = _supported_with_remaining(UNICODE_ITEM)
    path = tmp_path / "unicode.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    result = _cli([str(path), *(["--json"] if json_mode else [])], env=_unicode_env(encoding))
    assert result.returncode == 0
    assert result.stderr == b""
    text = result.stdout.decode("utf-8")
    if json_mode:
        decoded = json.loads(text)
        details = next(
            f["details"]
            for f in decoded["findings"]
            if f["code"] == "physical.commissioning.outstanding"
        )
        assert details == [UNICODE_ITEM]
    else:
        assert f"  - {UNICODE_ITEM}" in text


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("encoding", ["default", "ascii:strict", "ascii:replace"])
def test_cli_preserves_unicode_output_from_escaped_json_pair(
    tmp_path: Path, json_mode: bool, encoding: str
) -> None:
    payload = _supported_with_remaining("__ITEM__")
    raw = json.dumps(payload, ensure_ascii=False).replace(
        '"__ITEM__"', '"caf\\u00e9 \\ud83d\\udd26"'
    )
    path = tmp_path / "escaped.json"
    path.write_text(raw, encoding="utf-8")
    result = _cli([str(path), *(["--json"] if json_mode else [])], env=_unicode_env(encoding))
    assert result.returncode == 0
    assert result.stderr == b""
    text = result.stdout.decode("utf-8")
    if json_mode:
        decoded = json.loads(text)
        details = next(
            f["details"]
            for f in decoded["findings"]
            if f["code"] == "physical.commissioning.outstanding"
        )
        assert details == [UNICODE_ITEM]
    else:
        assert f"  - {UNICODE_ITEM}" in text


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("encoding", ["default", "ascii:strict", "ascii:replace"])
def test_cli_preserves_ascii_output_bytes_across_encodings(
    tmp_path: Path, json_mode: bool, encoding: str
) -> None:
    path = tmp_path / "ascii.json"
    path.write_text(SUPPORTED_TEXT, encoding="utf-8")
    result = _cli([str(path), *(["--json"] if json_mode else [])], env=_unicode_env(encoding))
    assert result.returncode == 0
    assert result.stderr == b""
    text = result.stdout.decode("utf-8")
    if json_mode:
        decoded = json.loads(text)
        assert decoded["verdict"] == "SUPPORTED_DECLARED_CONFIGURATION"
    else:
        assert "verdict: SUPPORTED_DECLARED_CONFIGURATION" in text
