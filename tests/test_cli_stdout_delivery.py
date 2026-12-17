"""Issue #12A R1: real stdout delivery errors and genuine op-amp conflict."""

from __future__ import annotations

import json
import os
import resource
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from test_change_cli import write_input
from test_changes import plan_data, value_edit
from test_connectivity import fixture

from circuit_ci.core.identity import state_identity
from circuit_ci.core.schemas import CircuitStateV2


# A kernel-enforced 64-byte file-size ceiling exposes buffered stdout
# failures that are otherwise deferred to CPython's interpreter shutdown.
def limited_stdout(alias: str, state: Path, paired: bool, gate: bool, output: Path):
    args = [str(Path(sys.executable).with_name(alias)), str(state)]
    if paired:
        plan = state.parent / "plan.json"
        raw = json.loads(state.read_bytes())
        write_input(
            plan,
            plan_data(
                value_edit("R1", 1000), base=state_identity(CircuitStateV2.model_validate(raw))
            ),
        )
        args += ["--plan", str(plan)]
    if gate:
        args.append("--gate")

    def set_limit() -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)

    with output.open("wb") as target:
        proc = subprocess.run(
            args, stdout=target, stderr=subprocess.PIPE, preexec_fn=set_limit, check=False
        )
    return proc


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("pass_state", [False, True])
def test_kernel_stdout_limit_is_controlled(alias, paired, gate, pass_state, tmp_path):
    state = tmp_path / "state.json"
    raw = fixture(r1=100 if pass_state else 1000, r2=1000)
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    write_input(state, raw)
    proc = limited_stdout(alias, state, paired, gate, tmp_path / "partial.json")
    assert proc.returncode == 1, (proc.returncode, proc.stderr)
    assert b"Traceback" not in proc.stderr
    assert b"output" in proc.stderr.lower() or b"stdout" in proc.stderr.lower()
    assert (tmp_path / "partial.json").stat().st_size <= 64


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("gate", [False, True])
def test_closed_pipe_controlled(alias, gate, tmp_path):
    state = tmp_path / "state.json"
    write_input(state, fixture())
    args = [str(Path(sys.executable).with_name(alias)), str(state)]
    if gate:
        args.append("--gate")
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    try:
        proc = subprocess.run(args, stdout=write_fd, stderr=subprocess.PIPE, check=False)
    finally:
        os.close(write_fd)
    assert proc.returncode == 1
    assert b"Traceback" not in proc.stderr


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_real_opamp_conflict_default_and_gate(alias, tmp_path):
    state = tmp_path / "opamp.json"
    raw = {
        "design_intent": "synthetic conflict",
        "version": "conflict-control",
        "components": {
            "U1": {"part_id": "U1", "kind": "opamp", "value": "synthetic"},
        },
        "rule_evidence": {
            "opamps": {
                "U1": {
                    "source": "synthetic explicit paths",
                    "decoupling": "absent",
                    "bias_return": "present",
                    "decoupling_capacitors": [],
                }
            }
        },
    }
    write_input(state, raw)
    args = [str(Path(sys.executable).with_name(alias)), str(state), "--pack", "opamp"]
    reporter = subprocess.run(args, capture_output=True, check=False)
    gated = subprocess.run([*args, "--gate"], capture_output=True, check=False)
    assert reporter.returncode == 0
    assert gated.returncode == 3
    assert not reporter.stderr and not gated.stderr
    report, gate_report = json.loads(reporter.stdout), json.loads(gated.stdout)
    assert report["status"] == gate_report["status"] == "CONFLICT_REQUIRES_REVIEW"
    assert report["findings"] == gate_report["findings"]
    assert any(f["severity"] == "CONFLICT" for f in report["findings"])
    for item in (report, gate_report):
        assert item["audit"]["pack_id"] == "electronics_opamp"
        assert item["audit"]["pack_version"] == "0.0.3"
        assert item["audit"]["caller_version"] == "conflict-control"
    assert report["audit"]["state_version"] == gate_report["audit"]["state_version"]
