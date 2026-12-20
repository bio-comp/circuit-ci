"""Issue #12A: installed reporter versus explicit engineering gate."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_change_cli import SENTINEL, write_input
from test_changes import plan_data, rewire, value_edit
from test_connectivity import fixture
from test_report_output import FAULT_DRIVER

from circuit_ci.cli import app as cli
from circuit_ci.core.identity import state_identity
from circuit_ci.core.schemas import CircuitStateV2, Status


def run_cli(
    alias: str,
    state: Path,
    *,
    gate: bool = False,
    plan: Path | None = None,
    out: Path | None = None,
):
    args = [str(Path(sys.executable).with_name(alias)), str(state), "--pack", "psu"]
    if plan is not None:
        args += ["--plan", str(plan)]
    if out is not None:
        args += ["--out", str(out)]
    if gate:
        args += ["--gate"]
    return subprocess.run(args, capture_output=True, check=False)


def make_case(tmp_path: Path, verdict: str, paired: bool, suffix: str):
    state = tmp_path / f"state.{suffix}"
    raw = fixture()
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    plan = None
    if paired:
        plan = tmp_path / f"plan.{suffix}"
        edit = {
            "AUTO_PASS": value_edit("R1", 100),
            "HARD_FAIL": value_edit("R1", 1000),
            "MISSING_DATA": rewire(),
        }[verdict]
        write_input(plan, plan_data(edit))
    else:
        raw["schema_version"] = "v1"
        raw.pop("connectivity")
        if verdict == "HARD_FAIL":
            raw["components"]["COUT"]["max_voltage"] = 10
        elif verdict == "MISSING_DATA":
            raw["rule_evidence"].pop("divider")
    write_input(state, raw)
    return state, plan


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("suffix", ["json", "yaml"])
@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("verdict", ["AUTO_PASS", "HARD_FAIL", "MISSING_DATA"])
@pytest.mark.parametrize("gate", [False, True])
def test_cli_delivery_and_verdict(alias, suffix, paired, verdict, gate, tmp_path):
    state, plan = make_case(tmp_path, verdict, paired, suffix)
    result = run_cli(alias, state, gate=gate, plan=plan)
    assert result.returncode == (3 if gate and verdict != "AUTO_PASS" else 0), result.stderr
    assert result.stderr == b""
    report = json.loads(result.stdout)
    selected = report["after"]["result"] if paired else report
    assert selected["status"] == verdict
    assert selected["audit"]["pack_id"] == "electronics_psu"
    assert selected["audit"]["pack_version"] == ("0.0.3" if paired else "0.0.2")


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("verdict", ["AUTO_PASS", "HARD_FAIL", "MISSING_DATA"])
def test_out_is_delivered_before_gate_exit(alias, verdict, tmp_path):
    state, plan = make_case(tmp_path, verdict, True, "json")
    out = tmp_path / "report.json"
    out.write_bytes(SENTINEL)
    result = run_cli(alias, state, gate=True, plan=plan, out=out)
    assert result.returncode == (0 if verdict == "AUTO_PASS" else 3)
    assert result.stderr == b""
    assert result.stdout == f"wrote {out}\n".encode()
    report = json.loads(out.read_bytes())
    assert report["after"]["result"]["status"] == verdict


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_invalid_destination_precedes_gate_verdict(alias, tmp_path):
    state, plan = make_case(tmp_path, "HARD_FAIL", True, "json")
    out = tmp_path / "missing" / "report.json"
    result = run_cli(alias, state, gate=True, plan=plan, out=out)
    assert result.returncode == 1
    assert result.stdout == b""
    assert not out.exists()


def test_policy_is_closed_for_all_supported_statuses():
    assert cli._gate_exit_code(Status.AUTO_PASS) == 0
    for status in Status:
        if status != Status.AUTO_PASS:
            assert cli._gate_exit_code(status) == 3
    for status in (None, "AUTO_PASS", "UNKNOWN", 0):
        assert cli._gate_exit_code(status) == 3


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("verdict", ["AUTO_PASS", "HARD_FAIL"])
def test_bash_e_continuation(alias, verdict, tmp_path):
    state, plan = make_case(tmp_path, verdict, True, "json")
    marker = tmp_path / "continued"
    script = f'''set -e
"{Path(sys.executable).with_name(alias)}" "{state}" --pack psu --plan "{plan}" --gate >/dev/null
printf yes > "{marker}"
'''
    result = subprocess.run(["bash", "-e", "-c", script], capture_output=True, check=False)
    assert result.returncode == (0 if verdict == "AUTO_PASS" else 3)
    assert marker.exists() is (verdict == "AUTO_PASS")


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_reporter_still_allows_bash_continuation(alias, tmp_path):
    state, plan = make_case(tmp_path, "HARD_FAIL", True, "json")
    marker = tmp_path / "continued"
    script = f'''set -e
"{Path(sys.executable).with_name(alias)}" "{state}" --pack psu --plan "{plan}" >/dev/null
printf yes > "{marker}"
'''
    result = subprocess.run(["bash", "-e", "-c", script], capture_output=True, check=False)
    assert result.returncode == 0
    assert marker.read_text() == "yes"


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_failing_before_repaired_after_is_success(alias, tmp_path):
    raw = fixture(r1=1000, r2=1000)
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    state = tmp_path / "state.json"
    plan = tmp_path / "plan.json"
    write_input(state, raw)

    write_input(
        plan,
        plan_data(value_edit("R1", 100), base=state_identity(CircuitStateV2.model_validate(raw))),
    )
    result = run_cli(alias, state, gate=True, plan=plan)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["before"]["result"]["status"] == "HARD_FAIL"
    assert report["after"]["result"]["status"] == "AUTO_PASS"
    assert report["edits"][0]["outcome"] == "CHANGED"


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("r1,expected", [(100, 0), (1000, 3)])
def test_noop_follows_result_status(alias, r1, expected, tmp_path):
    raw = fixture(r1=r1)
    raw["generated_at"] = "2026-12-14T00:00:00Z"

    state = tmp_path / "state.json"
    plan = tmp_path / "plan.json"
    write_input(state, raw)
    write_input(
        plan,
        plan_data(value_edit("R1", r1), base=state_identity(CircuitStateV2.model_validate(raw))),
    )
    result = run_cli(alias, state, gate=True, plan=plan)
    assert result.returncode == expected
    report = json.loads(result.stdout)
    assert report["edits"][0]["outcome"] == "NO_OP"
    assert report["after"]["result"]["status"] == ("AUTO_PASS" if expected == 0 else "HARD_FAIL")


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_preexisting_pass_report_cannot_override_failed_delivery(alias, tmp_path):
    state, plan = make_case(tmp_path, "AUTO_PASS", True, "json")
    output = tmp_path / "report.json"
    initial = run_cli(alias, state, gate=True, plan=plan, out=output)
    assert initial.returncode == 0
    previous = output.read_bytes()
    digest = hashlib.sha256(previous).hexdigest()
    bad = tmp_path / "missing-parent" / "report.json"
    failure = run_cli(alias, state, gate=True, plan=plan, out=bad)
    assert failure.returncode == 1
    assert failure.stdout == b""
    assert not bad.exists()
    assert output.read_bytes() == previous
    assert hashlib.sha256(output.read_bytes()).hexdigest() == digest
    assert b"wrote" not in failure.stderr


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_stale_digest_and_two_step_validation(alias, tmp_path):
    state, _ = make_case(tmp_path, "AUTO_PASS", True, "json")
    plan = tmp_path / "plan.json"
    write_input(plan, plan_data(value_edit("R1", 100), base="sha256:v2:" + "0" * 64))
    stale = run_cli(alias, state, gate=True, plan=plan)
    assert stale.returncode == 1
    assert stale.stdout == b""
    write_input(plan, plan_data(value_edit("R1", 1000), value_edit("R3", 100)))
    invalid = run_cli(alias, state, gate=True, plan=plan)
    assert invalid.returncode == 1
    assert invalid.stdout == b""


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_both_hard_and_missing_evidence_keep_hard_first(alias, tmp_path):
    raw = fixture()
    raw["components"]["COUT"]["max_voltage"] = 10
    raw["rule_evidence"].pop("divider")
    state = tmp_path / "state.json"
    write_input(state, raw)
    result = run_cli(alias, state, gate=True)
    assert result.returncode == 3
    payload = json.loads(result.stdout)
    assert payload["status"] == "HARD_FAIL"
    assert any(f["severity"] == "HARD" for f in payload["findings"])
    assert any(f["severity"] == "MISSING_DATA" for f in payload["findings"])


ANSI_SGR = re.compile(rb"\x1b\[[0-9;:]*m")


def strip_sgr(output: bytes) -> bytes:
    """Remove ANSI SGR styling so option tokens can be compared exactly."""
    return ANSI_SGR.sub(b"", output)


def has_option(output: bytes, option: str) -> bool:
    """Match one exact long option token after SGR normalization."""
    return (
        re.search(
            rb"(?<![\w-])" + re.escape(option.encode()) + rb"(?![\w-])",
            strip_sgr(output),
        )
        is not None
    )


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("forced_color", [False, True], ids=["plain", "forced-color"])
def test_invalid_input_and_help_are_independent(alias, tmp_path, forced_color):
    cli_path = str(Path(sys.executable).with_name(alias))
    environment = dict(os.environ)
    if forced_color:
        environment.pop("NO_COLOR", None)
        environment.update(FORCE_COLOR="1", TERM="xterm-256color", COLUMNS="80")
    else:
        environment.pop("FORCE_COLOR", None)
        environment.update(NO_COLOR="1", TERM="dumb")
    help_result = subprocess.run(
        [cli_path, "--help"], capture_output=True, check=False, env=environment
    )
    assert help_result.returncode == 0
    assert help_result.stderr == b""
    if forced_color:
        assert ANSI_SGR.search(help_result.stdout)
    assert has_option(help_result.stdout, "--gate")
    state = tmp_path / "state.json"
    state.write_text('{"schema_version":"v1","schema_version":"v1"}')
    invalid = run_cli(alias, state, gate=True)
    assert invalid.returncode == 2
    assert invalid.stdout == b""
    assert b"Traceback" not in invalid.stderr


def test_help_option_normalization_controls():
    split_hyphens = b"\x1b[1;36m-\x1b[0m\x1b[1;36m-gate\x1b[0m  <bool>"
    assert strip_sgr(split_hyphens) == b"--gate  <bool>"
    assert has_option(split_hyphens, "--gate")
    assert has_option(b"--\x1b[31mgate\x1b[0m  <bool>", "--gate")
    assert has_option(b"-\x1b[1m-\x1b[0mgate  <bool>", "--gate")
    assert strip_sgr(b"--gate  <bool>") == b"--gate  <bool>"
    assert has_option(b"--gate  <bool>", "--gate")
    assert not has_option(b"-- other options --", "--gate")
    assert not has_option(b"--gateway  <str>", "--gate")
    assert not has_option(b"--gated  <bool>", "--gate")
    assert not has_option(b"--gates  <bool>", "--gate")


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("link_kind", ["symlink", "hardlink", "directory"])
def test_gate_rejects_output_aliases(alias, link_kind, tmp_path):
    state, _ = make_case(tmp_path, "AUTO_PASS", False, "json")
    output = tmp_path / "destination.json"
    if link_kind == "symlink":
        output.symlink_to(state)
    elif link_kind == "hardlink":
        os.link(state, output)
    else:
        output.mkdir()
    original = state.read_bytes()
    result = run_cli(alias, state, gate=True, out=output)
    assert result.returncode == 2
    assert result.stdout == b""
    assert state.read_bytes() == original


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("fault", ["write", "replace"])
def test_failed_gated_delivery_preserves_existing_auto_pass(alias, fault, tmp_path):
    """A prior passing report is not a receipt for a failed current invocation."""
    if fault == "write":
        pytest.importorskip("resource")
    state, plan = make_case(tmp_path, "AUTO_PASS", True, "json")
    output = tmp_path / "report.json"
    first = run_cli(alias, state, gate=True, plan=plan, out=output)
    assert first.returncode == 0
    prior = output.read_bytes()
    original_inputs = (state.read_bytes(), plan.read_bytes())
    previous_digest = hashlib.sha256(prior).hexdigest()
    command = [
        str(state),
        "--pack",
        "psu",
        "--plan",
        str(plan),
        "--out",
        str(output),
        "--gate",
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            FAULT_DRIVER,
            fault,
            str(Path(sys.executable).with_name(alias)),
            *command,
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert result.stdout == b""
    assert result.stderr and b"wrote " not in result.stderr
    assert output.read_bytes() == prior
    assert hashlib.sha256(output.read_bytes()).hexdigest() == previous_digest
    assert (state.read_bytes(), plan.read_bytes()) == original_inputs
    assert not list(tmp_path.glob(".cci-*"))


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_existing_auto_pass_does_not_authorize_failed_gate_with_hard_result(alias, tmp_path):
    """Keep old output even when the new run would be a hard engineering failure."""
    state, plan = make_case(tmp_path, "AUTO_PASS", True, "json")
    out = tmp_path / "report.json"
    assert run_cli(alias, state, gate=True, plan=plan, out=out).returncode == 0
    prior = out.read_bytes()
    write_input(plan, plan_data(value_edit("R1", 1000)))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            FAULT_DRIVER,
            "replace",
            str(Path(sys.executable).with_name(alias)),
            str(state),
            "--pack",
            "psu",
            "--plan",
            str(plan),
            "--out",
            str(out),
            "--gate",
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert result.stdout == b""
    assert out.read_bytes() == prior
    assert b"wrote " not in result.stderr


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_opamp_gate_preserves_report_pack(alias):
    """The second experimental pack takes the same opt-in process policy."""
    state = Path(__file__).resolve().parents[1] / "docs" / "example_state_psu.yaml"
    command = [str(Path(sys.executable).with_name(alias)), str(state), "--pack", "opamp"]
    reporter = subprocess.run(command, capture_output=True, check=False)
    gate = subprocess.run([*command, "--gate"], capture_output=True, check=False)
    assert reporter.returncode == 0
    assert gate.returncode == 3
    reported = json.loads(reporter.stdout)
    gated = json.loads(gate.stdout)
    # Each report generates an independent audit timestamp; gate policy must
    # not alter identity, pack metadata, findings or status.
    reported["audit"].pop("generated_at")
    gated["audit"].pop("generated_at")
    assert gated == reported
    assert gate.stderr == b""
    assert gated["status"] == "MISSING_DATA"
