"""Independent synthetic v2 state projection and topology controls."""

from __future__ import annotations

import copy
import hashlib
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from circuit_ci.core import schemas
from circuit_ci.core.identity import canonical_state_bytes, state_identity

VECTORS = [
    (
        100,
        1000,
        1204,
        "61e2b6c79a12a5a75861c910221df44dadffeeca158abf7f30c23ea66b9cfce1",
        "AUTO_PASS",
    ),
    (
        1000,
        1000,
        1205,
        "1fe9a60f2b17efda85466bb8969287136b5ce2681c61fba1fb9976d54e804edd",
        "HARD_FAIL",
    ),
    (
        1000,
        100,
        1204,
        "ede7000e9937014917872857087dc22c559c05c5bdd42797e9797e7ec742cae6",
        "HARD_FAIL",
    ),
    (
        200,
        2000,
        1204,
        "30af7f633af75004694e67498e9bfe26482c9e001328db01b24277d65a18ae1d",
        "AUTO_PASS",
    ),
]
BASE_ID = "sha256:v2:" + VECTORS[0][3]


def fixture(r1=100, r2=1000):
    return {
        "schema_version": "v2",
        "design_intent": "Synthetic divider",
        "version": "same",
        "constraints": {"vin_v": 12},
        "components": {
            "R1": {"part_id": "R1", "kind": "resistor", "value": r1, "max_power_watts": 0.012},
            "R2": {"part_id": "R2", "kind": "resistor", "value": r2, "max_power_watts": 0.25},
            "COUT": {"part_id": "COUT", "kind": "capacitor", "value": "470uF", "max_voltage": 16},
        },
        "rule_evidence": {
            "divider": {
                "topology": "ideal_unloaded_series_r1_r2_across_vin",
                "source": "synthetic ideal DC",
            },
            "output_cap": {"dc_voltage_v": 12, "source": "synthetic fixed supply"},
        },
        "connectivity": {
            "source": "synthetic wiring",
            "vin_net": "N1",
            "return_net": "N0",
            "nets": {
                "N1": [{"part_id": "R1", "pin": "1"}, {"part_id": "COUT", "pin": "1"}],
                "N2": [{"part_id": "R1", "pin": "2"}, {"part_id": "R2", "pin": "1"}],
                "N0": [{"part_id": "R2", "pin": "2"}, {"part_id": "COUT", "pin": "2"}],
            },
        },
    }


def expected_bytes(r1, r2):
    # Independently specified complete canonical byte vector. No model serialization.
    return (
        'circuit-ci:state:v2\n{"components":{"COUT":{"kind":"capacitor","max_current":null,'
        '"max_power_watts":null,"max_voltage":16.0,"notes":null,"part_id":"COUT",'
        '"tolerance_pct":null,"value":"470uF"},"R1":{"kind":"resistor","max_current":null,'
        '"max_power_watts":0.012,"max_voltage":null,"notes":null,"part_id":"R1",'
        f'"tolerance_pct":null,"value":{r1}.0'
        '},"R2":{"kind":"resistor","max_current":null,"max_power_watts":0.25,'
        '"max_voltage":null,"notes":null,"part_id":"R2","tolerance_pct":null,'
        f'"value":{r2}.0'
        '}},"connectivity":{"nets":{"N0":[{"part_id":"COUT","pin":"2"},'
        '{"part_id":"R2","pin":"2"}],"N1":[{"part_id":"COUT","pin":"1"},'
        '{"part_id":"R1","pin":"1"}],"N2":[{"part_id":"R1","pin":"2"},'
        '{"part_id":"R2","pin":"1"}]},"return_net":"N0","source":"synthetic wiring",'
        '"vin_net":"N1"},"constraints":{"max_ripple_mv":null,"min_phase_margin_deg":null,'
        '"target_fc_hz":null,"target_gain_db":null,"target_i_out":null,"target_v_out":null,'
        '"vin_v":12.0},"design_intent":"Synthetic divider","missing_prerequisites":[],'
        '"rule_evidence":{"divider":{"source":"synthetic ideal DC","topology":'
        '"ideal_unloaded_series_r1_r2_across_vin"},"opamps":{},"output_cap":'
        '{"dc_voltage_v":12.0,"source":"synthetic fixed supply"}},"schema_version":"v2"}'
    ).encode("utf-8")


@pytest.mark.parametrize("r1,r2,length,digest,status", VECTORS)
def test_fixed_v2_vectors(r1, r2, length, digest, status):
    expected = expected_bytes(r1, r2)
    assert len(expected) == length
    assert hashlib.sha256(expected).hexdigest() == digest
    assert hasattr(schemas, "CircuitStateV2"), "opt-in typed v2 schema not implemented"
    state = schemas.CircuitStateV2.model_validate(fixture(r1, r2))
    assert canonical_state_bytes(state) == expected
    assert state_identity(state) == "sha256:v2:" + digest


@given(st.permutations(["N0", "N1", "N2"]), st.booleans(), st.booleans(), st.booleans())
def test_unordered_net_and_endpoint_identity(order, a, b, c):
    raw = fixture()
    nets = raw["connectivity"]["nets"]
    raw["connectivity"]["nets"] = {
        key: list(reversed(nets[key])) if reverse else nets[key]
        for key, reverse in zip(order, (a, b, c), strict=True)
    }
    raw["components"] = dict(reversed(list(raw["components"].items())))
    raw["version"] = "caller only"
    raw["generated_at"] = "2026-12-14T01:00:00+01:00"
    state = schemas.CircuitStateV2.model_validate(raw)
    assert state_identity(state) == BASE_ID
    assert state.generated_at.isoformat() == "2026-12-14T00:00:00+00:00"
    assert state.components["COUT"].value == "470uF"


def test_connectivity_and_source_are_bound():
    raw = fixture()
    raw["connectivity"]["source"] = "different wiring evidence"
    assert state_identity(schemas.CircuitStateV2.model_validate(raw)) != BASE_ID
    raw = fixture()
    nets = raw["connectivity"]["nets"]
    nets["N1"].append(nets["N2"].pop())
    assert state_identity(schemas.CircuitStateV2.model_validate(raw)) != BASE_ID


@pytest.mark.parametrize(
    "defect",
    [
        "blank_source",
        "blank_net",
        "blank_part",
        "roles_same",
        "role_unknown",
        "unknown_component",
        "bad_pin",
        "numeric_pin",
        "duplicate_local",
        "duplicate_cross",
        "extra_terminal",
        "extra_connectivity",
        "mismatch",
        "unsupported_kind",
        "opamp_evidence",
        "mixed",
        "missing",
        "wrong_version",
        "missing_version",
        "wrong_nets_type",
    ],
)
def test_v2_closed_connectivity(defect):
    raw = fixture()
    conn = raw["connectivity"]
    nets = conn["nets"]
    endpoint = nets["N1"][0]
    if defect == "blank_source":
        conn["source"] = " "
    elif defect == "blank_net":
        nets[" "] = []
    elif defect == "blank_part":
        raw["components"][" "] = {"part_id": " ", "kind": "resistor", "value": 1}
    elif defect == "roles_same":
        conn["return_net"] = "N1"
    elif defect == "role_unknown":
        conn["return_net"] = "unknown"
    elif defect == "unknown_component":
        endpoint["part_id"] = "R3"
    elif defect == "bad_pin":
        endpoint["pin"] = "3"
    elif defect == "numeric_pin":
        endpoint["pin"] = 1
    elif defect == "duplicate_local":
        nets["N1"].append(copy.deepcopy(endpoint))
    elif defect == "duplicate_cross":
        nets["N0"].append(copy.deepcopy(endpoint))
    elif defect == "extra_terminal":
        endpoint["typo"] = 1
    elif defect == "extra_connectivity":
        conn["typo"] = 1
    elif defect == "mismatch":
        raw["components"]["R1"]["part_id"] = "r1"
    elif defect == "unsupported_kind":
        raw["components"]["R1"]["kind"] = "opamp"
    elif defect == "opamp_evidence":
        raw["rule_evidence"]["opamps"] = {"U1": {"source": "synthetic"}}
    elif defect == "mixed":
        raw["netlist_graph"] = {}
    elif defect == "missing":
        del raw["connectivity"]
    elif defect == "wrong_version":
        raw["schema_version"] = "v1"
    elif defect == "missing_version":
        del raw["schema_version"]
    elif defect == "wrong_nets_type":
        conn["nets"] = []
    with pytest.raises(ValueError):
        schemas.CircuitStateV2.model_validate(raw)


def test_dispatch_never_infers_v2():
    raw = fixture()
    assert isinstance(schemas.validate_state(raw), schemas.CircuitStateV2)
    del raw["schema_version"]
    with pytest.raises(ValueError):
        schemas.validate_state(raw)
    del raw["connectivity"]
    assert isinstance(schemas.validate_state(raw), schemas.CircuitState)
    for invalid in (None, True, "v3", 2):
        with pytest.raises(ValueError):
            schemas.validate_state(raw | {"schema_version": invalid})


def test_nested_mutation_and_unchecked_input_revalidated():
    state = schemas.CircuitStateV2.model_validate(fixture())
    state.connectivity.nets["N0"].append(state.connectivity.nets["N1"][0])
    for operation in (schemas.CircuitStateV2.model_validate, state_identity):
        with pytest.raises(ValueError):
            operation(state)
    state = schemas.CircuitStateV2.model_validate(fixture())
    copied = state.model_copy(update={"connectivity": {"source": ""}})
    with pytest.raises(ValueError):
        state_identity(copied)
    terminal = schemas.Terminal.model_construct(part_id="R1", pin="9")
    state.connectivity.nets["N1"][0] = terminal
    with pytest.raises(ValueError):
        state_identity(state)


@pytest.mark.parametrize("r1,r2,length,digest,status", VECTORS)
def test_wired_divider_evaluates_bound_report(r1, r2, length, digest, status):
    from circuit_ci.packs.psu.pack import lint

    state = schemas.CircuitStateV2.model_validate(fixture(r1, r2))
    result = lint(state)
    assert result.status.value == status
    assert result.audit.state_version == "sha256:v2:" + digest
    assert result.audit.caller_version == "same"
    assert result.audit.pack_id == "electronics_psu"
    assert result.audit.pack_version == "0.0.3"
    if status == "HARD_FAIL":
        assert len(result.findings) == 1
        finding = result.findings[0]
        assert finding.rule_id == "PSU_RATING_RESISTOR_WATTAGE"
        assert finding.severity == schemas.Severity.HARD
        assert finding.message.startswith("R1:")
        assert "connectivity.nets" in finding.facts_used
        assert "components.R1.max_power_watts" in finding.facts_used
        expected = Fraction(12**2 * r1, (r1 + r2) ** 2)
        assert expected > Fraction(12, 1000)
        assert float(finding.message.split(" power ")[1].split(" W")[0]) == pytest.approx(
            float(expected), rel=1e-8
        )
    else:
        assert result.findings == []


def test_reversed_logical_pin_orientation_is_valid():
    from circuit_ci.packs.psu.pack import lint

    raw = fixture()
    for terminals in raw["connectivity"]["nets"].values():
        for terminal in terminals:
            if terminal["part_id"] in ("R1", "R2"):
                terminal["pin"] = "2" if terminal["pin"] == "1" else "1"
    state = schemas.CircuitStateV2.model_validate(raw)
    assert state_identity(state) != BASE_ID
    assert lint(state).status == schemas.Status.AUTO_PASS


@pytest.mark.parametrize("defect", ["rewire", "omit", "short", "load", "no_declaration"])
@pytest.mark.parametrize("cap_rating", [16, 10])
def test_unsupported_divider_never_calculates_and_keeps_independent_cap(defect, cap_rating):
    from circuit_ci.packs.psu.pack import lint

    raw = fixture()
    nets = raw["connectivity"]["nets"]
    if defect == "rewire":
        nets["N1"].append(nets["N2"].pop(1))
    elif defect == "omit":
        nets["N2"].pop(1)
    elif defect == "short":
        nets["N1"].append(nets["N2"].pop(0))
    elif defect == "load":
        raw["components"]["RX"] = {"part_id": "RX", "kind": "resistor", "value": 100}
        nets["N2"].append({"part_id": "RX", "pin": "1"})
        nets["N0"].append({"part_id": "RX", "pin": "2"})
    elif defect == "no_declaration":
        del raw["rule_evidence"]["divider"]
    raw["components"]["R1"]["max_power_watts"] = 1e-12
    raw["components"]["COUT"]["max_voltage"] = cap_rating
    result = lint(schemas.CircuitStateV2.model_validate(raw))
    ids = {f.rule_id for f in result.findings}
    assert "PSU_DIVIDER_TOPOLOGY_UNKNOWN" in ids
    assert "PSU_RATING_RESISTOR_WATTAGE" not in ids
    assert "connectivity.nets" in next(
        f.facts_used for f in result.findings if f.rule_id == "PSU_DIVIDER_TOPOLOGY_UNKNOWN"
    )
    if cap_rating == 10:
        assert result.status == schemas.Status.HARD_FAIL
        assert "PSU_RATING_CAP_VOLTAGE" in ids
    else:
        assert result.status == schemas.Status.MISSING_DATA
        assert "PSU_RATING_CAP_VOLTAGE" not in ids


@pytest.mark.parametrize(
    "defect", ["cap_at_tap", "wrong_dc", "no_dc", "extra_unassigned", "prerequisite"]
)
def test_incomplete_or_contradictory_evidence_blocks_approval(defect):
    from circuit_ci.packs.psu.pack import lint

    raw = fixture()
    if defect == "cap_at_tap":
        raw["connectivity"]["nets"]["N2"].append(raw["connectivity"]["nets"]["N1"].pop(1))
    elif defect == "wrong_dc":
        raw["rule_evidence"]["output_cap"]["dc_voltage_v"] = 15
    elif defect == "no_dc":
        del raw["rule_evidence"]["output_cap"]
    elif defect == "extra_unassigned":
        raw["components"]["RX"] = {"part_id": "RX", "kind": "resistor", "value": 100}
    elif defect == "prerequisite":
        raw["missing_prerequisites"] = ["synthetic unresolved"]
    result = lint(schemas.CircuitStateV2.model_validate(raw))
    assert result.status == schemas.Status.MISSING_DATA
    assert not any(f.severity == schemas.Severity.HARD for f in result.findings)


def test_v2_pack_boundary_rejects_mutation_and_legacy_edits_and_opamp():
    from circuit_ci.packs.opamp.pack import lint as opamp
    from circuit_ci.packs.psu.pack import lint

    state = schemas.CircuitStateV2.model_validate(fixture())
    with pytest.raises(NotImplementedError):
        opamp(state)
    for pack in (lint, opamp):
        with pytest.raises(NotImplementedError):
            pack(state, schemas.ProposedChange(edits=[]))
    state.connectivity.nets["N0"].append(state.connectivity.nets["N1"][0])
    with pytest.raises(ValueError):
        lint(state)


def test_v2_identity_only_sorts_endpoint_lists():
    raw = fixture()
    raw["missing_prerequisites"] = ["first", "second"]
    left = schemas.CircuitStateV2.model_validate(raw)
    right = left.model_copy(deep=True)
    right.missing_prerequisites.reverse()
    original = left.model_dump(mode="python")
    assert state_identity(left) != state_identity(right)
    assert left.model_dump(mode="python") == original
    right = left.model_copy(update={"generated_at": left.generated_at.replace(year=2025)})
    assert state_identity(left) == state_identity(right)


@pytest.mark.parametrize("corruption", ["mutated", "copied", "unchecked"])
def test_all_boundaries_revalidate_nested_connectivity(corruption):
    from circuit_ci.packs.psu.pack import lint, verify_change

    state = schemas.CircuitStateV2.model_validate(fixture())
    if corruption == "mutated":
        state.connectivity.nets["N0"].append(state.connectivity.nets["N1"][0])
    elif corruption == "copied":
        bad = state.connectivity.nets["N1"][0].model_copy(update={"pin": "3"})
        state.connectivity.nets["N1"][0] = bad
    else:
        state.connectivity.nets["N1"][0] = schemas.Terminal.model_construct(part_id="R1", pin="3")
    request = schemas.ChangePlanV1.model_validate(
        {
            "edit_version": "v1",
            "base_state_version": BASE_ID,
            "source": "synthetic",
            "edits": [{"action": "SET_VALUE", "target_part_id": "R1", "new_value": 1000}],
        }
    )
    for boundary in (
        schemas.CircuitStateV2.model_validate,
        canonical_state_bytes,
        lint,
        lambda candidate: verify_change(candidate, request),
    ):
        with pytest.raises(ValueError):
            boundary(state)


@pytest.mark.parametrize("vin", ["omitted", None, 0, -1, 12])
@pytest.mark.parametrize("rating", [10, 12, 16])
def test_r1_fixed_rail_cap_evidence_without_supply(vin, rating):
    from circuit_ci.packs.psu.pack import check_cap_voltage_rating, lint

    raw = fixture()
    raw["components"]["COUT"]["max_voltage"] = rating
    if vin == "omitted":
        del raw["constraints"]["vin_v"]
    else:
        raw["constraints"]["vin_v"] = vin
    state = schemas.CircuitStateV2.model_validate(raw)
    rule = check_cap_voltage_rating(state)
    result = lint(state)
    over = rating == 10 and vin in ("omitted", None, 12)
    expected = []
    if vin != 12:
        expected.append(("PSU_CAP_RAIL_EVIDENCE_UNKNOWN", "MISSING_DATA"))
    if over:
        expected.append(("PSU_RATING_CAP_VOLTAGE", "HARD"))
    assert [(f.rule_id, f.severity) for f in rule.findings] == expected
    assert rule.complete == (vin == 12)
    assert result.status == ("HARD_FAIL" if over else "AUTO_PASS" if vin == 12 else "MISSING_DATA")
    if vin != 12:
        assert result.findings[0].rule_id == "PSU_MISSING_VIN"
        assert not any(f.rule_id == "PSU_RATING_RESISTOR_WATTAGE" for f in result.findings)
    if over:
        assert rule.findings[-1].facts_used == [
            "rule_evidence.output_cap.dc_voltage_v",
            "rule_evidence.output_cap.source",
            "components.COUT.max_voltage",
            "connectivity.nets",
            "connectivity.vin_net",
            "connectivity.return_net",
            "connectivity.source",
            "constraints.vin_v",
        ]
        assert (
            rule.findings[-1].message
            == "COUT supplied steady DC voltage 12 V > supplied rating 10 V"
        )


@pytest.mark.parametrize("defect", ["no_direct", "wrong_rail", "unassigned", "contradiction"])
def test_r1_no_unsupported_cap_hard_finding(defect):
    from circuit_ci.packs.psu.pack import lint

    raw = fixture()
    del raw["constraints"]["vin_v"]
    raw["components"]["COUT"]["max_voltage"] = 10
    if defect == "no_direct":
        del raw["rule_evidence"]["output_cap"]
    elif defect == "wrong_rail":
        raw["connectivity"]["nets"]["N2"].append(raw["connectivity"]["nets"]["N1"].pop(1))
    elif defect == "unassigned":
        raw["connectivity"]["nets"]["N1"].pop(1)
    else:
        raw["constraints"]["vin_v"] = 15
    result = lint(schemas.CircuitStateV2.model_validate(raw))
    assert result.status != "AUTO_PASS"
    assert not any(f.rule_id == "PSU_RATING_CAP_VOLTAGE" for f in result.findings)
