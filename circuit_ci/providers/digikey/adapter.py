"""Inventory-gap orchestration for the DigiKey Product Information V4 adapter.

``resolve_gap`` accepts one uncovered requirement, discovers a cut-tape
variation by exact manufacturer/MPN identity, independently confirms that exact
current SKU through ProductDetails and returns normalized supplier evidence.
It never allocates inventory, selects by similarity or historical alias, prices
a landed order, or claims physical fit or live procurement qualification.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, TypedDict
from urllib.parse import urlsplit

from ...core.sourcing import InventoryRequirementV1, Packaging
from .client import (
    DigikeyClient,
    DigikeyClientError,
    DigikeyForbidden,
    DigikeyInvalidIdentifier,
    DigikeyInvalidResponse,
    DigikeyLiveAccessNotEnabled,
    DigikeyNotFound,
    DigikeyQuotaExhausted,
    DigikeyRateLimited,
    DigikeyRedirectRejected,
    DigikeyRequestBudgetExceeded,
    DigikeyResponseTooLarge,
    DigikeyTimeout,
    DigikeyUnauthorized,
    DigikeyUnavailable,
    DigikeyUnexpectedStatus,
    DigikeyUnsafeWireLogging,
    RequestBudget,
    validate_product_number,
)
from .models import (
    DigikeyCoverageLimitation,
    DigikeyFilterSetV1,
    DigikeyGapRequestV1,
    DigikeyObservationV1,
    DigikeyOutcome,
    DigikeyPriceBreakV1,
    DigikeyPriceTierV1,
    DigikeyPricingResponseV1,
    DigikeyPricingSelection,
    DigikeyPricingVariationV1,
    DigikeyProductPricingV1,
    DigikeyQuotaEvidenceV1,
    DigikeyReasonCode,
    DigikeySearchLocaleV1,
    DigikeySettingsUsedV1,
    parse_digikey_product_url,
    selected_variant_outcome,
)

_SUPPORTED_LOCALE = ("US", "en", "USD")
_CUT_TAPE_NAMES = frozenset({"Cut Tape", "Cut Tape (CT)"})
_REQUESTED_FILTERS = DigikeyFilterSetV1(
    is_in_stock=False, exclude_marketplace=False, exclude_tariff=False
)
_PRICE_LIMIT = 10
_MAX_CATALOG_IDENTIFIER_LENGTH = 18


class _RequiredObservationFields(TypedDict):
    requirement_id: str
    uncovered_qty: int
    manufacturer: str
    mpn: str
    requested_packaging: Packaging
    requested_filters: DigikeyFilterSetV1
    transport_mode: Literal["MOCK", "LIVE", "OFFLINE"]
    observed_at: datetime


class _ObservationFields(_RequiredObservationFields, total=False):
    required_current_sku: str | None
    historical_sku_hint: str | None
    historical_alias_evidence: Literal["OBSERVED", "NOT_OBSERVED", "UNKNOWN"]
    historical_alias_population_inspected: bool
    pricing_selection: DigikeyPricingSelection
    pricing_exact_identity_count: int
    selected_current_sku: str | None
    details_requested_sku: str | None
    packaging_name: str | None
    packaging: Literal["CUT_TAPE"] | None
    supplier_name: str | None
    observed_manufacturer: str | None
    observed_mpn: str | None
    marketplace: bool | None
    tariff_active: bool | None
    region: str | None
    language: str | None
    currency: str | None
    available_quantity: int | None
    standard_package_quantity: int | None
    minimum_order_quantity: int | None
    max_distribution_quantity: int | None
    standard_pricing: list[DigikeyPriceTierV1]
    lifecycle_status: str | None
    product_discontinued: bool | None
    product_end_of_life: bool | None
    pricing_is_discontinued: bool | None
    pricing_is_obsolete: bool | None
    pricing_is_end_of_life: bool | None
    manufacturer_lead_weeks: str | None
    product_url: str | None
    datasheet_url: str | None
    catalog_identity: Literal["CONFIRMED", "UNKNOWN", "MALFORMED", "MISMATCH"]
    catalog_item_id: int | None
    applied_filters: DigikeyFilterSetV1
    quota_evidence: list[DigikeyQuotaEvidenceV1]


@dataclass
class _ObservationBuilder:
    """Accumulate sanitized evidence for one gap before strict construction."""

    fields: _ObservationFields
    budget: RequestBudget | None = None
    reasons: list[DigikeyReasonCode] = field(default_factory=list)
    limitations: list[DigikeyCoverageLimitation] = field(default_factory=list)
    coverage: Literal["COMPLETE", "LIMITED", "UNKNOWN"] = "UNKNOWN"
    http_status: int | None = None

    def observe(
        self,
        outcome: DigikeyOutcome,
        reasons: tuple[DigikeyReasonCode, ...] | list[DigikeyReasonCode] = (),
        *,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> DigikeyObservationV1:
        failure_outcomes = {
            "UNAUTHORIZED",
            "FORBIDDEN",
            "NOT_FOUND",
            "RATE_LIMITED",
            "TIMEOUT",
            "UNAVAILABLE",
            "INVALID_RESPONSE",
            "UNEXPECTED_STATUS",
            "REDIRECT_REJECTED",
            "RESPONSE_TOO_LARGE",
            "QUOTA_EXHAUSTED",
        }
        resolved_status = http_status
        if resolved_status is None and outcome in failure_outcomes:
            resolved_status = self.http_status
        payload: dict[str, object] = {
            **self.fields,
            "outcome": outcome,
            "reasons": _dedupe([*self.reasons, *reasons]),
            "coverage": self.coverage,
            "coverage_limitations": self.limitations,
            "endpoint_provenance": (
                [] if self.budget is None else list(self.budget.attempted_endpoints)
            ),
            "attempt_history": ([] if self.budget is None else list(self.budget.attempt_history)),
            "quota_evidence": ([] if self.budget is None else list(self.budget.quota_observations)),
            "http_status": resolved_status,
            "retry_after_seconds": retry_after_seconds,
        }
        return DigikeyObservationV1.model_validate(payload)


def _dedupe(values: list[DigikeyReasonCode]) -> list[DigikeyReasonCode]:
    unique: list[DigikeyReasonCode] = []
    for value in values:
        if value not in unique:
            unique.append(value)
    return unique


def _evidence_text(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise DigikeyInvalidResponse()
    if not value.strip():
        return None
    return value


def _locale_values(
    locale: DigikeySearchLocaleV1 | None,
) -> tuple[str | None, str | None, str | None]:
    if locale is None:
        return (None, None, None)
    return (
        _evidence_text(locale.Site),
        _evidence_text(locale.Language),
        _evidence_text(locale.Currency),
    )


def _locale_supported(locale: DigikeySearchLocaleV1 | None) -> bool | None:
    values = _locale_values(locale)
    if any(value is None for value in values):
        return None
    return values == _SUPPORTED_LOCALE


def _applied_filters(settings_used: DigikeySettingsUsedV1 | None) -> DigikeyFilterSetV1:
    if settings_used is None or settings_used.Filters is None:
        return DigikeyFilterSetV1()
    filters = settings_used.Filters
    return DigikeyFilterSetV1(
        is_in_stock=filters.IsInStock,
        exclude_marketplace=filters.ExcludeMarketplace,
        exclude_tariff=filters.ExcludeTariff,
    )


def _filter_reasons(applied: DigikeyFilterSetV1) -> list[DigikeyReasonCode]:
    reasons: list[DigikeyReasonCode] = []
    if applied.is_in_stock is None or applied.exclude_marketplace is None:
        reasons.append("APPLIED_FILTER_UNKNOWN")
    if applied.exclude_tariff is None:
        reasons.append("TARIFF_FILTER_UNKNOWN")
    requested = _REQUESTED_FILTERS
    if (
        (applied.is_in_stock is not None and applied.is_in_stock != requested.is_in_stock)
        or (
            applied.exclude_marketplace is not None
            and applied.exclude_marketplace != requested.exclude_marketplace
        )
        or (
            applied.exclude_tariff is not None
            and applied.exclude_tariff != requested.exclude_tariff
        )
    ):
        reasons.append("APPLIED_FILTER_CONFLICT")
    return reasons


@dataclass(frozen=True)
class _Coverage:
    coverage: Literal["COMPLETE", "LIMITED", "UNKNOWN"]
    limitations: tuple[DigikeyCoverageLimitation, ...]
    contradictory: bool = False


def _pricing_coverage(pricing: DigikeyPricingResponseV1) -> _Coverage:
    """Apply the fixed count-versus-page decision table; no pagination exists."""
    returned = len(pricing.ProductPricings)
    total = pricing.ProductsCount
    limitations: list[DigikeyCoverageLimitation] = ["NO_PAGINATION"]
    if returned > _PRICE_LIMIT:
        return _Coverage("UNKNOWN", tuple(limitations), contradictory=True)
    if total is None:
        limitations.append("PRICING_COUNT_UNKNOWN")
        return _Coverage("UNKNOWN", tuple(limitations))
    if total > returned:
        limitations.append("PRICING_TRUNCATED")
        return _Coverage("LIMITED", tuple(limitations))
    if total < returned:
        return _Coverage("UNKNOWN", tuple(limitations), contradictory=True)
    return _Coverage("COMPLETE", tuple(limitations))


@dataclass(frozen=True)
class _CatalogIdentity:
    kind: Literal["VALID", "MISSING", "MALFORMED"]
    item_id: int | None = None


def _catalog_identity(url: str | None) -> _CatalogIdentity:
    """Validate a documented DigiKey product URL before extracting its catalog ID."""
    identity = parse_digikey_product_url(url)
    return _CatalogIdentity(identity.kind, identity.item_id)


def _https_url(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        return None
    return value


def _digikey_product_url(value: str | None) -> str | None:
    return value if parse_digikey_product_url(value).kind == "VALID" else None


def _unique_break_quantities(tiers: list[DigikeyPriceBreakV1] | None) -> bool:
    if tiers is None:
        return True
    quantities = [tier.BreakQuantity for tier in tiers]
    return len(set(quantities)) == len(quantities)


def _price_tiers(
    tiers: list[DigikeyPriceBreakV1] | None,
) -> list[DigikeyPriceTierV1] | None:
    if tiers is None:
        return []
    if not _unique_break_quantities(tiers):
        return None
    normalized = [
        DigikeyPriceTierV1(
            break_quantity=tier.BreakQuantity,
            unit_price=tier.UnitPrice,
            total_price=tier.TotalPrice,
        )
        for tier in tiers
    ]
    return sorted(normalized, key=lambda tier: tier.break_quantity)


def _exact_identity(product: DigikeyProductPricingV1, request: DigikeyGapRequestV1) -> bool:
    requirement = request.gap.requirement
    manufacturer = product.Manufacturer.Name if product.Manufacturer is not None else None
    return (
        manufacturer == requirement.part.manufacturer
        and product.ManufacturerProductNumber == requirement.part.mpn
    )


def _alias_evidence(
    pricing: DigikeyPricingResponseV1,
    request: DigikeyGapRequestV1,
    selected_product: DigikeyProductPricingV1 | None,
) -> Literal["OBSERVED", "NOT_OBSERVED", "UNKNOWN"]:
    """Bind historical-alias evidence to the exact requested product only."""
    hint = request.historical_sku_hint
    if hint is None:
        return "UNKNOWN"
    if selected_product is not None:
        products = [selected_product]
    else:
        identity = [
            product for product in pricing.ProductPricings if _exact_identity(product, request)
        ]
        if len(identity) != 1:
            return "UNKNOWN"
        products = identity
    names = products[0].OtherNames
    if names is None:
        return "UNKNOWN"
    return "OBSERVED" if hint in names else "NOT_OBSERVED"


@dataclass(frozen=True)
class _Selection:
    outcome: Literal["ELIGIBLE", "NO_MATCH", "MISMATCH", "AMBIGUOUS", "HOLD", "CONFLICT"]
    reasons: tuple[DigikeyReasonCode, ...] = ()
    product: DigikeyProductPricingV1 | None = None
    variation: DigikeyPricingVariationV1 | None = None


def _sku_conflict_reasons(
    pricing: DigikeyPricingResponseV1,
    request: DigikeyGapRequestV1,
    *,
    sku: str,
) -> list[DigikeyReasonCode]:
    requirement = request.gap.requirement
    matches: list[tuple[DigikeyProductPricingV1, DigikeyPricingVariationV1]] = []
    for product in pricing.ProductPricings:
        for variation in product.ProductVariations or []:
            if _evidence_text(variation.DigiKeyProductNumber) == sku:
                matches.append((product, variation))
    if len(matches) <= 1:
        return []
    reasons: list[DigikeyReasonCode] = []
    manufacturers = {
        _evidence_text(product.Manufacturer.Name) if product.Manufacturer is not None else None
        for product, _ in matches
    }
    manufacturer_ids = {
        product.Manufacturer.Id
        for product, _ in matches
        if product.Manufacturer is not None and product.Manufacturer.Id is not None
    }
    mpns = {_evidence_text(product.ManufacturerProductNumber) for product, _ in matches}
    packages = {
        _evidence_text(variation.PackageType.Name) if variation.PackageType is not None else None
        for _, variation in matches
    }
    package_ids = {
        variation.PackageType.Id
        for _, variation in matches
        if variation.PackageType is not None and variation.PackageType.Id is not None
    }
    catalog_ids: set[int] = set()
    for product, _ in matches:
        identity = _catalog_identity(product.ProductUrl)
        if identity.kind == "VALID" and identity.item_id is not None:
            catalog_ids.add(identity.item_id)
        elif identity.kind == "MALFORMED":
            reasons.append("CATALOG_IDENTITY_MALFORMED")
    if len(manufacturers) > 1 or manufacturers != {requirement.part.manufacturer}:
        reasons.append("MANUFACTURER_MISMATCH")
    if len(manufacturer_ids) > 1:
        reasons.append("MANUFACTURER_MISMATCH")
    if len(mpns) > 1 or mpns != {requirement.part.mpn}:
        reasons.append("MPN_MISMATCH")
    if len(packages) > 1:
        reasons.append("PACKAGING_MISMATCH")
    if len(package_ids) > 1:
        reasons.append("PACKAGING_MISMATCH")
    if len(catalog_ids) > 1:
        reasons.append("CATALOG_IDENTITY_MISMATCH")
    return _dedupe(reasons)


def _select_variation(
    pricing: DigikeyPricingResponseV1, request: DigikeyGapRequestV1
) -> _Selection:
    requirement = request.gap.requirement
    manufacturer = requirement.part.manufacturer
    mpn = requirement.part.mpn
    required_sku = request.required_current_sku
    if not pricing.ProductPricings:
        return _Selection("NO_MATCH", ("EMPTY_SEARCH",))

    if required_sku is not None:
        conflict_reasons = _sku_conflict_reasons(pricing, request, sku=required_sku)
        if conflict_reasons:
            return _Selection("CONFLICT", tuple(conflict_reasons))

    identity_reasons: list[DigikeyReasonCode] = []
    identity_products: list[DigikeyProductPricingV1] = []
    potentially_eligible_missing_identity = False
    potentially_eligible_missing_variations = False
    for product in pricing.ProductPricings:
        raw_name = product.Manufacturer.Name if product.Manufacturer is not None else None
        name = _evidence_text(raw_name)
        manufacturer_known_wrong = name is not None and name != manufacturer
        manufacturer_missing = name is None
        raw_mpn = _evidence_text(product.ManufacturerProductNumber)
        mpn_known_wrong = raw_mpn is not None and raw_mpn != mpn
        mpn_missing = raw_mpn is None

        if manufacturer_missing:
            identity_reasons.append("MANUFACTURER_MISSING")
        elif manufacturer_known_wrong:
            identity_reasons.append("MANUFACTURER_MISMATCH")
        if mpn_missing:
            identity_reasons.append("MPN_MISSING")
        elif mpn_known_wrong:
            identity_reasons.append("MPN_MISMATCH")

        definitively_ineligible = manufacturer_known_wrong or mpn_known_wrong
        if not definitively_ineligible and not manufacturer_missing and not mpn_missing:
            identity_products.append(product)
            if product.ProductVariations is None:
                potentially_eligible_missing_variations = True
        elif not definitively_ineligible and (manufacturer_missing or mpn_missing):
            potentially_eligible_missing_identity = True
    if not identity_products:
        reasons = _dedupe(identity_reasons) or ["NO_ELIGIBLE_VARIATION"]
        if potentially_eligible_missing_identity:
            return _Selection("HOLD", tuple(reasons))
        return _Selection("MISMATCH", tuple(reasons))
    if potentially_eligible_missing_identity or potentially_eligible_missing_variations:
        hold_reasons = _dedupe(identity_reasons) or ["COVERAGE_LIMITED"]
        return _Selection("HOLD", tuple(hold_reasons))

    eligible: list[tuple[DigikeyProductPricingV1, DigikeyPricingVariationV1]] = []
    variation_reasons: list[DigikeyReasonCode] = []
    potentially_eligible_missing_variation = False
    for product in identity_products:
        variations = product.ProductVariations or []
        if product.ProductVariations is None:
            potentially_eligible_missing_variation = True
            continue
        for variation in variations:
            package = (
                _evidence_text(variation.PackageType.Name)
                if variation.PackageType is not None
                else None
            )
            if package is None:
                variation_reasons.append("PACKAGING_MISSING")
                potentially_eligible_missing_variation = True
                continue
            if package not in _CUT_TAPE_NAMES:
                variation_reasons.append("PACKAGING_MISMATCH")
                continue
            raw_sku = _evidence_text(variation.DigiKeyProductNumber)
            if raw_sku is None:
                variation_reasons.append("CURRENT_SKU_MISSING")
                potentially_eligible_missing_variation = True
                continue
            try:
                sku = validate_product_number(raw_sku)
            except DigikeyInvalidIdentifier:
                variation_reasons.append("INVALID_SKU")
                potentially_eligible_missing_variation = True
                continue
            if required_sku is not None and sku != required_sku:
                variation_reasons.append("REQUIRED_SKU_MISMATCH")
                continue
            eligible.append((product, variation))
    if potentially_eligible_missing_variation and eligible:
        return _Selection("HOLD", tuple(_dedupe(variation_reasons)))
    if len(eligible) > 1:
        return _Selection("AMBIGUOUS", ("MULTIPLE_ELIGIBLE_VARIATIONS",))
    if len(eligible) == 1:
        product, variation = eligible[0]
        selected_sku = _evidence_text(variation.DigiKeyProductNumber)
        if selected_sku is not None:
            conflict_reasons = _sku_conflict_reasons(pricing, request, sku=selected_sku)
            if conflict_reasons:
                return _Selection("CONFLICT", tuple(conflict_reasons))
        return _Selection("ELIGIBLE", (), product, variation)
    mismatch = any(
        reason in variation_reasons for reason in ("PACKAGING_MISMATCH", "REQUIRED_SKU_MISMATCH")
    )
    if potentially_eligible_missing_variation:
        return _Selection("HOLD", tuple(_dedupe(variation_reasons)) or ("NO_ELIGIBLE_VARIATION",))
    outcome: Literal["MISMATCH", "HOLD"] = "MISMATCH" if mismatch else "HOLD"
    return _Selection(outcome, tuple(_dedupe(variation_reasons)) or ("NO_ELIGIBLE_VARIATION",))


def _lifecycle_conflict(
    status: str | None,
    *,
    details_discontinued: bool | None,
    details_end_of_life: bool | None,
    pricing_discontinued: bool | None,
    pricing_obsolete: bool | None,
    pricing_end_of_life: bool | None,
) -> bool:
    if (
        details_discontinued is not None
        and pricing_discontinued is not None
        and details_discontinued != pricing_discontinued
    ):
        return True
    if (
        details_end_of_life is not None
        and pricing_end_of_life is not None
        and details_end_of_life != pricing_end_of_life
    ):
        return True
    status_text = _evidence_text(status)
    normalized = status_text.strip().lower() if status_text is not None else None
    if normalized == "active":
        return any(
            flag is True
            for flag in (
                details_discontinued,
                details_end_of_life,
                pricing_discontinued,
                pricing_obsolete,
                pricing_end_of_life,
            )
        )
    if normalized == "discontinued":
        if details_discontinued is False or pricing_discontinued is False:
            return True
    if normalized in {"end of life", "end-of-life", "eol"}:
        if details_end_of_life is False or pricing_end_of_life is False:
            return True
    return False


def _failure(
    error: DigikeyClientError,
) -> tuple[DigikeyOutcome, DigikeyReasonCode, int | None, int | None]:
    if isinstance(error, DigikeyUnauthorized):
        return "UNAUTHORIZED", "UNAUTHORIZED", 401, None
    if isinstance(error, DigikeyForbidden):
        return "FORBIDDEN", "FORBIDDEN", 403, None
    if isinstance(error, DigikeyNotFound):
        return "NOT_FOUND", "NOT_FOUND", 404, None
    if isinstance(error, DigikeyRateLimited):
        return "RATE_LIMITED", "RATE_LIMITED", 429, error.retry_after_seconds
    if isinstance(error, DigikeyTimeout):
        return "TIMEOUT", "TIMEOUT", error.http_status, None
    if isinstance(error, DigikeyRedirectRejected):
        return "REDIRECT_REJECTED", "REDIRECT_REJECTED", error.http_status, None
    if isinstance(error, DigikeyResponseTooLarge):
        return "RESPONSE_TOO_LARGE", "RESPONSE_TOO_LARGE", error.http_status, None
    if isinstance(error, DigikeyQuotaExhausted):
        return "QUOTA_EXHAUSTED", "QUOTA_EXHAUSTED", None, None
    if isinstance(error, DigikeyRequestBudgetExceeded):
        return "HOLD", "REQUEST_BUDGET_EXHAUSTED", None, None
    if isinstance(error, DigikeyInvalidIdentifier):
        return "HOLD", "INVALID_IDENTIFIER", None, None
    if isinstance(error, DigikeyLiveAccessNotEnabled):
        return "UNAVAILABLE", "LIVE_ACCESS_NOT_ENABLED", None, None
    if isinstance(error, DigikeyUnsafeWireLogging):
        return "UNAVAILABLE", "UNSAFE_WIRE_LOGGING", None, None
    if isinstance(error, DigikeyInvalidResponse):
        return "INVALID_RESPONSE", "INVALID_RESPONSE", error.http_status, None
    if isinstance(error, DigikeyUnexpectedStatus):
        return "UNEXPECTED_STATUS", "UNEXPECTED_HTTP_STATUS", error.status_code, None
    if isinstance(error, DigikeyUnavailable):
        return "UNAVAILABLE", "TRANSPORT_UNAVAILABLE", error.http_status, None
    return "UNAVAILABLE", "TRANSPORT_UNAVAILABLE", None, None


def resolve_gap(request: DigikeyGapRequestV1, client: DigikeyClient) -> DigikeyObservationV1:
    """Resolve one uncovered requirement to exact supplier observations.

    A zero gap does no supplier work. Only exact manufacturer, full MPN,
    explicitly identified cut-tape packaging and a nonempty current SKU can be
    selected; historical aliases never become orderable SKUs. ProductDetails
    must independently confirm the same exact variation and catalog item.
    """
    validated = DigikeyGapRequestV1.model_validate(request)
    requirement = validated.gap.requirement
    builder = _ObservationBuilder(
        fields={
            "requirement_id": requirement.requirement_id,
            "uncovered_qty": validated.gap.uncovered_qty,
            "manufacturer": requirement.part.manufacturer,
            "mpn": requirement.part.mpn,
            "requested_packaging": validated.requested_packaging,
            "required_current_sku": validated.required_current_sku,
            "historical_sku_hint": validated.historical_sku_hint,
            "requested_filters": _REQUESTED_FILTERS,
            "transport_mode": client.execution_mode,
            "observed_at": datetime.now(UTC),
        }
    )
    try:
        return _resolve_gap_validated(validated, requirement, builder, client)
    except DigikeyInvalidResponse as error:
        outcome, reason, status, retry_after = _failure(error)
        return builder.observe(
            outcome, (reason,), http_status=status, retry_after_seconds=retry_after
        )


def _resolve_gap_validated(
    validated: DigikeyGapRequestV1,
    requirement: InventoryRequirementV1,
    builder: _ObservationBuilder,
    client: DigikeyClient,
) -> DigikeyObservationV1:
    if validated.gap.uncovered_qty == 0:
        return builder.observe("NOT_NEEDED")
    if validated.requested_packaging != "CUT_TAPE":
        return builder.observe("HOLD", ("PACKAGING_UNSUPPORTED",))

    budget = client.new_budget()
    builder.budget = budget
    builder.http_status = None
    try:
        pricing_call = client.fetch_pricing(requirement.part.mpn, budget)
    except DigikeyClientError as error:
        outcome, reason, status, retry_after = _failure(error)
        return builder.observe(
            outcome, (reason,), http_status=status, retry_after_seconds=retry_after
        )

    pricing = pricing_call.payload
    builder.http_status = pricing_call.status_code
    settings_used = pricing.SettingsUsed
    applied = _applied_filters(settings_used)
    locale = settings_used.SearchLocale if settings_used is not None else None
    region, language, currency = _locale_values(locale)
    builder.fields["applied_filters"] = applied
    builder.fields["region"] = region
    builder.fields["language"] = language
    builder.fields["currency"] = currency
    coverage = _pricing_coverage(pricing)
    builder.coverage = coverage.coverage
    builder.limitations.extend(coverage.limitations)
    if coverage.contradictory:
        return builder.observe(
            "INVALID_RESPONSE", ("INVALID_RESPONSE",), http_status=pricing_call.status_code
        )
    builder.reasons = _filter_reasons(applied)
    if coverage.coverage == "LIMITED":
        builder.reasons.append("COVERAGE_LIMITED")
    elif coverage.coverage == "UNKNOWN":
        builder.reasons.append("COVERAGE_UNKNOWN")

    supported_locale = _locale_supported(locale)
    if supported_locale is None:
        builder.limitations.append("PRICING_LOCALE_UNUSABLE")
        builder.coverage = "UNKNOWN"
        return builder.observe("HOLD", ("LOCALE_UNKNOWN",))
    if not supported_locale:
        builder.limitations.append("PRICING_LOCALE_UNUSABLE")
        builder.coverage = "UNKNOWN"
        return builder.observe("HOLD", ("LOCALE_MISMATCH",))

    selection = _select_variation(pricing, validated)
    builder.fields["pricing_selection"] = selection.outcome
    builder.fields["pricing_exact_identity_count"] = sum(
        _exact_identity(product, validated) for product in pricing.ProductPricings
    )
    alias_evidence = _alias_evidence(pricing, validated, selection.product)
    builder.fields["historical_alias_evidence"] = alias_evidence
    builder.fields["historical_alias_population_inspected"] = alias_evidence != "UNKNOWN"
    if selection.outcome != "ELIGIBLE":
        outcome = selection.outcome
        if outcome in ("NO_MATCH", "MISMATCH"):
            exhaustive = builder.coverage == "COMPLETE" and not {
                "APPLIED_FILTER_CONFLICT",
                "APPLIED_FILTER_UNKNOWN",
                "TARIFF_FILTER_UNKNOWN",
            }.intersection(builder.reasons)
            if not exhaustive:
                outcome = "HOLD"
        return builder.observe(outcome, selection.reasons)

    selected_product = selection.product
    selected_variation = selection.variation
    if selected_product is None or selected_variation is None:
        return builder.observe("HOLD", ("NO_ELIGIBLE_VARIATION",))
    sku = _evidence_text(selected_variation.DigiKeyProductNumber)
    if sku is None:
        return builder.observe("HOLD", ("CURRENT_SKU_MISSING",))
    if not _unique_break_quantities(selected_variation.StandardPricing):
        return builder.observe(
            "INVALID_RESPONSE", ("INVALID_RESPONSE",), http_status=pricing_call.status_code
        )
    builder.fields["details_requested_sku"] = sku
    builder.http_status = None
    try:
        details_call = client.fetch_product_details(sku, budget)
    except DigikeyClientError as error:
        outcome, reason, status, retry_after = _failure(error)
        if outcome == "NOT_FOUND" and error.operation == "PRODUCT_DETAILS":
            reason = "DETAILS_NOT_FOUND"
        return builder.observe(
            outcome, (reason,), http_status=status, retry_after_seconds=retry_after
        )

    details = details_call.payload
    builder.http_status = details_call.status_code
    product = details.Product
    details_locale = details.SearchLocaleUsed
    details_region, details_language, details_currency = _locale_values(details_locale)
    if details_region is not None or details_language is not None or details_currency is not None:
        builder.fields["region"] = details_region
        builder.fields["language"] = details_language
        builder.fields["currency"] = details_currency

    details_supported = _locale_supported(details_locale)
    if details_supported is None:
        builder.limitations.append("DETAILS_LOCALE_UNUSABLE")
        return builder.observe("HOLD", ("DETAILS_LOCALE_UNKNOWN",))
    if not details_supported:
        builder.limitations.append("DETAILS_LOCALE_UNUSABLE")
        return builder.observe("HOLD", ("DETAILS_LOCALE_MISMATCH",))

    conflicts: list[DigikeyReasonCode] = []
    manufacturer_name = product.Manufacturer.Name if product.Manufacturer is not None else None
    if manufacturer_name != requirement.part.manufacturer:
        conflicts.append("DETAILS_MANUFACTURER_MISMATCH")
    pricing_manufacturer_id = (
        selected_product.Manufacturer.Id if selected_product.Manufacturer is not None else None
    )
    details_manufacturer_id = product.Manufacturer.Id if product.Manufacturer is not None else None
    if (
        pricing_manufacturer_id is not None
        and details_manufacturer_id is not None
        and pricing_manufacturer_id != details_manufacturer_id
    ):
        conflicts.append("DETAILS_MANUFACTURER_MISMATCH")
    if product.ManufacturerProductNumber != requirement.part.mpn:
        conflicts.append("DETAILS_MPN_MISMATCH")
    matching = [
        variation
        for variation in product.ProductVariations or []
        if variation.DigiKeyProductNumber == sku
    ]
    if not matching:
        conflicts.append("SKU_DISAGREEMENT")
    elif len(matching) > 1:
        conflicts.append("DETAILS_SKU_AMBIGUOUS")
    variation = matching[0] if len(matching) == 1 else None
    package_name = (
        variation.PackageType.Name
        if variation is not None and variation.PackageType is not None
        else None
    )
    if variation is not None and package_name not in _CUT_TAPE_NAMES:
        conflicts.append("DETAILS_PACKAGE_DISAGREEMENT")
    pricing_package_id = (
        selected_variation.PackageType.Id if selected_variation.PackageType is not None else None
    )
    details_package_id = (
        variation.PackageType.Id
        if variation is not None and variation.PackageType is not None
        else None
    )
    if (
        variation is not None
        and pricing_package_id is not None
        and details_package_id is not None
        and pricing_package_id != details_package_id
    ):
        conflicts.append("DETAILS_PACKAGE_DISAGREEMENT")

    pricing_catalog = _catalog_identity(selected_product.ProductUrl)
    details_catalog = _catalog_identity(product.ProductUrl)
    if (
        pricing_catalog.kind == "VALID"
        and details_catalog.kind == "VALID"
        and pricing_catalog.item_id != details_catalog.item_id
    ):
        catalog_identity: Literal["CONFIRMED", "UNKNOWN", "MALFORMED", "MISMATCH"] = "MISMATCH"
    elif "MALFORMED" in (pricing_catalog.kind, details_catalog.kind):
        catalog_identity = "MALFORMED"
    elif "MISSING" in (pricing_catalog.kind, details_catalog.kind):
        catalog_identity = "UNKNOWN"
    else:
        catalog_identity = "CONFIRMED"
    builder.fields["catalog_identity"] = catalog_identity
    builder.fields["catalog_item_id"] = (
        pricing_catalog.item_id if catalog_identity == "CONFIRMED" else None
    )
    product_url = _digikey_product_url(_evidence_text(product.ProductUrl))
    if product_url is not None:
        builder.fields["product_url"] = product_url
    if catalog_identity == "MISMATCH":
        conflicts.append("CATALOG_IDENTITY_MISMATCH")
    if conflicts:
        return builder.observe("CONFLICT", conflicts)
    if catalog_identity == "MALFORMED":
        return builder.observe("HOLD", ("CATALOG_IDENTITY_MALFORMED",))
    if catalog_identity == "UNKNOWN" or variation is None:
        return builder.observe("HOLD", ("CATALOG_IDENTITY_UNKNOWN",))

    lifecycle_status = _evidence_text(
        product.ProductStatus.Status if product.ProductStatus is not None else None
    )
    builder.fields["lifecycle_status"] = lifecycle_status
    builder.fields["product_discontinued"] = product.Discontinued
    builder.fields["product_end_of_life"] = product.EndOfLife
    builder.fields["pricing_is_discontinued"] = selected_product.IsDiscontinued
    builder.fields["pricing_is_obsolete"] = selected_product.IsObsolete
    builder.fields["pricing_is_end_of_life"] = selected_product.IsEndOfLife
    if _lifecycle_conflict(
        lifecycle_status,
        details_discontinued=product.Discontinued,
        details_end_of_life=product.EndOfLife,
        pricing_discontinued=selected_product.IsDiscontinued,
        pricing_obsolete=selected_product.IsObsolete,
        pricing_end_of_life=selected_product.IsEndOfLife,
    ):
        return builder.observe("HOLD", ("LIFECYCLE_CONFLICT",))

    tiers = _price_tiers(variation.StandardPricing)
    if tiers is None:
        return builder.observe(
            "INVALID_RESPONSE", ("INVALID_RESPONSE",), http_status=details_call.status_code
        )
    product_url = _digikey_product_url(_evidence_text(product.ProductUrl))
    datasheet_url = _https_url(_evidence_text(product.DatasheetUrl))
    if product.DatasheetUrl is not None and datasheet_url is None:
        builder.limitations.append("DATASHEET_URL_UNUSABLE")
    # Complete all potentially failing semantic text normalization before
    # publishing any final variant facts into the observation builder.
    supplier_name = (
        _evidence_text(variation.Supplier.Name) if variation.Supplier is not None else None
    )
    observed_manufacturer = _evidence_text(manufacturer_name)
    observed_mpn = _evidence_text(product.ManufacturerProductNumber)
    manufacturer_lead_weeks = _evidence_text(product.ManufacturerLeadWeeks)
    builder.fields["selected_current_sku"] = sku
    builder.fields["packaging_name"] = package_name
    builder.fields["packaging"] = "CUT_TAPE"
    builder.fields["supplier_name"] = supplier_name
    builder.fields["observed_manufacturer"] = observed_manufacturer
    builder.fields["observed_mpn"] = observed_mpn
    builder.fields["marketplace"] = variation.MarketPlace
    builder.fields["tariff_active"] = variation.TariffActive
    builder.fields["available_quantity"] = variation.QuantityAvailableforPackageType
    builder.fields["standard_package_quantity"] = variation.StandardPackage
    builder.fields["minimum_order_quantity"] = variation.MinimumOrderQuantity
    builder.fields["max_distribution_quantity"] = variation.MaxQuantityForDistribution
    builder.fields["standard_pricing"] = tiers
    builder.fields["manufacturer_lead_weeks"] = manufacturer_lead_weeks
    builder.fields["product_url"] = product_url
    builder.fields["datasheet_url"] = datasheet_url
    reasons = list(builder.reasons)
    if variation.QuantityAvailableforPackageType is None:
        reasons.append("UNKNOWN_QUANTITY")
    elif variation.QuantityAvailableforPackageType == 0:
        reasons.append("ZERO_QUANTITY_AVAILABLE")
    if variation.MinimumOrderQuantity is None:
        reasons.append("UNKNOWN_MOQ")
    if not tiers:
        reasons.append("UNKNOWN_PRICE")
    if variation.TariffActive is None:
        reasons.append("TARIFF_FILTER_UNKNOWN")
    reasons.extend(
        (
            "UNKNOWN_DELIVERY",
            "UNKNOWN_SHIPPING",
            "UNKNOWN_LANDED_COST",
            "UNKNOWN_ORDER_INCREMENT",
        )
    )
    builder.reasons = _dedupe(reasons)
    return builder.observe(selected_variant_outcome(builder.coverage, applied))
