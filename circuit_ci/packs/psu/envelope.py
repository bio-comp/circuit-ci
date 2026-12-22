"""Strict bounded operating-envelope request for the ideal series divider.

Scope: one independently bounded R1, a fixed R2 and fixed Vin in the
established ideal unloaded series topology. This is a library contract only;
the installed CLI remains nominal and does not consume an envelope request.

Numerical contract: request quantities use the state numeric domain (finite
binary64 normalized from supported numbers or decimal strings; signed zero
becomes positive zero). They are interpreted as exact rationals from their
shortest decimal representation, exactly like the nominal PSU rule. Bounds are
closed inclusive intervals; an absent bounds value is unknown, while equal
lower and upper values are an explicit zero-width interval. Every comparison
and every reported maximum, limit and signed margin is exact rational
arithmetic; no epsilon or floating-point tolerance is applied. Report powers
and margins are canonical reduced fraction text in watts (``n`` or ``n/d``),
and limiting conditions are canonical fraction text in ohms.
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from fractions import Fraction
from math import isfinite
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from ...core.engine import missing, route_findings
from ...core.identity import state_identity
from ...core.schemas import (
    CircuitStateV2,
    ComponentFact,
    Finding,
    LinterResult,
    NonblankText,
    Quantity,
    Severity,
    Status,
    StrictStateModel,
)
from .pack import divider_topology_supported, lint

_REQUEST_DOMAIN = b"circuit-ci:divider-envelope-request:v1\n"
_REQUEST_IDENTITY_PREFIX = "sha256:envelope-request:v1:"
_PARAMETER_APPLICABILITY = "ideal_unloaded_series_r1_r2_across_vin"
_RATING_APPLICABILITY = "steady_dc_resistor_dissipation"

ParameterApplicability = Literal[
    "ideal_unloaded_series_r1_r2_across_vin",
    "unspecified",
]
RatingApplicability = Literal["steady_dc_resistor_dissipation", "unspecified"]
DependencyRole = Literal["independent", "fixed", "shared", "correlated", "unknown"]
ParameterUnit = Literal["V", "ohm"]
EnvelopeScope = Literal["ideal_unloaded_dc_series_r1_r2_resistor_dissipation"]

PositiveQuantity = Annotated[Quantity, Field(gt=0)]


class EnvelopeRequestError(ValueError):
    """A well-formed request is stale or inconsistent with its bound state."""


class EnvelopeBoundsV1(StrictStateModel):
    """Closed inclusive interval in the parameter's declared unit."""

    lower: PositiveQuantity
    upper: PositiveQuantity

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.lower > self.upper:
            raise ValueError("bounds require lower <= upper")
        return self


class EnvelopeParameterV1(StrictStateModel):
    """One parameter's identity, unit, provenance, role and optional bounds."""

    unit: ParameterUnit
    nominal: PositiveQuantity
    bounds: EnvelopeBoundsV1 | None = None
    source: NonblankText
    applicability: ParameterApplicability
    dependency_role: DependencyRole

    @model_validator(mode="after")
    def contains_nominal(self) -> Self:
        if self.bounds is not None and not (self.bounds.lower <= self.nominal <= self.bounds.upper):
            raise ValueError("nominal must lie within declared bounds")
        return self


class DividerParametersV1(StrictStateModel):
    """Exactly the three series-divider quantities, each with an explicit unit."""

    vin_v: EnvelopeParameterV1
    r1_ohms: EnvelopeParameterV1
    r2_ohms: EnvelopeParameterV1

    @model_validator(mode="after")
    def units_match_identities(self) -> Self:
        for parameter_id, parameter, unit in (
            ("vin_v", self.vin_v, "V"),
            ("r1_ohms", self.r1_ohms, "ohm"),
            ("r2_ohms", self.r2_ohms, "ohm"),
        ):
            if parameter.unit != unit:
                raise ValueError(f"{parameter_id} requires unit {unit!r}")
        return self


class RatingEvidenceV1(StrictStateModel):
    """Separate applicability evidence linked to one state rating field."""

    state_field: Literal["components.R1.max_power_watts", "components.R2.max_power_watts"]
    unit: Literal["W"]
    source: NonblankText
    applicability: RatingApplicability


class ResistorRatingEvidenceV1(StrictStateModel):
    r1: RatingEvidenceV1 | None = None
    r2: RatingEvidenceV1 | None = None

    @model_validator(mode="after")
    def links_match_parts(self) -> Self:
        for part_id, entry in (("R1", self.r1), ("R2", self.r2)):
            if entry is not None and entry.state_field != (f"components.{part_id}.max_power_watts"):
                raise ValueError("rating evidence must link to its own state field")
        return self


class DividerEnvelopeRequestV1(StrictStateModel):
    """Complete envelope claim bound to one exact v2 circuit-state identity."""

    request_version: Literal["v1"]
    scope: EnvelopeScope
    base_state_version: str = Field(pattern=r"^sha256:v2:[0-9a-f]{64}$")
    source: NonblankText
    parameters: DividerParametersV1
    ratings: ResistorRatingEvidenceV1


_RATIONAL_TEXT = re.compile(r"-?(?:0|[1-9][0-9]*)(?:/[1-9][0-9]*)?")


def _render_rational(value: Fraction) -> str:
    """Render exact digits without the interpreter's int-string digit limit.

    Decimal's integer conversion and fixed-point formatting are independent of
    both that limit and the caller's decimal context.
    """
    numerator = format(Decimal(value.numerator), "f")
    if value.denominator == 1:
        return numerator
    return f"{numerator}/{format(Decimal(value.denominator), 'f')}"


def _parse_rational(value: str) -> Fraction:
    """Parse canonical fraction text without int(str) digit limits."""
    numerator_text, separator, denominator_text = value.partition("/")
    numerator = Fraction(Decimal(numerator_text))
    if not separator:
        return numerator
    return numerator / Fraction(Decimal(denominator_text))


def _canonical_rational(value: str) -> str:
    if type(value) is not str or _RATIONAL_TEXT.fullmatch(value) is None:
        raise ValueError("expected canonical rational text")
    if value != _render_rational(_parse_rational(value)):
        raise ValueError("rational text is not in canonical reduced form")
    return value


ExactRational = Annotated[str, AfterValidator(_canonical_rational)]


class LimitingConditionV1(StrictStateModel):
    """Exact maximizer of a bounded power; field-name suffixes carry the unit."""

    r1_ohms: ExactRational
    r2_ohms: ExactRational
    vin_v: ExactRational


class ResistorEnvelopeV1(StrictStateModel):
    """One resistor's bounded result, qualification and governing evidence.

    ``rating_qualified`` records whether an applicable limit was established
    for this part, independently of the electrical model. ``evaluation_complete``
    additionally requires a qualified maximum and signed margin together.
    ``facts_used`` is populated whenever the bounded maximum is qualified; it
    lists the calculation facts plus rating evidence only for a qualified
    rating comparison, so a missing rating never erases the calculation
    provenance but is never attributed as governing either.
    ``unsupported_evidence`` lists the fact paths that withheld qualification.
    ``signed_margin_watts`` is the applicable limit minus the maximum power, so
    a negative value is an overload. Unavailable facts stay explicitly null.
    """

    part_id: Literal["R1", "R2"]
    evaluation_complete: bool
    rating_qualified: bool
    applicable_limit_watts: ExactRational | None = None
    maximum_power_watts: ExactRational | None = None
    limiting: LimitingConditionV1 | None = None
    signed_margin_watts: ExactRational | None = None
    facts_used: list[str] = Field(default_factory=list)
    unsupported_evidence: list[str] = Field(default_factory=list)


class GoverningSourcesV1(StrictStateModel):
    """Caller-declared sources for the evaluated facts, not authenticated retrieval."""

    request: NonblankText
    vin_v: NonblankText
    r1_ohms: NonblankText
    r2_ohms: NonblankText
    r1_rating: NonblankText | None = None
    r2_rating: NonblankText | None = None
    divider_topology: NonblankText | None = None
    connectivity: NonblankText


class DeclaredParameterV1(StrictStateModel):
    """Echo of one declared quantity; declaration is not qualification.

    ``lower`` and ``upper`` carry the exact endpoints of the declared closed
    interval in ``unit``. Both stay null when no bounds were declared, while an
    explicitly declared zero-width point has ``lower == upper``.
    """

    unit: ParameterUnit
    nominal: ExactRational
    lower: ExactRational | None = None
    upper: ExactRational | None = None
    applicability: ParameterApplicability
    dependency_role: DependencyRole
    source: NonblankText


class DeclaredParametersV1(StrictStateModel):
    """Exactly the three declared divider quantities, each with its unit."""

    vin_v: DeclaredParameterV1
    r1_ohms: DeclaredParameterV1
    r2_ohms: DeclaredParameterV1


class DeclaredEnvelopeV1(StrictStateModel):
    """The validated request content echoed for visibility, never as evidence.

    This records what the caller declared, including unsupported applicability
    or roles and absent rating evidence. Qualification is reported separately
    by ``interval_qualified`` and each resistor's ``rating_qualified``.
    """

    parameters: DeclaredParametersV1
    ratings: ResistorRatingEvidenceV1


ToleranceField = Literal["components.R1.tolerance_pct", "components.R2.tolerance_pct"]


class ToleranceConsultationV1(StrictStateModel):
    """One consulted legacy tolerance field and what it established.

    ``tolerance_pct`` is never converted into bounds. ``absent`` means the state
    carried no value. For R1, ``not_compared`` is a present value without
    explicit bounds to compare. R2 is compared with the required fixed-value
    model even when its bounds are absent or invalid, so a present R2 value is
    always ``consistent`` (zero) or ``inconsistent`` (nonzero).
    ``consistent``/``inconsistent`` record the exact comparison outcome; a
    consistent tolerance check does not qualify the interval itself.
    """

    state_field: ToleranceField
    value_pct: ExactRational | None = None
    disposition: Literal["absent", "not_compared", "consistent", "inconsistent"]


class DividerEnvelopeReportV1(BaseModel):
    """Envelope evaluation plus the unchanged, separately labeled nominal report.

    ``status`` aggregates the nominal findings and the bounded envelope findings
    under the established precedence. ``nominal`` is the ordinary pack report
    unmodified. ``findings`` contains only the bounded-envelope findings.
    ``declared`` echoes the validated request (units, exact interval endpoints,
    applicability, dependency roles and sources); a declaration is not a
    qualification. ``interval_qualified`` says whether that declared R1
    interval was accepted as the evaluated electrical model, and
    ``tolerance_consultations`` records every legacy tolerance field consulted
    with its exact disposition. Ratings are qualified per resistor.

    This is a typed output aggregate, not an untrusted ingress boundary; its
    nested envelope values keep their own strict validation.
    """

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        revalidate_instances="always",
    )

    report_version: Literal["v1"] = "v1"
    scope: EnvelopeScope
    status: Status
    coverage_complete: bool
    state_version: str = Field(pattern=r"^sha256:v2:[0-9a-f]{64}$")
    request_identity: str = Field(pattern=r"^sha256:envelope-request:v1:[0-9a-f]{64}$")
    interval_qualified: bool
    declared: DeclaredEnvelopeV1
    tolerance_consultations: list[ToleranceConsultationV1]
    sources: GoverningSourcesV1
    nominal: LinterResult
    r1: ResistorEnvelopeV1
    r2: ResistorEnvelopeV1
    findings: list[Finding]


def canonical_envelope_request_bytes(request: DividerEnvelopeRequestV1) -> bytes:
    """Encode the complete validated request projection deterministically.

    Every request field is decision-relevant, so the projection includes all of
    them. Mapping keys sort, sequences keep declared order, optional omitted and
    explicit null values materialize identically, and normalized binary64
    numbers use their shortest round-trip JSON spelling.
    """
    snapshot = DividerEnvelopeRequestV1.model_validate(request)
    projection = snapshot.model_dump(mode="python")
    return _REQUEST_DOMAIN + json.dumps(
        projection,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def envelope_request_identity(request: DividerEnvelopeRequestV1) -> str:
    """Return a domain-separated SHA-256 identity of validated request content."""
    encoded = canonical_envelope_request_bytes(request)
    return _REQUEST_IDENTITY_PREFIX + hashlib.sha256(encoded).hexdigest()


def _exact(value: float) -> Fraction:
    return Fraction(str(value))


def _positive(value: float | str | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if isfinite(number) and number > 0 else None


def _maybe(value: Fraction | None) -> str | None:
    return None if value is None else _render_rational(value)


def _declared_parameter(parameter: EnvelopeParameterV1) -> DeclaredParameterV1:
    bounds = parameter.bounds
    return DeclaredParameterV1(
        unit=parameter.unit,
        nominal=_render_rational(_exact(parameter.nominal)),
        lower=None if bounds is None else _render_rational(_exact(bounds.lower)),
        upper=None if bounds is None else _render_rational(_exact(bounds.upper)),
        applicability=parameter.applicability,
        dependency_role=parameter.dependency_role,
        source=parameter.source,
    )


def _power_r1(vin: Fraction, r2: Fraction, r1: Fraction) -> Fraction:
    return vin * vin * r1 / (r1 + r2) ** 2


def _power_r2(vin: Fraction, r2: Fraction, r1: Fraction) -> Fraction:
    return vin * vin * r2 / (r1 + r2) ** 2


def _resistor_value(part: ComponentFact | None, part_id: str) -> float | None:
    if part is None or part.part_id != part_id or part.kind != "resistor":
        return None
    return _positive(part.value)


def _limit(part: ComponentFact | None, part_id: str) -> Fraction | None:
    if part is None or part.part_id != part_id or part.kind != "resistor":
        return None
    rating = _positive(part.max_power_watts)
    return None if rating is None else _exact(rating)


def evaluate_divider_envelope(
    state: CircuitStateV2,
    request: DividerEnvelopeRequestV1,
) -> DividerEnvelopeReportV1:
    """Evaluate one bounded R1 interval with fixed R2 and Vin.

    Raises ``EnvelopeRequestError`` for a stale base identity or a request whose
    fixed/nominal parameters contradict the state. Malformed or mutated typed
    objects are revalidated at this boundary and raise a validation error. A
    well-formed request with unsupported dependencies, missing bounds, ratings
    or applicability, or loaded/uncertain topology returns a non-pass report
    with incomplete coverage instead.
    """
    validated_state = CircuitStateV2.model_validate(state)
    validated_request = DividerEnvelopeRequestV1.model_validate(request)
    identity = state_identity(validated_state)
    if validated_request.base_state_version != identity:
        raise EnvelopeRequestError("request does not match the full base state identity")

    parameters = validated_request.parameters
    components = validated_state.components
    r1_part = components.get("R1")
    r2_part = components.get("R2")
    state_vin = _positive(validated_state.constraints.vin_v)
    state_r1 = _resistor_value(r1_part, "R1")
    state_r2 = _resistor_value(r2_part, "R2")

    if state_vin is not None and _exact(state_vin) != _exact(parameters.vin_v.nominal):
        raise EnvelopeRequestError("vin_v nominal does not match the state")
    if state_r2 is not None and _exact(state_r2) != _exact(parameters.r2_ohms.nominal):
        raise EnvelopeRequestError("r2_ohms nominal does not match the state")
    if state_r1 is not None and _exact(state_r1) != _exact(parameters.r1_ohms.nominal):
        raise EnvelopeRequestError("r1_ohms nominal does not match the state")

    findings: list[Finding] = []
    complete = True
    blockers: dict[str, list[str]] = {"R1": [], "R2": []}

    def withhold(
        rule_id: str,
        message: str,
        *facts: str,
        resistors: tuple[str, ...] = ("R1", "R2"),
    ) -> None:
        nonlocal complete
        complete = False
        findings.extend(missing(rule_id, message, *facts).findings)
        for part_id in resistors:
            blockers[part_id].extend(facts)

    def calculation_facts() -> list[str]:
        """Paths that support the bounded electrical maximum itself."""
        return [
            "request.scope",
            "request.parameters.vin_v.bounds",
            "request.parameters.r1_ohms.bounds",
            "request.parameters.r2_ohms.bounds",
            "constraints.vin_v",
            "components.R1.value",
            "components.R2.value",
            "rule_evidence.divider.topology",
            "rule_evidence.divider.source",
            "connectivity.nets",
            "connectivity.vin_net",
            "connectivity.return_net",
            "connectivity.source",
        ]

    def rating_facts(part_id: str) -> list[str]:
        """Paths of one rating comparison; governing only when qualified."""
        return [f"request.ratings.{part_id.lower()}", f"components.{part_id}.max_power_watts"]

    def governing_facts(part_id: str) -> list[str]:
        return [*calculation_facts(), *rating_facts(part_id)]

    def used_facts(part_id: str, maximum: Fraction | None, rating_qualified: bool) -> list[str]:
        """Paths supporting the qualified maximum and any qualified rating.

        A consulted path is not evidence for a result: rating declarations and
        state ratings appear here only when the comparison was qualified.
        Unqualified declarations remain visible in ``declared`` and
        ``unsupported_evidence`` instead.
        """
        if maximum is None:
            return []
        return [
            *calculation_facts(),
            *(rating_facts(part_id) if rating_qualified else []),
        ]

    topology_facts = (
        "rule_evidence.divider",
        "connectivity.nets",
        "connectivity.vin_net",
        "connectivity.return_net",
        "connectivity.source",
    )
    topology_ok = True
    if validated_state.rule_evidence.divider is None or not divider_topology_supported(
        validated_state
    ):
        withhold(
            "PSU_ENVELOPE_TOPOLOGY_UNKNOWN",
            "Require explicit ideal unloaded R1/R2 series topology across vin_v",
            *topology_facts,
        )
        topology_ok = False

    input_ok = True
    if state_vin is None:
        withhold(
            "PSU_ENVELOPE_INPUT_UNKNOWN",
            "Require finite positive vin_v",
            "constraints.vin_v",
        )
        input_ok = False
    if state_r1 is None or state_r2 is None:
        withhold(
            "PSU_ENVELOPE_INPUT_UNKNOWN",
            "Require finite positive R1 and R2 resistance in ohms",
            "components.R1.value",
            "components.R2.value",
        )
        input_ok = False

    applicability_ok = True
    for parameter_id, parameter in (
        ("vin_v", parameters.vin_v),
        ("r1_ohms", parameters.r1_ohms),
        ("r2_ohms", parameters.r2_ohms),
    ):
        if parameter.applicability != _PARAMETER_APPLICABILITY:
            withhold(
                "PSU_ENVELOPE_APPLICABILITY_UNKNOWN",
                f"{parameter_id}: require an explicit applicable unloaded-divider scope",
                f"request.parameters.{parameter_id}.applicability",
            )
            applicability_ok = False

    roles_ok = True
    for parameter_id, parameter, required in (
        ("r1_ohms", parameters.r1_ohms, "independent"),
        ("r2_ohms", parameters.r2_ohms, "fixed"),
        ("vin_v", parameters.vin_v, "fixed"),
    ):
        if parameter.dependency_role != required:
            withhold(
                "PSU_ENVELOPE_DEPENDENCY_UNSUPPORTED",
                f"{parameter_id}: only {required!r} is supported; dependence is never assumed",
                f"request.parameters.{parameter_id}.dependency_role",
            )
            roles_ok = False

    r1_bounds = parameters.r1_ohms.bounds
    r2_bounds = parameters.r2_ohms.bounds
    vin_bounds = parameters.vin_v.bounds
    bounds_ok = True
    if r1_bounds is None:
        withhold(
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
            "r1_ohms: require explicit closed bounds; tolerance is not a bound",
            "request.parameters.r1_ohms.bounds",
        )
        bounds_ok = False
    if r2_bounds is None:
        withhold(
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
            "r2_ohms: require explicit closed bounds for a fixed value",
            "request.parameters.r2_ohms.bounds",
        )
        bounds_ok = False
    elif _exact(r2_bounds.lower) != _exact(r2_bounds.upper):
        withhold(
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
            "r2_ohms: only a fixed R2 (zero-width bounds) is supported",
            "request.parameters.r2_ohms.bounds",
        )
        bounds_ok = False
    if vin_bounds is None:
        withhold(
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
            "vin_v: require explicit closed bounds for a fixed supply",
            "request.parameters.vin_v.bounds",
        )
        bounds_ok = False
    elif _exact(vin_bounds.lower) != _exact(vin_bounds.upper):
        withhold(
            "PSU_ENVELOPE_BOUNDS_UNKNOWN",
            "vin_v: only a fixed supply (zero-width bounds) is supported",
            "request.parameters.vin_v.bounds",
        )
        bounds_ok = False

    r1_limit = _limit(r1_part, "R1")
    r2_limit = _limit(r2_part, "R2")

    def rating_applicable(
        part_id: str, entry: RatingEvidenceV1 | None, limit: Fraction | None
    ) -> bool:
        applicable = True
        if limit is None:
            withhold(
                "PSU_ENVELOPE_RATING_UNKNOWN",
                f"{part_id}: require finite positive applicable power rating",
                f"components.{part_id}.max_power_watts",
                resistors=(part_id,),
            )
            applicable = False
        if entry is None:
            withhold(
                "PSU_ENVELOPE_RATING_UNKNOWN",
                f"{part_id}: require separate applicable rating evidence",
                f"request.ratings.{part_id.lower()}",
                resistors=(part_id,),
            )
            applicable = False
        elif entry.applicability != _RATING_APPLICABILITY:
            withhold(
                "PSU_ENVELOPE_RATING_UNKNOWN",
                f"{part_id}: rating applicability is unspecified",
                f"request.ratings.{part_id.lower()}.applicability",
                resistors=(part_id,),
            )
            applicable = False
        return applicable

    r1_rating_ok = rating_applicable("R1", validated_request.ratings.r1, r1_limit)
    r2_rating_ok = rating_applicable("R2", validated_request.ratings.r2, r2_limit)

    tolerance_ok = True
    tolerance_consultations: list[ToleranceConsultationV1] = []
    for part_id, part, bounds in (
        ("R1", r1_part, r1_bounds),
        ("R2", r2_part, r2_bounds),
    ):
        field: ToleranceField = (
            "components.R1.tolerance_pct" if part_id == "R1" else "components.R2.tolerance_pct"
        )
        tolerance = (
            None if part is None or part.tolerance_pct is None else _exact(part.tolerance_pct)
        )
        if part is None or part.kind != "resistor" or tolerance is None:
            tolerance_consultations.append(
                ToleranceConsultationV1(
                    state_field=field,
                    value_pct=None if tolerance is None else _render_rational(tolerance),
                    disposition="absent" if tolerance is None else "not_compared",
                )
            )
            continue
        disposition: Literal["not_compared", "consistent", "inconsistent"] = "not_compared"
        if part_id == "R1" and bounds is not None:
            nominal = _exact(parameters.r1_ohms.nominal)
            expected = (
                nominal * (1 - tolerance / 100),
                nominal * (1 + tolerance / 100),
            )
            actual = (_exact(bounds.lower), _exact(bounds.upper))
            if actual == expected:
                disposition = "consistent"
            else:
                disposition = "inconsistent"
                withhold(
                    "PSU_ENVELOPE_TOLERANCE_INCONSISTENT",
                    "R1: legacy tolerance_pct disagrees with the explicit bounds; "
                    "it is never reinterpreted",
                    "components.R1.tolerance_pct",
                    "request.parameters.r1_ohms.bounds",
                )
                tolerance_ok = False
        elif part_id == "R2":
            if tolerance == 0:
                disposition = "consistent"
            else:
                disposition = "inconsistent"
                withhold(
                    "PSU_ENVELOPE_TOLERANCE_INCONSISTENT",
                    "R2: a fixed value cannot carry a nonzero legacy tolerance",
                    "components.R2.tolerance_pct",
                    "request.parameters.r2_ohms.bounds",
                )
                tolerance_ok = False
        tolerance_consultations.append(
            ToleranceConsultationV1(
                state_field=field,
                value_pct=_render_rational(tolerance),
                disposition=disposition,
            )
        )

    r1_maximum: Fraction | None = None
    r2_maximum: Fraction | None = None
    r1_limiting: LimitingConditionV1 | None = None
    r2_limiting: LimitingConditionV1 | None = None
    if (
        topology_ok
        and input_ok
        and roles_ok
        and bounds_ok
        and applicability_ok
        and tolerance_ok
        and state_vin is not None
        and state_r2 is not None
        and r1_bounds is not None
    ):
        vin = _exact(state_vin)
        r2 = _exact(state_r2)
        low, high = _exact(r1_bounds.lower), _exact(r1_bounds.upper)
        # P1(R1) rises to R1 = R2 and falls after it: both endpoints plus the
        # interior stationary point are the complete candidate set. The first
        # candidate wins an exact tie, so the lower endpoint is preferred.
        candidates = [low, high]
        if low < r2 < high:
            candidates.append(r2)
        best_r1 = candidates[0]
        best_power = _power_r1(vin, r2, best_r1)
        for candidate in candidates[1:]:
            power = _power_r1(vin, r2, candidate)
            if power > best_power:
                best_r1, best_power = candidate, power
        r1_maximum = best_power
        r1_limiting = LimitingConditionV1(
            r1_ohms=_render_rational(best_r1),
            r2_ohms=_render_rational(r2),
            vin_v=_render_rational(vin),
        )
        # P2 decreases strictly with R1 for positive values: the lower bound
        # is its maximum.
        r2_maximum = _power_r2(vin, r2, low)
        r2_limiting = LimitingConditionV1(
            r1_ohms=_render_rational(low),
            r2_ohms=_render_rational(r2),
            vin_v=_render_rational(vin),
        )

    r1_applicable = r1_limit if r1_rating_ok else None
    r2_applicable = r2_limit if r2_rating_ok else None
    r1_margin = None if r1_applicable is None or r1_maximum is None else r1_applicable - r1_maximum
    r2_margin = None if r2_applicable is None or r2_maximum is None else r2_applicable - r2_maximum

    if (
        r1_maximum is not None
        and r1_applicable is not None
        and r1_limiting is not None
        and r1_bounds is not None
        and r1_maximum > r1_applicable
    ):
        findings.append(
            Finding(
                rule_id="PSU_ENVELOPE_RESISTOR_WATTAGE",
                severity=Severity.HARD,
                message=(
                    f"R1: maximum bounded ideal DC power {_render_rational(r1_maximum)} W "
                    f"> applicable limit {_render_rational(r1_applicable)} W over R1 in "
                    f"[{_render_rational(_exact(r1_bounds.lower))}, "
                    f"{_render_rational(_exact(r1_bounds.upper))}] ohm "
                    f"(at R1={r1_limiting.r1_ohms} ohm)"
                ),
                facts_used=governing_facts("R1"),
            )
        )
    if (
        r2_maximum is not None
        and r2_applicable is not None
        and r2_limiting is not None
        and r2_maximum > r2_applicable
    ):
        findings.append(
            Finding(
                rule_id="PSU_ENVELOPE_RESISTOR_WATTAGE",
                severity=Severity.HARD,
                message=(
                    f"R2: maximum bounded ideal DC power {_render_rational(r2_maximum)} W "
                    f"> applicable limit {_render_rational(r2_applicable)} W "
                    f"at the R1 lower bound {r2_limiting.r1_ohms} ohm"
                ),
                facts_used=governing_facts("R2"),
            )
        )

    r1_evaluation_complete = (
        r1_maximum is not None and r1_applicable is not None and r1_margin is not None
    )
    r2_evaluation_complete = (
        r2_maximum is not None and r2_applicable is not None and r2_margin is not None
    )
    interval_qualified = r1_maximum is not None and r2_maximum is not None
    divider = validated_state.rule_evidence.divider
    sources = GoverningSourcesV1(
        request=validated_request.source,
        vin_v=parameters.vin_v.source,
        r1_ohms=parameters.r1_ohms.source,
        r2_ohms=parameters.r2_ohms.source,
        r1_rating=(
            None if validated_request.ratings.r1 is None else validated_request.ratings.r1.source
        ),
        r2_rating=(
            None if validated_request.ratings.r2 is None else validated_request.ratings.r2.source
        ),
        divider_topology=None if divider is None else divider.source,
        connectivity=validated_state.connectivity.source,
    )

    nominal_report = lint(validated_state)
    nominal_complete = not any(
        finding.severity == Severity.MISSING_DATA for finding in nominal_report.findings
    )
    coverage_complete = nominal_complete and complete
    status = route_findings(
        [*nominal_report.findings, *findings],
        coverage_complete=coverage_complete,
    )
    return DividerEnvelopeReportV1(
        scope=validated_request.scope,
        status=status,
        coverage_complete=coverage_complete,
        state_version=identity,
        request_identity=envelope_request_identity(validated_request),
        interval_qualified=interval_qualified,
        declared=DeclaredEnvelopeV1(
            parameters=DeclaredParametersV1(
                vin_v=_declared_parameter(parameters.vin_v),
                r1_ohms=_declared_parameter(parameters.r1_ohms),
                r2_ohms=_declared_parameter(parameters.r2_ohms),
            ),
            ratings=validated_request.ratings,
        ),
        tolerance_consultations=tolerance_consultations,
        sources=sources,
        nominal=nominal_report,
        r1=ResistorEnvelopeV1(
            part_id="R1",
            evaluation_complete=r1_evaluation_complete,
            rating_qualified=r1_applicable is not None,
            applicable_limit_watts=_maybe(r1_applicable),
            maximum_power_watts=_maybe(r1_maximum),
            limiting=r1_limiting,
            signed_margin_watts=_maybe(r1_margin),
            facts_used=used_facts("R1", r1_maximum, r1_applicable is not None),
            unsupported_evidence=([] if r1_evaluation_complete else sorted(set(blockers["R1"]))),
        ),
        r2=ResistorEnvelopeV1(
            part_id="R2",
            evaluation_complete=r2_evaluation_complete,
            rating_qualified=r2_applicable is not None,
            applicable_limit_watts=_maybe(r2_applicable),
            maximum_power_watts=_maybe(r2_maximum),
            limiting=r2_limiting,
            signed_margin_watts=_maybe(r2_margin),
            facts_used=used_facts("R2", r2_maximum, r2_applicable is not None),
            unsupported_evidence=([] if r2_evaluation_complete else sorted(set(blockers["R2"]))),
        ),
        findings=findings,
    )
