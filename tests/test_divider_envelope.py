"""Independent controls for the bounded divider operating-envelope contract."""

from __future__ import annotations

import copy
import decimal
import hashlib
import json
import math
import subprocess
import sys
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from circuit_ci.core.identity import state_identity
from circuit_ci.core.schemas import CircuitStateV2, Severity, Status
from circuit_ci.packs.psu.envelope import (
    DividerEnvelopeRequestV1,
    EnvelopeRequestError,
    ResistorEnvelopeV1,
    canonical_envelope_request_bytes,
    envelope_request_identity,
    evaluate_divider_envelope,
)
from circuit_ci.packs.psu.pack import divider_topology_supported, lint

APPLICABILITY = "ideal_unloaded_series_r1_r2_across_vin"
RATING_APPLICABILITY = "steady_dc_resistor_dissipation"
BASE_DIGEST = "sha256:v2:" + "0" * 64


def state_raw(
    *,
    r1: object = 900,
    r2: object = 1000,
    vin: object = 12,
    r1_limit: object = 0.03595,
    r2_limit: object = 0.25,
    r1_tolerance: object = None,
    r2_tolerance: object = None,
    cout_dc: object = 12,
    cout_rating: object = 16,
) -> dict[str, object]:
    raw: dict[str, object] = {
        "schema_version": "v2",
        "design_intent": "Synthetic bounded divider",
        "version": "same",
        "constraints": {},
        "components": {
            "R1": {
                "part_id": "R1",
                "kind": "resistor",
                "value": r1,
                "max_power_watts": r1_limit,
            },
            "R2": {
                "part_id": "R2",
                "kind": "resistor",
                "value": r2,
                "max_power_watts": r2_limit,
            },
            "COUT": {
                "part_id": "COUT",
                "kind": "capacitor",
                "value": "470uF",
                "max_voltage": cout_rating,
            },
        },
        "rule_evidence": {
            "divider": {"topology": APPLICABILITY, "source": "synthetic ideal DC"},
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
    if vin is not None:
        raw["constraints"] = {"vin_v": vin}  # type: ignore[dict-item]
    if cout_dc is not None:
        raw["rule_evidence"]["output_cap"] = {  # type: ignore[index]
            "dc_voltage_v": cout_dc,
            "source": "synthetic fixed supply",
        }
    if r1_tolerance is not None:
        raw["components"]["R1"]["tolerance_pct"] = r1_tolerance  # type: ignore[index]
    if r2_tolerance is not None:
        raw["components"]["R2"]["tolerance_pct"] = r2_tolerance  # type: ignore[index]
    return raw


def make_state(**kwargs: object) -> CircuitStateV2:
    return CircuitStateV2.model_validate(state_raw(**kwargs))


def parameter(
    unit: str,
    nominal: object,
    bounds: tuple[object, object] | None,
    source: str,
    *,
    applicability: str = APPLICABILITY,
    dependency_role: str = "independent",
) -> dict[str, object]:
    return {
        "unit": unit,
        "nominal": nominal,
        "bounds": None if bounds is None else {"lower": bounds[0], "upper": bounds[1]},
        "source": source,
        "applicability": applicability,
        "dependency_role": dependency_role,
    }


_UNSET = object()


def request_raw(
    state: CircuitStateV2,
    *,
    vin: object = 12,
    r1: object = 900,
    r2: object = 1000,
    r1_bounds: tuple[object, object] | None = (900, 1100),
    r2_bounds: tuple[object, object] | None = _UNSET,  # type: ignore[assignment]
    vin_bounds: tuple[object, object] | None = _UNSET,  # type: ignore[assignment]
) -> dict[str, object]:
    if r2_bounds is _UNSET:
        r2_bounds = (r2, r2)
    if vin_bounds is _UNSET:
        vin_bounds = (vin, vin)
    return {
        "request_version": "v1",
        "scope": "ideal_unloaded_dc_series_r1_r2_resistor_dissipation",
        "base_state_version": state_identity(state),
        "source": "synthetic envelope study",
        "parameters": {
            "vin_v": parameter(
                "V",
                vin,
                vin_bounds,
                "supply datasheet",
                dependency_role="fixed",
            ),
            "r1_ohms": parameter("ohm", r1, r1_bounds, "resistor datasheet"),
            "r2_ohms": parameter(
                "ohm",
                r2,
                r2_bounds,
                "resistor datasheet",
                dependency_role="fixed",
            ),
        },
        "ratings": {
            "r1": {
                "state_field": "components.R1.max_power_watts",
                "unit": "W",
                "source": "resistor datasheet",
                "applicability": RATING_APPLICABILITY,
            },
            "r2": {
                "state_field": "components.R2.max_power_watts",
                "unit": "W",
                "source": "resistor datasheet",
                "applicability": RATING_APPLICABILITY,
            },
        },
    }


def run(
    state: CircuitStateV2,
    raw: dict[str, object] | None = None,
):
    request = DividerEnvelopeRequestV1.model_validate(
        raw if raw is not None else request_raw(state)
    )
    return evaluate_divider_envelope(state, request)


def finding_ids(findings) -> list[str]:
    return [finding.rule_id for finding in findings]


REQUEST_VECTOR_BYTES = (
    b"circuit-ci:divider-envelope-request:v1\n"
    b'{"base_state_version":"sha256:v2:' + b"0" * 64 + b'",'
    b'"parameters":{"r1_ohms":{"applicability":"ideal_unloaded_series_r1_r2_across_vin",'
    b'"bounds":{"lower":900.0,"upper":1100.0},"dependency_role":"independent",'
    b'"nominal":900.0,"source":"resistor datasheet","unit":"ohm"},'
    b'"r2_ohms":{"applicability":"ideal_unloaded_series_r1_r2_across_vin",'
    b'"bounds":{"lower":1000.0,"upper":1000.0},"dependency_role":"fixed",'
    b'"nominal":1000.0,"source":"resistor datasheet","unit":"ohm"},'
    b'"vin_v":{"applicability":"ideal_unloaded_series_r1_r2_across_vin",'
    b'"bounds":{"lower":12.0,"upper":12.0},"dependency_role":"fixed",'
    b'"nominal":12.0,"source":"supply datasheet","unit":"V"}},'
    b'"ratings":{"r1":{"applicability":"steady_dc_resistor_dissipation",'
    b'"source":"resistor datasheet","state_field":"components.R1.max_power_watts","unit":"W"},'
    b'"r2":{"applicability":"steady_dc_resistor_dissipation",'
    b'"source":"resistor datasheet","state_field":"components.R2.max_power_watts","unit":"W"}},'
    b'"request_version":"v1","scope":"ideal_unloaded_dc_series_r1_r2_resistor_dissipation",'
    b'"source":"synthetic envelope study"}'
)


def vector_request() -> DividerEnvelopeRequestV1:
    state = make_state()
    raw = request_raw(state)
    raw["base_state_version"] = BASE_DIGEST
    return DividerEnvelopeRequestV1.model_validate(raw)


def test_fixed_canonical_request_vector():
    request = vector_request()
    expected = REQUEST_VECTOR_BYTES
    assert len(expected) == 1152
    assert hashlib.sha256(expected).hexdigest() == (
        "21d520cd65c47a724fe9ebb04fcbb320bf71d96efc5039ee7be4a3e139594ba5"
    )
    assert canonical_envelope_request_bytes(request) == expected
    assert envelope_request_identity(request) == (
        "sha256:envelope-request:v1:" + hashlib.sha256(expected).hexdigest()
    )
    assert envelope_request_identity(request) != state_identity(make_state())


def test_equivalent_supported_representations_share_identity():
    request = vector_request()
    raw = request.model_dump(mode="python")
    equivalent = copy.deepcopy(raw)
    equivalent["parameters"]["vin_v"]["nominal"] = "12.0"
    equivalent["parameters"]["r1_ohms"]["bounds"] = {"lower": "900", "upper": "1100.0"}
    equivalent["parameters"]["r2_ohms"]["source"] = "resistor datasheet"
    # Reorder every mapping: JSON object order is not content.
    reordered = json.loads(
        json.dumps(equivalent), object_pairs_hook=lambda pairs: dict(reversed(pairs))
    )
    other = DividerEnvelopeRequestV1.model_validate_json(json.dumps(reordered))
    assert envelope_request_identity(other) == envelope_request_identity(request)
    assert canonical_envelope_request_bytes(other) == canonical_envelope_request_bytes(request)


def test_omitted_optional_and_explicit_null_are_equivalent_for_identity():
    state = make_state()
    omitted = request_raw(state, r1_bounds=None)
    del omitted["parameters"]["r1_ohms"]["bounds"]
    explicit = copy.deepcopy(omitted)
    explicit["parameters"]["r1_ohms"]["bounds"] = None
    left = DividerEnvelopeRequestV1.model_validate(omitted)
    right = DividerEnvelopeRequestV1.model_validate(explicit)
    assert envelope_request_identity(left) == envelope_request_identity(right)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.__setitem__("source", "different study"),
        lambda raw: raw.__setitem__("base_state_version", "sha256:v2:" + "1" * 64),
        lambda raw: raw["parameters"]["vin_v"].__setitem__("source", "other supply"),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("source", "other part"),
        lambda raw: raw["parameters"]["r1_ohms"]["bounds"].__setitem__("lower", 899),
        lambda raw: raw["parameters"]["r1_ohms"]["bounds"].__setitem__("upper", 1101),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("nominal", 901),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("dependency_role", "fixed"),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("applicability", "unspecified"),
        lambda raw: raw["ratings"]["r1"].__setitem__("source", "other datasheet"),
        lambda raw: raw["ratings"]["r1"].__setitem__("applicability", "unspecified"),
    ],
)
def test_material_request_changes_change_identity(mutate):
    request = vector_request()
    raw = request.model_dump(mode="python")
    mutate(raw)
    changed = DividerEnvelopeRequestV1.model_validate(raw)
    assert envelope_request_identity(changed) != envelope_request_identity(request)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw["parameters"]["vin_v"].__setitem__("unit", "ohm"),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("unit", "V"),
        lambda raw: raw["parameters"]["r2_ohms"].__setitem__("unit", "W"),
        lambda raw: raw["ratings"]["r1"].__setitem__("unit", "V"),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__(
            "bounds", {"lower": 1100, "upper": 900}
        ),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__(
            "bounds", {"lower": 1000, "upper": 1100}
        ),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("nominal", 0),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("nominal", True),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("nominal", "900 ohm"),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("nominal", float("inf")),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("nominal", float("nan")),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("typo", 1),
        lambda raw: raw["parameters"]["r1_ohms"].__setitem__("source", " "),
        lambda raw: raw["parameters"]["r1_ohms"]["bounds"].__setitem__("typo", 1),
        lambda raw: raw["parameters"].pop("r2_ohms"),
        lambda raw: raw["ratings"]["r1"].__setitem__(
            "state_field", "components.R2.max_power_watts"
        ),
        lambda raw: raw.__setitem__("typo", 1),
        lambda raw: raw.__setitem__("request_version", "v2"),
    ],
)
def test_malformed_request_is_rejected_without_a_verdict(mutate):
    state = make_state()
    raw = request_raw(state)
    mutate(raw)
    with pytest.raises(ValueError):
        request = DividerEnvelopeRequestV1.model_validate(raw)
        evaluate_divider_envelope(state, request)


def test_duplicate_json_mapping_keys_are_rejected():
    with pytest.raises(ValueError):
        DividerEnvelopeRequestV1.model_validate_json(
            '{"request_version":"v1","request_version":"v1"}'
        )


def test_unchecked_and_typed_corruption_is_revalidated():
    state = make_state()
    request = DividerEnvelopeRequestV1.model_validate(request_raw(state))
    unchecked = DividerEnvelopeRequestV1.model_construct(
        request_version="v2",
        base_state_version=state_identity(state),
        source="synthetic",
        parameters=request.parameters,
        ratings=request.ratings,
    )
    with pytest.raises(ValueError):
        evaluate_divider_envelope(state, unchecked)
    with pytest.raises(ValueError):
        DividerEnvelopeRequestV1.model_construct(request_version="v1", typo=True)
    copied = request.model_copy(update={"parameters": {"r1_ohms": {}}})
    with pytest.raises(ValueError):
        evaluate_divider_envelope(state, copied)
    object.__setattr__(request.parameters.r1_ohms.bounds, "upper", -5)
    with pytest.raises(ValueError):
        evaluate_divider_envelope(state, request)


def test_stale_state_binding_is_rejected_even_with_the_same_caller_label():
    state = make_state()
    request = DividerEnvelopeRequestV1.model_validate(request_raw(state))
    changed = make_state(r1=901)
    assert changed.version == state.version == "same"
    with pytest.raises(EnvelopeRequestError):
        evaluate_divider_envelope(changed, request)
    assert state_identity(changed) != request.base_state_version


@pytest.mark.parametrize(
    "patch",
    [
        {"r2": 999},
        {"vin": 11},
        {"r1": 901},
    ],
)
def test_fixed_parameter_must_match_the_state(patch):
    state = make_state()
    raw = request_raw(state)
    if "r2" in patch:
        raw["parameters"]["r2_ohms"]["nominal"] = patch["r2"]
        raw["parameters"]["r2_ohms"]["bounds"] = {"lower": 999, "upper": 999}
    if "vin" in patch:
        raw["parameters"]["vin_v"]["nominal"] = patch["vin"]
        raw["parameters"]["vin_v"]["bounds"] = {"lower": 11, "upper": 11}
    if "r1" in patch:
        raw["parameters"]["r1_ohms"]["nominal"] = patch["r1"]
        raw["parameters"]["r1_ohms"]["bounds"] = {"lower": 800, "upper": 1100}
    with pytest.raises(EnvelopeRequestError):
        run(state, raw)


def test_decisive_nominal_pass_but_interior_bounded_failure():
    state = make_state()
    report = run(state)
    assert report.status == Status.HARD_FAIL
    assert report.coverage_complete
    assert report.nominal.status == Status.AUTO_PASS
    assert report.nominal.findings == []
    assert report.state_version == state_identity(state)
    assert report.r1.applicable_limit_watts == "719/20000"
    assert report.r1.maximum_power_watts == "9/250"
    assert report.r1.limiting.r1_ohms == "1000"
    assert report.r1.signed_margin_watts == "-1/20000"
    assert report.r2.applicable_limit_watts == "1/4"
    assert report.r2.maximum_power_watts == "72/1805"
    assert report.r2.limiting.r1_ohms == "900"
    assert report.r2.signed_margin_watts == "1517/7220"
    hard = [finding for finding in report.findings if finding.severity == Severity.HARD]
    assert [finding.rule_id for finding in hard] == ["PSU_ENVELOPE_RESISTOR_WATTAGE"]
    assert hard[0].message == (
        "R1: maximum bounded ideal DC power 9/250 W > applicable limit "
        "719/20000 W over R1 in [900, 1100] ohm (at R1=1000 ohm)"
    )
    assert "request.parameters.r1_ohms.bounds" in hard[0].facts_used
    assert "components.R1.max_power_watts" in hard[0].facts_used


def test_endpoint_only_control_would_wrongly_qualify_the_decisive_case():
    # Independent nodal arithmetic, not the production formulas.
    vin, r2, low, high = Fraction(12), Fraction(1000), Fraction(900), Fraction(1100)
    limit = Fraction("0.03595")

    def p1(r1: Fraction) -> Fraction:
        tap = vin * r2 / (r1 + r2)
        return (vin - tap) ** 2 / r1

    endpoints = max(p1(low), p1(high))
    assert (p1(low), p1(high), p1(r2)) == (
        Fraction(12960, 361) / 1000,
        Fraction(1760, 49) / 1000,
        Fraction(36, 1000),
    )
    assert endpoints < limit < p1(r2)
    # Executed known-bad control: a corner-only solver returns AUTO_PASS here,
    # while the acceptance test above requires HARD_FAIL from the real one.
    endpoint_only_verdict = Status.AUTO_PASS if endpoints <= limit else Status.HARD_FAIL
    assert endpoint_only_verdict == Status.AUTO_PASS
    assert run(make_state()).status == Status.HARD_FAIL


def test_exact_equality_is_not_an_overload_and_neighbours_are():
    state = make_state(r1_limit=float(Fraction(9, 250)))
    report = run(state)
    assert report.status == Status.AUTO_PASS
    assert report.r1.maximum_power_watts == "9/250"
    assert report.r1.signed_margin_watts == "0"
    below = math.nextafter(float(Fraction(9, 250)), 0)
    state = make_state(r1_limit=below)
    report = run(state)
    assert report.status == Status.HARD_FAIL
    assert report.r1.signed_margin_watts == str(Fraction(str(below)) - Fraction(9, 250))
    above = math.nextafter(float(Fraction(9, 250)), math.inf)
    assert run(make_state(r1_limit=above)).status == Status.AUTO_PASS


def test_sufficient_margin_is_reported_exactly():
    report = run(make_state(r1_limit=0.04))
    assert report.status == Status.AUTO_PASS
    assert report.r1.maximum_power_watts == "9/250"
    assert report.r1.signed_margin_watts == "1/250"
    assert report.findings == []


@pytest.mark.parametrize(
    "low,high,limiting",
    [
        (500, 900, "900"),
        (1100, 1300, "1100"),
        (900, 1100, "1000"),
        (1000, 1100, "1000"),
        (900, 1000, "1000"),
        (1000, 1000, "1000"),
    ],
)
def test_r1_stationary_point_and_endpoints(low, high, limiting):
    state = make_state(r1=low, r1_limit=1.0)
    report = run(state, request_raw(state, r1=low, r1_bounds=(low, high)))
    r1 = Fraction(limiting)
    # Independent nodal derivation, not the production power expression.
    tap = Fraction(12) * 1000 / (r1 + 1000)
    assert Fraction(report.r1.maximum_power_watts) == (Fraction(12) - tap) ** 2 / r1
    assert report.r1.limiting.r1_ohms == limiting


@pytest.mark.parametrize("low,high", [(500, 900), (900, 1100), (1100, 1300), (1000, 1000)])
def test_r2_maximum_is_at_the_lower_r1_bound(low, high):
    state = make_state(r1=low, r1_limit=1.0, r2_limit=1.0)
    report = run(state, request_raw(state, r1=low, r1_bounds=(low, high)))
    tap = Fraction(12) * 1000 / (Fraction(low) + 1000)
    assert Fraction(report.r2.maximum_power_watts) == tap**2 / 1000
    assert report.r2.limiting.r1_ohms == str(low)
    # The independent monotonic control: every sampled point is no larger.
    for point in (Fraction(low + high, 2), Fraction(high)):
        other = Fraction(12) * 1000 / (point + 1000)
        assert other**2 / 1000 <= tap**2 / 1000


def test_r2_range_overload_despite_nominal_pass():
    state = make_state(r1=1100, r1_limit=0.04, r2_limit=0.035)
    report = run(state, request_raw(state, r1=1100, r1_bounds=(900, 1100)))
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.HARD_FAIL
    hard = [finding for finding in report.findings if finding.severity == Severity.HARD]
    assert len(hard) == 1
    assert hard[0].message.startswith("R2:")
    assert report.r1.signed_margin_watts == "1/250"
    assert Fraction(report.r2.maximum_power_watts) > Fraction(7, 200)
    assert Fraction(report.r2.signed_margin_watts) < 0


def test_zero_width_r1_interval_is_distinct_from_absent_bounds():
    state = make_state()
    report = run(state, request_raw(state, r1_bounds=(900, 900)))
    assert report.coverage_complete
    assert report.status == Status.AUTO_PASS
    assert report.r1.maximum_power_watts == "324/9025"
    raw = request_raw(state, r1_bounds=None)
    report = run(state, raw)
    assert not report.coverage_complete
    assert report.status == Status.MISSING_DATA
    assert report.r1.maximum_power_watts is None
    assert "PSU_ENVELOPE_BOUNDS_UNKNOWN" in finding_ids(report.findings)


@pytest.mark.parametrize(
    "mutate,rule_id",
    [
        (
            lambda raw: raw["parameters"]["r1_ohms"].__setitem__("bounds", None),
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
        ),
        (
            lambda raw: raw["parameters"]["r2_ohms"].__setitem__("bounds", None),
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
        ),
        (
            lambda raw: raw["parameters"]["vin_v"].__setitem__("bounds", None),
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
        ),
        (lambda raw: raw["ratings"].__setitem__("r1", None), "PSU_ENVELOPE_RATING_UNKNOWN"),
        (lambda raw: raw["ratings"].__setitem__("r2", None), "PSU_ENVELOPE_RATING_UNKNOWN"),
        (
            lambda raw: raw["parameters"]["r1_ohms"].__setitem__("applicability", "unspecified"),
            "PSU_ENVELOPE_APPLICABILITY_UNKNOWN",
        ),
        (
            lambda raw: raw["ratings"]["r1"].__setitem__("applicability", "unspecified"),
            "PSU_ENVELOPE_RATING_UNKNOWN",
        ),
        (
            lambda raw: raw["parameters"]["r1_ohms"].__setitem__("dependency_role", "shared"),
            "PSU_ENVELOPE_DEPENDENCY_UNSUPPORTED",
        ),
        (
            lambda raw: raw["parameters"]["r2_ohms"].__setitem__("dependency_role", "independent"),
            "PSU_ENVELOPE_DEPENDENCY_UNSUPPORTED",
        ),
        (
            lambda raw: raw["parameters"]["vin_v"].__setitem__("dependency_role", "correlated"),
            "PSU_ENVELOPE_DEPENDENCY_UNSUPPORTED",
        ),
        (
            lambda raw: raw["parameters"]["r2_ohms"].__setitem__(
                "bounds", {"lower": 900, "upper": 1100}
            ),
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
        ),
    ],
)
def test_missing_or_unsupported_evidence_withholds_qualification(mutate, rule_id):
    state = make_state()
    raw = request_raw(state)
    mutate(raw)
    report = run(state, raw)
    assert not report.coverage_complete
    assert report.status != Status.AUTO_PASS
    assert rule_id in finding_ids(report.findings)


@pytest.mark.parametrize("part_id", ["R1", "R2"])
def test_missing_state_rating_is_withheld(part_id):
    state = make_state(**{f"{part_id.lower()}_limit": None})
    report = run(state)
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_RATING_UNKNOWN" in finding_ids(report.findings)
    assert getattr(report, part_id.lower()).applicable_limit_watts is None


def test_missing_supply_quantity_withholds():
    report = run(make_state(vin=None))
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_INPUT_UNKNOWN" in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None


def test_nonpositive_resistance_withholds():
    report = run(make_state(r1=0))
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_INPUT_UNKNOWN" in finding_ids(report.findings)


def test_opaque_resistor_string_withholds():
    report = run(make_state(r1="not-a-number"))
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_INPUT_UNKNOWN" in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None


@pytest.mark.parametrize("value", ["470uF", 900])
def test_nonresistor_component_withholds_instead_of_being_used(value):
    raw = state_raw()
    raw["components"]["R1"]["kind"] = "capacitor"
    raw["components"]["R1"]["value"] = value
    state = CircuitStateV2.model_validate(raw)
    report = run(state)
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_INPUT_UNKNOWN" in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None


def test_nonfixed_vin_bounds_withhold():
    state = make_state()
    report = run(state, request_raw(state, vin_bounds=(11, 13)))
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_BOUNDS_UNKNOWN" in finding_ids(report.findings)


def complete_envelope(**overrides: object) -> ResistorEnvelopeV1:
    """A fully populated envelope so a mutation fails only at its own field."""
    fields: dict[str, object] = {
        "part_id": "R1",
        "evaluation_complete": True,
        "rating_qualified": True,
        "applicable_limit_watts": "1/25",
        "maximum_power_watts": "9/250",
        "limiting": {"r1_ohms": "1000", "r2_ohms": "1000", "vin_v": "12"},
        "signed_margin_watts": "1/250",
        "facts_used": ["request.parameters.r1_ohms.bounds"],
        "unsupported_evidence": [],
    }
    fields.update(overrides)
    return ResistorEnvelopeV1(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field,value",
    [
        ("maximum_power_watts", "2/4"),
        ("maximum_power_watts", "0.5"),
        ("maximum_power_watts", "-0"),
        ("maximum_power_watts", "1/0"),
        ("maximum_power_watts", "01"),
        ("maximum_power_watts", "1/-2"),
        ("maximum_power_watts", 1),
        ("applicable_limit_watts", "2/4"),
        ("signed_margin_watts", "0.5"),
        ("limiting", {"r1_ohms": "01", "r2_ohms": "1000", "vin_v": "12"}),
    ],
)
def test_report_rejects_noncanonical_exact_values_at_the_intended_field(field, value):
    with pytest.raises(ValidationError) as excinfo:
        complete_envelope(**{field: value})
    expected = ("limiting", "r1_ohms") if field == "limiting" else (field,)
    assert [error["loc"] for error in excinfo.value.errors()] == [expected]


@pytest.mark.parametrize(
    "field,value",
    [
        ("maximum_power_watts", "9/250"),
        ("maximum_power_watts", "2/3"),
        ("applicable_limit_watts", "1/25"),
        ("signed_margin_watts", "-1/20000"),
        ("maximum_power_watts", "1/" + "9" * 200),
        ("limiting", {"r1_ohms": "1/3", "r2_ohms": "1000", "vin_v": "12"}),
    ],
)
def test_report_accepts_and_round_trips_canonical_exact_values(field, value):
    envelope = complete_envelope(**{field: value})
    if field == "limiting":
        assert envelope.limiting is not None
        assert envelope.limiting.r1_ohms == value["r1_ohms"]  # type: ignore[index]
    else:
        assert getattr(envelope, field) == value
    assert ResistorEnvelopeV1.model_validate_json(envelope.model_dump_json()) == envelope


def test_request_scope_is_required_and_typed():
    raw = request_raw(make_state())
    del raw["scope"]
    with pytest.raises(ValueError):
        DividerEnvelopeRequestV1.model_validate(raw)
    raw["scope"] = "general"
    with pytest.raises(ValueError):
        DividerEnvelopeRequestV1.model_validate(raw)


def test_report_carries_scope_identities_sources_and_governing_facts():
    state = make_state()
    request = DividerEnvelopeRequestV1.model_validate(request_raw(state))
    report = evaluate_divider_envelope(state, request)
    assert report.scope == "ideal_unloaded_dc_series_r1_r2_resistor_dissipation"
    assert report.state_version == state_identity(state)
    assert report.request_identity == envelope_request_identity(request)
    assert report.nominal.status == Status.AUTO_PASS
    sources = report.sources
    assert sources.request == request.source
    assert sources.vin_v == request.parameters.vin_v.source
    assert sources.r1_ohms == request.parameters.r1_ohms.source
    assert sources.r2_ohms == request.parameters.r2_ohms.source
    assert sources.r1_rating == request.ratings.r1.source
    assert sources.r2_rating == request.ratings.r2.source
    assert sources.divider_topology == state.rule_evidence.divider.source
    assert sources.connectivity == state.connectivity.source
    for resistor, part in ((report.r1, "R1"), (report.r2, "R2")):
        assert resistor.evaluation_complete
        assert resistor.unsupported_evidence == []
        assert f"request.ratings.{part.lower()}" in resistor.facts_used
        assert f"components.{part}.max_power_watts" in resistor.facts_used
        assert "request.parameters.r1_ohms.bounds" in resistor.facts_used
        assert "rule_evidence.divider.topology" in resistor.facts_used
        assert "connectivity.nets" in resistor.facts_used
    assert report.r1.limiting.r1_ohms == "1000"
    assert report.r1.limiting.r2_ohms == "1000"
    assert report.r1.limiting.vin_v == "12"
    assert report.r2.limiting.r1_ohms == "900"
    assert report.r2.limiting.r2_ohms == "1000"
    assert report.r2.limiting.vin_v == "12"


def test_missing_r2_rating_marks_only_r2_incomplete():
    state = make_state()
    raw = request_raw(state)
    raw["ratings"]["r2"] = None
    report = run(state, raw)
    assert report.r1.evaluation_complete
    assert not report.r2.evaluation_complete
    assert report.r1.maximum_power_watts == "9/250"
    assert report.r2.maximum_power_watts == "72/1805"
    assert report.r2.limiting.r1_ohms == "900"
    assert report.r2.applicable_limit_watts is None
    assert report.r2.signed_margin_watts is None
    assert "request.ratings.r2" in report.r2.unsupported_evidence
    assert "components.R2.max_power_watts" not in report.r2.unsupported_evidence
    assert report.r1.unsupported_evidence == []


def test_unspecified_applicability_marks_both_incomplete_with_evidence():
    state = make_state()
    raw = request_raw(state)
    raw["parameters"]["r1_ohms"]["applicability"] = "unspecified"
    report = run(state, raw)
    for resistor in (report.r1, report.r2):
        assert not resistor.evaluation_complete
        assert "request.parameters.r1_ohms.applicability" in resistor.unsupported_evidence
        assert resistor.maximum_power_watts is None
        assert resistor.limiting is None
        assert resistor.signed_margin_watts is None


def test_report_exposes_declared_quantities_units_roles_and_sources():
    state = make_state()
    report = run(state)
    declared = report.declared
    assert declared.parameters.vin_v.unit == "V"
    assert declared.parameters.vin_v.nominal == "12"
    assert (declared.parameters.vin_v.lower, declared.parameters.vin_v.upper) == ("12", "12")
    assert declared.parameters.vin_v.applicability == APPLICABILITY
    assert declared.parameters.vin_v.dependency_role == "fixed"
    assert declared.parameters.vin_v.source == "supply datasheet"
    assert declared.parameters.r1_ohms.unit == "ohm"
    assert declared.parameters.r1_ohms.nominal == "900"
    assert (declared.parameters.r1_ohms.lower, declared.parameters.r1_ohms.upper) == (
        "900",
        "1100",
    )
    assert declared.parameters.r1_ohms.dependency_role == "independent"
    assert declared.parameters.r2_ohms.dependency_role == "fixed"
    assert (declared.parameters.r2_ohms.lower, declared.parameters.r2_ohms.upper) == (
        "1000",
        "1000",
    )
    assert declared.ratings.r1 is not None
    assert declared.ratings.r1.state_field == "components.R1.max_power_watts"
    assert declared.ratings.r1.unit == "W"
    assert declared.ratings.r1.applicability == RATING_APPLICABILITY
    assert declared.ratings.r1.source == "resistor datasheet"
    assert declared.ratings.r2 is not None


def test_absent_bounds_and_explicit_points_are_distinguished_in_the_report():
    state = make_state()
    absent = run(state, request_raw(state, r1_bounds=None))
    assert (absent.declared.parameters.r1_ohms.lower, absent.declared.parameters.r1_ohms.upper) == (
        None,
        None,
    )
    assert (
        absent.declared.parameters.r2_ohms.lower,
        absent.declared.parameters.r2_ohms.upper,
    ) == ("1000", "1000")
    point = run(state, request_raw(state, r1_bounds=(900, 900)))
    assert (point.declared.parameters.r1_ohms.lower, point.declared.parameters.r1_ohms.upper) == (
        "900",
        "900",
    )


def test_absent_rating_evidence_is_declared_as_null_not_invented():
    state = make_state()
    raw = request_raw(state)
    raw["ratings"]["r2"] = None
    report = run(state, raw)
    assert report.declared.ratings.r1 is not None
    assert report.declared.ratings.r2 is None


def test_declared_range_is_not_presented_as_qualified():
    state = make_state()
    report = run(state)
    assert report.interval_qualified is True
    assert report.r1.rating_qualified is True
    assert report.r2.rating_qualified is True
    raw = request_raw(state)
    raw["parameters"]["r1_ohms"]["applicability"] = "unspecified"
    unsupported = run(state, raw)
    assert unsupported.declared.parameters.r1_ohms.applicability == "unspecified"
    assert (
        unsupported.declared.parameters.r1_ohms.lower,
        unsupported.declared.parameters.r1_ohms.upper,
    ) == ("900", "1100")
    assert unsupported.interval_qualified is False
    assert unsupported.r1.maximum_power_watts is None
    # Rating evidence is qualified independently of the electrical model.
    assert unsupported.r1.rating_qualified is True
    assert unsupported.r1.evaluation_complete is False
    inconsistent = run(make_state(r1_tolerance=1))
    assert inconsistent.interval_qualified is False
    assert inconsistent.declared.parameters.r1_ohms.upper == "1100"
    assert inconsistent.r1.maximum_power_watts is None
    raw = request_raw(state)
    raw["ratings"]["r2"] = None
    missing_rating = run(state, raw)
    assert missing_rating.interval_qualified is True
    assert missing_rating.r1.rating_qualified is True
    assert missing_rating.r2.rating_qualified is False
    assert missing_rating.r2.evaluation_complete is False
    assert missing_rating.r2.maximum_power_watts == "72/1805"


def test_legacy_tolerance_consultation_paths_are_reported_with_dispositions():
    state = make_state()
    report = run(state)
    assert [
        (entry.state_field, entry.value_pct, entry.disposition)
        for entry in report.tolerance_consultations
    ] == [
        ("components.R1.tolerance_pct", None, "absent"),
        ("components.R2.tolerance_pct", None, "absent"),
    ]
    tolerant = make_state(r1_tolerance=1)
    consistent = run(tolerant, request_raw(tolerant, r1_bounds=(891, 909)))
    assert consistent.interval_qualified is True
    assert consistent.tolerance_consultations[0].value_pct == "1"
    assert consistent.tolerance_consultations[0].disposition == "consistent"
    inconsistent = run(tolerant)
    assert inconsistent.tolerance_consultations[0].disposition == "inconsistent"
    assert inconsistent.interval_qualified is False
    uncompared = run(tolerant, request_raw(tolerant, r1_bounds=None))
    assert uncompared.tolerance_consultations[0].disposition == "not_compared"
    zero_tolerance = run(make_state(r2_tolerance=0))
    assert zero_tolerance.tolerance_consultations[1].value_pct == "0"
    assert zero_tolerance.tolerance_consultations[1].disposition == "consistent"
    nonzero = run(make_state(r2_tolerance=1))
    assert nonzero.tolerance_consultations[1].disposition == "inconsistent"
    assert nonzero.interval_qualified is False


def test_calculation_provenance_survives_a_missing_required_rating():
    state = make_state()
    raw = request_raw(state)
    raw["ratings"]["r2"] = None
    report = run(state, raw)
    assert report.r2.maximum_power_watts == "72/1805"
    assert report.r2.limiting is not None
    assert report.r1.facts_used
    assert "request.parameters.r1_ohms.bounds" in report.r2.facts_used
    assert "constraints.vin_v" in report.r2.facts_used
    assert "components.R2.value" in report.r2.facts_used
    assert "request.ratings.r2" not in report.r2.facts_used
    assert "request.ratings.r2" in report.r2.unsupported_evidence
    raw = request_raw(state)
    raw["ratings"]["r1"] = None
    report = run(state, raw)
    assert report.r1.maximum_power_watts == "9/250"
    assert "request.ratings.r1" not in report.r1.facts_used
    assert "request.ratings.r1" in report.r1.unsupported_evidence
    # No applicable rating comparison exists, so the state rating path does
    # not govern the result merely because the state carries a finite value.
    assert "components.R1.max_power_watts" not in report.r1.facts_used


def test_two_intervals_both_pass_with_the_same_interior_maximum_but_stay_distinct():
    state = make_state(r1_limit=0.04)
    narrow = run(state, request_raw(state, r1_bounds=(900, 1100)))
    wide = run(state, request_raw(state, r1_bounds=(900, 1200)))
    for report in (narrow, wide):
        assert report.status == Status.AUTO_PASS
        assert report.coverage_complete
        assert report.r1.maximum_power_watts == "9/250"
        assert report.r1.signed_margin_watts == "1/250"
        assert report.r1.limiting.r1_ohms == "1000"
    assert narrow.request_identity != wide.request_identity
    narrow_payload = json.loads(narrow.model_dump_json())
    wide_payload = json.loads(wide.model_dump_json())
    assert narrow_payload["declared"]["parameters"]["r1_ohms"]["upper"] == "1100"
    assert wide_payload["declared"]["parameters"]["r1_ohms"]["upper"] == "1200"
    assert narrow_payload["declared"] != wide_payload["declared"]


def test_unsupported_rating_applicability_does_not_govern_facts():
    state = make_state(r1_limit=0.04, r2_limit=0.25)
    raw = request_raw(state)
    raw["ratings"]["r2"]["applicability"] = "unspecified"
    report = run(state, raw)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.MISSING_DATA
    assert report.interval_qualified is True
    assert report.r2.maximum_power_watts == "72/1805"
    assert report.r2.rating_qualified is False
    assert report.r2.applicable_limit_watts is None
    assert report.r2.signed_margin_watts is None
    assert "request.ratings.r2" not in report.r2.facts_used
    assert "components.R2.max_power_watts" not in report.r2.facts_used
    assert "request.ratings.r2.applicability" in report.r2.unsupported_evidence
    assert report.declared.ratings.r2 is not None
    assert report.declared.ratings.r2.applicability == "unspecified"
    assert "request.ratings.r1" in report.r1.facts_used
    assert "components.R1.max_power_watts" in report.r1.facts_used


@pytest.mark.parametrize("part_id", ["R1", "R2"])
def test_missing_state_rating_removes_only_its_governing_paths(part_id):
    state = make_state(**{f"{part_id.lower()}_limit": None})
    report = run(state)
    part = getattr(report, part_id.lower())
    other_id = "R2" if part_id == "R1" else "R1"
    other = getattr(report, other_id.lower())
    assert part.maximum_power_watts is not None
    assert part.rating_qualified is False
    assert part.applicable_limit_watts is None
    assert f"components.{part_id}.max_power_watts" not in part.facts_used
    assert f"request.ratings.{part_id.lower()}" not in part.facts_used
    assert f"components.{part_id}.max_power_watts" in part.unsupported_evidence
    assert f"request.ratings.{other_id.lower()}" in other.facts_used
    assert f"components.{other_id}.max_power_watts" in other.facts_used


@pytest.mark.parametrize("part_id", ["R1", "R2"])
def test_missing_rating_declaration_removes_only_its_governing_paths(part_id):
    state = make_state()
    raw = request_raw(state)
    raw["ratings"][part_id.lower()] = None
    report = run(state, raw)
    part = getattr(report, part_id.lower())
    other_id = "R2" if part_id == "R1" else "R1"
    other = getattr(report, other_id.lower())
    assert part.maximum_power_watts is not None
    assert part.rating_qualified is False
    assert f"request.ratings.{part_id.lower()}" not in part.facts_used
    assert f"request.ratings.{part_id.lower()}" in part.unsupported_evidence
    assert f"request.ratings.{other_id.lower()}" in other.facts_used


def test_range_only_hard_survives_inapplicable_unrelated_rating():
    state = make_state()
    raw = request_raw(state)
    raw["ratings"]["r2"]["applicability"] = "unspecified"
    report = run(state, raw)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.HARD_FAIL
    hard = [finding for finding in report.findings if finding.severity == Severity.HARD]
    assert len(hard) == 1
    assert hard[0].message.startswith("R1:")
    assert report.r2.rating_qualified is False


def test_r2_tolerance_disposition_does_not_depend_on_r2_bounds():
    state = make_state(r2_tolerance=0)
    assert run(state).tolerance_consultations[1].disposition == "consistent"
    absent = run(state, request_raw(state, r2_bounds=None))
    assert absent.tolerance_consultations[1].disposition == "consistent"
    assert absent.interval_qualified is False
    assert "PSU_ENVELOPE_BOUNDS_UNKNOWN" in finding_ids(absent.findings)
    wide = run(state, request_raw(state, r2_bounds=(900, 1100)))
    assert wide.tolerance_consultations[1].disposition == "consistent"
    assert wide.interval_qualified is False
    nonzero = make_state(r2_tolerance=1)
    absent_nonzero = run(nonzero, request_raw(nonzero, r2_bounds=None))
    assert absent_nonzero.tolerance_consultations[1].disposition == "inconsistent"
    assert "PSU_ENVELOPE_TOLERANCE_INCONSISTENT" in finding_ids(absent_nonzero.findings)
    assert absent_nonzero.interval_qualified is False


def test_auto_pass_report_serializes_completely():
    state = make_state(r1_limit=0.04)
    report = run(state)
    assert report.status == Status.AUTO_PASS
    assert report.findings == []
    payload = json.loads(report.model_dump_json())
    assert payload["scope"] == "ideal_unloaded_dc_series_r1_r2_resistor_dissipation"
    assert payload["status"] == "AUTO_PASS"
    assert payload["coverage_complete"] is True
    assert payload["r1"]["evaluation_complete"] is True
    assert payload["r1"]["maximum_power_watts"] == "9/250"
    assert payload["r1"]["applicable_limit_watts"] == "1/25"
    assert payload["r1"]["signed_margin_watts"] == "1/250"
    assert payload["r1"]["limiting"] == {
        "r1_ohms": "1000",
        "r2_ohms": "1000",
        "vin_v": "12",
    }
    assert payload["r1"]["unsupported_evidence"] == []
    assert payload["r2"]["evaluation_complete"] is True
    assert payload["nominal"]["status"] == "AUTO_PASS"
    assert payload["findings"] == []
    reloaded = type(report).model_validate_json(report.model_dump_json())
    assert reloaded.r1 == report.r1
    assert reloaded.r2 == report.r2
    assert reloaded.sources == report.sources


def test_assigned_920_ohm_nominal_control():
    state = make_state(r1=920, r1_limit=0.0361)
    report = run(state, request_raw(state, r1=920))
    # Independent nodal arithmetic: 12 V across 920 and 1000 ohms.
    tap = Fraction(12) * 1000 / (Fraction(920) + 1000)
    nominal_power = (Fraction(12) - tap) ** 2 / Fraction(920)
    assert nominal_power == Fraction(575, 16) / 1000
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.AUTO_PASS
    assert report.r1.maximum_power_watts == "9/250"
    assert report.r1.signed_margin_watts == "1/10000"
    assert report.r1.limiting.r1_ohms == "1000"


@pytest.mark.parametrize("parameter_id", ["r1_ohms", "r2_ohms", "vin_v"])
def test_unspecified_applicability_prevents_bounded_hard(parameter_id):
    state = make_state()
    raw = request_raw(state)
    raw["parameters"][parameter_id]["applicability"] = "unspecified"
    report = run(state, raw)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.MISSING_DATA
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_APPLICABILITY_UNKNOWN" in finding_ids(report.findings)
    assert "PSU_ENVELOPE_RESISTOR_WATTAGE" not in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None
    assert report.r1.signed_margin_watts is None
    assert report.r2.maximum_power_watts is None
    assert report.r2.signed_margin_watts is None


def test_zero_r1_tolerance_with_nonzero_width_prevents_bounded_hard():
    state = make_state(r1_tolerance=0)
    report = run(state)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.MISSING_DATA
    assert "PSU_ENVELOPE_TOLERANCE_INCONSISTENT" in finding_ids(report.findings)
    assert "PSU_ENVELOPE_RESISTOR_WATTAGE" not in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None
    assert report.r1.signed_margin_watts is None


def test_nonzero_fixed_r2_tolerance_prevents_bounded_hard():
    state = make_state(r2_tolerance=1)
    report = run(state)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.MISSING_DATA
    assert "PSU_ENVELOPE_TOLERANCE_INCONSISTENT" in finding_ids(report.findings)
    assert "PSU_ENVELOPE_RESISTOR_WATTAGE" not in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None


def test_range_only_r1_hard_survives_missing_r2_rating_evidence():
    state = make_state()
    raw = request_raw(state)
    raw["ratings"]["r2"] = None
    report = run(state, raw)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.HARD_FAIL
    hard = [finding for finding in report.findings if finding.severity == Severity.HARD]
    assert len(hard) == 1
    assert hard[0].message.startswith("R1:")
    assert report.r1.maximum_power_watts == "9/250"
    assert report.r1.signed_margin_watts == "-1/20000"
    assert report.r2.applicable_limit_watts is None
    assert report.r2.signed_margin_watts is None


def test_range_only_r2_hard_survives_missing_r1_rating_evidence():
    state = make_state(r1=1100, r1_limit=0.04, r2_limit=0.035)
    raw = request_raw(state, r1=1100)
    raw["ratings"]["r1"] = None
    report = run(state, raw)
    assert report.nominal.status == Status.AUTO_PASS
    assert report.status == Status.HARD_FAIL
    hard = [finding for finding in report.findings if finding.severity == Severity.HARD]
    assert len(hard) == 1
    assert hard[0].message.startswith("R2:")
    assert report.r1.applicable_limit_watts is None
    assert report.r1.signed_margin_watts is None


def test_loaded_tap_withholds_envelope_and_reuses_the_nominal_predicate():
    raw = state_raw()
    raw["components"]["RX"] = {"part_id": "RX", "kind": "resistor", "value": 100}
    raw["connectivity"]["nets"]["N2"].append({"part_id": "RX", "pin": "1"})  # type: ignore[index]
    raw["connectivity"]["nets"]["N0"].append({"part_id": "RX", "pin": "2"})  # type: ignore[index]
    state = CircuitStateV2.model_validate(raw)
    assert not divider_topology_supported(state)
    report = run(state)
    assert not report.coverage_complete
    assert "PSU_ENVELOPE_TOPOLOGY_UNKNOWN" in finding_ids(report.findings)
    assert report.r1.maximum_power_watts is None
    assert "PSU_DIVIDER_TOPOLOGY_UNKNOWN" in finding_ids(report.nominal.findings)


@pytest.mark.parametrize("defect", ["clean", "rewire", "short", "omit", "load"])
def test_topology_finding_agrees_with_the_shared_predicate(defect):
    raw = state_raw()
    nets = raw["connectivity"]["nets"]
    if defect == "rewire":
        nets["N1"].append(nets["N2"].pop(1))
    elif defect == "short":
        nets["N1"].append(nets["N2"].pop(0))
    elif defect == "omit":
        nets["N2"].pop(1)
    elif defect == "load":
        raw["components"]["RX"] = {"part_id": "RX", "kind": "resistor", "value": 100}
        nets["N2"].append({"part_id": "RX", "pin": "1"})
        nets["N0"].append({"part_id": "RX", "pin": "2"})
    state = CircuitStateV2.model_validate(raw)
    report = run(state)
    found = "PSU_ENVELOPE_TOPOLOGY_UNKNOWN" in finding_ids(report.findings)
    assert found is (not divider_topology_supported(state))
    if found:
        assert report.r1.maximum_power_watts is None
    else:
        assert report.r1.maximum_power_watts is not None


def test_mutated_state_is_revalidated_before_evaluation():
    state = make_state()
    request = DividerEnvelopeRequestV1.model_validate(request_raw(state))
    state.connectivity.nets["N0"].append(state.connectivity.nets["N1"][0])
    with pytest.raises(ValueError):
        evaluate_divider_envelope(state, request)
    copied = make_state().model_copy(update={"constraints": {"vin_v": "12V"}})
    with pytest.raises(ValueError):
        evaluate_divider_envelope(copied, request)


def test_inconsistent_legacy_tolerance_never_produces_approval():
    state = make_state(r1_tolerance=1)
    report = run(state)
    assert not report.coverage_complete
    assert report.status != Status.AUTO_PASS
    assert "PSU_ENVELOPE_TOLERANCE_INCONSISTENT" in finding_ids(report.findings)
    state = make_state(r2_tolerance=1)
    report = run(state)
    assert "PSU_ENVELOPE_TOLERANCE_INCONSISTENT" in finding_ids(report.findings)


def test_consistent_legacy_tolerance_is_not_reinterpreted_as_bounds():
    state = make_state(r1=1000, r1_tolerance=1, r1_limit=0.04)
    report = run(state, request_raw(state, r1=1000, r1_bounds=(990, 1010)))
    assert report.coverage_complete
    assert report.status == Status.AUTO_PASS
    assert report.r1.maximum_power_watts == "9/250"
    # Tolerance alone never supplies bounds.
    raw = request_raw(state, r1=1000, r1_bounds=None)
    report = run(state, raw)
    assert "PSU_ENVELOPE_BOUNDS_UNKNOWN" in finding_ids(report.findings)


def test_independent_cout_hard_failure_survives_missing_range_coverage():
    state = make_state(cout_rating=10)
    raw = request_raw(state, r1_bounds=None)
    report = run(state, raw)
    assert report.status == Status.HARD_FAIL
    assert not report.coverage_complete
    assert report.nominal.status == Status.HARD_FAIL
    assert "PSU_RATING_CAP_VOLTAGE" in finding_ids(report.nominal.findings)
    assert "PSU_ENVELOPE_BOUNDS_UNKNOWN" in finding_ids(report.findings)


def test_known_r1_hard_violation_survives_missing_r2_rating():
    state = make_state(r1_limit=0.001)
    raw = request_raw(state)
    raw["ratings"]["r2"] = None
    report = run(state, raw)
    assert report.status == Status.HARD_FAIL
    assert "PSU_RATING_RESISTOR_WATTAGE" in finding_ids(report.nominal.findings)
    assert "PSU_ENVELOPE_RATING_UNKNOWN" in finding_ids(report.findings)


def test_nominal_report_is_returned_unchanged_and_separately_labeled():
    state = make_state()
    report = run(state)
    direct = lint(state)
    assert report.nominal.status == direct.status
    assert report.nominal.findings == direct.findings
    assert report.nominal.audit.state_version == direct.audit.state_version
    assert report.nominal.audit.caller_version == "same"
    assert report.nominal.audit.pack_version == "0.0.3"
    reloaded = type(report).model_validate_json(report.model_dump_json())
    assert reloaded.nominal.status == report.nominal.status
    assert reloaded.findings == report.findings


def test_decimal_context_and_rendering_precision_do_not_change_the_decision():
    state = make_state()
    request = DividerEnvelopeRequestV1.model_validate(request_raw(state))
    baseline = evaluate_divider_envelope(state, request)
    with decimal.localcontext() as context:
        context.prec = 3
        context.rounding = decimal.ROUND_UP
        context.Emin, context.Emax = -2, 2
        for signal in (decimal.Inexact, decimal.Rounded, decimal.Underflow):
            context.traps[signal] = True
        before = repr(context)
        repeated = evaluate_divider_envelope(state, request)
        assert repr(context) == before
    assert repeated.r1 == baseline.r1
    assert repeated.r2 == baseline.r2
    assert repeated.status == baseline.status
    assert repeated.findings == baseline.findings


EXTREME_CHILD = r"""
import sys
sys.set_int_max_str_digits(640)
import decimal, json
from pathlib import Path
from circuit_ci.core.schemas import CircuitStateV2
from circuit_ci.packs.psu.envelope import (
    DividerEnvelopeRequestV1,
    DividerEnvelopeReportV1,
    evaluate_divider_envelope,
)
assert sys.get_int_max_str_digits() == 640
payload = json.loads(Path(sys.argv[1]).read_text())
state = CircuitStateV2.model_validate(payload["state"])
request = DividerEnvelopeRequestV1.model_validate(payload["request"])
with decimal.localcontext() as context:
    context.prec = 3
    context.rounding = decimal.ROUND_UP
    context.Emin, context.Emax = -2, 2
    for signal in (decimal.Inexact, decimal.Rounded, decimal.Underflow):
        context.traps[signal] = True
    report = evaluate_divider_envelope(state, request)
expected = payload["expected"]
assert report.status.value == expected["status"]
assert report.r1.maximum_power_watts == expected["r1_max"]
assert report.r1.applicable_limit_watts == expected["r1_limit"]
assert report.r1.signed_margin_watts == expected["r1_margin"]
assert report.r2.maximum_power_watts == expected["r2_max"]
assert report.r2.signed_margin_watts == expected["r2_margin"]
encoded = report.model_dump_json()
reloaded = DividerEnvelopeReportV1.model_validate_json(encoded)
assert reloaded.r1 == report.r1 and reloaded.r2 == report.r2
assert reloaded.findings == report.findings
assert sys.get_int_max_str_digits() == 640
print("EXTREME_OK")
"""


def _fraction_text(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


@pytest.mark.parametrize(
    "vin,resistance,extreme",
    [(1e308, 5e-324, "numerator"), (5e-324, 1e308, "denominator")],
)
def test_extreme_exact_rationals_survive_integer_string_limit(vin, resistance, extreme, tmp_path):
    state = make_state(
        r1=resistance,
        r2=resistance,
        vin=vin,
        r1_limit=1e300,
        r2_limit=1e300,
        cout_dc=vin,
        cout_rating=1.7e308,
    )
    raw_request = request_raw(
        state,
        vin=vin,
        r1=resistance,
        r2=resistance,
        r1_bounds=(resistance, resistance),
    )
    # Independent nodal oracle; no production helper participates.
    v, r = Fraction(str(vin)), Fraction(str(resistance))
    tap = v * r / (r + r)
    p1 = (v - tap) ** 2 / r
    p2 = tap**2 / r
    limit = Fraction(str(1e300))
    if extreme == "numerator":
        assert len(str(p1.numerator)) > 640
    else:
        assert len(str(p1.denominator)) > 640
    expected = {
        "status": "HARD_FAIL" if p1 > limit or p2 > limit else "AUTO_PASS",
        "r1_max": _fraction_text(p1),
        "r1_limit": _fraction_text(limit),
        "r1_margin": _fraction_text(limit - p1),
        "r2_max": _fraction_text(p2),
        "r2_margin": _fraction_text(limit - p2),
    }
    payload = {
        "state": state_raw(
            r1=resistance,
            r2=resistance,
            vin=vin,
            r1_limit=1e300,
            r2_limit=1e300,
            cout_dc=vin,
            cout_rating=1.7e308,
        ),
        "request": raw_request,
        "expected": expected,
    }
    data = tmp_path / "extreme.json"
    data.write_text(json.dumps(payload))
    parent_limit = sys.get_int_max_str_digits()
    run = subprocess.run(
        [sys.executable, "-B", "-c", EXTREME_CHILD, str(data)],
        capture_output=True,
    )
    assert run.returncode == 0, run.stderr.decode(errors="replace")
    assert b"EXTREME_OK" in run.stdout
    assert sys.get_int_max_str_digits() == parent_limit


@settings(max_examples=25, deadline=None)
@given(
    vin=st.integers(1, 60),
    r2=st.integers(1, 2000),
    low=st.integers(1, 2000),
    width=st.integers(0, 2000),
)
def test_hypothesis_bounded_maxima_match_independent_nodal_calculation(vin, r2, low, width):
    high = low + width
    state = make_state(
        r1=low,
        r2=r2,
        vin=vin,
        r1_limit=1e9,
        r2_limit=1e9,
        cout_dc=vin,
        cout_rating=1e9,
    )
    report = run(state, request_raw(state, vin=vin, r2=r2, r1=low, r1_bounds=(low, high)))

    def tap(r1: Fraction) -> Fraction:
        return Fraction(vin) * Fraction(r2) / (r1 + Fraction(r2))

    def p1(r1: Fraction) -> Fraction:
        return (Fraction(vin) - tap(r1)) ** 2 / r1

    def p2(r1: Fraction) -> Fraction:
        return tap(r1) ** 2 / Fraction(r2)

    candidates = [Fraction(low), Fraction(high)]
    if low < r2 < high:
        candidates.append(Fraction(r2))
    expected = max(p1(candidate) for candidate in candidates)
    assert Fraction(report.r1.maximum_power_watts) == expected
    assert Fraction(report.r2.maximum_power_watts) == p2(Fraction(low))
    for candidate in candidates:
        source = Fraction(vin) ** 2 / (candidate + Fraction(r2))
        assert p1(candidate) + p2(candidate) == source
        assert p1(candidate) <= expected
    for sample in (Fraction(low + high, 2), Fraction(low + 1), Fraction(high - 1)):
        if Fraction(low) <= sample <= Fraction(high):
            assert p1(sample) <= expected
