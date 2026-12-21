"""Issue #12A R1: real stdout delivery errors and genuine op-amp conflict."""

from __future__ import annotations

import json
import os
import re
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
def limited_stdout(
    alias: str, state: Path, paired: bool, gate: bool, output: Path, pass_state: bool
):
    args = [str(Path(sys.executable).with_name(alias)), str(state)]
    if paired:
        plan = state.parent / "plan.json"
        raw = json.loads(state.read_bytes())
        write_input(
            plan,
            plan_data(
                value_edit("R1", 100 if pass_state else 1000),
                base=state_identity(CircuitStateV2.model_validate(raw)),
            ),
        )
        args += ["--plan", str(plan)]
    if gate:
        args.append("--gate")

    normal = subprocess.run(args, capture_output=True, check=False)
    assert normal.returncode == (3 if gate and not pass_state else 0), normal.stderr
    report = json.loads(normal.stdout)
    selected = report["after"]["result"] if paired else report
    assert selected["status"] == ("AUTO_PASS" if pass_state else "HARD_FAIL")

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
    proc = limited_stdout(alias, state, paired, gate, tmp_path / "partial.json", pass_state)
    assert proc.returncode == 1, (proc.returncode, proc.stderr)
    assert b"Traceback" not in proc.stderr
    assert b"output" in proc.stderr.lower() or b"stdout" in proc.stderr.lower()
    assert (tmp_path / "partial.json").stat().st_size == 64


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


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("gate", [False, True])
def test_file_receipt_closed_pipe(alias, gate, tmp_path):
    state = tmp_path / "state.json"
    out = tmp_path / "report.json"
    write_input(state, fixture())
    args = [str(Path(sys.executable).with_name(alias)), str(state), "--out", str(out)]
    if gate:
        args.append("--gate")
    rd, wr = os.pipe()
    os.close(rd)
    try:
        proc = subprocess.run(args, stdout=wr, stderr=subprocess.PIPE, check=False)
    finally:
        os.close(wr)
    assert proc.returncode == 1
    assert b"Cannot deliver stdout" in proc.stderr
    assert b"Traceback" not in proc.stderr
    assert json.loads(out.read_bytes())["status"] == "AUTO_PASS"


def delivery_case(root: Path, pass_state: bool, paired: bool) -> list[str]:
    """CLI operands for a passing or nonpassing run, optionally with a plan."""
    state = root / "state.json"
    raw = fixture(r1=100 if pass_state else 1000, r2=1000)
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    write_input(state, raw)
    args = [str(state)]
    if paired:
        plan = root / "plan.json"
        write_input(
            plan,
            plan_data(
                value_edit("R1", 100 if pass_state else 1000),
                base=state_identity(CircuitStateV2.model_validate(raw)),
            ),
        )
        args += ["--plan", str(plan)]
    return args


def closed_stdout(alias: str, args: list[str], marker: Path):
    """Run with descriptor 1 closed before exec under a real shell with set -e."""
    return subprocess.run(
        [
            "bash",
            "-e",
            "-c",
            'marker=$1; shift; "$@" 1>&-; printf continued > "$marker"',
            "probe",
            str(marker),
            str(Path(sys.executable).with_name(alias)),
            *args,
        ],
        capture_output=True,
        check=False,
    )


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("pass_state", [False, True])
def test_absent_stdout_is_a_delivery_failure(alias, paired, gate, pass_state, tmp_path):
    """A closed descriptor 1 must fail the run, not silently complete a gate."""
    args = delivery_case(tmp_path, pass_state, paired)
    if gate:
        args.append("--gate")
    marker = tmp_path / "continued"
    proc = closed_stdout(alias, args, marker)
    assert proc.returncode == 1, (proc.returncode, proc.stderr)
    assert not marker.exists()
    assert b"Cannot deliver stdout" in proc.stderr
    assert b"Traceback" not in proc.stderr


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("gate", [False, True])
def test_absent_stdout_receipt_fails_after_file_commit(alias, gate, tmp_path):
    """The committed report survives, but its undeliverable receipt fails the run."""
    args = delivery_case(tmp_path, True, False)
    out = tmp_path / "report.json"
    args += ["--out", str(out)]
    if gate:
        args.append("--gate")
    marker = tmp_path / "continued"
    proc = closed_stdout(alias, args, marker)
    assert proc.returncode == 1, (proc.returncode, proc.stderr)
    assert not marker.exists()
    assert json.loads(out.read_bytes())["status"] == "AUTO_PASS"
    assert b"Cannot deliver stdout" in proc.stderr


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("pass_state", [False, True])
def test_dev_null_stdout_remains_a_functioning_destination(alias, gate, pass_state, tmp_path):
    """Intentional redirection to the null device is not an absent stream."""
    args = delivery_case(tmp_path, pass_state, False)
    if gate:
        args.append("--gate")
    with open(os.devnull, "wb") as sink:
        proc = subprocess.run(
            [str(Path(sys.executable).with_name(alias)), *args],
            stdout=sink,
            stderr=subprocess.PIPE,
            check=False,
        )
    assert proc.returncode == (0 if pass_state or not gate else 3)
    assert proc.stderr == b""


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("mode", ["combined-file", "closed-stderr-pipe", "full-stderr-file"])
def test_compound_stream_failures_exit_one(alias, paired, gate, mode, tmp_path):
    """A failed diagnostic stream must not turn exit 1 into shutdown exit 120."""
    args = delivery_case(tmp_path, True, paired)
    if gate:
        args.append("--gate")
    exe = str(Path(sys.executable).with_name(alias))

    def set_limit() -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)

    output = tmp_path / f"{mode}.stdout"
    with output.open("wb") as target:
        if mode == "combined-file":
            proc = subprocess.run(
                [exe, *args],
                stdout=target,
                stderr=subprocess.STDOUT,
                preexec_fn=set_limit,
                check=False,
            )
        elif mode == "closed-stderr-pipe":
            read_fd, write_fd = os.pipe()
            os.close(read_fd)
            try:
                proc = subprocess.run(
                    [exe, *args],
                    stdout=target,
                    stderr=write_fd,
                    preexec_fn=set_limit,
                    check=False,
                )
            finally:
                os.close(write_fd)
        else:
            diagnostic = tmp_path / f"{mode}.stderr"
            diagnostic.write_bytes(b"x" * 64)
            with diagnostic.open("ab") as stderr_target:
                proc = subprocess.run(
                    [exe, *args],
                    stdout=target,
                    stderr=stderr_target,
                    preexec_fn=set_limit,
                    check=False,
                )
    assert proc.returncode == 1, (mode, proc.returncode)


def test_settle_stream_absent_and_closed_need_no_recovery(tmp_path):
    """Absent or already-closed streams have no buffer left for shutdown."""
    from circuit_ci.cli import app as cli

    assert cli._settle_stream(None, failed=False)
    assert cli._settle_stream(None, failed=True)
    stream = (tmp_path / "closed.txt").open("w")
    stream.close()
    assert cli._settle_stream(stream, failed=False)
    assert cli._settle_stream(stream, failed=True)


def strip_sgr(output: bytes) -> bytes:
    """Remove ANSI SGR styling from a captured diagnostic stream."""
    return re.sub(rb"\x1b\[[0-9;:]*m", b"", output)


@pytest.mark.parametrize("fault", ["unexpected", "redirect", "flush", "open"])
def test_stdout_recovery_faults(fault):
    driver = """
import errno
import sys
from unittest.mock import patch
from circuit_ci.cli import app as cli
fault = sys.argv[1]
if fault == "unexpected":
    with patch.object(cli.typer, "echo", side_effect=RuntimeError("unexpected stdout error")):
        cli._deliver_stdout("report")
else:
    def echo(text, **kwargs):
        if not kwargs.get("err"):
            raise OSError(errno.EIO, "stdout failure")
        print(text, file=sys.stderr, flush=True)
    with patch.object(cli.typer, "echo", side_effect=echo):
        if fault == "redirect":
            with patch.object(cli.os, "dup2", side_effect=OSError(errno.EIO, "redirect failure")):
                cli._deliver_stdout("report")
        elif fault == "open":
            with patch("builtins.open", side_effect=OSError(errno.EIO, "open failure")):
                cli._deliver_stdout("report")
        else:
            with patch.object(sys.stdout, "flush", side_effect=OSError(errno.EIO, "flush failure")):
                cli._deliver_stdout("report")
"""
    proc = subprocess.run([sys.executable, "-c", driver, fault], capture_output=True, check=False)
    assert proc.returncode == 1
    if fault == "unexpected":
        normalized = strip_sgr(proc.stderr)
        assert b"RuntimeError: unexpected stdout error" in normalized
        # Tracebacks carry SGR styling only on some runtimes and terminals.
        if sys.version_info >= (3, 13) and os.environ.get("FORCE_COLOR"):
            assert normalized != proc.stderr
    else:
        assert b"Cannot deliver stdout" in proc.stderr
        assert b"Traceback" not in proc.stderr
