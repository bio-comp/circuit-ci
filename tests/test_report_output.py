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


def invoke_raw(alias, state, plan, raw, cwd, *, driver=None, receipt=None):
    script = str(Path(sys.executable).with_name(alias))
    args = [script, str(state), "--pack", "psu"]
    if plan is not None:
        args.extend(["--plan", str(plan)])
    args.extend(["--out", raw])
    if driver is not None:
        args = [sys.executable, "-B", "-c", driver, str(receipt), *args]
    return subprocess.run(args, cwd=cwd, capture_output=True, check=False)


def tree_snapshot(root):
    return {
        p.relative_to(root): (
            ("link", os.readlink(p))
            if p.is_symlink()
            else ("directory",)
            if p.is_dir()
            else ("file", p.read_bytes())
        )
        for p in root.rglob("*")
    }


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("mode", ["ordinary", "paired"])
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("ending", ["/", "/.", "///"])
@pytest.mark.parametrize("absolute", [False, True])
def test_directory_only_output_spelling(alias, mode, existing, ending, absolute, tmp_path):
    state, plan = report_inputs(tmp_path, mode, "HARD_FAIL")
    actual = tmp_path / "actual"
    actual.mkdir()
    prior = actual / "prev.json"
    if existing:
        prior.write_bytes(SENTINEL)
    before = tree_snapshot(tmp_path)
    raw = str(prior if absolute else prior.relative_to(tmp_path)) + ending
    result = invoke_raw(alias, state, plan, raw, tmp_path)
    assert_output_error(result)
    assert result.returncode == 2
    assert tree_snapshot(tmp_path) == before


STAGING_DRIVER = """
import json
import os
import runpy
import sys
from pathlib import Path
receipt, alias, *args = sys.argv[1:]
events = []
def audit(event, args):
    if event == "tempfile.mkstemp":
        path = Path(args[0])
        if path.name.startswith(".cci-"):
            st = path.parent.stat()
            events.append([str(path), st.st_dev, st.st_ino])
sys.addaudithook(audit)
sys.argv = [alias, *args]
try:
    runpy.run_path(alias, run_name="__main__")
finally:
    Path(receipt).write_text(json.dumps(events))
"""


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("mode", ["ordinary", "paired"])
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize(
    "spelling", ["actual/./prev..json", "nav/direct/prev..json", "nav/jump/../prev..json"]
)
@pytest.mark.parametrize("readonly_nav", [False, True])
def test_staging_beside_resolved_destination(
    alias, mode, existing, spelling, readonly_nav, tmp_path
):
    case = tmp_path / "case"
    case.mkdir()
    state, plan = report_inputs(case, mode, "MISSING_DATA")
    nav, actual = case / "nav", case / "actual"
    nav.mkdir()
    (actual / "leaf").mkdir(parents=True)
    (nav / "jump").symlink_to(actual / "leaf", target_is_directory=True)
    (nav / "direct").symlink_to(actual, target_is_directory=True)
    (nav / "unrelated").write_bytes(b"keep nav")
    (actual / "unrelated").write_bytes(b"keep actual")
    prior = actual / "prev..json"
    if existing:
        prior.write_bytes(SENTINEL)
    assert (nav / "jump" / "..").samefile(actual)
    before = tree_snapshot(case)
    actual_identity = actual.stat()
    receipt = tmp_path / "staging.json"
    if readonly_nav:
        nav.chmod(0o555)
    try:
        if readonly_nav and (os.access(nav, os.W_OK) or not os.access(nav, os.X_OK)):
            pytest.skip("requires an unprivileged searchable, non-writable directory")
        result = invoke_raw(
            alias, state, plan, spelling, case, driver=STAGING_DRIVER, receipt=receipt
        )
    finally:
        nav.chmod(0o755)
    assert result.returncode == 0, result.stderr
    assert not result.stderr and result.stdout.startswith(b"wrote ")
    events = json.loads(receipt.read_bytes())
    assert len(events) == 1
    staged, dev, ino = events[0]
    assert (dev, ino) == (actual_identity.st_dev, actual_identity.st_ino)
    assert not Path(staged).exists()
    assert_verdict(json.loads(prior.read_bytes()), mode, "MISSING_DATA")
    before[prior.relative_to(case)] = ("file", prior.read_bytes())
    assert tree_snapshot(case) == before


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("target", ["ordinary", "paired-state", "paired-plan"])
def test_alias_under_symlink_parent_step(alias, target, tmp_path):
    mode = "ordinary" if target == "ordinary" else "paired"
    state, plan = report_inputs(tmp_path, mode, "AUTO_PASS")
    nav, actual = tmp_path / "nav", tmp_path / "actual"
    nav.mkdir()
    (actual / "leaf").mkdir(parents=True)
    (nav / "jump").symlink_to(actual / "leaf", target_is_directory=True)
    selected = plan if target == "paired-plan" else state
    assert selected is not None
    os.link(selected, actual / "aliased.json")
    assert (nav / "jump" / ".." / "aliased.json").samefile(selected)
    before = tree_snapshot(tmp_path)
    result = invoke_raw(alias, state, plan, "nav/jump/../aliased.json", tmp_path)
    assert_output_error(result)
    assert result.returncode == 2
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("parent", ["absent", "regular"])
def test_invalid_intermediate_parent_not_simplified(alias, parent, tmp_path):
    state, plan = report_inputs(tmp_path, "paired", "AUTO_PASS")
    (tmp_path / "regular").write_bytes(b"not a directory")
    (tmp_path / "prev.json").write_bytes(SENTINEL)
    before = tree_snapshot(tmp_path)
    result = invoke_raw(alias, state, plan, parent + "/../prev.json", tmp_path)
    assert_output_error(result)
    assert result.returncode == 1
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("invalid", ["state", "plan"])
def test_input_validation_precedes_directory_only_output(alias, invalid, tmp_path):
    state, plan = report_inputs(tmp_path, "paired", "AUTO_PASS")
    assert plan is not None
    (state if invalid == "state" else plan).write_bytes(b"{")
    before = tree_snapshot(tmp_path)
    result = invoke_raw(alias, state, plan, "prev.json/", tmp_path)
    assert result.returncode == 2
    assert result.stdout == b"" and invalid.encode() in result.stderr
    assert b"Traceback" not in result.stderr
    assert tree_snapshot(tmp_path) == before
