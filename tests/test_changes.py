"""Atomic change and independently bound paired-report controls."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_connectivity import BASE_ID, VECTORS, expected_bytes, fixture

from circuit_ci.core import schemas
from circuit_ci.packs.psu import pack


def value_edit(part, value):
    return {"action": "SET_VALUE", "target_part_id": part, "new_value": value}


def rewire(part="R2", pin="1", old="N2", new="N1"):
    return {
        "action": "REWIRE",
        "target_part_id": part,
        "pin": pin,
        "from_net": old,
        "to_net": new,
    }


def plan_data(*edits, base=BASE_ID, source="synthetic value change"):
    return {
        "edit_version": "v1",
        "base_state_version": base,
        "source": source,
        "edits": list(edits),
    }


def state(r1=100, r2=1000):
    raw = fixture(r1, r2)
    raw["generated_at"] = "2026-12-14T00:00:00Z"
    return schemas.CircuitStateV2.model_validate(raw)


def plan(*edits, **kwargs):
    return schemas.ChangePlanV1.model_validate(plan_data(*edits, **kwargs))


def projection(r1, r2):
    return json.loads(expected_bytes(r1, r2).split(b"\n", 1)[1])


def digest(proj):
    return (
        "sha256:v2:"
        + hashlib.sha256(
            b"circuit-ci:state:v2\n"
            + json.dumps(proj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


def assert_entry(entry, expected_proj, expected_status, expected_r1_power=None):
    """Compare complete content, identity, label, pack and independently expected findings."""
    expected_state = dict(expected_proj, version="same", generated_at="2026-12-14T00:00:00Z")
    actual_state = copy.deepcopy(entry["state"])
    for endpoints in actual_state["connectivity"]["nets"].values():
        endpoints.sort(key=lambda t: (t["part_id"], t["pin"]))
    assert actual_state == expected_state
    result = entry["result"]
    assert result["status"] == expected_status
    audit = result["audit"]
    assert audit["state_version"] == digest(expected_proj)
    assert audit["caller_version"] == "same"
    assert audit["pack_id"] == "electronics_psu"
    assert audit["pack_version"] == "0.0.3"
    stamp = datetime.fromisoformat(audit["generated_at"])
    assert stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0
    if expected_status == "AUTO_PASS":
        assert result["findings"] == []
    elif expected_status == "HARD_FAIL":
        assert expected_r1_power is not None
        expected_text = format(float(expected_r1_power), ".9g")
        assert result["findings"] == [
            {
                "rule_id": "PSU_RATING_RESISTOR_WATTAGE",
                "severity": "HARD",
                "message": f"R1: calculated nominal ideal DC power {expected_text} W > supplied rating 0.012 W",
                "facts_used": [
                    "rule_evidence.divider.topology",
                    "rule_evidence.divider.source",
                    "constraints.vin_v",
                    "components.R1.value",
                    "components.R2.value",
                    "components.R1.max_power_watts",
                    "connectivity.nets",
                    "connectivity.vin_net",
                    "connectivity.return_net",
                    "connectivity.source",
                ],
            }
        ]
    else:
        assert expected_status == "MISSING_DATA"
        assert result["findings"] == [
            {
                "rule_id": "PSU_DIVIDER_TOPOLOGY_UNKNOWN",
                "severity": "MISSING_DATA",
                "message": "Require explicit ideal unloaded R1/R2 series topology across vin_v",
                "facts_used": [
                    "rule_evidence.divider",
                    "connectivity.nets",
                    "connectivity.vin_net",
                    "connectivity.return_net",
                    "connectivity.source",
                ],
            }
        ]


def assert_value_report(payload, r1, r2, status, edits, normalized_plan):
    assert payload["report_version"] == "v1"
    assert payload["plan"] == normalized_plan
    assert payload["edits"] == edits
    assert_entry(payload["before"], projection(100, 1000), "AUTO_PASS")
    assert_entry(
        payload["after"],
        projection(r1, r2),
        status,
        Fraction(144 * r1, (r1 + r2) ** 2),
    )


def applied_value(part, old, new):
    return {
        "action": "SET_VALUE",
        "target_part_id": part,
        "old_value": old,
        "new_value": new,
        "outcome": "NO_OP" if old == new else "CHANGED",
    }


def test_value_change_public_api_turns_pass_into_hard_fail():
    assert hasattr(pack, "verify_change"), "typed atomic change API not implemented"
    request = plan(value_edit("R1", 1000))
    before = state()
    result = pack.verify_change(before, request)
    payload = json.loads(result.model_dump_json())
    assert_value_report(
        payload,
        1000,
        1000,
        "HARD_FAIL",
        [applied_value("R1", 100, 1000)],
        plan_data(value_edit("R1", 1000)),
    )
    assert Fraction(144 * 100, 1100**2) == Fraction(36, 3025)
    assert Fraction(144 * 1000, 2000**2) == Fraction(9, 250)
    assert before.components["R1"].value == 100
    assert result.before.result.audit.generated_at.tzinfo is UTC
    assert result.after.result.audit.generated_at.tzinfo is UTC


@pytest.mark.parametrize("r1,r2,length,hex_digest,status", VECTORS)
def test_complete_ordered_plan_matches_independent_vectors(r1, r2, length, hex_digest, status):
    request = plan(value_edit("R1", r1), value_edit("R2", r2))
    payload = json.loads(pack.verify_change(state(), request).model_dump_json())
    assert_value_report(
        payload,
        r1,
        r2,
        status,
        [applied_value("R1", 100, r1), applied_value("R2", 1000, r2)],
        plan_data(value_edit("R1", r1), value_edit("R2", r2)),
    )
    assert payload["after"]["result"]["audit"]["state_version"] == "sha256:v2:" + hex_digest


def test_reverse_failure_requires_newly_bound_plan():
    first = pack.verify_change(state(), plan(value_edit("R1", 1000)))
    failed_id = "sha256:v2:" + VECTORS[1][3]
    repaired = pack.verify_change(first.after.state, plan(value_edit("R1", 100), base=failed_id))
    payload = json.loads(repaired.model_dump_json())
    assert_entry(payload["before"], projection(1000, 1000), "HARD_FAIL", Fraction(9, 250))
    assert_entry(payload["after"], projection(100, 1000), "AUTO_PASS")
    assert payload["edits"] == [applied_value("R1", 1000, 100)]
    with pytest.raises(ValueError):
        pack.verify_change(first.after.state, plan(value_edit("R1", 1000)))


def test_intermediate_failure_not_used_as_final_verdict():
    intermediate = pack.verify_change(state(), plan(value_edit("R1", 200)))
    assert intermediate.after.result.status == schemas.Status.HARD_FAIL
    assert Fraction(144 * 200, 1200**2) == Fraction(1, 50)
    final = pack.verify_change(state(), plan(value_edit("R1", 200), value_edit("R2", 2000)))
    assert final.after.result.status == schemas.Status.AUTO_PASS
    assert final.after.result.audit.state_version == "sha256:v2:" + VECTORS[3][3]


def test_rewire_clears_stale_divider_not_fixed_cap_evidence():
    request = plan(rewire(), source="synthetic rewire")
    report = pack.verify_change(state(), request)
    payload = json.loads(report.model_dump_json())
    assert payload["plan"] == plan_data(rewire(), source="synthetic rewire")
    assert payload["edits"] == [
        {
            "action": "REWIRE",
            "target_part_id": "R2",
            "pin": "1",
            "old_net": "N2",
            "new_net": "N1",
            "outcome": "CHANGED",
        }
    ]
    assert_entry(payload["before"], projection(100, 1000), "AUTO_PASS")
    expected = projection(100, 1000)
    expected["connectivity"]["nets"]["N2"].remove({"part_id": "R2", "pin": "1"})
    expected["connectivity"]["nets"]["N1"].append({"part_id": "R2", "pin": "1"})
    expected["connectivity"]["source"] = "synthetic rewire"
    expected["rule_evidence"]["divider"] = None
    assert_entry(payload["after"], expected, "MISSING_DATA")
    assert (
        report.after.state.rule_evidence.output_cap == report.before.state.rule_evidence.output_cap
    )


def test_noop_keeps_all_provenance():
    original = state()
    report = pack.verify_change(
        original, plan(value_edit("R1", "100.0"), rewire(new="N2"), source="noop")
    )
    assert report.before.state == report.after.state
    assert (
        report.before.result.audit.state_version
        == report.after.result.audit.state_version
        == BASE_ID
    )
    assert [edit.outcome for edit in report.edits] == ["NO_OP", "NO_OP"]
    assert report.plan.edits[0].new_value == 100.0
    assert report.report_version == "v1"
    payload = json.loads(report.model_dump_json())
    assert_entry(payload["before"], projection(100, 1000), "AUTO_PASS")
    assert_entry(payload["after"], projection(100, 1000), "AUTO_PASS")


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "SWAP_PART", "target_part_id": "R1", "new_value": 100},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": True},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": 0},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": -1},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": "100k"},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": "1e-999"},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": float("inf")},
        {"action": "SET_VALUE", "target_part_id": "R1", "new_value": 100, "params": {}},
        {"action": "SET_VALUE", "target_part_id": "COUT", "new_value": 100},
        {"action": "SET_VALUE", "target_part_id": "RX", "new_value": 100},
        {"action": "REWIRE", "target_part_id": "R2", "pin": "3", "from_net": "N2", "to_net": "N1"},
        {"action": "REWIRE", "target_part_id": "R2", "pin": 1, "from_net": "N2", "to_net": "N1"},
        {"action": "REWIRE", "target_part_id": "R2", "pin": "1", "from_net": "N0", "to_net": "N1"},
        {
            "action": "REWIRE",
            "target_part_id": "R2",
            "pin": "1",
            "from_net": "N2",
            "to_net": "unknown",
        },
    ],
)
def test_valid_first_invalid_second_rejects_without_mutation(bad):
    original = state()
    before = original.model_dump_json()
    with pytest.raises(ValueError):
        request = plan(value_edit("R1", 1000), bad)
        pack.verify_change(original, request)
    assert original.model_dump_json() == before


@pytest.mark.parametrize(
    "edits",
    [
        [],
        [value_edit("R1", 200), value_edit("R1", 300)],
        [rewire(), rewire(new="N0")],
    ],
)
def test_empty_or_repeated_write_rejected(edits):
    with pytest.raises(ValueError):
        plan(*edits)


@pytest.mark.parametrize(
    "patch",
    [
        {"edit_version": "v2"},
        {"edit_version": None},
        {"source": " "},
        {"base_state_version": "same"},
        {"base_state_version": "sha256:v1:" + "a" * 64},
        {"extra": True},
        {"edits": None},
    ],
)
def test_plan_closed_version_source_and_identity(patch):
    with pytest.raises(ValueError):
        schemas.ChangePlanV1.model_validate(plan_data(value_edit("R1", 200)) | patch)


def test_target_must_be_matching_resistor_and_pin_assigned():
    raw = fixture()
    raw["components"]["R1"]["kind"] = "capacitor"
    wrong_kind = schemas.CircuitStateV2.model_validate(raw)
    expected = projection(100, 1000)
    expected["components"]["R1"]["kind"] = "capacitor"
    with pytest.raises(ValueError, match="matching R1 or R2 resistor"):
        pack.verify_change(wrong_kind, plan(value_edit("R1", 1000), base=digest(expected)))
    raw = fixture()
    raw["connectivity"]["nets"]["N2"].pop()
    unassigned = schemas.CircuitStateV2.model_validate(raw)
    expected = projection(100, 1000)
    expected["connectivity"]["nets"]["N2"].pop()
    with pytest.raises(ValueError, match="actual assigned old net"):
        pack.verify_change(unassigned, plan(rewire(), base=digest(expected)))

    expected = projection(100, 1000)
    expected["components"].pop("R1")
    for net in expected["connectivity"]["nets"].values():
        net[:] = [terminal for terminal in net if terminal["part_id"] != "R1"]
    absent = schemas.CircuitStateV2.model_validate(dict(expected, version="same"))
    with pytest.raises(ValueError, match="matching R1 or R2 resistor"):
        pack.verify_change(absent, plan(value_edit("R1", 1000), base=digest(expected)))


def test_change_boundaries_revalidate_unchecked_and_mutated_plan():
    original = state()
    request = plan(value_edit("R1", 1000))
    request.edits.append(
        schemas.SetValueEdit.model_construct(
            action="SET_VALUE",
            target_part_id="R2",
            new_value=True,
        )
    )
    with pytest.raises(ValueError):
        pack.verify_change(original, request)
    request = plan(value_edit("R1", 1000))
    original.connectivity.nets["N0"].append(original.connectivity.nets["N1"][0])
    with pytest.raises(ValueError):
        pack.verify_change(original, request)
    with pytest.raises(ValueError):
        pack.verify_change(state(), request.model_copy(update={"source": " "}))


def test_report_defensively_captures_all_nested_state():
    original = state()
    request = plan(value_edit("R1", 1000))
    report = pack.verify_change(original, request)
    stable = report.model_dump_json()
    original.components["R1"].value = 500
    request.edits.clear()
    report.before.state.components["R1"].value = 1
    report.before.state.connectivity.nets.clear()
    report.after.result.findings.clear()
    report.after.result.audit.caller_version = "forged"
    report.plan.edits[0].new_value = 77
    report.edits[0].new_value = 77
    report.plan.edits.clear()
    report.edits.clear()
    assert report.model_dump_json() == stable
    assert report.before.state.components["R1"].value == 100
    assert report.after.state.components["R1"].value == 1000
    assert report.after.result.findings[0].rule_id == "PSU_RATING_RESISTOR_WATTAGE"


@pytest.mark.parametrize("r1,r2,status", [(1000, 1000, "HARD_FAIL"), (200, 2000, "AUTO_PASS")])
@pytest.mark.parametrize(
    "attack",
    [
        "swap",
        "reuse_verdict",
        "wrong_pack",
        "same_label_state",
        "wrong_label",
        "wrong_edit",
        "wrong_finding",
        "wrong_pack_version",
        "wrong_plan",
    ],
)
def test_independent_verifier_rejects_report_substitutions(r1, r2, status, attack):
    request_data = plan_data(value_edit("R1", r1), value_edit("R2", r2))
    expected_edits = [applied_value("R1", 100, r1), applied_value("R2", 1000, r2)]
    payload = json.loads(
        pack.verify_change(
            state(), schemas.ChangePlanV1.model_validate(request_data)
        ).model_dump_json()
    )
    assert_value_report(payload, r1, r2, status, expected_edits, request_data)
    forged = copy.deepcopy(payload)
    if attack == "swap":
        forged["before"], forged["after"] = forged["after"], forged["before"]
    elif attack == "reuse_verdict":
        forged["after"]["result"] = forged["before"]["result"]
    elif attack == "wrong_pack":
        forged["after"]["result"]["audit"]["pack_id"] = "electronics_opamp"
    elif attack == "same_label_state":
        forged["after"]["state"] = forged["before"]["state"]
    elif attack == "wrong_label":
        forged["after"]["result"]["audit"]["caller_version"] = "other"
    elif attack == "wrong_edit":
        forged["edits"][0]["new_value"] = 99
    elif attack == "wrong_finding":
        # Retain the correct audit/digest: content binding alone cannot establish the verdict.
        forged["after"]["result"]["findings"] = (
            []
            if status == "HARD_FAIL"
            else [
                {
                    "rule_id": "PSU_RATING_RESISTOR_WATTAGE",
                    "severity": "HARD",
                    "message": "invented",
                    "facts_used": [],
                }
            ]
        )
    elif attack == "wrong_pack_version":
        forged["after"]["result"]["audit"]["pack_version"] = "0.0.2"
    elif attack == "wrong_plan":
        forged["plan"]["source"] = "substituted"
    with pytest.raises(AssertionError):
        assert_value_report(forged, r1, r2, status, expected_edits, request_data)


@given(st.integers(min_value=1, max_value=2000), st.integers(min_value=1, max_value=2000))
def test_atomic_nominal_values_and_rational_outcome(r1, r2):
    report = pack.verify_change(state(), plan(value_edit("R1", r1), value_edit("R2", r2)))
    assert report.after.state.components["R1"].value == r1
    assert report.after.state.components["R2"].value == r2
    hard = Fraction(144 * r1, (r1 + r2) ** 2) > Fraction(12, 1000) or Fraction(
        144 * r2, (r1 + r2) ** 2
    ) > Fraction(1, 4)
    assert report.after.result.status.value == ("HARD_FAIL" if hard else "AUTO_PASS")


R1_MISSING_VIN_ID = "sha256:v2:6bd29ba311995c3744696b747fd5b172d0ac0116eb29abf7452f62e5efe6a099"
R1_REWIRED_ID = "sha256:v2:9332f6af226a88a8f33471e037fb60171a1dd2b7544468e2aba370137dbe9705"


def assert_r1_cap_report(result, after):
    assert result["status"] == "HARD_FAIL"
    assert result["audit"]["state_version"] == (R1_REWIRED_ID if after else R1_MISSING_VIN_ID)
    assert result["audit"]["caller_version"] == "same"
    assert result["audit"]["pack_id"] == "electronics_psu"
    assert result["audit"]["pack_version"] == "0.0.3"
    assert [(f["rule_id"], f["severity"]) for f in result["findings"]] == [
        ("PSU_DIVIDER_TOPOLOGY_UNKNOWN" if after else "PSU_MISSING_VIN", "MISSING_DATA"),
        ("PSU_CAP_RAIL_EVIDENCE_UNKNOWN", "MISSING_DATA"),
        ("PSU_RATING_CAP_VOLTAGE", "HARD"),
    ]
    assert result["findings"][-1]["facts_used"] == [
        "rule_evidence.output_cap.dc_voltage_v",
        "rule_evidence.output_cap.source",
        "components.COUT.max_voltage",
        "connectivity.nets",
        "connectivity.vin_net",
        "connectivity.return_net",
        "connectivity.source",
        "constraints.vin_v",
    ]


@pytest.mark.parametrize("omit", [True, False])
def test_r1_rewire_keeps_direct_cap_hard_with_missing_vin(omit):
    raw = fixture()
    raw["components"]["COUT"]["max_voltage"] = 10
    raw["constraints"]["vin_v"] = None
    if omit:
        del raw["constraints"]["vin_v"]
    original = schemas.CircuitStateV2.model_validate(raw)
    request = plan(rewire(), base=R1_MISSING_VIN_ID, source="director topology change")
    report = json.loads(pack.verify_change(original, request).model_dump_json())
    assert_r1_cap_report(report["before"]["result"], False)
    assert_r1_cap_report(report["after"]["result"], True)
    assert report["before"]["state"]["constraints"]["vin_v"] is None
    assert report["after"]["state"]["constraints"]["vin_v"] is None
    assert report["after"]["state"]["rule_evidence"]["divider"] is None
    assert (
        report["after"]["state"]["rule_evidence"]["output_cap"]
        == raw["rule_evidence"]["output_cap"]
    )
    assert report["after"]["state"]["connectivity"]["source"] == "director topology change"


@pytest.mark.parametrize("variant", ["set_value", "rewire"])
@pytest.mark.parametrize("mode", ["raw", "unchecked", "removed"])
def test_r1_missing_action_reports_indexed_validation_without_evaluation(
    variant, mode, monkeypatch
):
    from pydantic import ValidationError

    if variant == "set_value":
        cls, data, action = (
            schemas.SetValueEdit,
            {"target_part_id": "R2", "new_value": 200},
            "SET_VALUE",
        )
    else:
        cls, data, action = (
            schemas.RewireEdit,
            {"target_part_id": "R2", "pin": "1", "from_net": "N2", "to_net": "N1"},
            "REWIRE",
        )
    original = state()
    stable = original.model_dump_json()
    request = plan(value_edit("R1", 1000))
    bad = data if mode == "raw" else cls.model_construct(**data)
    if mode == "removed":
        bad = cls(action=action, **data)
        del bad.action
    request.edits.append(bad)
    good_before = request.edits[0].model_dump_json()

    def forbidden(*args, **kwargs):
        pytest.fail("Invalid plan must not evaluate any snapshot")

    monkeypatch.setattr(pack, "lint", forbidden)
    for validate in (
        lambda: schemas.ChangePlanV1.model_validate(request),
        lambda: pack.verify_change(original, request),
    ):
        with pytest.raises(ValidationError) as error:
            validate()
        assert [(e["loc"], e["type"]) for e in error.value.errors()] == [
            (("edits", 1), "union_tag_not_found")
        ]
        assert original.model_dump_json() == stable
        assert request.edits[0].model_dump_json() == good_before
        assert request.edits[-1] is bad
