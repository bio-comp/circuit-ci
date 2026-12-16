"""Exercise the installed root reporters and shared strict state/plan ingress."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_changes import (
    applied_value,
    assert_value_report,
    plan_data,
    rewire,
    value_edit,
)
from test_connectivity import BASE_ID, fixture

SENTINEL = b"\x00previous report\xff\n"


def write_input(path, data):
    if path.suffix == ".json":
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def invoke(alias, state, plan=None, out=None, pack="psu"):
    args = [str(Path(sys.executable).with_name(alias)), str(state), "--pack", pack]
    if plan is not None:
        args.extend(["--plan", str(plan)])
    if out is not None:
        args.extend(["--out", str(out)])
    return subprocess.run(args, capture_output=True, check=False)


def inputs(tmp_path, suffix, edits=None):
    state = tmp_path / f"state.{suffix}"
    request = tmp_path / f"plan.{suffix}"
    raw = fixture()
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    write_input(state, raw)
    write_input(request, plan_data(*(edits or [value_edit("R1", 1000)])))
    return state, request


@pytest.mark.parametrize("alias,suffix", [("cci", "yaml"), ("circuitci", "json")])
def test_installed_value_change(alias, suffix, tmp_path):
    state, request = inputs(tmp_path, suffix)
    out = tmp_path / "report.json" if suffix == "json" else None
    result = invoke(alias, state, request, out)
    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    payload = json.loads(out.read_bytes() if out is not None else result.stdout)
    assert_value_report(
        payload,
        1000,
        1000,
        "HARD_FAIL",
        [applied_value("R1", 100, 1000)],
        plan_data(value_edit("R1", 1000)),
    )
    ordinary = invoke(alias, state)
    assert ordinary.returncode == 0
    report = json.loads(ordinary.stdout)
    assert report["status"] == "AUTO_PASS"
    assert report["audit"]["state_version"] == BASE_ID


@pytest.mark.parametrize("alias,suffix", [("cci", "yaml"), ("circuitci", "json")])
def test_installed_rewire(alias, suffix, tmp_path):
    state, request = inputs(tmp_path, suffix, [rewire()])
    result = invoke(alias, state, request)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["before"]["result"]["status"] == "AUTO_PASS"
    assert report["after"]["result"]["status"] == "MISSING_DATA"
    assert [f["rule_id"] for f in report["after"]["result"]["findings"]] == [
        "PSU_DIVIDER_TOPOLOGY_UNKNOWN"
    ]
    assert report["after"]["state"]["rule_evidence"]["divider"] is None
    assert (
        report["after"]["state"]["rule_evidence"]["output_cap"]
        == (report["before"]["state"]["rule_evidence"]["output_cap"])
    )
    assert report["edits"] == [
        {
            "action": "REWIRE",
            "target_part_id": "R2",
            "pin": "1",
            "old_net": "N2",
            "new_net": "N1",
            "outcome": "CHANGED",
        }
    ]


def assert_invalid(result, code):
    assert result.returncode == code, result.stderr
    assert result.stdout == b""
    assert result.stderr
    assert b"Traceback" not in result.stderr


@pytest.mark.parametrize("alias,suffix", [("cci", "yaml"), ("circuitci", "json")])
@pytest.mark.parametrize("target", ["state", "plan"])
@pytest.mark.parametrize("defect", ["utf8", "nested_duplicate", "underflow", "syntax"])
def test_lexical_errors_share_ingress(alias, suffix, target, defect, tmp_path):
    state, request = inputs(tmp_path, suffix)
    path = state if target == "state" else request
    text = path.read_text(encoding="utf-8")
    if defect == "utf8":
        raw = b"\xff"
    elif defect == "syntax":
        raw = b"{"
    elif suffix == "json":
        key = '"vin_v": 12' if target == "state" else '"new_value": 1000'
        replacement = (
            f"{key}, {key}" if defect == "nested_duplicate" else key.split(":")[0] + ": 1e-999"
        )
        assert key in text
        raw = text.replace(key, replacement, 1).encode()
    else:
        key = "vin_v: 12" if target == "state" else "new_value: 1000"
        assert key in text
        replacement = (
            f"{key}\n  {key}"
            if defect == "nested_duplicate"
            else key.split(":")[0] + ": !!float 1e-999"
        )
        raw = text.replace(key, replacement, 1).encode()
    path.write_bytes(raw)
    out = tmp_path / "absent.json"
    assert_invalid(invoke(alias, state, request, out), 2)
    assert not out.exists()
    out.write_bytes(SENTINEL)
    assert_invalid(invoke(alias, state, request, out), 2)
    assert out.read_bytes() == SENTINEL


@pytest.mark.parametrize("target", ["state", "plan"])
@pytest.mark.parametrize("defect", ["null_tag", "merge", "alias_duplicate", "numeric_tag"])
def test_yaml_lexical_controls(target, defect, tmp_path):
    state, request = inputs(tmp_path, "yaml")
    path = state if target == "state" else request
    if target == "state":
        key, indent = "vin_v: 12", "  "
    else:
        key, indent = "new_value: 1000", "  "
    raw = path.read_text(encoding="utf-8")
    assert key in raw
    replacements = {
        "null_tag": key.split(":")[0] + ": !!null -1",
        "numeric_tag": key.split(":")[0] + ": !!float 1:99",
        "merge": f"{key}\n{indent}<<: {{extra: 1}}",
        "alias_duplicate": f"{key.split(':')[0]}: &same 12\n{indent}{key.split(':')[0]}: *same",
    }
    path.write_text(raw.replace(key, replacements[defect], 1), encoding="utf-8")
    assert_invalid(invoke("cci", state, request), 2)


@pytest.mark.parametrize("alias,suffix", [("cci", "yaml"), ("circuitci", "json")])
@pytest.mark.parametrize(
    "defect,code",
    [
        ("state_version", 1),
        ("plan_version", 1),
        ("state_null", 1),
        ("plan_null", 1),
        ("invalid_target", 1),
        ("stale", 1),
        ("invalid_second", 1),
        ("v1_plan", 2),
        ("opamp_plan", 2),
        ("v2_opamp", 2),
        ("plan_bool", 1),
    ],
)
def test_schema_or_operation_failure_has_no_report(alias, suffix, defect, code, tmp_path):
    state, request = inputs(tmp_path, suffix)
    st, pl = fixture(), plan_data(value_edit("R1", 1000))
    pack = "psu"
    selected_plan = request
    if defect == "state_version":
        st["schema_version"] = "v3"
    elif defect == "plan_version":
        pl["edit_version"] = "v2"
    elif defect == "state_null":
        st["connectivity"] = None
    elif defect == "plan_null":
        pl["edits"][0]["new_value"] = None
    elif defect == "invalid_target":
        pl["edits"][0]["target_part_id"] = "COUT"
    elif defect == "stale":
        pl["base_state_version"] = "sha256:v2:" + "0" * 64
    elif defect == "invalid_second":
        pl["edits"].append(rewire(old="N0"))
    elif defect == "v1_plan":
        st.pop("connectivity")
        st["schema_version"] = "v1"
    elif defect == "opamp_plan":
        pack = "opamp"
    elif defect == "v2_opamp":
        pack, selected_plan = "opamp", None
    else:
        pl["edits"][0]["new_value"] = True
    write_input(state, st)
    write_input(request, pl)
    out = tmp_path / "report.json"
    assert_invalid(invoke(alias, state, selected_plan, pack=pack), code)
    assert_invalid(invoke(alias, state, selected_plan, out, pack), code)
    assert not out.exists()
    out.write_bytes(SENTINEL)
    assert_invalid(invoke(alias, state, selected_plan, out, pack), code)
    assert out.read_bytes() == SENTINEL


def test_valid_aliases_and_numeric_forms(tmp_path):
    state, request = inputs(tmp_path, "yaml")
    raw = request.read_text(encoding="utf-8")
    raw = raw.replace("source: synthetic value change", "source: &target R1")
    raw = raw.replace("target_part_id: R1", "target_part_id: *target")
    raw = raw.replace("new_value: 1000", "new_value: !!float 16:40")
    request.write_text(raw, encoding="utf-8")
    result = invoke("cci", state, request)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["after"]["state"]["components"]["R1"]["value"] == 1000


@pytest.mark.parametrize("alias,suffix", [("cci", "yaml"), ("circuitci", "json")])
def test_plan_accepts_representable_subnormal(alias, suffix, tmp_path):
    state, request = inputs(tmp_path, suffix, [value_edit("R1", 5e-324)])
    result = invoke(alias, state, request)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["edits"][0]["new_value"].hex() == "0x0.0000000000001p-1022"
    assert payload["after"]["state"]["components"]["R1"]["value"] == 5e-324
    assert payload["after"]["result"]["status"] == "AUTO_PASS"


@pytest.mark.parametrize("target", ["state", "plan"])
def test_directory_is_controlled_input_failure(target, tmp_path):
    state, request = inputs(tmp_path, "yaml")
    if target == "state":
        state = tmp_path
    else:
        request = tmp_path
    out = tmp_path / "report.json"
    out.write_bytes(SENTINEL)
    assert_invalid(invoke("cci", state, request, out), 2)
    assert out.read_bytes() == SENTINEL


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("target", ["state", "plan"])
@pytest.mark.parametrize("escape", [r'"\U00110000"', r'"\UFFFFFFFF"'])
def test_r1_out_of_range_yaml_escape(alias, target, escape, tmp_path):
    state, request = inputs(tmp_path, "yaml")
    path, old = (
        (state, "version: same")
        if target == "state"
        else (request, "source: synthetic value change")
    )
    raw = path.read_text(encoding="utf-8")
    assert old in raw
    path.write_text(raw.replace(old, old.split(":")[0] + ": " + escape, 1), encoding="utf-8")
    out = tmp_path / "report.json"
    assert_invalid(invoke(alias, state, request), 2)
    assert_invalid(invoke(alias, state, request, out), 2)
    assert not out.exists()
    out.write_bytes(SENTINEL)
    assert_invalid(invoke(alias, state, request, out), 2)
    assert out.read_bytes() == SENTINEL


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("target", ["state", "plan"])
@pytest.mark.parametrize(
    "escape,want",
    [
        (r'"\U00000041"', "A"),
        (r'"\U0010FFFF"', chr(0x10FFFF)),
        (r'"\\U00110000"', r"\U00110000"),
        (r"'\U00110000'", r"\U00110000"),
    ],
)
def test_r1_valid_yaml_escape_and_quoted_literal(alias, target, escape, want, tmp_path):
    state, request = inputs(tmp_path, "yaml")
    path, old = (
        (state, "version: same")
        if target == "state"
        else (request, "source: synthetic value change")
    )
    raw = path.read_text(encoding="utf-8")
    assert old in raw
    path.write_text(raw.replace(old, old.split(":")[0] + ": " + escape, 1), encoding="utf-8")
    result = invoke(alias, state, request)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    report = json.loads(result.stdout)
    if target == "state":
        assert report["before"]["result"]["audit"]["caller_version"] == want
        assert report["after"]["result"]["audit"]["caller_version"] == want
    else:
        assert report["plan"]["source"] == want
    assert report["after"]["result"]["status"] == "HARD_FAIL"


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("omit", [True, False])
def test_r1_missing_vin_cap_hard_in_both_report_paths(alias, omit, tmp_path):
    from test_changes import R1_MISSING_VIN_ID, assert_r1_cap_report

    state, request = inputs(tmp_path, "yaml")
    raw = fixture()
    raw["components"]["COUT"]["max_voltage"] = 10
    raw["constraints"]["vin_v"] = None
    if omit:
        del raw["constraints"]["vin_v"]
    write_input(state, raw)
    write_input(
        request, plan_data(rewire(), base=R1_MISSING_VIN_ID, source="director topology change")
    )
    ordinary = invoke(alias, state)
    assert ordinary.returncode == 0 and not ordinary.stderr
    assert_r1_cap_report(json.loads(ordinary.stdout), False)
    pair = invoke(alias, state, request)
    assert pair.returncode == 0 and not pair.stderr
    report = json.loads(pair.stdout)
    assert_r1_cap_report(report["before"]["result"], False)
    assert_r1_cap_report(report["after"]["result"], True)
