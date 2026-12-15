"""Issue #28: reporter delivery must preserve caller inputs and prior reports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_change_cli import SENTINEL, invoke, write_input
from test_changes import plan_data, rewire, value_edit
from test_connectivity import fixture


def report_inputs(root, mode, verdict):
    """Fresh synthetic state/plan; expected status is selected independently."""
    raw = fixture()
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    state = root / "state.json"
    plan = None
    if mode == "ordinary":
        raw.pop("connectivity")
        raw["schema_version"] = "v1"
        if verdict == "HARD_FAIL":
            raw["components"]["COUT"]["max_voltage"] = 10
        elif verdict == "MISSING_DATA":
            raw["rule_evidence"].pop("divider")
    else:
        plan = root / "plan.json"
        edit = {
            "AUTO_PASS": value_edit("R1", 100),
            "HARD_FAIL": value_edit("R1", 1000),
            "MISSING_DATA": rewire(),
        }[verdict]
        write_input(plan, plan_data(edit))
    write_input(state, raw)
    return state, plan


def snapshot(state, plan):
    return {p: p.read_bytes() for p in (state, plan) if p is not None}


def assert_preserved(before):
    assert {p: p.read_bytes() for p in before} == before


def assert_output_error(result):
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert result.stdout == b""
    assert result.stderr
    assert b"Traceback" not in result.stderr
    assert b"wrote " not in result.stderr
    assert b"output" in result.stderr.lower() or b"--out" in result.stderr


def assert_verdict(data, mode, expected):
    if mode == "paired":
        assert data["before"]["result"]["status"] == "AUTO_PASS"
        assert data["after"]["result"]["status"] == expected
    else:
        assert data["status"] == expected


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("verdict", ["AUTO_PASS", "HARD_FAIL", "MISSING_DATA"])
@pytest.mark.parametrize("target", ["ordinary", "paired-state", "paired-plan"])
@pytest.mark.parametrize("spelling", ["same", "relative", "hardlink", "symlink"])
def test_input_identity_collision_preserves_bytes(alias, verdict, target, spelling, tmp_path):
    mode = "ordinary" if target == "ordinary" else "paired"
    state, plan = report_inputs(tmp_path, mode, verdict)
    selected = plan if target == "paired-plan" else state
    assert selected is not None
    before = snapshot(state, plan)
    if spelling == "same":
        out = selected
    elif spelling == "relative":
        child = tmp_path / "child"
        child.mkdir()
        out = Path(os.path.relpath(child, Path.cwd())) / ".." / selected.name
    else:
        out = tmp_path / "alias.json"
        try:
            if spelling == "hardlink":
                os.link(selected, out)
            else:
                out.symlink_to(selected)
        except (OSError, NotImplementedError) as error:
            pytest.skip(f"filesystem does not support {spelling}: {error}")
        before[out] = selected.read_bytes()
    original_inode = selected.stat().st_ino
    result = invoke(alias, state, plan, out)
    assert_output_error(result)
    assert_preserved(before)
    assert selected.stat().st_ino == original_inode
    if spelling == "symlink":
        assert out.is_symlink()
    if spelling == "hardlink":
        assert out.stat().st_ino == original_inode


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("mode", ["ordinary", "paired"])
@pytest.mark.parametrize("verdict", ["AUTO_PASS", "HARD_FAIL", "MISSING_DATA"])
def test_distinct_report_and_stdout_deliver_completed_verdict(alias, mode, verdict, tmp_path):
    state, plan = report_inputs(tmp_path, mode, verdict)
    before = snapshot(state, plan)
    result = invoke(alias, state, plan)
    assert result.returncode == 0 and result.stderr == b""
    assert_verdict(json.loads(result.stdout), mode, verdict)
    out = tmp_path / "report.json"
    for prior in (False, True):
        if prior:
            out.write_bytes(SENTINEL)
        result = invoke(alias, state, plan, out)
        assert result.returncode == 0 and result.stderr == b""
        assert result.stdout == f"wrote {out}\n".encode()
        assert_verdict(json.loads(out.read_bytes()), mode, verdict)
        assert_preserved(before)
        assert set(tmp_path.iterdir()) == set(before) | {out}


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("mode", ["ordinary", "paired"])
@pytest.mark.parametrize(
    "destination", ["directory", "missing-parent", "dangling-link", "distinct-link"]
)
def test_invalid_destination_has_no_receipt(alias, mode, destination, tmp_path):
    state, plan = report_inputs(tmp_path, mode, "AUTO_PASS")
    before = snapshot(state, plan)
    out = tmp_path / "report.json"
    if destination == "directory":
        out.mkdir()
    elif destination == "missing-parent":
        out = tmp_path / "absent-parent" / "report.json"
    else:
        target = tmp_path / "link-target.json"
        if destination == "distinct-link":
            target.write_bytes(SENTINEL)
            before[target] = SENTINEL
        try:
            out.symlink_to(target)
        except (OSError, NotImplementedError) as error:
            pytest.skip(f"filesystem does not support symlinks: {error}")
    entries = set(tmp_path.iterdir())
    result = invoke(alias, state, plan, out)
    assert_output_error(result)
    assert_preserved(before)
    assert set(tmp_path.iterdir()) == entries
    if destination == "directory":
        assert out.is_dir() and not list(out.iterdir())
    elif destination == "missing-parent":
        assert not out.parent.exists()
    else:
        assert out.is_symlink()
        assert target.exists() == (destination == "distinct-link")


# Execute the installed console script under the exact interpreter. A real
# kernel file-size limit causes a short/failed write, including buffered close.
# Only the final OS rename is substituted for the deterministic replacement fault.
FAULT_DRIVER = """
import errno
import os
import runpy
import sys
from pathlib import Path
fault, alias, *args = sys.argv[1:]
sys.argv = [alias, *args]
if fault == "write":
    import resource
    import signal
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))
else:
    real_replace = os.replace
    target = Path(args[args.index("--out") + 1])
    def replace(src, dst, *a, **kw):
        if Path(dst) == target:
            if fault == "unexpected":
                raise RuntimeError("synthetic unrelated programming error")
            raise PermissionError(errno.EACCES, "synthetic replacement failure", str(dst))
        return real_replace(src, dst, *a, **kw)
    os.replace = replace
runpy.run_path(alias, run_name="__main__")
"""


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("mode", ["ordinary", "paired"])
@pytest.mark.parametrize("fault", ["write", "replace"])
@pytest.mark.parametrize("existing", [False, True])
def test_delivery_failure_preserves_inputs_and_previous_report(
    alias, mode, fault, existing, tmp_path
):
    if fault == "write":
        pytest.importorskip("resource")
    state, plan = report_inputs(tmp_path, mode, "HARD_FAIL")
    before = snapshot(state, plan)
    out = tmp_path / "report.json"
    if existing:
        out.write_bytes(SENTINEL)
    entries = set(tmp_path.iterdir())
    args = [str(state), "--pack", "psu"]
    if plan is not None:
        args += ["--plan", str(plan)]
    args += ["--out", str(out)]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            FAULT_DRIVER,
            fault,
            str(Path(sys.executable).with_name(alias)),
            *args,
        ],
        capture_output=True,
        check=False,
    )
    assert_output_error(result)
    assert_preserved(before)
    assert set(tmp_path.iterdir()) == entries
    if fault == "replace":
        assert b"synthetic replacement failure" in result.stderr
    if existing:
        assert out.read_bytes() == SENTINEL
    else:
        assert not out.exists()


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("defect,code", [("state", 2), ("plan", 2), ("stale", 1)])
def test_invalid_inputs_keep_report_sentinel_and_inputs(alias, defect, code, tmp_path):
    state, plan = report_inputs(tmp_path, "paired", "AUTO_PASS")
    assert plan is not None
    if defect == "state":
        state.write_bytes(b"{")
    elif defect == "plan":
        plan.write_bytes(b"{")
    else:
        raw = json.loads(plan.read_bytes())
        raw["base_state_version"] = "sha256:v2:" + "0" * 64
        write_input(plan, raw)
    before = snapshot(state, plan)
    out = tmp_path / "report.json"
    for existing in (False, True):
        if existing:
            out.write_bytes(SENTINEL)
        result = invoke(alias, state, plan, out)
        assert result.returncode == code
        assert not result.stdout and result.stderr and b"Traceback" not in result.stderr
        assert_preserved(before)
        if existing:
            assert out.read_bytes() == SENTINEL
        else:
            assert not out.exists()


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_distinct_hardlinked_report_replaced_without_mutating_other_entry(alias, tmp_path):
    state, plan = report_inputs(tmp_path, "paired", "AUTO_PASS")
    before = snapshot(state, plan)
    out = tmp_path / "report.json"
    other = tmp_path / "old-report.json"
    other.write_bytes(SENTINEL)
    try:
        os.link(other, out)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"filesystem does not support hardlinks: {error}")
    result = invoke(alias, state, plan, out)
    assert result.returncode == 0 and not result.stderr
    assert_verdict(json.loads(out.read_bytes()), "paired", "AUTO_PASS")
    assert other.read_bytes() == SENTINEL
    assert not out.samefile(other)
    assert_preserved(before)


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_unexpected_programming_error_is_not_translated_to_output_error(alias, tmp_path):
    state, plan = report_inputs(tmp_path, "paired", "AUTO_PASS")
    before = snapshot(state, plan)
    out = tmp_path / "report.json"
    out.write_bytes(SENTINEL)
    assert plan is not None
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            FAULT_DRIVER,
            "unexpected",
            str(Path(sys.executable).with_name(alias)),
            str(state),
            "--plan",
            str(plan),
            "--out",
            str(out),
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert not result.stdout
    assert b"RuntimeError" in result.stderr
    assert b"synthetic unrelated programming error" in result.stderr
    assert b"Cannot write output" not in result.stderr
    assert_preserved(before)
    assert out.read_bytes() == SENTINEL
    assert set(tmp_path.iterdir()) == set(before) | {out}
