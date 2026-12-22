"""Deterministic offline sourcing-evidence qualification.

This module evaluates one exact component requirement against caller-supplied,
normalized candidate and supply evidence. It performs no discovery, network
access, supplier ranking, equivalence inference, price optimization, physical
fit analysis or purchasing. Every positive outcome is conditional offline
evidence: ``FIXTURE_QUALIFIED`` means the bounded criteria were exercised on the
supplied fixture, never that a real offer is orderable or that a design is safe.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, field_validator, model_validator

from .schemas import NonblankText, StrictStateModel, UtcTimestamp


class SourcingInputError(ValueError):
    """Structurally inconsistent or unbound sourcing/inventory input."""


def _exact_identifier(value: str) -> str:
    value.encode("utf-8")
    if not value or value != value.strip():
        raise ValueError("identifier must be nonempty without surrounding whitespace")
    return value


ExactIdentifier = Annotated[str, AfterValidator(_exact_identifier)]


def _region_code(value: str) -> str:
    if re.fullmatch(r"[A-Z]{2}", value) is None:
        raise ValueError("region must be an exact uppercase two-letter code")
    return value


def _currency_code(value: str) -> str:
    if re.fullmatch(r"[A-Z]{3}", value) is None:
        raise ValueError("currency must be an exact uppercase three-letter code")
    return value


RegionCode = Annotated[str, AfterValidator(_region_code)]
CurrencyCode = Annotated[str, AfterValidator(_currency_code)]
PositiveInt = Annotated[int, Field(gt=0)]
NonnegativeInt = Annotated[int, Field(ge=0)]


Orientation = Literal["STANDARD_TOP", "REVERSE_BOTTOM"]
Mounting = Literal["SMT", "THROUGH_HOLE"]
Packaging = Literal["CUT_TAPE", "REEL", "TRAY", "BULK"]
DocumentSourceKind = Literal["PINNED_MANUFACTURER", "SYNTHETIC_MANUFACTURER"]
ContentVerification = Literal["APPLICABLE", "WRONG", "UNVERIFIED"]
Ownership = Literal["OWNED", "ORDERED", "PLANNED", "UNVERIFIED"]
ObservationSourceKind = Literal["CATALOG_SNAPSHOT", "SYNTHETIC_DIRECT"]
SearchOutcome = Literal["RESULTS", "EMPTY", "UNAUTHORIZED", "RATE_LIMITED", "UNAVAILABLE"]
SearchCoverage = Literal["COMPLETE", "LIMITED", "UNKNOWN"]
Lifecycle = Literal["ACTIVE", "NOT_ACTIVE", "UNKNOWN"]
DeliveryBasis = Literal["DATED_ON_HAND", "GENERIC_LEAD_TIME", "INBOUND", "UNKNOWN"]
AxisStatus = Literal["PASS", "FAIL", "HOLD"]
CandidateDisposition = Literal["OFFLINE_FAIL", "HOLD", "FIXTURE_QUALIFIED"]


ReasonCode = Literal[
    "PART_IDENTITY_MISMATCH",
    "VARIANT_MISMATCH",
    "VARIANT_UNKNOWN",
    "IDENTITY_REQUIRED",
    "REVISION_EVIDENCE_REQUIRED",
    "DOCUMENT_MISSING",
    "DOCUMENT_WRONG",
    "DOCUMENT_UNVERIFIED",
    "APPLICABLE_SPEC_REQUIRED",
    "SPECIFICATION_MISSING",
    "SPECIFICATION_MISMATCH",
    "SPECIFICATION_INCOMPLETE",
    "SNAPSHOT_ONLY",
    "FILTER_MISMATCH",
    "FILTER_UNKNOWN",
    "COVERAGE_LIMITED",
    "COVERAGE_UNKNOWN",
    "WARNINGS_PRESENT",
    "WARNING_EVIDENCE_UNKNOWN",
    "DIAGNOSTICS_INCOMPLETE",
    "SEARCH_NOT_SUCCESSFUL",
    "FRESHNESS_UNKNOWN",
    "STALE_EVIDENCE",
    "INVALID_TIME_ORDER",
    "LIFECYCLE_REVIEW_REQUIRED",
    "LIFECYCLE_UNKNOWN",
    "ORDER_QUANTITY_TOO_SMALL",
    "MOQ_NOT_MET",
    "ORDER_INCREMENT_NOT_MET",
    "INSUFFICIENT_STOCK",
    "QUANTITY_EVIDENCE_UNKNOWN",
    "QUALIFIED_STOCK_REQUIRED",
    "REGION_MISMATCH",
    "REGION_UNKNOWN",
    "DELIVERY_UNVERIFIED",
    "DELIVERY_DATE_IN_PAST",
    "DELIVERY_TOO_LATE",
    "CURRENCY_MISMATCH",
    "CURRENCY_UNSUPPORTED",
    "COST_INCOMPLETE",
    "QUALIFIED_PRICE_REQUIRED",
]


class PartKeyV1(StrictStateModel):
    """Exact manufacturer identity; MPNs are never case-folded or aliased."""

    manufacturer: ExactIdentifier
    mpn: ExactIdentifier


class ConnectorSpecV1(StrictStateModel):
    """Declared nominal connector attributes, never a physical fit assertion.

    Every attribute is required to be present. An observed document record may
    declare an attribute explicitly unknown (``None``); a sourcing requirement
    must be complete, enforced by ``SourcingRequestV1``.
    """

    contact_count: PositiveInt | None
    pitch_um: PositiveInt | None
    profile_um: PositiveInt | None
    orientation: Orientation | None
    mounting: Mounting | None

    def require_complete(self) -> None:
        if (
            self.contact_count is None
            or self.pitch_um is None
            or self.profile_um is None
            or self.orientation is None
            or self.mounting is None
        ):
            raise ValueError("requirement connector specification must be complete")


class InventoryRequirementV1(StrictStateModel):
    requirement_id: ExactIdentifier
    part: PartKeyV1
    required_revision: ExactIdentifier | None
    required_qty: PositiveInt
    spare_qty: NonnegativeInt


class InventoryUnitV1(StrictStateModel):
    """One physical unit, never a bulk quantity."""

    unit_id: ExactIdentifier
    part: PartKeyV1
    revision: ExactIdentifier | None
    ownership: Ownership
    condition_verified: bool
    available: bool
    revision_verified: bool


class InventoryGapV1(StrictStateModel):
    """Caller-declared uncovered requirement; not independently verified stock."""

    requirement: InventoryRequirementV1
    allocated_unit_ids: list[ExactIdentifier]
    uncovered_qty: NonnegativeInt

    @model_validator(mode="after")
    def conserved(self) -> Self:
        if len(set(self.allocated_unit_ids)) != len(self.allocated_unit_ids):
            raise ValueError("allocated unit identifiers must be unique")
        total_required = self.requirement.required_qty + self.requirement.spare_qty
        if self.uncovered_qty != total_required - len(self.allocated_unit_ids):
            raise ValueError("allocated quantity and uncovered quantity must be conserved")
        return self


class DocumentEvidenceV1(StrictStateModel):
    """Supplied document evidence; asserted verification is not trusted retrieval."""

    part: PartKeyV1
    source_kind: DocumentSourceKind
    source_locator: NonblankText
    document_id: ExactIdentifier
    document_revision: ExactIdentifier | None
    document_section: NonblankText
    download_success: bool
    content_verification: ContentVerification
    specification: ConnectorSpecV1 | None


class SupplyEvidenceV1(StrictStateModel):
    """One supplier offer's declared stock, price and delivery evidence."""

    part: PartKeyV1
    supplier: ExactIdentifier
    sku: ExactIdentifier
    packaging: Packaging
    source_locator: NonblankText
    data_as_of: UtcTimestamp | None
    observed_at: UtcTimestamp | None
    price_as_of: UtcTimestamp | None
    region: RegionCode | None
    currency: CurrencyCode | None
    lifecycle: Lifecycle
    available_qty: NonnegativeInt | None
    moq: PositiveInt | None
    order_increment: PositiveInt | None
    proposed_order_qty: PositiveInt | None
    delivery_by: UtcTimestamp | None
    delivery_basis: DeliveryBasis
    unit_price_minor: NonnegativeInt | None
    shipping_minor: NonnegativeInt | None
    tax_minor: NonnegativeInt | None
    other_fees_minor: NonnegativeInt | None


class CandidateV1(StrictStateModel):
    candidate_id: ExactIdentifier
    part: PartKeyV1
    supplier: ExactIdentifier
    sku: ExactIdentifier | None
    packaging: Packaging | None
    document: DocumentEvidenceV1 | None
    supply: SupplyEvidenceV1 | None


class SearchObservationV1(StrictStateModel):
    """One preserved search receipt; it is evidence, not a live quote."""

    observation_version: Literal["v1"]
    requirement_id: ExactIdentifier
    query_part: PartKeyV1
    provider: NonblankText
    source_locator: NonblankText
    source_kind: ObservationSourceKind
    snapshot_as_of: UtcTimestamp | None
    observed_at: UtcTimestamp | None
    requested_min_stock: NonnegativeInt | None
    applied_min_stock: NonnegativeInt | None
    coverage: SearchCoverage
    warnings: list[NonblankText] | None
    diagnostics_complete: bool | None
    diagnostic_reason: NonblankText | None
    outcome: SearchOutcome
    candidates: list[CandidateV1]

    @model_validator(mode="after")
    def candidate_evidence_consistent(self) -> Self:
        candidate_ids = [candidate.candidate_id for candidate in self.candidates]
        if len(set(candidate_ids)) != len(candidate_ids):
            raise ValueError("candidate identifiers must be unique")
        complete = [
            (
                candidate.part.manufacturer,
                candidate.part.mpn,
                candidate.supplier,
                candidate.sku,
                candidate.packaging,
            )
            for candidate in self.candidates
            if candidate.sku is not None and candidate.packaging is not None
        ]
        if len(set(complete)) != len(complete):
            raise ValueError("complete candidate identities must be unique")
        if self.outcome == "RESULTS" and not self.candidates:
            raise ValueError("RESULTS requires at least one candidate")
        if self.outcome != "RESULTS" and self.candidates:
            raise ValueError("only RESULTS may carry candidates")
        return self


class SourcingRequestV1(StrictStateModel):
    """One exact supplier offer bound to one uncovered inventory requirement."""

    request_version: Literal["v1"]
    gap: InventoryGapV1
    specification: ConnectorSpecV1
    target_supplier: ExactIdentifier
    target_sku: ExactIdentifier
    target_packaging: Packaging
    region: RegionCode
    currency: CurrencyCode
    evaluated_at: UtcTimestamp
    required_by: UtcTimestamp
    ttl_seconds: PositiveInt

    @model_validator(mode="after")
    def request_consistent(self) -> Self:
        if self.gap.uncovered_qty <= 0:
            raise ValueError("a sourcing request requires a positive uncovered quantity")
        self.specification.require_complete()
        if self.required_by < self.evaluated_at:
            raise ValueError("required_by must not precede evaluated_at")
        return self


class AxisResultV1(StrictStateModel):
    status: AxisStatus
    reason_codes: list[ReasonCode]

    @model_validator(mode="after")
    def nonpassing_has_reasons(self) -> Self:
        if self.status != "PASS" and not self.reason_codes:
            raise ValueError("a nonpassing axis requires at least one reason code")
        return self


class CandidateResultV1(StrictStateModel):
    """One candidate's independent axis outcomes and conditional totals."""

    candidate_id: ExactIdentifier
    part: PartKeyV1
    supplier: ExactIdentifier
    sku: ExactIdentifier | None
    packaging: Packaging | None
    declared_order_qty: PositiveInt | None
    declared_available_qty: NonnegativeInt | None
    document_source_locator: NonblankText | None
    supply_source_locator: NonblankText | None
    identity: AxisResultV1
    variant: AxisResultV1
    document: AxisResultV1
    specification: AxisResultV1
    search_coverage: AxisResultV1
    freshness: AxisResultV1
    lifecycle: AxisResultV1
    quantity: AxisResultV1
    delivery: AxisResultV1
    landed_cost: AxisResultV1
    extended_item_cost_minor: NonnegativeInt | None
    landed_cost_minor: NonnegativeInt | None
    physical_fit: Literal["UNVERIFIED"] = "UNVERIFIED"
    disposition: CandidateDisposition


class SourcingReportV1(StrictStateModel):
    """Deterministic offline report; never a build-ready or procurement verdict."""

    report_version: Literal["v1"] = "v1"
    request: SourcingRequestV1
    observation: SearchObservationV1
    search_outcome: SearchOutcome
    candidate_results: list[CandidateResultV1]
    live_procurement_qualified: Literal[False] = False

    @field_validator("live_procurement_qualified", mode="before")
    @classmethod
    def require_literal_false(cls, value: object) -> Literal[False]:
        if value is not False:
            raise ValueError("live_procurement_qualified must be Boolean false")
        return False

    @model_validator(mode="after")
    def results_consistent(self) -> Self:
        if self.search_outcome != self.observation.outcome:
            raise ValueError("report search outcome must match the observation")
        result_ids = [result.candidate_id for result in self.candidate_results]
        if result_ids != sorted(result_ids):
            raise ValueError("candidate results must be sorted by candidate identifier")
        if len(set(result_ids)) != len(result_ids):
            raise ValueError("candidate result identifiers must be unique")
        observed_ids = {candidate.candidate_id for candidate in self.observation.candidates}
        if set(result_ids) != observed_ids:
            raise ValueError("candidate results must cover exactly the observation candidates")
        expected_results = _candidate_results(self.request, self.observation)
        if len(expected_results) != len(self.candidate_results):
            raise ValueError("candidate result count does not match independent evaluation")
        for index, (supplied, expected) in enumerate(
            zip(self.candidate_results, expected_results, strict=True)
        ):
            if supplied != expected:
                raise ValueError(f"candidate result {index} does not match independent evaluation")
        return self


def compute_inventory_gaps(
    requirements: list[InventoryRequirementV1],
    units: list[InventoryUnitV1],
) -> list[InventoryGapV1]:
    """Allocate eligible owned units deterministically and report uncovered need.

    Requirements and units are processed in ascending identifier order. A unit is
    eligible only when it is owned, available, physically and revision verified,
    carries a known revision, exactly matches manufacturer/MPN and any requested
    revision, and has not already been allocated. This is a fixture mechanism,
    not an optimal allocation policy, and it reserves no real inventory.
    """
    if not isinstance(requirements, list):
        raise SourcingInputError("inventory requirements must be a list")
    if not isinstance(units, list):
        raise SourcingInputError("inventory units must be a list")
    validated_requirements = [
        InventoryRequirementV1.model_validate(requirement) for requirement in requirements
    ]
    validated_units = [InventoryUnitV1.model_validate(unit) for unit in units]

    requirement_ids = [requirement.requirement_id for requirement in validated_requirements]
    if len(set(requirement_ids)) != len(requirement_ids):
        raise SourcingInputError("duplicate inventory requirement identifier")
    unit_ids = [unit.unit_id for unit in validated_units]
    if len(set(unit_ids)) != len(unit_ids):
        raise SourcingInputError("duplicate physical inventory unit identifier")

    sorted_units = sorted(validated_units, key=lambda unit: unit.unit_id)
    allocated: set[str] = set()
    gaps: list[InventoryGapV1] = []
    for requirement in sorted(validated_requirements, key=lambda item: item.requirement_id):
        total_required = requirement.required_qty + requirement.spare_qty
        allocated_ids: list[str] = []
        for unit in sorted_units:
            if len(allocated_ids) >= total_required:
                break
            if unit.unit_id in allocated:
                continue
            if _unit_is_eligible(requirement, unit):
                allocated_ids.append(unit.unit_id)
                allocated.add(unit.unit_id)
        gaps.append(
            InventoryGapV1(
                requirement=requirement,
                allocated_unit_ids=allocated_ids,
                uncovered_qty=total_required - len(allocated_ids),
            )
        )
    return gaps


def _unit_is_eligible(requirement: InventoryRequirementV1, unit: InventoryUnitV1) -> bool:
    if unit.ownership != "OWNED":
        return False
    if not unit.available or not unit.condition_verified or not unit.revision_verified:
        return False
    if unit.revision is None or unit.part != requirement.part:
        return False
    if requirement.required_revision is not None:
        return unit.revision == requirement.required_revision
    return True


def evaluate_sourcing(
    request: SourcingRequestV1,
    observation: SearchObservationV1,
) -> SourcingReportV1:
    """Evaluate one exact requirement against one preserved search observation.

    Malformed or internally inconsistent input raises a validation error or
    ``SourcingInputError`` and returns no report. Well-formed negative, missing,
    stale or unsupported evidence instead produces an outcome report whose axes
    explain why qualification was withheld.
    """
    validated_request = SourcingRequestV1.model_validate(request)
    validated_observation = SearchObservationV1.model_validate(observation)
    return SourcingReportV1(
        request=validated_request,
        observation=validated_observation,
        search_outcome=validated_observation.outcome,
        candidate_results=_candidate_results(validated_request, validated_observation),
    )


def _candidate_results(
    request: SourcingRequestV1,
    observation: SearchObservationV1,
) -> list[CandidateResultV1]:
    """Derive the complete deterministic result list for validated inputs.

    Shared by public evaluation and the report's semantic validator so a
    supplied result list can never disagree with its own request/observation
    binding, candidate evidence or axis evaluation.
    """
    requirement = request.gap.requirement
    if observation.requirement_id != requirement.requirement_id:
        raise SourcingInputError("observation is bound to a different requirement")
    if observation.query_part != requirement.part:
        raise SourcingInputError("observation query part does not match the requirement")
    for candidate in observation.candidates:
        _require_candidate_binding(candidate)
    return [
        _evaluate_candidate(request, observation, candidate)
        for candidate in sorted(observation.candidates, key=lambda item: item.candidate_id)
    ]


def _require_candidate_binding(candidate: CandidateV1) -> None:
    supply = candidate.supply
    if supply is None:
        return
    if (
        supply.part != candidate.part
        or supply.supplier != candidate.supplier
        or supply.sku != candidate.sku
        or supply.packaging != candidate.packaging
    ):
        raise SourcingInputError("supply evidence does not bind exactly to its candidate")


def _passing() -> AxisResultV1:
    return AxisResultV1(status="PASS", reason_codes=[])


def _holding(*reasons: ReasonCode) -> AxisResultV1:
    return AxisResultV1(status="HOLD", reason_codes=_dedupe(list(reasons)))


def _failing(*reasons: ReasonCode) -> AxisResultV1:
    return AxisResultV1(status="FAIL", reason_codes=_dedupe(list(reasons)))


def _dedupe(reasons: list[ReasonCode]) -> list[ReasonCode]:
    unique: list[ReasonCode] = []
    for reason in reasons:
        if reason not in unique:
            unique.append(reason)
    return unique


def _identity_axis(request: SourcingRequestV1, candidate: CandidateV1) -> AxisResultV1:
    if candidate.part != request.gap.requirement.part:
        return _failing("PART_IDENTITY_MISMATCH")
    return _passing()


def _variant_axis(
    request: SourcingRequestV1,
    candidate: CandidateV1,
    identity: AxisResultV1,
) -> AxisResultV1:
    mismatched = (
        candidate.supplier != request.target_supplier
        or (candidate.sku is not None and candidate.sku != request.target_sku)
        or (candidate.packaging is not None and candidate.packaging != request.target_packaging)
    )
    if mismatched:
        return _failing("VARIANT_MISMATCH")
    unknown = candidate.sku is None or candidate.packaging is None
    if unknown:
        return _holding("VARIANT_UNKNOWN")
    if identity.status != "PASS":
        return _holding("IDENTITY_REQUIRED")
    if request.gap.requirement.required_revision is not None:
        return _holding("REVISION_EVIDENCE_REQUIRED")
    return _passing()


def _document_axis(candidate: CandidateV1) -> AxisResultV1:
    document = candidate.document
    if document is None:
        return _holding("DOCUMENT_MISSING")
    if document.part != candidate.part or document.content_verification == "WRONG":
        return _failing("DOCUMENT_WRONG")
    if (
        not document.download_success
        or document.document_revision is None
        or document.content_verification == "UNVERIFIED"
    ):
        return _holding("DOCUMENT_UNVERIFIED")
    return _passing()


def _specification_axis(
    request: SourcingRequestV1,
    candidate: CandidateV1,
    identity: AxisResultV1,
    document: AxisResultV1,
) -> AxisResultV1:
    if identity.status != "PASS" or document.status != "PASS":
        return _holding("APPLICABLE_SPEC_REQUIRED")
    observed = candidate.document.specification if candidate.document is not None else None
    if observed is None:
        return _holding("SPECIFICATION_MISSING")
    required = request.specification
    attributes = (
        (observed.contact_count, required.contact_count),
        (observed.pitch_um, required.pitch_um),
        (observed.profile_um, required.profile_um),
        (observed.orientation, required.orientation),
        (observed.mounting, required.mounting),
    )
    if any(value is not None and value != expected for value, expected in attributes):
        return _failing("SPECIFICATION_MISMATCH")
    if any(value is None for value, _expected in attributes):
        return _holding("SPECIFICATION_INCOMPLETE")
    return _passing()


def _search_coverage_axis(observation: SearchObservationV1) -> AxisResultV1:
    reasons: list[ReasonCode] = []
    if observation.source_kind != "SYNTHETIC_DIRECT":
        reasons.append("SNAPSHOT_ONLY")
    requested = observation.requested_min_stock
    applied = observation.applied_min_stock
    if requested is not None and applied is not None and requested != applied:
        reasons.append("FILTER_MISMATCH")
    if requested is None or applied is None:
        reasons.append("FILTER_UNKNOWN")
    if observation.coverage == "LIMITED":
        reasons.append("COVERAGE_LIMITED")
    elif observation.coverage == "UNKNOWN":
        reasons.append("COVERAGE_UNKNOWN")
    if observation.warnings is None:
        reasons.append("WARNING_EVIDENCE_UNKNOWN")
    elif observation.warnings:
        reasons.append("WARNINGS_PRESENT")
    if observation.diagnostics_complete is not True:
        reasons.append("DIAGNOSTICS_INCOMPLETE")
    if observation.outcome != "RESULTS":
        reasons.append("SEARCH_NOT_SUCCESSFUL")
    return _passing() if not reasons else _holding(*reasons)


def _freshness_component(
    source: datetime | None,
    observed_at: datetime | None,
    evaluated_at: datetime,
    ttl_seconds: int,
) -> AxisResultV1:
    if source is None or observed_at is None:
        return _holding("FRESHNESS_UNKNOWN")
    if source > evaluated_at or observed_at > evaluated_at or source > observed_at:
        return _holding("INVALID_TIME_ORDER")
    age = evaluated_at - source
    age_microseconds = (age.days * 86400 + age.seconds) * 1_000_000 + age.microseconds
    if age_microseconds > ttl_seconds * 1_000_000:
        return _holding("STALE_EVIDENCE")
    return _passing()


def _stock_freshness(request: SourcingRequestV1, candidate: CandidateV1) -> AxisResultV1:
    supply = candidate.supply
    return _freshness_component(
        None if supply is None else supply.data_as_of,
        None if supply is None else supply.observed_at,
        request.evaluated_at,
        request.ttl_seconds,
    )


def _price_freshness(request: SourcingRequestV1, candidate: CandidateV1) -> AxisResultV1:
    supply = candidate.supply
    return _freshness_component(
        None if supply is None else supply.price_as_of,
        None if supply is None else supply.observed_at,
        request.evaluated_at,
        request.ttl_seconds,
    )


def _freshness_axis(request: SourcingRequestV1, candidate: CandidateV1) -> AxisResultV1:
    stock = _stock_freshness(request, candidate)
    price = _price_freshness(request, candidate)
    if stock.status == "PASS" and price.status == "PASS":
        return _passing()
    return _holding(*stock.reason_codes, *price.reason_codes)


def _lifecycle_axis(candidate: CandidateV1) -> AxisResultV1:
    supply = candidate.supply
    if supply is None or supply.lifecycle == "UNKNOWN":
        return _holding("LIFECYCLE_UNKNOWN")
    if supply.lifecycle == "NOT_ACTIVE":
        return _holding("LIFECYCLE_REVIEW_REQUIRED")
    return _passing()


def _quantity_axis(
    request: SourcingRequestV1,
    observation: SearchObservationV1,
    candidate: CandidateV1,
    identity: AxisResultV1,
    variant: AxisResultV1,
) -> AxisResultV1:
    supply = candidate.supply
    qualified = (
        identity.status == "PASS"
        and variant.status == "PASS"
        and observation.source_kind == "SYNTHETIC_DIRECT"
        and _stock_freshness(request, candidate).status == "PASS"
        and supply is not None
    )
    if not qualified or supply is None:
        return _holding("QUALIFIED_STOCK_REQUIRED")
    proposed = supply.proposed_order_qty
    reasons: list[ReasonCode] = []
    if proposed is not None and proposed < request.gap.uncovered_qty:
        reasons.append("ORDER_QUANTITY_TOO_SMALL")
    if proposed is not None and supply.moq is not None and proposed < supply.moq:
        reasons.append("MOQ_NOT_MET")
    if (
        proposed is not None
        and supply.order_increment is not None
        and proposed % supply.order_increment != 0
    ):
        reasons.append("ORDER_INCREMENT_NOT_MET")
    if (
        proposed is not None
        and supply.available_qty is not None
        and supply.available_qty < proposed
    ):
        reasons.append("INSUFFICIENT_STOCK")
    if reasons:
        return _failing(*reasons)
    if (
        proposed is None
        or supply.moq is None
        or supply.order_increment is None
        or supply.available_qty is None
    ):
        return _holding("QUANTITY_EVIDENCE_UNKNOWN")
    return _passing()


def _delivery_axis(
    request: SourcingRequestV1,
    observation: SearchObservationV1,
    candidate: CandidateV1,
    identity: AxisResultV1,
    variant: AxisResultV1,
) -> AxisResultV1:
    supply = candidate.supply
    if supply is not None and supply.region is not None and supply.region != request.region:
        return _failing("REGION_MISMATCH")
    if supply is None or supply.region is None:
        return _holding("REGION_UNKNOWN")
    qualified = (
        identity.status == "PASS"
        and variant.status == "PASS"
        and observation.source_kind == "SYNTHETIC_DIRECT"
        and _stock_freshness(request, candidate).status == "PASS"
    )
    if not qualified:
        return _holding("DELIVERY_UNVERIFIED")
    if supply.delivery_basis != "DATED_ON_HAND" or supply.delivery_by is None:
        return _holding("DELIVERY_UNVERIFIED")
    if supply.delivery_by < request.evaluated_at:
        return _holding("DELIVERY_DATE_IN_PAST")
    if supply.delivery_by > request.required_by:
        return _failing("DELIVERY_TOO_LATE")
    return _passing()


def _landed_cost_axis(
    request: SourcingRequestV1,
    observation: SearchObservationV1,
    candidate: CandidateV1,
    identity: AxisResultV1,
    variant: AxisResultV1,
) -> AxisResultV1:
    supply = candidate.supply
    if supply is None:
        return _holding("QUALIFIED_PRICE_REQUIRED")
    if supply.region is None:
        return _holding("REGION_UNKNOWN")
    if supply.region != request.region:
        return _holding("REGION_MISMATCH")
    if supply.currency is not None and supply.currency != request.currency:
        return _holding("CURRENCY_MISMATCH")
    if supply.currency is None or request.currency != "USD":
        return _holding("CURRENCY_UNSUPPORTED")
    qualified = (
        identity.status == "PASS"
        and variant.status == "PASS"
        and observation.source_kind == "SYNTHETIC_DIRECT"
        and _price_freshness(request, candidate).status == "PASS"
    )
    if not qualified:
        return _holding("QUALIFIED_PRICE_REQUIRED")
    if (
        supply.unit_price_minor is None
        or supply.shipping_minor is None
        or supply.tax_minor is None
        or supply.other_fees_minor is None
        or supply.proposed_order_qty is None
    ):
        return _holding("COST_INCOMPLETE")
    return _passing()


def _minor_costs(supply: SupplyEvidenceV1) -> tuple[int, int]:
    # Every amount is an integer minor unit and every field was checked non-None
    # by the landed-cost axis before this helper is called.
    assert supply.unit_price_minor is not None
    assert supply.shipping_minor is not None
    assert supply.tax_minor is not None
    assert supply.other_fees_minor is not None
    assert supply.proposed_order_qty is not None
    extended = supply.proposed_order_qty * supply.unit_price_minor
    landed = extended + supply.shipping_minor + supply.tax_minor + supply.other_fees_minor
    return extended, landed


def _evaluate_candidate(
    request: SourcingRequestV1,
    observation: SearchObservationV1,
    candidate: CandidateV1,
) -> CandidateResultV1:
    identity = _identity_axis(request, candidate)
    variant = _variant_axis(request, candidate, identity)
    document = _document_axis(candidate)
    specification = _specification_axis(request, candidate, identity, document)
    search_coverage = _search_coverage_axis(observation)
    freshness = _freshness_axis(request, candidate)
    lifecycle = _lifecycle_axis(candidate)
    quantity = _quantity_axis(request, observation, candidate, identity, variant)
    delivery = _delivery_axis(request, observation, candidate, identity, variant)
    landed_cost = _landed_cost_axis(request, observation, candidate, identity, variant)

    axes = (
        identity,
        variant,
        document,
        specification,
        search_coverage,
        freshness,
        lifecycle,
        quantity,
        delivery,
        landed_cost,
    )
    if any(axis.status == "FAIL" for axis in axes):
        disposition: CandidateDisposition = "OFFLINE_FAIL"
    elif any(axis.status == "HOLD" for axis in axes):
        disposition = "HOLD"
    elif observation.source_kind == "SYNTHETIC_DIRECT":
        disposition = "FIXTURE_QUALIFIED"
    else:
        disposition = "HOLD"

    extended: int | None = None
    landed: int | None = None
    if landed_cost.status == "PASS" and candidate.supply is not None:
        extended, landed = _minor_costs(candidate.supply)

    supply = candidate.supply
    document_evidence = candidate.document
    return CandidateResultV1(
        candidate_id=candidate.candidate_id,
        part=candidate.part,
        supplier=candidate.supplier,
        sku=candidate.sku,
        packaging=candidate.packaging,
        declared_order_qty=None if supply is None else supply.proposed_order_qty,
        declared_available_qty=None if supply is None else supply.available_qty,
        document_source_locator=(
            None if document_evidence is None else document_evidence.source_locator
        ),
        supply_source_locator=None if supply is None else supply.source_locator,
        identity=identity,
        variant=variant,
        document=document,
        specification=specification,
        search_coverage=search_coverage,
        freshness=freshness,
        lifecycle=lifecycle,
        quantity=quantity,
        delivery=delivery,
        landed_cost=landed_cost,
        extended_item_cost_minor=extended,
        landed_cost_minor=landed,
        disposition=disposition,
    )
