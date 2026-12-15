"""PSU finding text must support the strict nominal decision, even at a boundary."""

import decimal
import json
import math
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest
from test_connectivity import BASE_ID, fixture

from circuit_ci.core.identity import state_identity
from circuit_ci.core.schemas import ChangePlanV1, validate_state
from circuit_ci.packs.psu.pack import lint, verify_change


def divider(version, v, first, second, watts, volts=16):
    data = fixture(first, second)
    if version == "v1":
        data.pop("connectivity")
        data["schema_version"] = version
    data["constraints"]["vin_v"] = v
    data["rule_evidence"]["output_cap"]["dc_voltage_v"] = v
    data["components"]["R1"]["max_power_watts"] = watts
    data["components"]["COUT"]["max_voltage"] = volts
    return data


def plan_for(identity, value):
    return {
        "edit_version": "v1",
        "source": "synthetic value change",
        "base_state_version": identity,
        "edits": [{"action": "SET_VALUE", "target_part_id": "R1", "new_value": value}],
    }


def check_hard(result, expected, rating, unit):
    assert result["status"] == "HARD_FAIL"
    (finding,) = result["findings"]
    assert finding["severity"] == "HARD"
    if unit == "W":
        assert finding["rule_id"] == "PSU_RATING_RESISTOR_WATTAGE"
        part = finding["message"].split(":")[0]
        assert f"components.{part}.max_power_watts" in finding["facts_used"]
    else:
        assert finding["rule_id"] == "PSU_RATING_CAP_VOLTAGE"
        assert "components.COUT.max_voltage" in finding["facts_used"]
    left, right = finding["message"].split(" > supplied rating ")
    *_, number, left_unit = left.split()
    limit, right_unit = right.split()
    assert left_unit == right_unit == unit
    shown = Fraction(number)
    assert Fraction(limit) == Fraction(str(rating)) < shown
    assert Fraction(str(rating)) < expected
    # Nine significant digits or a lossless fallback, checked without floats.
    assert abs(shown - expected) * 10**9 <= 5 * expected


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("unit,limit", [("W", 0.009), ("V", 12.0)])
@pytest.mark.parametrize("side", [-1, 0, 1])
def test_strict_boundary(version, unit, limit, side):
    rating = math.nextafter(limit, limit + side)
    if unit == "W":
        # Scherz & Monk, 4th ed., Fig. 2.43: 3 V across 1 kOhm.
        raw = divider(version, 9, 1000, 2000, rating)
        expected = Fraction(3**2, 1000)
    else:
        raw = divider(version, 12, 100, 1000, 0.012, rating)
        expected = Fraction(12)
    result = lint(validate_state(raw)).model_dump(mode="json")
    if side < 0:
        check_hard(result, expected, rating, unit)
    else:
        assert result["status"] == "AUTO_PASS"
        assert not result["findings"]


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize(
    "v,first,second,rating",
    [
        (12, 100, 1002, 0.01185766),
        (12, 100, 1002, 0.01185766845300246),
        (1, 1, 2, 0.1111111111111111),
        (1, 1, 1, 0.24999999999999997),
    ],
)
def test_report_supports_exact_decision(version, v, first, second, rating):
    drop = Fraction(v * first, first + second)
    expected = drop**2 / first
    raw = divider(version, v, first, second, rating)
    result = lint(validate_state(raw)).model_dump(mode="json")
    check_hard(result, expected, rating, "W")
    if float(expected) == rating:
        number = result["findings"][0]["message"].split(" W >")[0].split()[-1]
        assert Fraction(number) == expected
        raw["components"]["R1"]["max_power_watts"] = math.nextafter(rating, math.inf)
        assert lint(validate_state(raw)).status == "AUTO_PASS"


def evaluate(mode):
    if mode in ("v1", "v2"):
        return lint(validate_state(divider(mode, 12, 101, 990, 0.012)))
    base = validate_state(fixture())
    plan = ChangePlanV1.model_validate(plan_for(BASE_ID, mode))
    report = verify_change(base, plan)
    assert report.before.result.status == "AUTO_PASS"
    assert report.before.result.audit.state_version == BASE_ID
    assert report.after.result.audit.state_version == state_identity(report.after.state)
    return report.after.result


@pytest.mark.parametrize("mode", ["v1", "v2", 200, 201])
@pytest.mark.parametrize(
    "traps,rounding",
    [
        ([decimal.Inexact], decimal.ROUND_DOWN),
        ([decimal.Rounded], decimal.ROUND_UP),
        ([], decimal.ROUND_UP),
        ([], decimal.ROUND_DOWN),
        ([decimal.Rounded, decimal.Inexact, decimal.Underflow], decimal.ROUND_FLOOR),
    ],
)
def test_caller_context_is_unchanged_and_irrelevant(mode, traps, rounding):
    baseline = evaluate(mode)
    assert baseline.status == "HARD_FAIL"
    with decimal.localcontext() as context:
        context.prec = 3
        context.rounding = rounding
        context.capitals = 0
        context.flags[decimal.DivisionByZero] = True
        if len(traps) > 1:
            context.Emin, context.Emax = -1, 1
        for signal in traps:
            context.traps[signal] = True
        before = repr(context)
        assert evaluate(mode).findings == baseline.findings
        assert decimal.getcontext() is context
        assert repr(context) == before


@pytest.mark.parametrize("v,resistance", [(1e308, 5e-324), (1e-160, 1.0)])
def test_extreme_power(v, resistance):
    data = divider("v2", v, resistance, resistance, 5e-324, v)
    power = (Fraction(str(v)) / 2) ** 2 / Fraction(str(resistance))
    with decimal.localcontext() as context:
        context.Emin, context.Emax = -2, 2
        context.traps[decimal.Underflow] = True
        result = lint(validate_state(data)).model_dump(mode="json")
    assert len(result["findings"]) == (2 if power > Fraction("0.25") else 1)
    for finding in result["findings"]:
        rate = 5e-324 if finding["message"].startswith("R1:") else 0.25
        check_hard({**result, "findings": [finding]}, power, rate, "W")


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
@pytest.mark.parametrize("mode", ["v1", "v2", "paired"])
@pytest.mark.parametrize("to_file", [False, True])
def test_installed_report_boundary(alias, mode, to_file, tmp_path):
    rating = 0.01185766845300246
    paired = mode == "paired"
    raw = divider("v1" if mode == "v1" else "v2", 12, 10 if paired else 100, 1002, rating)
    state = validate_state(raw)
    src = tmp_path / "state.json"
    src.write_text(json.dumps(raw))
    args = [str(Path(sys.executable).with_name(alias)), str(src), "--pack", "psu"]
    if paired:
        plan = plan_for(state_identity(state), 100)
        request = tmp_path / "plan.json"
        request.write_text(json.dumps(plan))
        args.extend(["--plan", str(request)])
    dst = tmp_path / "report.json"
    if to_file:
        args.extend(["--out", str(dst)])
    run = subprocess.run(args, capture_output=True, check=True)
    assert not run.stderr
    report = json.loads(dst.read_bytes() if to_file else run.stdout)
    if paired:
        assert report["before"]["result"]["status"] == "AUTO_PASS"
        assert report["before"]["result"]["audit"]["state_version"] == state_identity(state)
        report = report["after"]["result"]
        raw["components"]["R1"]["value"] = 100
    assert report["audit"]["state_version"] == state_identity(validate_state(raw))
    check_hard(report, Fraction(3600, 303601), rating, "W")


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_voltage_above_integer_rating_keeps_last_digit(version):
    volts = math.nextafter(12.0, math.inf)
    raw = divider(version, volts, 100, 1000, 0.012, 12)
    result = lint(validate_state(raw)).model_dump(mode="json")
    check_hard(result, Fraction(str(volts)), 12, "V")


def test_second_resistor_and_independent_capacitor_survive_missing_rating():
    raw = divider("v2", 9, 1000, 2000, None, 8)
    rating = math.nextafter(0.018, 0)
    raw["components"]["R2"]["max_power_watts"] = rating
    result = lint(validate_state(raw)).model_dump(mode="json")
    missing, second, cap = result["findings"]
    assert missing["rule_id"] == "PSU_RESISTOR_WATTAGE_UNKNOWN"
    assert second["message"].startswith("R2:")
    check_hard({**result, "findings": [second]}, Fraction(6**2, 2000), rating, "W")
    check_hard({**result, "findings": [cap]}, Fraction(9), 8, "V")
