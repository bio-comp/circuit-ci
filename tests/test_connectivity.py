"""Independent synthetic v2 state projection and topology controls."""

from __future__ import annotations

import copy
import hashlib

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
