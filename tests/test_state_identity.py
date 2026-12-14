"""Strict state boundary and independent v1 content-binding controls."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from circuit_ci.core.schemas import (
    AuditPacket,
    CircuitEdit,
    CircuitState,
    ComponentFact,
    ProposedChange,
)
from circuit_ci.packs.opamp.pack import lint as lint_opamp
from circuit_ci.packs.psu.pack import lint as lint_psu

BASE = {"design_intent": "fixture", "version": "same"}
EMPTY_BYTES = (
    b'circuit-ci:state:v1\n{"components":{},"constraints":{"max_ripple_mv":null,'
    b'"min_phase_margin_deg":null,"target_fc_hz":null,"target_gain_db":null,'
    b'"target_i_out":null,"target_v_out":null,"vin_v":null},"design_intent":"fixture",'
    b'"missing_prerequisites":[],"netlist_graph":{},"rule_evidence":{"divider":null,'
    b'"opamps":{},"output_cap":null},"schema_version":"v1"}'
)


@pytest.mark.parametrize(
    "patch",
    [
        {"missing_prerequistes": ["unknown"]},
        {"schema_version": None},
        {"schema_version": "v2"},
        {"schema_version": True},
        {"schema_version": 1},
        {"constraints": {"vin_v": True}},
        {"constraints": {"vin_v": "12V"}},
        {"constraints": {"vin_v": float("inf")}},
        {"constraints": {"vin_v": "1e999"}},
        {"constraints": {"vin_v": "1e-999"}},
        {"constraints": {"target_gain_db": float("nan")}},
        {"constraints": {"max_ripple_mv": -1}},
        {"constraints": {"target_fc_hz": -1}},
        {"constraints": {"vin_volts": 12}},
        {
            "components": {
                "R1": {
                    "part_id": "R1",
                    "kind": "resistor",
                    "value": 1,
                    "max_power_watts_typo": 0.001,
                }
            }
        },
        {"components": {"R1": {"part_id": 1, "kind": "resistor", "value": 1}}},
        {"components": {"R1": {"part_id": "R1", "kind": "resistor", "value": True}}},
        {"components": {"R1": {"part_id": "R1", "kind": "resistor", "value": "NaN"}}},
        {
            "components": {
                "R1": {"part_id": "R1", "kind": "resistor", "value": 1, "tolerance_pct": True}
            }
        },
        {
            "components": {
                "R1": {"part_id": "R1", "kind": "resistor", "value": 1, "max_current": -1}
            }
        },
        {"missing_prerequisites": [False]},
        {"missing_prerequisites": ("x",)},
        {"netlist_graph": {"R1": [1]}},
        {"netlist_graph": {1: ["R1"]}},
        {"rule_evidence": {"opamps": {"U1": {"source": "x", "surprise": 1}}}},
        {"generated_at": "2026-12-06T00:00:00"},
        {"generated_at": 1760000000},
        {"version": 1},
    ],
)
def test_invalid_structure(patch: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CircuitState.model_validate(BASE | patch)


def test_legacy_and_aware_timestamps() -> None:
    legacy = CircuitState.model_validate(BASE)
    explicit = CircuitState.model_validate(BASE | {"schema_version": "v1"})
    assert legacy.schema_version == explicit.schema_version == "v1"
    assert legacy.generated_at.tzinfo is UTC
    supplied = datetime(2026, 12, 6, 12, tzinfo=timezone(timedelta(hours=2)))
    state = CircuitState.model_validate(BASE | {"generated_at": supplied})
    assert state.generated_at == datetime(2026, 12, 6, 10, tzinfo=UTC)
    assert state.generated_at.tzinfo is UTC
    result = lint_psu(state)
    assert result.audit.generated_at.tzinfo is UTC
    assert result.audit.caller_version == "same"


@pytest.mark.parametrize("lint", [lint_psu, lint_opamp])
def test_unsupported_edits_and_revalidation(lint) -> None:
    sample = CircuitState.model_validate(BASE)
    with pytest.raises(NotImplementedError):
        lint(sample, ProposedChange(edits=[]))
    with pytest.raises(NotImplementedError):
        lint(
            sample,
            ProposedChange(
                edits=[CircuitEdit(action="SET_VALUE", target_part_id="R1", new_value=1000)]
            ),
        )
    sample.missing_prerequisites.append(1)  # deliberately break a mutable container
    with pytest.raises(ValidationError):
        lint(sample)
    bad = CircuitState.model_construct(design_intent=1, version="same")
    with pytest.raises(ValidationError):
        lint(bad)
    with pytest.raises(ValidationError):
        lint(CircuitState.model_validate(BASE).model_copy(update={"typo": True}))
    with pytest.raises(ValueError):
        CircuitState.model_construct(**BASE, typo=True)
    component = ComponentFact.model_construct(part_id="R1", kind="resistor", value=float("nan"))
    with pytest.raises(ValidationError):
        CircuitState.model_validate(BASE | {"components": {"R1": component}})
    sample = CircuitState.model_validate(BASE)
    sample.components["R1"] = component
    with pytest.raises(ValidationError):
        lint(sample)


def test_fixed_content_vector_and_equivalent_input() -> None:
    from circuit_ci.core.identity import canonical_state_bytes, state_identity

    state = CircuitState.model_validate(BASE)
    assert canonical_state_bytes(state) == EMPTY_BYTES
    expected = "sha256:v1:849c216e14ccfefa6b646f7a4dae17629cf8c2f4d7070a95e05629015a5ec347"
    assert "sha256:v1:" + hashlib.sha256(EMPTY_BYTES).hexdigest() == expected
    assert state_identity(state) == expected
    equivalent = CircuitState.model_validate_json(
        '{"version":"other","schema_version":"v1","generated_at":"2026-12-06T01:00:00+01:00",'
        '"design_intent":"fixture","components":{},"constraints":{"vin_v":null}}'
    )
    assert state_identity(equivalent) == expected
    assert lint_psu(state).audit.state_version == expected


@given(st.permutations(["vin_v", "target_v_out", "target_gain_db"]))
def test_numeric_mapping_equivalence(order: list[str]) -> None:
    from circuit_ci.core.identity import state_identity

    values = {"vin_v": "12.0", "target_v_out": "-0", "target_gain_db": "-3.5"}
    other = {"vin_v": 12, "target_v_out": 0.0, "target_gain_db": -3.5}
    left = CircuitState.model_validate(BASE | {"constraints": {key: values[key] for key in order}})
    right = CircuitState.model_validate(BASE | {"constraints": other})
    assert state_identity(left) == state_identity(right)
    assert left.constraints.target_gain_db == -3.5


def test_component_strings_and_changed_content() -> None:
    from circuit_ci.core.identity import state_identity

    a = CircuitState.model_validate(
        BASE
        | {
            "components": {
                "R1": {
                    "part_id": "R1",
                    "kind": "resistor",
                    "value": "100.0",
                    "max_power_watts": "0.25",
                },
                "U1": {"part_id": "U1", "kind": "opamp", "value": "00123"},
            },
            "rule_evidence": {
                "divider": {
                    "topology": "ideal_unloaded_series_r1_r2_across_vin",
                    "source": "source A",
                }
            },
            "missing_prerequisites": ["x", "y"],
        }
    )
    assert a.components["R1"].value == 100.0
    assert a.components["U1"].value == "00123"
    b = a.model_copy(deep=True)
    b.components["R1"].max_power_watts = 0.1
    assert state_identity(a) != state_identity(b)
    b = a.model_copy(deep=True)
    b.rule_evidence.divider.source = "source B"
    assert state_identity(a) != state_identity(b)
    b = a.model_copy(deep=True)
    b.rule_evidence.divider = None
    assert state_identity(a) != state_identity(b)
    b = a.model_copy(deep=True)
    b.missing_prerequisites.reverse()
    assert state_identity(a) != state_identity(b)
    assert lint_psu(a).audit.state_version != lint_psu(b).audit.state_version


@pytest.mark.parametrize(
    "raw",
    [
        '{"design_intent":"x","version":"same","missing_prerequisites":["risk"],'
        '"missing_prerequisites":[]}',
        '{"design_intent":"x","version":"same","constraints":{"vin_v":1,"vin_v":12}}',
        '{"design_intent":"x","version":"same","constraints":{"vin_v":NaN}}',
        '{"design_intent":"x","version":"same","constraints":{"vin_v":1e999}}',
        '{"design_intent":"x","version":"same","constraints":{"vin_v":1e-999}}',
    ],
)
def test_direct_json_never_discards_competing_or_invalid_quantities(raw: str) -> None:
    with pytest.raises(ValueError):
        CircuitState.model_validate_json(raw)


def test_no_per_call_permissive_state_validation() -> None:
    with pytest.raises(ValueError):
        CircuitState.model_validate(BASE | {"typo": 1}, extra="ignore")
    with pytest.raises(ValueError):
        CircuitState.model_validate(BASE | {"missing_prerequisites": ("risk",)}, strict=False)
    with pytest.raises(ValueError):
        CircuitState.model_validate_json(
            '{"design_intent":"x","version":"same","typo":1}', extra="ignore"
        )
    with pytest.raises(ValueError):
        CircuitState.model_validate_strings(BASE)
    with pytest.raises(ValueError):
        CircuitState.model_validate(object(), from_attributes=True)


@pytest.mark.parametrize(
    "patch",
    [
        {"design_intent": "\ud800"},
        {"version": "\ud800"},
        {"missing_prerequisites": ["\ud800"]},
        {"netlist_graph": {"\ud800": []}},
        {"components": {"U1": {"part_id": "U1", "kind": "opamp", "value": "\ud800"}}},
    ],
)
def test_unencodable_content_is_invalid_at_ingress(patch: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CircuitState.model_validate(BASE | patch)


# Independently specified and checked using the system shasum executable.
NONEMPTY_BYTES = (
    'circuit-ci:state:v1\n{"components":{"R1":{"kind":"resistor","max_current":null,'
    '"max_power_watts":0.25,"max_voltage":null,"notes":"Ω","part_id":"R1",'
    '"tolerance_pct":null,"value":100.0}},"constraints":{"max_ripple_mv":null,'
    '"min_phase_margin_deg":null,"target_fc_hz":null,"target_gain_db":-3.0,'
    '"target_i_out":null,"target_v_out":0.0,"vin_v":12.0},"design_intent":"fixture Ω",'
    '"missing_prerequisites":["b","a"],"netlist_graph":{"R1":["N2","N1"]},'
    '"rule_evidence":{"divider":{"source":"bench α","topology":'
    '"ideal_unloaded_series_r1_r2_across_vin"},"opamps":{},"output_cap":null},'
    '"schema_version":"v1"}'
).encode("utf-8")
NONEMPTY_ID = "sha256:v1:1db6823d26f061595d800ad45572c37d1bdcf4d8806f4f58c7a0345a8f4332ce"


def test_nonempty_canonical_vector_and_projection_fields() -> None:
    from circuit_ci.core.identity import _CONTENT_FIELDS, canonical_state_bytes, state_identity

    assert set(CircuitState.model_fields) == _CONTENT_FIELDS | {"version", "generated_at"}
    state = CircuitState.model_validate(
        {
            "design_intent": "fixture Ω",
            "version": "other",
            "constraints": {"vin_v": "12", "target_gain_db": -3, "target_v_out": "-0.0"},
            "components": {
                "R1": {
                    "part_id": "R1",
                    "kind": "resistor",
                    "value": "1e2",
                    "max_power_watts": 0.25,
                    "notes": "Ω",
                }
            },
            "netlist_graph": {"R1": ["N2", "N1"]},
            "missing_prerequisites": ["b", "a"],
            "rule_evidence": {
                "divider": {
                    "source": " bench α ",
                    "topology": "ideal_unloaded_series_r1_r2_across_vin",
                }
            },
        }
    )
    assert canonical_state_bytes(state) == NONEMPTY_BYTES
    assert "sha256:v1:" + hashlib.sha256(NONEMPTY_BYTES).hexdigest() == NONEMPTY_ID
    assert state_identity(state) == NONEMPTY_ID
    assert lint_psu(state).audit.state_version == NONEMPTY_ID
    assert state_identity(CircuitState.model_validate_json(state.model_dump_json())) == NONEMPTY_ID
    state.netlist_graph["R1"].reverse()
    assert state_identity(state) != NONEMPTY_ID


def test_audit_aware_timestamp_and_reject_legacy_unbound_report() -> None:
    payload = {
        "state_version": NONEMPTY_ID,
        "caller_version": "other",
        "pack_id": "pack",
        "pack_version": "0",
        "generated_at": "2026-12-06T12:00:00+02:00",
    }
    audit = AuditPacket.model_validate(payload)
    assert audit.generated_at == datetime(2026, 12, 6, 10, tzinfo=UTC)
    assert audit.generated_at.tzinfo is UTC
    with pytest.raises(ValidationError):
        audit.generated_at = datetime(2026, 12, 6)
    with pytest.raises(ValidationError):
        AuditPacket.model_validate(payload | {"generated_at": "2026-12-06T12:00:00"})
    with pytest.raises(ValidationError):
        AuditPacket.model_validate({**payload, "state_version": "other"})
    with pytest.raises(ValidationError):
        AuditPacket.model_validate(
            {key: val for key, val in payload.items() if key != "caller_version"}
        )


def test_bypass_nested_evidence_and_missing_fields() -> None:
    from circuit_ci.core.identity import state_identity
    from circuit_ci.core.schemas import OutputCapEvidence, RuleEvidence

    bad_evidence = OutputCapEvidence.model_construct(source="fixture", dc_voltage_v=True)
    with pytest.raises(ValidationError):
        RuleEvidence(output_cap=bad_evidence)
    sample = CircuitState.model_validate(BASE)
    bypassed = RuleEvidence.model_construct(output_cap=bad_evidence)
    with pytest.raises(ValidationError):
        sample.rule_evidence = bypassed
    sample = sample.model_copy(update={"rule_evidence": bypassed})
    with pytest.raises(ValidationError):
        state_identity(sample)
    with pytest.raises(ValidationError):
        lint_psu(sample)
    sample = CircuitState.model_validate(BASE)
    sample.components["R1"] = ComponentFact.model_construct(part_id="R1", kind="resistor")
    with pytest.raises(ValidationError):
        lint_opamp(sample)
    with pytest.raises(ValueError):
        OutputCapEvidence.model_construct(source="fixture", dc_voltage_v=1, typo=2)


POSITIVE = {
    "design_intent": "synthetic ideal divider",
    "version": "same",
    "constraints": {"vin_v": 12},
    "components": {
        "R1": {"part_id": "R1", "kind": "resistor", "value": 100, "max_power_watts": 0.012},
        "R2": {"part_id": "R2", "kind": "resistor", "value": 1000, "max_power_watts": 0.25},
        "COUT": {"part_id": "COUT", "kind": "capacitor", "value": "470uF", "max_voltage": 16},
    },
    "rule_evidence": {
        "divider": {"topology": "ideal_unloaded_series_r1_r2_across_vin", "source": "fixture"},
        "output_cap": {"dc_voltage_v": 15.0, "source": "fixture"},
    },
}


@pytest.mark.parametrize("alias", ["cci", "circuitci"])
def test_real_cli_fail_closed_and_same_label_binding(tmp_path: Path, alias: str) -> None:
    import copy

    path = tmp_path / "state.json"
    output = tmp_path / "report.json"
    executable = Path(sys.executable).with_name(alias)

    def invoke(data: dict[str, object], *, extra: tuple[str, ...] = ()):
        path.write_text(json.dumps(data), encoding="utf-8")
        return subprocess.run(
            [str(executable), str(path), *extra], capture_output=True, check=False
        )

    positive = invoke(POSITIVE)
    assert positive.returncode == 0
    first = json.loads(positive.stdout)
    assert first["status"] == "AUTO_PASS"
    missing = invoke(POSITIVE | {"missing_prerequisites": ["risk"]})
    assert missing.returncode == 0
    second = json.loads(missing.stdout)
    assert second["status"] == "MISSING_DATA"
    hard_state = copy.deepcopy(POSITIVE)
    hard_state["components"]["R1"]["max_power_watts"] = 0.001
    hard = invoke(hard_state)
    assert hard.returncode == 0
    third = json.loads(hard.stdout)
    assert third["status"] == "HARD_FAIL"
    assert {r["audit"]["caller_version"] for r in (first, second, third)} == {"same"}
    assert len({r["audit"]["state_version"] for r in (first, second, third)}) == 3
    typo = POSITIVE | {"missing_prerequistes": ["risk"]}
    competing = copy.deepcopy(POSITIVE)
    competing["components"]["R1"]["max_power_watts_typo"] = 0.001
    for bad in (typo, competing):
        output.write_bytes(b"previous report sentinel")
        for extra in ((), ("--out", str(output))):
            invalid = invoke(bad, extra=extra)
            assert invalid.returncode != 0
            assert invalid.stdout == b""
            assert output.read_bytes() == b"previous report sentinel"


def test_actual_yaml_json_equivalence_with_numeric_exponent(tmp_path: Path) -> None:
    import yaml

    yaml_path = tmp_path / "state.yaml"
    json_path = tmp_path / "state.json"
    yaml_path.write_text(yaml.safe_dump(POSITIVE), encoding="utf-8")
    json_path.write_text(
        json.dumps(POSITIVE).replace('"dc_voltage_v": 15.0', '"dc_voltage_v": 15e0'),
        encoding="utf-8",
    )
    executable = Path(sys.executable).with_name("cci")

    def report(path: Path):
        r = subprocess.run([str(executable), str(path)], capture_output=True, check=False)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    left, right = report(yaml_path), report(json_path)
    assert left["status"] == right["status"] == "AUTO_PASS"
    assert left["audit"]["state_version"] == right["audit"]["state_version"]


@pytest.mark.parametrize(
    "raw",
    [
        '{"design_intent":"x","version":"same","constraints":{"vin_v":1,"vin_v":12}}',
        '{"design_intent":"x","version":"same","constraints":{"vin_v":1e-999}}',
        "design_intent: x\nversion: same\n",
    ],
)
def test_json_cli_parse_errors_do_not_fall_back_or_overwrite(tmp_path: Path, raw: str) -> None:
    from typer.testing import CliRunner

    from circuit_ci.cli.app import app

    path = tmp_path / "state.json"
    output = tmp_path / "report.json"
    path.write_text(raw, encoding="utf-8")
    output.write_bytes(b"sentinel")
    result = CliRunner().invoke(app, [str(path), "--out", str(output)])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert output.read_bytes() == b"sentinel"


def test_numeric_range_and_opaque_values() -> None:
    from circuit_ci.core.schemas import CircuitConstraints

    assert CircuitConstraints(vin_v="1_000").vin_v == 1000.0
    assert CircuitConstraints(target_gain_db="-3.5").target_gain_db == -3.5
    for bad in (10**400, "1e999999999999999999999999999"):
        with pytest.raises(ValidationError):
            CircuitConstraints.model_validate({"vin_v": bad})
    assert ComponentFact(part_id="U1", kind="opamp", value="1e999").value == "1e999"
    assert ComponentFact(part_id="R1", kind="resistor", value="100k").value == "100k"


def test_ordered_capacitor_declarations_bind_content() -> None:
    from circuit_ci.core.identity import state_identity
    from circuit_ci.core.schemas import OpampEvidence

    state = CircuitState.model_validate(BASE)
    state.rule_evidence.opamps["U1"] = OpampEvidence(
        source="fixture", decoupling_capacitors=["C1", "C2"]
    )
    original = state_identity(state)
    state.rule_evidence.opamps["U1"].decoupling_capacitors.reverse()
    assert state_identity(state) != original


def test_timestamp_utc_normalization_range_error() -> None:
    too_early = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=1)))
    with pytest.raises(ValidationError):
        CircuitState.model_validate(BASE | {"generated_at": too_early})
