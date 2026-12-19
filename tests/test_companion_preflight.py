"""Declared-evidence controls for the standalone LAN Lantern preflight."""

from __future__ import annotations

import json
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
