"""Controls for uncovered-inventory-gap resolution through the DigiKey adapter.

The adapter is exercised end to end over ``httpx2.MockTransport`` with invented
synthetic payloads. No production response, credential or commercial value is
copied here, and no network request leaves the process.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import get_args

import httpx2
import pytest
from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from pydantic import ValidationError

from circuit_ci.core.sourcing import (
    InventoryGapV1,
    InventoryRequirementV1,
    ObservationSourceKind,
    SearchObservationV1,
    SourcingReportV1,
)
from circuit_ci.providers.digikey.adapter import resolve_gap
from circuit_ci.providers.digikey.client import DigikeyClient
from circuit_ci.providers.digikey.models import (
    DigikeyGapRequestV1,
    DigikeyObservationV1,
    DigikeyPriceTierV1,
    DigikeyReasonCode,
    DigikeySettings,
    parse_digikey_product_url,
)

MANUFACTURER = "Fixture Manufacturer"
MPN = "FIXTURE-MPN-1"
SKU = "111-ND"
OTHER_SKU = "222-ND"
HISTORICAL_SKU = "FIXTURE-HISTORICAL"
CATALOG_ID = "1234567"
PRODUCT_URL = "https://www.digikey.com/product-detail/en/fixture-parts/FIXTURE-MPN-1/111-ND/1234567"
DATASHEET_URL = "https://www.digikey.com/en/datasheets/fixture.pdf"
LOCALE = {"Site": "US", "Language": "en", "Currency": "USD"}
CUT_TAPE = "Cut Tape (CT)"

_DECIMAL_MARKER = "@@EXACT@@"


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return f"{_DECIMAL_MARKER}{value}{_DECIMAL_MARKER}"
    raise TypeError(f"unsupported synthetic value {type(value)!r}")


def encode(payload: object) -> str:
    """Serialize synthetic payloads while keeping Decimal evidence exact."""
    text = json.dumps(payload, default=_json_default)
    return re.sub(rf'"{_DECIMAL_MARKER}([^"]+){_DECIMAL_MARKER}"', r"\1", text)


def json_response(payload: object, status: int = 200) -> httpx2.Response:
    return httpx2.Response(status, text=encode(payload))


def price_tier(quantity: int, unit: str, total: str | None = None) -> dict[str, object]:
    tier: dict[str, object] = {"BreakQuantity": quantity, "UnitPrice": Decimal(unit)}
    if total is not None:
        tier["TotalPrice"] = Decimal(total)
    return tier


def pricing_variation(**overrides: object) -> dict[str, object]:
    variation: dict[str, object] = {
        "DigiKeyProductNumber": SKU,
        "PackageType": {"Id": 2, "Name": CUT_TAPE},
        "QuantityAvailableforPackageType": 500,
        "MinimumOrderQuantity": 1,
        "MaxQuantityForDistribution": 500,
        "MarketPlace": False,
        "IsTariffActive": False,
        "StandardPricing": [price_tier(1, "0.0123"), price_tier(10, "0.0100")],
    }
    variation.update(overrides)
    return variation


def pricing_product(**overrides: object) -> dict[str, object]:
    product: dict[str, object] = {
        "ManufacturerProductNumber": MPN,
        "Manufacturer": {"Id": 1, "Name": MANUFACTURER},
        "Description": {"ProductDescription": "Fixture connector"},
        "QuantityAvailable": 500,
        "ProductUrl": PRODUCT_URL,
        "OtherNames": [HISTORICAL_SKU],
        "ProductVariations": [pricing_variation()],
    }
    product.update(overrides)
    return product


def pricing_payload(
    *,
    products: list[dict[str, object]] | None = None,
    products_count: int = 1,
    locale: dict[str, str] | None | object = LOCALE,
    filters: dict[str, object] | None | object = {
        "IsInStock": False,
        "ExcludeMarketplace": False,
        "ExcludeTariff": False,
    },
) -> dict[str, object]:
    used: dict[str, object] = {}
    if locale is not _OMIT:
        used["SearchLocale"] = locale
    if filters is not _OMIT:
        used["Filters"] = filters
    return {
        "ProductPricings": [pricing_product()] if products is None else products,
        "ProductsCount": products_count,
        "SettingsUsed": used,
    }


def details_variation(**overrides: object) -> dict[str, object]:
    variation: dict[str, object] = {
        "DigiKeyProductNumber": SKU,
        "PackageType": {"Id": 2, "Name": CUT_TAPE},
        "Supplier": {"Id": 1, "Name": "DigiKey"},
        "StandardPricing": [price_tier(1, "0.0123"), price_tier(10, "0.0100")],
        "MarketPlace": False,
        "TariffActive": False,
        "QuantityAvailableforPackageType": 500,
        "MinimumOrderQuantity": 1,
        "MaxQuantityForDistribution": 500,
        "StandardPackage": 100,
    }
    variation.update(overrides)
    return variation


def details_payload(
    *,
    product: dict[str, object] | None = None,
    locale: dict[str, str] | None | object = LOCALE,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "Product": product
        if product is not None
        else {
            "ManufacturerProductNumber": MPN,
            "Manufacturer": {"Id": 1, "Name": MANUFACTURER},
            "ProductUrl": PRODUCT_URL,
            "DatasheetUrl": DATASHEET_URL,
            "ManufacturerLeadWeeks": "10",
            "ProductStatus": {"Id": 0, "Status": "Active"},
            "ProductVariations": [details_variation()],
        }
    }
    if locale is not _OMIT:
        payload["SearchLocaleUsed"] = locale
    return payload


class _Omit:
    pass


_OMIT = _Omit()


def only_pricing_product(payload: dict[str, object]) -> dict[str, object]:
    products = payload["ProductPricings"]
    assert isinstance(products, list) and products
    product = products[0]
    assert isinstance(product, dict)
    return product


def only_pricing_variation(payload: dict[str, object]) -> dict[str, object]:
    variations = only_pricing_product(payload)["ProductVariations"]
    assert isinstance(variations, list) and variations
    variation = variations[0]
    assert isinstance(variation, dict)
    return variation


def only_details_product(payload: dict[str, object]) -> dict[str, object]:
    product = payload["Product"]
    assert isinstance(product, dict)
    return product


def only_details_variation(payload: dict[str, object]) -> dict[str, object]:
    variations = only_details_product(payload)["ProductVariations"]
    assert isinstance(variations, list) and variations
    variation = variations[0]
    assert isinstance(variation, dict)
    return variation


def token_response() -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"access_token": "fixture-token", "token_type": "Bearer", "expires_in": 300},
    )


@dataclass
class Supplier:
    """Serve synthetic pricing/details payloads and record request order."""

    pricing: object = _OMIT
    details: object = _OMIT
    requests: list[httpx2.Request] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.pricing is _OMIT:
            self.pricing = pricing_payload()
        if self.details is _OMIT:
            self.details = details_payload()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.path == "/v1/oauth2/token":
            return token_response()
        if request.url.path.endswith("/pricing"):
            return self._respond(self.pricing)
        if request.url.path.endswith("/productdetails"):
            return self._respond(self.details)
        raise AssertionError(f"unexpected request path {request.url.path}")

    @staticmethod
    def _respond(value: object) -> httpx2.Response:
        if isinstance(value, httpx2.Response):
            return value
        if isinstance(value, Exception):
            raise value
        return json_response(value)

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    def count(self, suffix: str) -> int:
        return sum(1 for path in self.paths if path.endswith(suffix))


def settings() -> DigikeySettings:
    return DigikeySettings(
        client_id="fixture-client", client_secret="fixture-secret", account_id="fixture-account"
    )


def run(request: DigikeyGapRequestV1, supplier: Supplier) -> DigikeyObservationV1:
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        return resolve_gap(request, client)


def make_gap(
    *,
    uncovered: int = 2,
    manufacturer: str = MANUFACTURER,
    mpn: str = MPN,
    required: int = 2,
    spare: int = 0,
) -> InventoryGapV1:
    allocated = required + spare - uncovered
    assert allocated >= 0
    requirement = InventoryRequirementV1.model_validate(
        {
            "requirement_id": "req-fixture-1",
            "part": {"manufacturer": manufacturer, "mpn": mpn},
            "required_revision": None,
            "required_qty": required,
            "spare_qty": spare,
        }
    )
    return InventoryGapV1(
        requirement=requirement,
        allocated_unit_ids=[f"unit-{index}" for index in range(allocated)],
        uncovered_qty=uncovered,
    )


def make_request(
    *,
    gap: InventoryGapV1 | None = None,
    packaging: str = "CUT_TAPE",
    required_sku: str | None = None,
    historical_sku: str | None = None,
) -> DigikeyGapRequestV1:
    return DigikeyGapRequestV1.model_validate(
        {
            "request_version": "v1",
            "gap": gap if gap is not None else make_gap(),
            "requested_packaging": packaging,
            "required_current_sku": required_sku,
            "historical_sku_hint": historical_sku,
        }
    )


def assert_not_matched(observation: DigikeyObservationV1) -> None:
    assert observation.outcome != "MATCHED"
    assert observation.selected_current_sku is None
    assert observation.packaging is None


# --------------------------------------------------------------------------- controls


def test_zero_inventory_gap_makes_no_http_calls() -> None:
    supplier = Supplier()
    observation = run(make_request(gap=make_gap(uncovered=0, required=1)), supplier)
    assert observation.outcome == "NOT_NEEDED"
    assert observation.uncovered_qty == 0
    assert supplier.requests == []


def test_unsupported_packaging_is_held_without_calls() -> None:
    supplier = Supplier()
    observation = run(make_request(packaging="REEL"), supplier)
    assert observation.outcome == "HOLD"
    assert "PACKAGING_UNSUPPORTED" in observation.reasons
    assert supplier.requests == []


def test_valid_uncovered_gap_requests_pricing_then_details() -> None:
    supplier = Supplier()
    observation = run(make_request(), supplier)
    assert observation.outcome == "MATCHED"
    assert supplier.paths == [
        "/v1/oauth2/token",
        f"/products/v4/search/{MPN}/pricing",
        f"/products/v4/search/{SKU}/productdetails",
    ]
    assert dict(supplier.requests[1].url.params) == {
        "limit": "10",
        "offset": "0",
        "inStock": "false",
        "excludeMarketplace": "false",
        "excludeTariff": "false",
    }
    assert observation.endpoint_provenance == [
        "OAUTH2_TOKEN",
        "PRODUCT_PRICING",
        "PRODUCT_DETAILS",
    ]


def test_supported_exact_sku_binds_pricing_and_details_identity() -> None:
    observation = run(make_request(), Supplier())
    assert observation.outcome == "MATCHED"
    assert observation.requirement_id == "req-fixture-1"
    assert observation.uncovered_qty == 2
    assert observation.manufacturer == MANUFACTURER
    assert observation.mpn == MPN
    assert observation.selected_current_sku == SKU
    assert observation.packaging == "CUT_TAPE"
    assert observation.packaging_name == CUT_TAPE
    assert observation.provider == "DigiKey"
    assert observation.supplier_name == "DigiKey"
    assert observation.observed_manufacturer == MANUFACTURER
    assert observation.observed_mpn == MPN
    assert observation.marketplace is False
    assert observation.tariff_active is False
    assert (observation.region, observation.language, observation.currency) == ("US", "en", "USD")
    assert observation.available_quantity == 500
    assert observation.standard_package_quantity == 100
    assert observation.minimum_order_quantity == 1
    assert observation.max_distribution_quantity == 500
    assert [(tier.break_quantity, tier.unit_price) for tier in observation.standard_pricing] == [
        (1, Decimal("0.0123")),
        (10, Decimal("0.0100")),
    ]
    assert observation.lifecycle_status == "Active"
    assert observation.manufacturer_lead_weeks == "10"
    assert observation.product_url == PRODUCT_URL
    assert observation.datasheet_url == DATASHEET_URL
    assert observation.requested_filters.is_in_stock is False
    assert observation.applied_filters.is_in_stock is False
    assert observation.coverage == "COMPLETE"
    assert observation.transport_mode == "MOCK"
    assert observation.live_procurement_qualified is False
    assert observation.physical_fit == "UNVERIFIED"
    assert observation.observed_at.tzinfo is not None


def test_wrong_manufacturer_with_identical_mpn_is_rejected() -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["Manufacturer"] = {"Id": 9, "Name": "Other Manufacturer"}
    observation = run(make_request(), Supplier(pricing=pricing))
    assert_not_matched(observation)
    assert observation.outcome == "MISMATCH"


def test_similar_mpn_with_another_suffix_is_rejected() -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["ManufacturerProductNumber"] = MPN + "0"
    observation = run(make_request(), Supplier(pricing=pricing))
    assert_not_matched(observation)
    assert observation.outcome == "MISMATCH"


def test_wrong_package_is_rejected() -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["PackageType"] = {"Id": 3, "Name": "Tape & Reel (TR)"}
    observation = run(make_request(), Supplier(pricing=pricing))
    assert_not_matched(observation)
    assert observation.outcome == "MISMATCH"
    assert "PACKAGING_MISMATCH" in observation.reasons


def test_historical_sku_in_other_names_never_becomes_current_sku() -> None:
    request = make_request(historical_sku=HISTORICAL_SKU)
    observation = run(request, Supplier())
    assert observation.outcome == "MATCHED"
    assert observation.selected_current_sku == SKU
    assert observation.historical_alias_evidence == "OBSERVED"

    missing_sku = pricing_payload()
    only_pricing_variation(missing_sku)["DigiKeyProductNumber"] = None
    held = run(request, Supplier(pricing=missing_sku, details=details_payload()))
    assert_not_matched(held)
    assert held.historical_alias_evidence == "OBSERVED"
    assert held.outcome == "HOLD"
    assert "CURRENT_SKU_MISSING" in held.reasons


def test_explicit_required_sku_mismatch_is_rejected() -> None:
    observation = run(make_request(required_sku=OTHER_SKU), Supplier())
    assert_not_matched(observation)
    assert observation.outcome == "MISMATCH"
    assert "REQUIRED_SKU_MISMATCH" in observation.reasons


def test_multiple_eligible_variations_are_ambiguous() -> None:
    pricing = pricing_payload()
    first = only_pricing_variation(pricing)
    second = copy.deepcopy(first)
    second["DigiKeyProductNumber"] = OTHER_SKU
    only_pricing_product(pricing)["ProductVariations"] = [first, second]
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert_not_matched(observation)
    assert observation.outcome == "AMBIGUOUS"
    assert "MULTIPLE_ELIGIBLE_VARIATIONS" in observation.reasons
    assert supplier.count("/productdetails") == 0


def test_pricing_details_sku_disagreement_is_rejected() -> None:
    details = details_payload()
    only_details_variation(details)["DigiKeyProductNumber"] = OTHER_SKU
    observation = run(make_request(), Supplier(details=details))
    assert_not_matched(observation)
    assert observation.outcome == "CONFLICT"
    assert "SKU_DISAGREEMENT" in observation.reasons


def test_pricing_details_catalog_identity_disagreement_is_rejected() -> None:
    details = details_payload()
    only_details_product(details)["ProductUrl"] = (
        "https://www.digikey.com/product-detail/en/fixture-parts/FIXTURE-MPN-1/111-ND/7654321"
    )
    observation = run(make_request(), Supplier(details=details))
    assert_not_matched(observation)
    assert observation.outcome == "CONFLICT"
    assert "CATALOG_IDENTITY_MISMATCH" in observation.reasons


def test_wrong_returned_pricing_locale_is_held() -> None:
    pricing = pricing_payload(locale={"Site": "DE", "Language": "de", "Currency": "EUR"})
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert observation.outcome == "HOLD"
    assert "LOCALE_MISMATCH" in observation.reasons
    assert (observation.region, observation.currency) == ("DE", "EUR")
    assert supplier.count("/productdetails") == 0


def test_missing_returned_pricing_locale_is_held() -> None:
    observation = run(make_request(), Supplier(pricing=pricing_payload(locale=None)))
    assert observation.outcome == "HOLD"
    assert "LOCALE_UNKNOWN" in observation.reasons


def test_wrong_returned_details_locale_is_held() -> None:
    details = details_payload(locale={"Site": "GB", "Language": "en", "Currency": "GBP"})
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert "DETAILS_LOCALE_MISMATCH" in observation.reasons


def test_omitted_false_valued_filters_remain_unknown() -> None:
    pricing = pricing_payload(filters=None)
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.applied_filters.is_in_stock is None
    assert observation.applied_filters.exclude_marketplace is None
    assert observation.applied_filters.exclude_tariff is None
    assert "APPLIED_FILTER_UNKNOWN" in observation.reasons
    assert "TARIFF_FILTER_UNKNOWN" in observation.reasons
    assert observation.outcome == "MATCHED"


def test_explicit_applied_filter_disagreement_is_preserved() -> None:
    pricing = pricing_payload(filters={"IsInStock": True, "ExcludeMarketplace": False})
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.requested_filters.is_in_stock is False
    assert observation.applied_filters.is_in_stock is True
    assert "APPLIED_FILTER_CONFLICT" in observation.reasons
    assert observation.outcome == "HOLD"


def test_tariff_filter_unavailable_is_never_a_qualified_exclusion() -> None:
    pricing = pricing_payload(filters={"IsInStock": False, "ExcludeMarketplace": False})
    details = details_payload()
    del only_details_variation(details)["TariffActive"]
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.applied_filters.exclude_tariff is None
    assert observation.tariff_active is None
    assert "TARIFF_FILTER_UNKNOWN" in observation.reasons
    assert observation.outcome == "MATCHED"


def test_incomplete_coverage_cannot_qualify_complete_search() -> None:
    pricing = pricing_payload(products_count=25)
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert observation.outcome == "HOLD"
    assert observation.coverage == "LIMITED"
    assert "COVERAGE_LIMITED" in observation.reasons
    assert "PRICING_TRUNCATED" in observation.coverage_limitations
    assert supplier.count("/productdetails") == 1


def test_http_200_empty_result_is_no_match_not_zero_stock() -> None:
    supplier = Supplier(pricing=pricing_payload(products=[], products_count=0))
    observation = run(make_request(), supplier)
    assert observation.outcome == "NO_MATCH"
    assert "EMPTY_SEARCH" in observation.reasons
    assert observation.available_quantity is None
    assert supplier.count("/productdetails") == 0


def test_explicit_zero_stock_is_preserved() -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["QuantityAvailableforPackageType"] = 0
    details = details_payload()
    only_details_variation(details)["QuantityAvailableforPackageType"] = 0
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "MATCHED"
    assert observation.available_quantity == 0
    assert "ZERO_QUANTITY_AVAILABLE" in observation.reasons


def test_missing_moq_stock_and_price_remain_unknown() -> None:
    pricing = pricing_payload()
    variation = only_pricing_variation(pricing)
    for key in ("MinimumOrderQuantity", "QuantityAvailableforPackageType", "StandardPricing"):
        del variation[key]
    details = details_payload()
    details_variation = only_details_variation(details)
    for key in ("MinimumOrderQuantity", "QuantityAvailableforPackageType", "StandardPricing"):
        del details_variation[key]
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "MATCHED"
    assert observation.minimum_order_quantity is None
    assert observation.available_quantity is None
    assert observation.standard_pricing == []
    assert "UNKNOWN_MOQ" in observation.reasons
    assert "UNKNOWN_QUANTITY" in observation.reasons
    assert "UNKNOWN_PRICE" in observation.reasons


def test_sub_cent_price_is_exact_decimal() -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["StandardPricing"] = [
        price_tier(1, "0.0012", "0.0012"),
        price_tier(1000, "0.0009"),
    ]
    details = details_payload()
    only_details_variation(details)["StandardPricing"] = [
        price_tier(1, "0.0012", "0.0012"),
        price_tier(1000, "0.0009"),
    ]
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "MATCHED"
    assert [tier.unit_price for tier in observation.standard_pricing] == [
        Decimal("0.0012"),
        Decimal("0.0009"),
    ]
    assert observation.standard_pricing[0].total_price == Decimal("0.0012")


@pytest.mark.parametrize(
    "break_quantity",
    [-1, True, "10", 0],
)
def test_invalid_nested_consumed_fields_are_rejected(break_quantity: object) -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["StandardPricing"] = [
        {"BreakQuantity": break_quantity, "UnitPrice": Decimal("0.5")}
    ]
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "INVALID_RESPONSE"
    assert "INVALID_RESPONSE" in observation.reasons


def test_429_outcome_preserves_retry_after_and_does_not_retry() -> None:
    supplier = Supplier(pricing=httpx2.Response(429, headers={"Retry-After": "9"}))
    observation = run(make_request(), supplier)
    assert observation.outcome == "RATE_LIMITED"
    assert observation.retry_after_seconds == 9
    assert supplier.count("/pricing") == 1
    assert supplier.count("/productdetails") == 0


@pytest.mark.parametrize(
    ("details", "outcome"),
    [
        (httpx2.Response(403), "FORBIDDEN"),
        (httpx2.Response(404), "NOT_FOUND"),
        (httpx2.ReadTimeout("read timed out"), "TIMEOUT"),
        (httpx2.ConnectError("connection failed"), "UNAVAILABLE"),
    ],
)
def test_distinct_details_failures_have_distinct_outcomes(details: object, outcome: str) -> None:
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == outcome
    assert_not_matched(observation)


def test_missing_delivery_and_landed_cost_evidence_remains_unknown() -> None:
    observation = run(make_request(), Supplier())
    assert observation.outcome == "MATCHED"
    assert observation.committed_delivery_date is None
    assert observation.shipping_cost is None
    assert observation.tax_cost is None
    assert observation.landed_cost is None
    assert observation.order_increment is None
    for reason in (
        "UNKNOWN_DELIVERY",
        "UNKNOWN_SHIPPING",
        "UNKNOWN_LANDED_COST",
        "UNKNOWN_ORDER_INCREMENT",
    ):
        assert reason in observation.reasons


def test_mock_transport_result_is_never_production_evidence() -> None:
    observation = run(make_request(), Supplier())
    assert observation.transport_mode == "MOCK"
    assert observation.live_procurement_qualified is False
    assert observation.physical_fit == "UNVERIFIED"


def test_seven_a_offline_contract_is_unchanged() -> None:
    assert get_args(ObservationSourceKind) == ("CATALOG_SNAPSHOT", "SYNTHETIC_DIRECT")
    assert SourcingReportV1.model_fields["live_procurement_qualified"].default is False
    assert SearchObservationV1.model_fields["source_kind"] is not None
    assert not issubclass(DigikeyObservationV1, SearchObservationV1)


def test_indeterminate_coverage_cannot_qualify_complete_search() -> None:
    pricing = pricing_payload()
    del pricing["ProductsCount"]
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert observation.coverage == "UNKNOWN"
    assert "COVERAGE_UNKNOWN" in observation.reasons
    assert "PRICING_COUNT_UNKNOWN" in observation.coverage_limitations


def test_catalog_identity_unknown_holds_instead_of_matching() -> None:
    details = details_payload()
    only_details_product(details)["ProductUrl"] = None
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert "CATALOG_IDENTITY_UNKNOWN" in observation.reasons
    assert observation.selected_current_sku is None


@pytest.mark.parametrize(
    ("removed", "reason"),
    [
        ("Manufacturer", "MANUFACTURER_MISSING"),
        ("ManufacturerProductNumber", "MPN_MISSING"),
    ],
)
def test_missing_pricing_identity_is_missing_evidence(removed: str, reason: str) -> None:
    pricing = pricing_payload()
    del only_pricing_product(pricing)[removed]
    observation = run(make_request(), Supplier(pricing=pricing))
    # R2-H: a missing identity field means the record could belong to the
    # requested part, so the adapter must not claim an exhaustive negative.
    assert observation.outcome == "HOLD"
    assert reason in observation.reasons


def test_missing_package_evidence_is_held() -> None:
    pricing = pricing_payload()
    del only_pricing_variation(pricing)["PackageType"]
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert "PACKAGING_MISSING" in observation.reasons


def test_duplicate_price_break_quantities_are_rejected() -> None:
    details = details_payload()
    only_details_variation(details)["StandardPricing"] = [
        price_tier(10, "0.0100"),
        price_tier(10, "0.0090"),
    ]
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "INVALID_RESPONSE"
    assert "INVALID_RESPONSE" in observation.reasons


def test_non_https_product_url_cannot_establish_catalog_identity() -> None:
    details = details_payload()
    only_details_product(details)["ProductUrl"] = PRODUCT_URL.replace("https://", "http://")
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert "CATALOG_IDENTITY_MALFORMED" in observation.reasons


# --------------------------------------------------------------------------- R1 controls


def test_contradictory_product_count_is_invalid() -> None:
    pricing = pricing_payload(
        products=[pricing_product(), pricing_product(ManufacturerProductNumber=MPN + "-B")],
        products_count=1,
    )
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert observation.outcome == "INVALID_RESPONSE"
    assert supplier.count("/productdetails") == 0


def test_pricing_page_larger_than_the_limit_is_invalid() -> None:
    products = [pricing_product(ManufacturerProductNumber=f"{MPN}-{index}") for index in range(11)]
    supplier = Supplier(pricing=pricing_payload(products=products, products_count=11))
    observation = run(make_request(), supplier)
    assert observation.outcome == "INVALID_RESPONSE"
    assert supplier.count("/productdetails") == 0


def test_empty_result_with_unknown_count_is_not_exhaustive_absence() -> None:
    pricing = pricing_payload(products=[], products_count=0)
    del pricing["ProductsCount"]
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert observation.coverage == "UNKNOWN"
    assert observation.available_quantity is None


@pytest.mark.parametrize(
    "url",
    [
        "https://[::1",
        "https://user@www.digikey.com/product-detail/en/x/1/111-ND/1234567",
        "https://www.digikey.com:8443/product-detail/en/x/1/111-ND/1234567",
        "https://www.digikey.com/product/1234567",
        "https://www.digikey.com/product-detail/en/x/1/111-ND/١٢٣",
        "https://www.digikey.com/product-detail/en/x/1/111-ND/0",
    ],
)
def test_malformed_catalog_urls_are_typed(url: str) -> None:
    details = details_payload()
    only_details_product(details)["ProductUrl"] = url
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert "CATALOG_IDENTITY_MALFORMED" in observation.reasons
    assert observation.catalog_identity == "MALFORMED"


def test_padded_provider_sku_is_rejected_before_details() -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["DigiKeyProductNumber"] = f" {SKU}"
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert observation.outcome == "HOLD"
    assert "INVALID_SKU" in observation.reasons
    assert supplier.count("/productdetails") == 0


def test_pricing_lifecycle_evidence_is_separately_attributed() -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["IsDiscontinued"] = False
    only_pricing_product(pricing)["IsObsolete"] = False
    details = details_payload()
    only_details_product(details)["Discontinued"] = False
    only_details_product(details)["EndOfLife"] = False
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "MATCHED"
    assert observation.product_discontinued is False
    assert observation.product_end_of_life is False
    assert observation.pricing_is_discontinued is False
    assert observation.pricing_is_obsolete is False


def test_contradictory_lifecycle_evidence_is_held() -> None:
    details = details_payload()
    only_details_product(details)["ProductStatus"] = {"Id": 0, "Status": "Active"}
    only_details_product(details)["EndOfLife"] = True
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert "LIFECYCLE_CONFLICT" in observation.reasons
    assert observation.lifecycle_status == "Active"
    assert observation.product_end_of_life is True


def test_duplicate_pricing_endpoint_price_breaks_are_rejected() -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["StandardPricing"] = [
        price_tier(10, "0.0100"),
        price_tier(10, "0.0090"),
    ]
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert observation.outcome == "INVALID_RESPONSE"
    assert supplier.count("/productdetails") == 0


def matched_observation() -> DigikeyObservationV1:
    observation = run(make_request(), Supplier())
    assert observation.outcome == "MATCHED"
    return observation


def test_valid_matched_observation_serializes_and_revalidates() -> None:
    observation = matched_observation()
    assert DigikeyObservationV1.model_validate(observation.model_dump()) == observation
    # JSON mode keeps exact Decimal evidence as strings rather than lossy
    # binary floats. R2-J: strict JSON ingress accepts the canonical decimal
    # string form for normalized observation money fields only.
    encoded = observation.model_dump_json()
    assert '"unit_price":"0.0123"' in encoded
    assert DigikeyObservationV1.model_validate_json(encoded) == observation


_MATCHED_MUTATIONS: list[tuple[str, object]] = [
    ("uncovered_qty", 0),
    ("requested_packaging", "REEL"),
    ("packaging_name", "Tape & Reel (TR)"),
    ("observed_manufacturer", "Other Manufacturer"),
    ("observed_mpn", "OTHER-MPN"),
    ("details_requested_sku", OTHER_SKU),
    ("required_current_sku", OTHER_SKU),
    ("region", "DE"),
    ("language", "de"),
    ("currency", "EUR"),
    ("coverage", "LIMITED"),
    ("catalog_identity", "UNKNOWN"),
    ("catalog_item_id", None),
    ("endpoint_provenance", ["OAUTH2_TOKEN", "PRODUCT_PRICING"]),
    ("reasons", ["SKU_DISAGREEMENT"]),
]


@pytest.mark.parametrize(("field_name", "value"), _MATCHED_MUTATIONS)
def test_matched_invariants_reject_contradictions(field_name: str, value: object) -> None:
    payload = matched_observation().model_dump()
    payload[field_name] = value
    with pytest.raises(ValidationError):
        DigikeyObservationV1.model_validate(payload)


def test_alias_on_an_unrelated_product_is_not_attributed() -> None:
    pricing = pricing_payload()
    exact = only_pricing_product(pricing)
    exact["OtherNames"] = []
    unrelated = pricing_product(
        Manufacturer={"Id": 2, "Name": "Other Manufacturer"},
        OtherNames=[HISTORICAL_SKU],
        ProductVariations=[pricing_variation(DigiKeyProductNumber=OTHER_SKU)],
    )
    pricing["ProductPricings"] = [exact, unrelated]
    pricing["ProductsCount"] = 2
    observation = run(make_request(historical_sku=HISTORICAL_SKU), Supplier(pricing=pricing))
    assert observation.outcome == "MATCHED"
    assert observation.historical_alias_evidence == "NOT_OBSERVED"


def test_ambiguous_identity_products_cannot_establish_alias_evidence() -> None:
    pricing = pricing_payload()
    first = pricing_product(OtherNames=[HISTORICAL_SKU])
    second = pricing_product(OtherNames=[])
    pricing["ProductPricings"] = [first, second]
    pricing["ProductsCount"] = 2
    observation = run(make_request(historical_sku=HISTORICAL_SKU), Supplier(pricing=pricing))
    assert observation.outcome == "AMBIGUOUS"
    assert observation.historical_alias_evidence == "UNKNOWN"


def test_quota_exhaustion_persists_across_requirements_on_one_client() -> None:
    response = httpx2.Response(
        200,
        text=encode(pricing_payload(products=[], products_count=0)),
        headers={"X-RateLimit-Remaining": "0"},
    )
    supplier = Supplier(pricing=response)
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        first = resolve_gap(make_request(), client)
        second = resolve_gap(make_request(), client)
    assert first.outcome == "NO_MATCH"
    assert second.outcome == "QUOTA_EXHAUSTED"
    assert supplier.count("/pricing") == 1


def test_explicit_required_sku_matching_the_variation_is_accepted() -> None:
    observation = run(make_request(required_sku=SKU), Supplier())
    assert observation.outcome == "MATCHED"
    assert observation.selected_current_sku == SKU
    assert observation.required_current_sku == SKU


def test_pricing_failure_endpoint_provenance_is_retained() -> None:
    observation = run(make_request(), Supplier(pricing=httpx2.Response(403)))
    assert observation.outcome == "FORBIDDEN"
    assert observation.endpoint_provenance == ["OAUTH2_TOKEN", "PRODUCT_PRICING"]


def test_details_failure_endpoint_provenance_is_retained() -> None:
    observation = run(make_request(), Supplier(details=httpx2.Response(403)))
    assert observation.outcome == "FORBIDDEN"
    assert observation.endpoint_provenance == [
        "OAUTH2_TOKEN",
        "PRODUCT_PRICING",
        "PRODUCT_DETAILS",
    ]


def test_cached_token_reuse_does_not_invent_oauth_provenance() -> None:
    supplier = Supplier()
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        client.fetch_pricing(MPN, client.new_budget())
        observation = resolve_gap(make_request(), client)
    assert observation.outcome == "MATCHED"
    assert observation.endpoint_provenance == ["PRODUCT_PRICING", "PRODUCT_DETAILS"]


def test_quota_evidence_is_preserved_in_the_observation() -> None:
    supplier = Supplier(
        pricing=httpx2.Response(
            429,
            headers={
                "Retry-After": "9",
                "X-RateLimit-Limit": "1000",
                "X-RateLimit-Remaining": "0",
            },
        )
    )
    observation = run(make_request(), supplier)
    assert observation.outcome == "RATE_LIMITED"
    assert observation.retry_after_seconds == 9
    evidence = observation.quota_evidence[-1]
    assert (evidence.rate_limit, evidence.rate_remaining, evidence.retry_after) == (
        1000,
        0,
        9,
    )


def test_unsafe_wire_logging_is_a_typed_outcome(
    caplog: pytest.LogCaptureFixture,
) -> None:
    supplier = Supplier()
    with caplog.at_level(logging.DEBUG, logger="httpcore2.connection"):
        observation = run(make_request(), supplier)
    assert observation.outcome == "UNAVAILABLE"
    assert "UNSAFE_WIRE_LOGGING" in observation.reasons
    assert supplier.requests == []


# --------------------------------------------------------------------------- properties

_MUTATED_TEXT = st.text(min_size=1, max_size=24).filter(lambda value: value.strip() == value)


@hypothesis_settings(max_examples=25, deadline=None)
@given(st.text(min_size=1, max_size=24).filter(lambda value: value != MANUFACTURER))
def test_mutated_manufacturer_never_matches(mutated: str) -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["Manufacturer"] = {"Id": 1, "Name": mutated}
    assert_not_matched(run(make_request(), Supplier(pricing=pricing)))


@hypothesis_settings(max_examples=25, deadline=None)
@given(st.text(min_size=1, max_size=24).filter(lambda value: value != MPN))
def test_mutated_full_mpn_never_matches(mutated: str) -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["ManufacturerProductNumber"] = mutated
    assert_not_matched(run(make_request(), Supplier(pricing=pricing)))


@hypothesis_settings(max_examples=25, deadline=None)
@given(st.text(min_size=1, max_size=24).filter(lambda value: value not in (CUT_TAPE, "Cut Tape")))
def test_mutated_package_name_never_matches(mutated: str) -> None:
    pricing = pricing_payload()
    only_pricing_variation(pricing)["PackageType"] = {"Id": 2, "Name": mutated}
    assert_not_matched(run(make_request(), Supplier(pricing=pricing)))


@hypothesis_settings(max_examples=25, deadline=None)
@given(_MUTATED_TEXT.filter(lambda value: value != SKU))
def test_mutated_explicit_required_sku_never_matches(mutated: str) -> None:
    assert_not_matched(run(make_request(required_sku=mutated), Supplier()))


# --------------------------------------------------------------------------- R2 regression contracts


def test_r2e_same_sku_conflict_across_products_is_not_selected() -> None:
    bad = pricing_product(
        Manufacturer={"Id": 2, "Name": "Other Manufacturer"},
        ProductVariations=[pricing_variation(PackageType={"Id": 3, "Name": "Tape & Reel (TR)"})],
    )
    pricing = pricing_payload(products=[pricing_product(), bad], products_count=2)
    observation = run(make_request(required_sku=SKU), Supplier(pricing=pricing))
    assert observation.outcome != "MATCHED"
    assert observation.selected_current_sku is None


def test_r2f_catalog_dot_segment_is_rejected() -> None:
    bad = PRODUCT_URL.rsplit("/", 1)[0] + "/../" + CATALOG_ID
    pricing = pricing_payload()
    only_pricing_product(pricing)["ProductUrl"] = bad
    details = details_payload()
    only_details_product(details)["ProductUrl"] = bad
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome != "MATCHED"
    assert observation.catalog_identity != "CONFIRMED"


def test_r2g_pricing_end_of_life_is_preserved_and_conflicts_active_status() -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["IsEndOfLife"] = True
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert "LIFECYCLE_CONFLICT" in observation.reasons
    assert observation.pricing_is_end_of_life is True


def test_r2h_incomplete_empty_search_is_not_exhaustive_negative() -> None:
    pricing = pricing_payload(
        products=[],
        products_count=0,
        filters={"IsInStock": True, "ExcludeMarketplace": False, "ExcludeTariff": False},
    )
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert observation.available_quantity is None


def test_r2i_observation_rejects_quota_for_unattempted_endpoint() -> None:
    payload = matched_observation().model_dump()
    payload["endpoint_provenance"] = ["PRODUCT_PRICING", "PRODUCT_DETAILS"]
    payload["quota_evidence"].append({"operation": "OAUTH2_TOKEN", "rate_remaining": 1})
    with pytest.raises(ValidationError):
        DigikeyObservationV1.model_validate(payload)


def test_r2j_observation_json_roundtrip_preserves_decimal() -> None:
    observation = matched_observation()
    encoded = observation.model_dump_json()
    restored = DigikeyObservationV1.model_validate_json(encoded)
    assert restored == observation
    assert restored.standard_pricing[0].unit_price == Decimal("0.0123")


# --------------------------------------------------------------------------- R3 regression contracts


def test_r3c_cross_endpoint_manufacturer_id_conflict() -> None:
    details = details_payload()
    only_details_product(details)["Manufacturer"] = {"Id": 99, "Name": MANUFACTURER}
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome != "MATCHED"


def test_r3e_missing_identity_not_exhaustive_blank_manufacturer() -> None:
    pricing = pricing_payload(
        products=[pricing_product(Manufacturer={"Name": " "})], products_count=1
    )
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"


def test_r3e_absent_variation_collection_not_exhaustive() -> None:
    wrong_variation = pricing_variation(
        DigiKeyProductNumber=OTHER_SKU, PackageType={"Id": 3, "Name": "Tape & Reel (TR)"}
    )
    products = [
        pricing_product(ProductVariations=None),
        pricing_product(ProductVariations=[wrong_variation]),
    ]
    observation = run(
        make_request(),
        Supplier(pricing=pricing_payload(products=products, products_count=len(products))),
    )
    assert observation.outcome == "HOLD"


def test_r3h_malformed_product_detail_path_rejected() -> None:
    for url in [
        "https://www.digikey.com/product-detail/not-a-locale/fixture-parts/FIXTURE-MPN-1/111-ND/1234567",
        "https://www.digikey.com/product-detail/en/fixture-parts/FIXTURE-MPN-1/111-ND/extra/1234567",
    ]:
        assert parse_digikey_product_url(url).kind == "MALFORMED"


def test_r3f_observation_decimal_roundtrip_canonical() -> None:
    observation = matched_observation()
    payload = observation.model_dump()
    payload["standard_pricing"][0]["unit_price"] = Decimal("1E-8")
    payload["standard_pricing"][0]["total_price"] = Decimal("1.0E-7")
    rebuilt = DigikeyObservationV1.model_validate(payload)
    restored = DigikeyObservationV1.model_validate_json(rebuilt.model_dump_json())
    assert restored == rebuilt
    assert restored.standard_pricing[0].unit_price.as_tuple() == Decimal("1E-8").as_tuple()


def test_r3f_python_mapping_cannot_enable_json_coercion() -> None:
    with pytest.raises(ValidationError):
        DigikeyPriceTierV1.model_validate(
            {"break_quantity": 1, "unit_price": "0.0123"}, context={"_json_mode": True}
        )


def test_r3j_padded_active_status_conflict_held() -> None:
    pricing = pricing_payload()
    only_pricing_product(pricing)["IsEndOfLife"] = True
    details = details_payload()
    only_details_product(details)["ProductStatus"] = {"Id": 0, "Status": " Active "}
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "HOLD"
    assert "LIFECYCLE_CONFLICT" in observation.reasons


def test_r3j_unusable_provider_text_typed_invalid_response() -> None:
    details = details_payload()
    only_details_variation(details)["Supplier"] = {"Name": "\ud800"}
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "INVALID_RESPONSE"


def test_r3i_adapter_retains_received_status_for_invalid_json() -> None:
    response = httpx2.Response(200, text="{", headers={"X-RateLimit-Remaining": "3"})
    observation = run(make_request(), Supplier(pricing=response))
    assert observation.outcome == "INVALID_RESPONSE"
    assert observation.http_status == 200


@pytest.mark.parametrize(
    "reason",
    [
        "UNAUTHORIZED",
        "RATE_LIMITED",
        "TIMEOUT",
        "EMPTY_SEARCH",
        "CURRENT_SKU_MISSING",
        "CATALOG_IDENTITY_UNKNOWN",
        "DETAILS_NOT_FOUND",
        "COVERAGE_LIMITED",
    ],
)
def test_r3d_match_rejects_fatal_or_contradictory_reason(reason: str) -> None:
    payload = matched_observation().model_dump()
    payload["reasons"].append(reason)
    with pytest.raises(ValidationError):
        DigikeyObservationV1.model_validate(payload)


@pytest.mark.parametrize(
    "mutation",
    [
        "reordered_provenance",
        "duplicate_provenance",
        "invalid_current_sku",
        "unknown_filters_no_reasons",
        "wrong_locale_negative",
        "no_pricing_provenance",
        "unrelated_failure_reason",
        "not_needed_selected_package",
        "negative_selected_moq",
        "offline_status",
        "procurement_evidence_on_conflict",
    ],
)
def test_r3d_observation_ingress_semantics(mutation: str) -> None:
    payload = matched_observation().model_dump()
    if mutation == "reordered_provenance":
        payload["endpoint_provenance"] = ["PRODUCT_DETAILS", "PRODUCT_PRICING", "OAUTH2_TOKEN"]
    elif mutation == "duplicate_provenance":
        payload["endpoint_provenance"].append("PRODUCT_DETAILS")
    elif mutation == "invalid_current_sku":
        payload.update(selected_current_sku="../x", details_requested_sku="../x")
    elif mutation in {
        "unknown_filters_no_reasons",
        "wrong_locale_negative",
        "no_pricing_provenance",
        "negative_selected_moq",
    }:
        payload = run(
            make_request(), Supplier(pricing=pricing_payload(products=[], products_count=0))
        ).model_dump()
        if mutation == "unknown_filters_no_reasons":
            payload["applied_filters"] = {
                "is_in_stock": None,
                "exclude_marketplace": None,
                "exclude_tariff": None,
            }
        elif mutation == "wrong_locale_negative":
            payload["region"] = "CA"
        elif mutation == "no_pricing_provenance":
            payload["endpoint_provenance"] = []
            payload["quota_evidence"] = []
        else:
            payload["minimum_order_quantity"] = 1
    elif mutation == "unrelated_failure_reason":
        payload["outcome"] = "UNAUTHORIZED"
        payload["reasons"] = ["UNKNOWN_PRICE"]
    elif mutation == "not_needed_selected_package":
        payload = {
            k: payload[k]
            for k in (
                "requirement_id",
                "manufacturer",
                "mpn",
                "requested_packaging",
                "observed_at",
                "transport_mode",
            )
        }
        payload.update(outcome="NOT_NEEDED", uncovered_qty=0, standard_package_quantity=100)
    elif mutation == "offline_status":
        payload = {
            k: payload[k]
            for k in ("requirement_id", "manufacturer", "mpn", "requested_packaging", "observed_at")
        }
        payload.update(outcome="HOLD", uncovered_qty=1, transport_mode="OFFLINE", http_status=200)
    else:
        payload["outcome"] = "CONFLICT"
        payload["reasons"] = ["DETAILS_MANUFACTURER_MISMATCH"]
    with pytest.raises(ValidationError):
        DigikeyObservationV1.model_validate(payload)


@pytest.mark.parametrize(
    "mutation", ["fatal_reason", "unknown_negative_filter", "provenance_order"]
)
def test_r3d_json_ingress_semantics(mutation: str) -> None:
    if mutation == "unknown_negative_filter":
        observation = run(
            make_request(), Supplier(pricing=pricing_payload(products=[], products_count=0))
        )
        payload = json.loads(observation.model_dump_json())
        payload["applied_filters"]["exclude_tariff"] = None
    else:
        payload = json.loads(matched_observation().model_dump_json())
        if mutation == "fatal_reason":
            payload["reasons"].append("RATE_LIMITED")
        else:
            payload["endpoint_provenance"].reverse()
    with pytest.raises(ValidationError):
        DigikeyObservationV1.model_validate_json(json.dumps(payload))


# Classify the public reason population independently of the validator's
# implementation. Every other reason must be rejected through both ingress paths.
_R4_MATCH_COMPATIBLE_REASONS = {
    "UNKNOWN_PRICE",
    "UNKNOWN_QUANTITY",
    "UNKNOWN_MOQ",
    "UNKNOWN_DELIVERY",
    "UNKNOWN_SHIPPING",
    "UNKNOWN_LANDED_COST",
    "UNKNOWN_ORDER_INCREMENT",
    "ZERO_QUANTITY_AVAILABLE",
    "APPLIED_FILTER_UNKNOWN",
    "TARIFF_FILTER_UNKNOWN",
}


def test_r4a_matched_reason_code_population_is_classified() -> None:
    from circuit_ci.providers.digikey.models import _MATCH_INCOMPATIBLE_REASONS

    assert (
        set(get_args(DigikeyReasonCode))
        == _MATCH_INCOMPATIBLE_REASONS | _R4_MATCH_COMPATIBLE_REASONS
    )
    assert _MATCH_INCOMPATIBLE_REASONS.isdisjoint(_R4_MATCH_COMPATIBLE_REASONS)


@pytest.mark.parametrize(
    "reason", sorted(set(get_args(DigikeyReasonCode)) - _R4_MATCH_COMPATIBLE_REASONS)
)
@pytest.mark.parametrize("json_mode", [False, True])
def test_r4_matched_rejects_every_incompatible_reason(reason: str, json_mode: bool) -> None:
    observation = matched_observation()
    payload = json.loads(observation.model_dump_json()) if json_mode else observation.model_dump()
    payload["reasons"].append(reason)
    with pytest.raises(ValueError):
        if json_mode:
            DigikeyObservationV1.model_validate_json(json.dumps(payload))
        else:
            DigikeyObservationV1.model_validate(payload)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("not_needed", [False, True])
@pytest.mark.parametrize(
    "mutation",
    [
        {"selected_current_sku": SKU, "packaging": "CUT_TAPE", "packaging_name": CUT_TAPE},
        {"details_requested_sku": SKU},
        {"supplier_name": "Fixture Supplier"},
        {"observed_manufacturer": MANUFACTURER},
        {"observed_mpn": MPN},
        {"marketplace": False},
        {"tariff_active": False},
        {"region": "US"},
        {"language": "en"},
        {"currency": "USD"},
        {"available_quantity": 0},
        {"standard_package_quantity": 1},
        {"minimum_order_quantity": 1},
        {"max_distribution_quantity": 1},
        {"lifecycle_status": "Active"},
        {"product_discontinued": False},
        {"product_end_of_life": False},
        {"pricing_is_discontinued": False},
        {"pricing_is_obsolete": False},
        {"pricing_is_end_of_life": False},
        {"manufacturer_lead_weeks": "12"},
        {"product_url": PRODUCT_URL},
        {"datasheet_url": DATASHEET_URL},
        {"catalog_item_id": 1234567},
        {"catalog_identity": "MALFORMED"},
        {"http_status": 200},
        {"retry_after_seconds": 0},
        {"historical_alias_evidence": "NOT_OBSERVED"},
        {"historical_alias_evidence": "OBSERVED"},
        {
            "applied_filters": {
                "is_in_stock": False,
                "exclude_marketplace": False,
                "exclude_tariff": False,
            }
        },
        {"coverage": "COMPLETE"},
        {"coverage_limitations": ["PRICING_COUNT_UNKNOWN"]},
        {"endpoint_provenance": ["PRODUCT_PRICING"]},
        {
            "endpoint_provenance": ["PRODUCT_PRICING"],
            "quota_evidence": [{"operation": "PRODUCT_PRICING"}],
        },
        {"standard_pricing": [{"break_quantity": 1, "unit_price": "0.0123"}]},
    ],
)
def test_r4_unobserved_supplier_facts_are_rejected(
    mutation: dict[str, object], not_needed: bool, json_mode: bool
) -> None:
    request = make_request(
        gap=make_gap(uncovered=0 if not_needed else 2),
        historical_sku=HISTORICAL_SKU,
        required_sku=SKU,
    )
    if not_needed:
        supplier = Supplier()
        observation = run(request, supplier)
        assert observation.outcome == "NOT_NEEDED" and not supplier.requests
    else:
        with DigikeyClient(settings()) as client:
            observation = resolve_gap(request, client)
        assert observation.transport_mode == "OFFLINE"
    assert observation.required_current_sku == SKU
    assert observation.historical_sku_hint == HISTORICAL_SKU
    assert DigikeyObservationV1.model_validate_json(observation.model_dump_json()) == observation
    payload = json.loads(observation.model_dump_json()) if json_mode else observation.model_dump()
    payload.update(mutation)
    if not json_mode and "standard_pricing" in mutation:
        payload["standard_pricing"] = [{"break_quantity": 1, "unit_price": Decimal("0.0123")}]
    with pytest.raises(ValueError):
        if json_mode:
            DigikeyObservationV1.model_validate_json(json.dumps(payload))
        else:
            DigikeyObservationV1.model_validate(payload)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("1E-257"),
        Decimal("1E+257"),
        Decimal("0E-257"),
        Decimal("0E+257"),
        Decimal("1" * 129),
        Decimal("1.0E-256"),
        Decimal("1" * 128 + "E+130"),
    ],
)
@pytest.mark.parametrize("field", ["unit_price", "total_price"])
def test_r4_outside_normalized_money_domain_is_rejected(value: Decimal, field: str) -> None:
    tier = {"break_quantity": 1, "unit_price": Decimal("0.0123"), field: value}
    with pytest.raises(ValueError):
        DigikeyPriceTierV1.model_validate(tier)
    with pytest.raises(ValueError):
        DigikeyPriceTierV1.model_validate_json(json.dumps(tier, default=str))
    observation = matched_observation()
    payload = observation.model_dump()
    payload["standard_pricing"][0][field] = value
    with pytest.raises(ValueError):
        DigikeyObservationV1.model_validate(payload)
    payload = json.loads(observation.model_dump_json())
    payload["standard_pricing"][0][field] = str(value)
    with pytest.raises(ValueError):
        DigikeyObservationV1.model_validate_json(json.dumps(payload))


@given(
    digits=st.lists(st.integers(min_value=0, max_value=9), min_size=1, max_size=128),
    exponent=st.integers(min_value=-256, max_value=256),
)
@hypothesis_settings(max_examples=100, deadline=None)
def test_r4_bounded_money_round_trip_preserves_exact_coefficient(
    digits: list[int], exponent: int
) -> None:
    value = Decimal((0, tuple(digits), exponent))
    if abs(value.adjusted()) > 256:
        with pytest.raises(ValueError):
            DigikeyPriceTierV1(break_quantity=1, unit_price=value)
        return
    tier = DigikeyPriceTierV1(break_quantity=1, unit_price=value, total_price=value)
    restored = DigikeyPriceTierV1.model_validate_json(tier.model_dump_json())
    assert restored.unit_price.as_tuple() == value.as_tuple()
    assert restored.total_price is not None
    assert restored.total_price.as_tuple() == value.as_tuple()


@pytest.mark.parametrize("number", ["0.001e-128", "0." + "0" * 126 + "1e-128", "1" * 128 + "e128"])
def test_r4_wire_money_round_trip_at_lexical_bound(number: str) -> None:
    body = encode(details_payload()).replace("0.0123", number, 1)
    observation = run(make_request(), Supplier(details=httpx2.Response(200, text=body)))
    assert observation.outcome == "MATCHED"
    restored = DigikeyObservationV1.model_validate_json(observation.model_dump_json())
    assert restored.standard_pricing[0].unit_price.as_tuple() == Decimal(number).as_tuple()


@pytest.mark.parametrize("phase", ["pricing", "details"])
@pytest.mark.parametrize(
    "kind,outcome", [(httpx2.ReadTimeout, "TIMEOUT"), (httpx2.ReadError, "UNAVAILABLE")]
)
@pytest.mark.parametrize("headers_received", [False, True])
def test_r4_failure_status_is_from_current_attempt(
    phase: str, kind: type[httpx2.RequestError], outcome: str, headers_received: bool
) -> None:
    class InterruptedBody(httpx2.SyncByteStream):
        def __iter__(self):
            yield b"{"
            raise kind("synthetic interrupted body")

    result = (
        httpx2.Response(200, stream=InterruptedBody(), headers={"X-RateLimit-Remaining": "3"})
        if headers_received
        else kind("synthetic pre-header failure")
    )
    supplier = Supplier(**{phase: result})
    events = []
    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(supplier), diagnostics=events.append
    ) as client:
        observation = resolve_gap(make_request(), client)
    assert observation.outcome == outcome
    expected_status = 200 if headers_received else None
    assert observation.http_status == events[-1].http_status == expected_status
    assert supplier.count("/pricing") == 1
    assert supplier.count("/productdetails") == (1 if phase == "details" else 0)
    if headers_received:
        assert observation.quota_evidence[-1].rate_remaining == 3


def test_r4_quota_refusal_before_details_has_no_stale_status() -> None:
    supplier = Supplier(
        pricing=httpx2.Response(
            200, text=encode(pricing_payload()), headers={"X-RateLimit-Remaining": "0"}
        )
    )
    observation = run(make_request(), supplier)
    assert observation.outcome == "QUOTA_EXHAUSTED"
    assert supplier.count("/productdetails") == 0
    assert observation.http_status is None
    assert observation.quota_evidence[-1].rate_remaining == 0


@pytest.mark.parametrize(
    "url",
    [
        PRODUCT_URL.replace("/en/", "/fr/"),
        PRODUCT_URL.replace(".com/", ".com:/"),
        " " + PRODUCT_URL,
        PRODUCT_URL + "?",
        PRODUCT_URL + "#",
        PRODUCT_URL + "\t",
    ],
)
def test_r4_catalog_shape_is_rejected_by_helper_and_adapter(url: str) -> None:
    assert parse_digikey_product_url(url).kind == "MALFORMED"
    details = details_payload()
    only_details_product(details)["ProductUrl"] = url
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome != "MATCHED"


@pytest.mark.parametrize("field", ["ProductUrl", "DatasheetUrl"])
def test_r4_unencodable_provider_url_retains_response_status(field: str) -> None:
    details = details_payload()
    only_details_product(details)[field] = "https://fixture.invalid/\ud800"
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "INVALID_RESPONSE"
    assert observation.http_status == 200


def test_r4_invalid_potentially_eligible_sku_prevents_exhaustive_negative() -> None:
    pricing = pricing_payload(
        products=[
            pricing_product(
                ProductVariations=[
                    pricing_variation(DigiKeyProductNumber="bad/sku"),
                    pricing_variation(PackageType={"Name": "Reel"}, DigiKeyProductNumber="reel"),
                ]
            )
        ]
    )
    supplier = Supplier(pricing=pricing)
    observation = run(make_request(), supplier)
    assert observation.outcome == "HOLD"
    assert "INVALID_SKU" in observation.reasons
    assert supplier.count("/productdetails") == 0


def test_r4_json_ingress_cannot_be_relaxed() -> None:
    for record in (
        matched_observation(),
        DigikeyPriceTierV1(break_quantity=1, unit_price=Decimal("0.0123")),
    ):
        for options in ({"strict": False}, {"extra": "ignore"}, {"extra": "allow"}):
            with pytest.raises(ValueError):
                type(record).model_validate_json(record.model_dump_json(), **options)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "base,mutation",
    [
        ("matched", {"http_status": 401}),
        ("matched", {"retry_after_seconds": 20}),
        ("matched", {"available_quantity": 0, "reasons": ["UNKNOWN_QUANTITY"]}),
        (
            "matched",
            {
                "requested_filters": {
                    "is_in_stock": True,
                    "exclude_marketplace": False,
                    "exclude_tariff": False,
                }
            },
        ),
        ("matched", {"quota_evidence": []}),
        ("negative", {"reasons": ["RATE_LIMITED"]}),
        ("negative", {"supplier_name": "Fixture supplier"}),
        (
            "negative",
            {"endpoint_provenance": ["OAUTH2_TOKEN", "PRODUCT_PRICING", "PRODUCT_DETAILS"]},
        ),
        ("unauthorized", {"http_status": 200}),
        ("unauthorized", {"endpoint_provenance": [], "quota_evidence": []}),
    ],
)
def test_r4_outcome_semantics_reject_contradictions(
    base: str, mutation: dict[str, object], json_mode: bool
) -> None:
    if base == "matched":
        observation = matched_observation()
    elif base == "negative":
        observation = run(
            make_request(), Supplier(pricing=pricing_payload(products=[], products_count=0))
        )
        assert observation.outcome == "NO_MATCH"
    else:
        observation = run(make_request(), Supplier(pricing=httpx2.Response(401)))
        assert observation.outcome == "UNAUTHORIZED"
    assert DigikeyObservationV1.model_validate_json(observation.model_dump_json()) == observation
    payload = json.loads(observation.model_dump_json()) if json_mode else observation.model_dump()
    payload.update(mutation)
    with pytest.raises(ValueError):
        if json_mode:
            DigikeyObservationV1.model_validate_json(json.dumps(payload))
        else:
            DigikeyObservationV1.model_validate(payload)


@pytest.mark.parametrize("case", ["count", "duplicate_price", "surrogate_supplier"])
def test_r4_invalid_semantic_response_retains_received_status(case: str) -> None:
    pricing, details = pricing_payload(), details_payload()
    if case == "count":
        pricing["ProductsCount"] = 0
    elif case == "duplicate_price":
        only_details_variation(details)["StandardPricing"] = [
            price_tier(1, "1"),
            price_tier(1, "2"),
        ]
    else:
        only_details_variation(details)["Supplier"] = {"Name": "\ud800"}
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "INVALID_RESPONSE"
    assert observation.http_status == 200


# R5 maintained regressions: test public ingress and real synthetic response
# sequences rather than only exercising private classification helpers.
def _r5_validate_mutation(
    observation: DigikeyObservationV1, mutation: dict[str, object], json_mode: bool
) -> DigikeyObservationV1:
    payload = json.loads(observation.model_dump_json()) if json_mode else observation.model_dump()
    payload.update(mutation)
    if json_mode:
        return DigikeyObservationV1.model_validate_json(json.dumps(payload))
    return DigikeyObservationV1.model_validate(payload)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "mutation",
    [
        {"http_status": 429},
        {"retry_after_seconds": 1},
        {"quota_evidence": []},
        {"reasons": ["INVALID_SKU"]},
        {"outcome": "MISMATCH"},
        {"catalog_identity": "MISMATCH"},
        {"catalog_item_id": 1},
        {"outcome": "AMBIGUOUS", "reasons": ["UNKNOWN_DELIVERY"]},
        {"outcome": "CONFLICT", "reasons": ["UNKNOWN_DELIVERY"]},
        {"outcome": "CONFLICT", "reasons": ["DETAILS_MPN_MISMATCH"]},
    ],
)
def test_r5_negative_outcome_and_selection_evidence(
    mutation: dict[str, object], json_mode: bool
) -> None:
    observation = run(
        make_request(), Supplier(pricing=pricing_payload(products=[], products_count=0))
    )
    assert observation.outcome == "NO_MATCH"
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValueError):
        _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r5_offline_and_not_needed_cannot_claim_supplier_conclusions(json_mode: bool) -> None:
    with DigikeyClient(settings()) as client:
        offline = resolve_gap(make_request(), client)
    no_work = run(make_request(gap=make_gap(uncovered=0)), Supplier())
    for observation in (offline, no_work):
        assert _r5_validate_mutation(observation, {}, json_mode) == observation
    for mutation in (
        {"outcome": "AMBIGUOUS", "reasons": ["MULTIPLE_ELIGIBLE_VARIATIONS"]},
        {"outcome": "CONFLICT", "reasons": ["SKU_DISAGREEMENT"]},
    ):
        with pytest.raises(ValueError):
            _r5_validate_mutation(offline, mutation, json_mode)
    with pytest.raises(ValueError):
        _r5_validate_mutation(no_work, {"reasons": ["EMPTY_SEARCH"]}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r5_ambiguous_incomplete_page_is_valid_without_selected_facts(json_mode: bool) -> None:
    pricing = pricing_payload(
        products=[
            pricing_product(
                ProductVariations=[
                    pricing_variation(),
                    pricing_variation(DigiKeyProductNumber=OTHER_SKU),
                ]
            )
        ],
        products_count=2,
    )
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "AMBIGUOUS" and observation.coverage == "LIMITED"
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValueError):
        _r5_validate_mutation(observation, {"selected_current_sku": SKU}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "status,wrong_status", [(429, None), (302, 200), (500, 200), (403, None), (404, None)]
)
def test_r5_received_failure_status_is_required(
    status: int, wrong_status: int | None, json_mode: bool
) -> None:
    observation = run(make_request(), Supplier(pricing=httpx2.Response(status)))
    assert observation.http_status == status
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValueError):
        _r5_validate_mutation(observation, {"http_status": wrong_status}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r5_retry_preserves_identical_quota_records_but_cannot_exceed_budget(
    json_mode: bool,
) -> None:
    supplier = Supplier()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/productdetails") and supplier.count("/productdetails") == 0:
            supplier.requests.append(request)
            return httpx2.Response(401)
        return supplier(request)

    with DigikeyClient(settings(), transport=httpx2.MockTransport(handler)) as client:
        observation = resolve_gap(make_request(), client)
    assert observation.outcome == "MATCHED"
    assert supplier.count("/token") == 2
    assert supplier.count("/pricing") == 1
    assert supplier.count("/productdetails") == 2
    detail_quotas = [q for q in observation.quota_evidence if q.operation == "PRODUCT_DETAILS"]
    assert len(detail_quotas) == 2 and detail_quotas[0] == detail_quotas[1]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    quotas = [q.model_dump() for q in observation.quota_evidence]
    for extra in (detail_quotas[0], observation.quota_evidence[0]):
        with pytest.raises(ValueError):
            _r5_validate_mutation(
                observation, {"quota_evidence": quotas + [extra.model_dump()]}, json_mode
            )


@pytest.mark.parametrize("refresh_status", [403, 404, 429, 500])
def test_r5_refresh_failure_uses_failed_oauth_operation(refresh_status: int) -> None:
    supplier = Supplier()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/productdetails"):
            supplier.requests.append(request)
            return httpx2.Response(401)
        if request.url.path.endswith("/token") and supplier.count("/token") == 1:
            supplier.requests.append(request)
            return httpx2.Response(refresh_status)
        return supplier(request)

    events = []
    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(handler), diagnostics=events.append
    ) as client:
        observation = resolve_gap(make_request(), client)
    assert observation.http_status == refresh_status
    assert "DETAILS_NOT_FOUND" not in observation.reasons
    assert events[-1].operation == "OAUTH2_TOKEN" and events[-1].http_status == refresh_status
    assert supplier.count("/productdetails") == 1 and supplier.count("/token") == 2
    if refresh_status == 404:
        assert observation.outcome == "NOT_FOUND" and "NOT_FOUND" in observation.reasons
    genuine = run(make_request(), Supplier(details=httpx2.Response(404)))
    assert genuine.outcome == "NOT_FOUND" and "DETAILS_NOT_FOUND" in genuine.reasons


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "field",
    [
        "available_quantity",
        "standard_package_quantity",
        "minimum_order_quantity",
        "max_distribution_quantity",
    ],
)
def test_r5_normalized_quantity_bounds_match_wire_policy(field: str, json_mode: bool) -> None:
    observation = matched_observation()
    assert (
        getattr(_r5_validate_mutation(observation, {field: 2147483647}, json_mode), field)
        == 2147483647
    )
    for invalid in (2147483648, True, -1, "1"):
        with pytest.raises(ValueError):
            _r5_validate_mutation(observation, {field: invalid}, json_mode)
    # Local uncovered demand belongs to a different domain.
    assert (
        _r5_validate_mutation(observation, {"uncovered_qty": 2147483648}, json_mode).uncovered_qty
        == 2147483648
    )


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "field", ["rate_limit", "rate_remaining", "burst_limit", "burst_remaining", "retry_after"]
)
def test_r5_quota_counter_bounds(field: str, json_mode: bool) -> None:
    observation = matched_observation()
    quotas = [q.model_dump() for q in observation.quota_evidence]
    quotas[-1][field] = 2147483647
    valid = _r5_validate_mutation(observation, {"quota_evidence": quotas}, json_mode)
    assert getattr(valid.quota_evidence[-1], field) == 2147483647
    for invalid in (2147483648, True, -1):
        quotas[-1][field] = invalid
        with pytest.raises(ValueError):
            _r5_validate_mutation(observation, {"quota_evidence": quotas}, json_mode)


@pytest.mark.parametrize("quantity", [2147483648, True, 0, "1"])
def test_r5_price_break_quantity_is_bounded_and_strict(quantity: object) -> None:
    control = DigikeyPriceTierV1(break_quantity=2147483647, unit_price=Decimal("0.01"))
    assert DigikeyPriceTierV1.model_validate_json(control.model_dump_json()) == control
    mapping = {"break_quantity": quantity, "unit_price": Decimal("0.01")}
    with pytest.raises(ValueError):
        DigikeyPriceTierV1.model_validate(mapping)
    with pytest.raises(ValueError):
        DigikeyPriceTierV1.model_validate_json(json.dumps(mapping, default=str))


@pytest.mark.parametrize("lexeme", ["0", "-0", "-0.0", "-0e3", "0.00"])
def test_r5_monetary_lexeme_preserved_for_unit_and_total(lexeme: str) -> None:
    details = details_payload()
    only_details_variation(details)["StandardPricing"] = [price_tier(1, "0.0123", "0.0123")]
    text = encode(details).replace("0.0123", lexeme)
    observation = run(make_request(), Supplier(details=httpx2.Response(200, text=text)))
    assert observation.outcome == "MATCHED"
    restored = DigikeyObservationV1.model_validate_json(observation.model_dump_json())
    tier = restored.standard_pricing[0]
    assert tier.unit_price.as_tuple() == Decimal(lexeme).as_tuple()
    assert (
        tier.total_price is not None and tier.total_price.as_tuple() == Decimal(lexeme).as_tuple()
    )


@pytest.mark.parametrize(
    "lexeme,outcome",
    [("-0", "INVALID_RESPONSE"), ("0.0", "INVALID_RESPONSE"), ("true", "INVALID_RESPONSE")],
)
def test_r5_numeric_parser_does_not_weaken_positive_price_break_quantity(
    lexeme: str, outcome: str
) -> None:
    text = encode(details_payload()).replace(
        '"BreakQuantity": 1,', f'"BreakQuantity": {lexeme},', 1
    )
    observation = run(make_request(), Supplier(details=httpx2.Response(200, text=text)))
    assert observation.outcome == outcome


@pytest.mark.parametrize("escaped", [f"%{i:02X}" for i in range(32)] + ["%7F"])
def test_r5_encoded_control_rejected_by_parser_adapter_and_ingress(escaped: str) -> None:
    url = PRODUCT_URL.replace("fixture-parts", f"fixture{escaped}parts")
    assert parse_digikey_product_url(url).kind == "MALFORMED"
    details = details_payload()
    only_details_product(details)["ProductUrl"] = url
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD" and observation.catalog_identity == "MALFORMED"
    assert observation.product_url is None
    for json_mode in (False, True):
        with pytest.raises(ValueError):
            _r5_validate_mutation(observation, {"product_url": url}, json_mode)


def test_r5_malformed_catalog_credentials_not_retained_but_valid_partial_url_is() -> None:
    url = PRODUCT_URL.replace("www.digikey.com", "fixture:PRIVATE-URL-MARKER@www.digikey.com")
    details = details_payload()
    only_details_product(details)["ProductUrl"] = url
    observation = run(make_request(), Supplier(details=details))
    assert observation.catalog_identity == "MALFORMED" and observation.product_url is None
    assert "PRIVATE-URL-MARKER" not in observation.model_dump_json()
    pricing = pricing_payload()
    only_pricing_product(pricing)["ProductUrl"] = url
    partial = run(make_request(), Supplier(pricing=pricing))
    assert partial.catalog_identity == "MALFORMED" and partial.product_url == PRODUCT_URL
    assert (
        parse_digikey_product_url(PRODUCT_URL.replace("fixture-parts", "fixture%20parts")).kind
        == "VALID"
    )


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("retry_after", [None, 0, 31, 2147483647])
def test_r5_rate_limit_retry_interval_matches_last_response(
    json_mode: bool, retry_after: int | None
) -> None:
    headers = {} if retry_after is None else {"Retry-After": str(retry_after)}
    observation = run(make_request(), Supplier(pricing=httpx2.Response(429, headers=headers)))
    assert observation.outcome == "RATE_LIMITED"
    assert (
        observation.retry_after_seconds == observation.quota_evidence[-1].retry_after == retry_after
    )
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    contradictory = None if retry_after is not None else 99
    with pytest.raises(ValueError):
        _r5_validate_mutation(observation, {"retry_after_seconds": contradictory}, json_mode)
    if retry_after is not None:
        with pytest.raises(ValueError):
            _r5_validate_mutation(
                observation, {"retry_after_seconds": (retry_after + 1) % 2147483648}, json_mode
            )


@pytest.mark.parametrize(
    "token,outcome",
    [
        ("-0", "MATCHED"),
        ("0", "MATCHED"),
        ("0.0", "INVALID_RESPONSE"),
        ("-0.0", "INVALID_RESPONSE"),
        ("true", "INVALID_RESPONSE"),
    ],
)
def test_r5_integer_zero_lexeme_keeps_quantity_domain(token: str, outcome: str) -> None:
    raw = encode(details_payload())
    assert '"QuantityAvailableforPackageType": 500' in raw
    payload = raw.replace(
        '"QuantityAvailableforPackageType": 500', '"QuantityAvailableforPackageType": ' + token, 1
    )
    observation = run(make_request(), Supplier(details=httpx2.Response(200, text=payload)))
    assert observation.outcome == outcome
    if outcome == "MATCHED":
        assert type(observation.available_quantity) is int and observation.available_quantity == 0


# R6: exercise the actual wire lifecycle and reject contradictory records
# even when the outcome and the older, aggregate provenance agree.
@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "base,mutation",
    [
        ("local", {"available_quantity": 42}),
        ("local", {"supplier_name": "Fixture supplier"}),
        ("local", {"catalog_identity": "MALFORMED"}),
        ("oauth_failure", {"available_quantity": 42}),
        ("oauth_failure", {"coverage": "COMPLETE"}),
        ("pricing_failure", {"details_requested_sku": SKU}),
        ("pricing_failure", {"lifecycle_status": "Active"}),
        ("ambiguous", {"supplier_name": "Fixture supplier"}),
        ("ambiguous", {"datasheet_url": DATASHEET_URL}),
        ("ambiguous", {"lifecycle_status": "Active"}),
        ("empty", {"historical_alias_evidence": "OBSERVED"}),
        ("empty", {"historical_alias_evidence": "NOT_OBSERVED"}),
        ("catalog_hold", {"reasons": ["COVERAGE_LIMITED", "CATALOG_IDENTITY_MISMATCH"]}),
        ("matched", {"outcome": "RATE_LIMITED", "http_status": 429, "reasons": ["RATE_LIMITED"]}),
        (
            "matched",
            {"outcome": "UNAVAILABLE", "http_status": None, "reasons": ["TRANSPORT_UNAVAILABLE"]},
        ),
    ],
)
def test_r6_ingress_stage_rejects_unsupported_facts(
    base: str, mutation: dict[str, object], json_mode: bool
) -> None:
    if base == "local":
        observation = run(make_request(packaging="REEL"), Supplier())
    elif base == "oauth_failure":
        with DigikeyClient(
            settings(), transport=httpx2.MockTransport(lambda _: httpx2.Response(403))
        ) as client:
            observation = resolve_gap(make_request(), client)
    elif base == "pricing_failure":
        observation = run(make_request(), Supplier(pricing=httpx2.Response(403)))
    elif base == "ambiguous":
        pricing = pricing_payload(
            products=[
                pricing_product(
                    ProductVariations=[
                        pricing_variation(),
                        pricing_variation(DigiKeyProductNumber=OTHER_SKU),
                    ]
                )
            ],
            products_count=1,
        )
        observation = run(make_request(), Supplier(pricing=pricing))
        assert observation.outcome == "AMBIGUOUS"
    elif base == "empty":
        observation = run(
            make_request(historical_sku=HISTORICAL_SKU),
            Supplier(pricing=pricing_payload(products=[], products_count=0)),
        )
        assert observation.outcome == "NO_MATCH"
    elif base == "catalog_hold":
        observation = run(make_request(), Supplier(pricing=pricing_payload(products_count=2)))
        assert observation.outcome == "HOLD" and observation.catalog_identity == "CONFIRMED"
    else:
        observation = matched_observation()
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "change", ["reverse", "early_rate", "early_burst", "extra_pricing", "first_order"]
)
def test_r6_ingress_response_order_and_latch(change: str, json_mode: bool) -> None:
    observation = matched_observation()
    quotas = [q.model_dump() for q in observation.quota_evidence]
    mutation: dict[str, object] = {"quota_evidence": quotas}
    if change == "reverse":
        quotas[1], quotas[2] = quotas[2], quotas[1]
    elif change == "early_rate":
        quotas[0]["rate_remaining"] = 0
    elif change == "early_burst":
        quotas[1]["burst_remaining"] = 0
    elif change == "extra_pricing":
        quotas.insert(2, quotas[1].copy())
    else:
        mutation["endpoint_provenance"] = ["PRODUCT_PRICING", "PRODUCT_DETAILS", "OAUTH2_TOKEN"]
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, mutation, json_mode)


def _r6_sequence(
    events: list[tuple[str, httpx2.Response | Exception]],
    request: DigikeyGapRequestV1 | None = None,
) -> DigikeyObservationV1:
    pending = list(events)

    def handler(http_request: httpx2.Request) -> httpx2.Response:
        suffix, response = pending.pop(0)
        assert http_request.url.path.endswith(suffix)
        if isinstance(response, Exception):
            raise response
        return response

    with DigikeyClient(settings(), transport=httpx2.MockTransport(handler)) as client:
        observation = resolve_gap(make_request() if request is None else request, client)
    assert not pending
    return observation


@pytest.mark.parametrize("json_mode", [False, True])
def test_r6_ingress_refresh_not_found_is_not_details_not_found(json_mode: bool) -> None:
    observation = _r6_sequence(
        [
            ("/token", token_response()),
            ("/pricing", json_response(pricing_payload())),
            ("/productdetails", httpx2.Response(401)),
            ("/token", httpx2.Response(404)),
        ]
    )
    assert observation.outcome == "NOT_FOUND"
    assert observation.reasons == ["NOT_FOUND"]
    assert observation.details_requested_sku == SKU
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, {"reasons": ["DETAILS_NOT_FOUND"]}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r6_ingress_retry_after_cannot_bind_to_earlier_response(json_mode: bool) -> None:
    observation = _r6_sequence(
        [
            ("/token", token_response()),
            (
                "/pricing",
                httpx2.Response(200, text=encode(pricing_payload()), headers={"Retry-After": "11"}),
            ),
            ("/productdetails", httpx2.Response(429, headers={"Retry-After": "19"})),
        ]
    )
    quotas = [quota.model_dump() for quota in observation.quota_evidence]
    quotas[1], quotas[2] = quotas[2], quotas[1]
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"quota_evidence": quotas, "retry_after_seconds": 11}, json_mode
        )


@pytest.mark.parametrize("retry_endpoint", ["/pricing", "/productdetails"])
def test_r6_retry_history_preserves_attempt_status_and_duplicate_quota(retry_endpoint: str) -> None:
    normal = [
        ("/token", token_response()),
        ("/pricing", json_response(pricing_payload())),
        ("/productdetails", json_response(details_payload())),
    ]
    index = 1 if retry_endpoint == "/pricing" else 2
    events = (
        normal[:index]
        + [(retry_endpoint, httpx2.Response(401)), ("/token", token_response())]
        + normal[index:]
    )
    observation = _r6_sequence(events)
    operations = {
        "/token": "OAUTH2_TOKEN",
        "/pricing": "PRODUCT_PRICING",
        "/productdetails": "PRODUCT_DETAILS",
    }
    assert observation.outcome == "MATCHED"
    assert [(a.operation, a.http_status, a.result) for a in observation.attempt_history] == [
        (
            operations[suffix],
            response.status_code,
            "OK" if response.status_code == 200 else "UNAUTHORIZED",
        )
        for suffix, response in events
    ]
    retries = [q for q in observation.quota_evidence if q.operation == operations[retry_endpoint]]
    assert len(retries) == 2 and retries[0] == retries[1]
    assert DigikeyObservationV1.model_validate_json(observation.model_dump_json()) == observation


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        "missing_refresh",
        "wrong_first",
        "after_terminal",
        "pending",
        "invalid_status",
        "missing_history",
    ],
)
def test_r6_coordinated_history_mutations_rejected(change: str, json_mode: bool) -> None:
    observation = _r6_sequence(
        [
            ("/token", token_response()),
            ("/pricing", httpx2.Response(401)),
            ("/token", token_response()),
            ("/pricing", json_response(pricing_payload())),
            ("/productdetails", json_response(details_payload())),
        ]
    )
    history = [a.model_dump() for a in observation.attempt_history]
    quotas = [q.model_dump() for q in observation.quota_evidence]
    if change == "missing_refresh":
        del history[2]
        del quotas[2]
    elif change == "wrong_first":
        history[0], history[1] = history[1], history[0]
        quotas[0], quotas[1] = quotas[1], quotas[0]
    elif change == "after_terminal":
        history[1].update(http_status=403, result="FORBIDDEN")
    elif change == "pending":
        history[-1]["result"] = None
    elif change == "invalid_status":
        history[0]["http_status"] = 404
    else:
        history.clear()
        quotas.clear()
    mutation = {
        "attempt_history": history,
        "quota_evidence": quotas,
        "endpoint_provenance": list(dict.fromkeys(a["operation"] for a in history)),
    }
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("phase", ["/pricing", "/productdetails"])
@pytest.mark.parametrize("headers_received", [False, True])
def test_r6_pre_and_post_header_attempts(phase: str, headers_received: bool) -> None:
    class Interrupted(httpx2.SyncByteStream):
        def __iter__(self):
            yield b"{"
            raise httpx2.ReadTimeout("synthetic interruption")

    interrupted = (
        httpx2.Response(200, stream=Interrupted(), headers={"X-RateLimit-Remaining": "5"})
        if headers_received
        else httpx2.ReadTimeout("synthetic pre-header interruption")
    )
    events: list[tuple[str, httpx2.Response | Exception]] = [("/token", token_response())]
    if phase == "/productdetails":
        events.append(("/pricing", json_response(pricing_payload())))
    events.append((phase, interrupted))
    observation = _r6_sequence(events)
    assert observation.outcome == "TIMEOUT"
    last = observation.attempt_history[-1]
    assert last.operation == ("PRODUCT_PRICING" if phase == "/pricing" else "PRODUCT_DETAILS")
    assert last.result == "TIMEOUT"
    assert last.http_status == (200 if headers_received else None)
    assert len(observation.quota_evidence) == len(events) - (not headers_received)
    assert DigikeyObservationV1.model_validate_json(observation.model_dump_json()) == observation


def test_r6_token_expiry_between_product_reads_is_not_a_retry() -> None:
    now = 0.0
    supplier = Supplier()

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal now
        response = supplier(request)
        if request.url.path.endswith("/pricing"):
            now += 241
        return response

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(handler), clock=lambda: now
    ) as client:
        observation = resolve_gap(make_request(), client)
    assert observation.outcome == "MATCHED"
    assert [a.operation for a in observation.attempt_history] == [
        "OAUTH2_TOKEN",
        "PRODUCT_PRICING",
        "OAUTH2_TOKEN",
        "PRODUCT_DETAILS",
    ]
    assert all(a.result == "OK" for a in observation.attempt_history)


def test_r6_retry_budget_refusal_preserves_prior_pricing_evidence() -> None:
    observation = _r6_sequence(
        [
            ("/token", token_response()),
            ("/pricing", httpx2.Response(401)),
            ("/token", token_response()),
            ("/pricing", json_response(pricing_payload())),
            ("/productdetails", httpx2.Response(401)),
        ]
    )
    assert observation.outcome == "HOLD"
    assert "REQUEST_BUDGET_EXHAUSTED" in observation.reasons
    assert observation.details_requested_sku == SKU
    assert observation.http_status is None
    assert observation.attempt_history[-1].result == "UNAUTHORIZED"
    assert DigikeyObservationV1.model_validate_json(observation.model_dump_json()) == observation


@pytest.mark.parametrize("json_mode", [False, True])
def test_r6_alias_inspection_preserved_for_packaging_mismatch(json_mode: bool) -> None:
    pricing = pricing_payload(
        products=[
            pricing_product(
                OtherNames=[HISTORICAL_SKU],
                ProductVariations=[
                    pricing_variation(PackageType={"Id": 3, "Name": "Tape & Reel (TR)"})
                ],
            )
        ],
        products_count=1,
    )
    observation = run(make_request(historical_sku=HISTORICAL_SKU), Supplier(pricing=pricing))
    assert observation.outcome == "MISMATCH"
    assert observation.historical_alias_evidence == "OBSERVED"
    assert observation.historical_alias_population_inspected
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"historical_alias_population_inspected": False}, json_mode
        )


# R7: use genuine synthetic resolution histories as the base for ingress
# controls. The original independent witnesses remain outside the repository.
@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "mutation",
    [
        {"observed_manufacturer": "Another Manufacturer"},
        {"observed_mpn": "Another-MPN"},
        {"packaging_name": "Tape & Reel"},
        {"requested_packaging": "REEL"},
        {"reasons": ["COVERAGE_LIMITED", "DETAILS_MPN_MISMATCH"]},
        {"reasons": ["COVERAGE_LIMITED", "UNAUTHORIZED"]},
        {"reasons": ["COVERAGE_LIMITED", "PACKAGING_UNSUPPORTED"]},
        {"reasons": ["COVERAGE_LIMITED", "EMPTY_SEARCH"]},
        {"outcome": "INVALID_RESPONSE", "http_status": 200, "reasons": ["INVALID_RESPONSE"]},
        {"reasons": ["COVERAGE_LIMITED", "APPLIED_FILTER_CONFLICT"]},
        {"reasons": ["COVERAGE_LIMITED", "COVERAGE_UNKNOWN"]},
    ],
)
def test_r7_discriminator_selected_hold(mutation: dict[str, object], json_mode: bool) -> None:
    observation = run(
        make_request(historical_sku=HISTORICAL_SKU),
        Supplier(pricing=pricing_payload(products_count=3)),
    )
    assert observation.outcome == "HOLD"
    assert observation.selected_current_sku == SKU
    assert observation.available_quantity == 500
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("selection", ["empty", "mismatch", "candidate"])
def test_r7_discriminator_required_continuation(selection: str, json_mode: bool) -> None:
    if selection == "empty":
        pricing = pricing_payload(products=[], products_count=0)
    elif selection == "mismatch":
        pricing = pricing_payload(products=[pricing_product(ManufacturerProductNumber="Wrong-MPN")])
    else:
        pricing = pricing_payload()
    response = json_response(pricing)
    response.headers["X-RateLimit-Remaining"] = "0"
    supplier = Supplier(pricing=response)
    observation = run(make_request(), supplier)
    assert supplier.count("/productdetails") == 0
    assert observation.http_status is None
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    if selection == "candidate":
        assert observation.outcome == "QUOTA_EXHAUSTED"
        assert observation.details_requested_sku == SKU
        mutation: dict[str, object] = {"details_requested_sku": None}
    else:
        assert observation.outcome == ("NO_MATCH" if selection == "empty" else "MISMATCH")
        assert observation.details_requested_sku is None
        mutation = {"outcome": "QUOTA_EXHAUSTED", "reasons": ["QUOTA_EXHAUSTED"]}
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("wrong_identity", ["mpn", "manufacturer"])
def test_r7_discriminator_alias_population(wrong_identity: str, json_mode: bool) -> None:
    product = pricing_product(OtherNames=[HISTORICAL_SKU])
    if wrong_identity == "mpn":
        product["ManufacturerProductNumber"] = "Wrong-MPN"
    else:
        product["Manufacturer"] = {"Id": 42, "Name": "Wrong Maker"}
    observation = run(
        make_request(historical_sku=HISTORICAL_SKU),
        Supplier(pricing=pricing_payload(products=[product])),
    )
    assert observation.outcome == "MISMATCH"
    assert observation.historical_alias_evidence == "UNKNOWN"
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {
                "historical_alias_evidence": "NOT_OBSERVED",
                "historical_alias_population_inspected": True,
            },
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("state", ["UNKNOWN", "MISMATCH"])
def test_r7_discriminator_catalog_reason(state: str, json_mode: bool) -> None:
    details = details_payload()
    only_details_product(details)["ProductUrl"] = "not-a-product-link"
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert observation.catalog_identity == "MALFORMED"
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, {"catalog_identity": state}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r7_discriminator_details_conflict_cannot_claim_lifecycle(json_mode: bool) -> None:
    details = details_payload()
    only_details_product(details)["Manufacturer"] = {"Id": 42, "Name": "Wrong Maker"}
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "CONFLICT"
    assert observation.catalog_identity == "CONFIRMED"
    assert observation.lifecycle_status is None
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"lifecycle_status": "Active", "product_discontinued": False}, json_mode
        )


@pytest.mark.parametrize("json_mode", [False, True])
def test_r7_discriminator_failed_details_cannot_claim_empty_pricing(json_mode: bool) -> None:
    observation = run(make_request(), Supplier(details=httpx2.Response(404)))
    assert observation.outcome == "NOT_FOUND"
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"reasons": ["DETAILS_NOT_FOUND", "EMPTY_SEARCH"]}, json_mode
        )


@pytest.mark.parametrize("field", ["Supplier", "ManufacturerLeadWeeks"])
def test_r7_discriminator_failed_normalization_is_atomic(field: str) -> None:
    details = details_payload()
    if field == "Supplier":
        only_details_variation(details)["Supplier"] = {"Name": "\ud800"}
    else:
        only_details_product(details)["ManufacturerLeadWeeks"] = "\ud800"
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "INVALID_RESPONSE"
    assert observation.http_status == 200
    assert observation.catalog_identity == "CONFIRMED"
    assert observation.selected_current_sku is None
    assert observation.observed_manufacturer is None
    assert observation.available_quantity is None
    assert not observation.standard_pricing
    assert DigikeyObservationV1.model_validate_json(observation.model_dump_json()) == observation


@pytest.mark.parametrize("json_mode", [False, True])
def test_r7_pricing_decision_and_population_preserved(json_mode: bool) -> None:
    # Two exact products, but only one eligible variation. The historical
    # alias belongs to the selected product, not the other exact product.
    product = pricing_product(OtherNames=[HISTORICAL_SKU])
    other = pricing_product(
        OtherNames=[],
        ProductVariations=[
            pricing_variation(
                DigiKeyProductNumber=OTHER_SKU,
                PackageType={"Id": 3, "Name": "Tape & Reel (TR)"},
            )
        ],
    )
    observation = run(
        make_request(historical_sku=HISTORICAL_SKU),
        Supplier(pricing=pricing_payload(products=[product, other], products_count=2)),
    )
    assert observation.outcome == "MATCHED"
    assert observation.pricing_selection == "ELIGIBLE"
    assert observation.pricing_exact_identity_count == 2
    assert observation.historical_alias_evidence == "OBSERVED"
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    for mutation in (
        {"pricing_exact_identity_count": 0},
        {"pricing_exact_identity_count": None},
        {"pricing_selection": "NOT_EVALUATED"},
        {"pricing_selection": "MISMATCH"},
    ):
        with pytest.raises(ValidationError):
            _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r7_compound_details_conflict_preserves_independent_catalog_state(json_mode: bool) -> None:
    details = details_payload()
    product = only_details_product(details)
    product["ProductUrl"] = "not-a-product-link"
    product["Manufacturer"] = {"Id": 42, "Name": "Wrong Maker"}
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "CONFLICT"
    assert observation.catalog_identity == "MALFORMED"
    assert "DETAILS_MANUFACTURER_MISMATCH" in observation.reasons
    assert "CATALOG_IDENTITY_MALFORMED" not in observation.reasons
    assert observation.selected_current_sku is None
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


def test_r7_reason_population_classified_by_semantic_phase() -> None:
    from circuit_ci.providers.digikey.models import (
        _DETAILS_CONFLICT_REASONS,
        _DETAILS_PARTIAL_REASONS,
        _FAILURE_REASON_REQUIRED,
        _LOCAL_HOLD_REASONS,
        _PRICING_CONTEXT_REASONS,
        _PRICING_SELECTION_REASONS,
        _SELECTED_LIMITATION_REASONS,
    )

    classified = (
        _DETAILS_CONFLICT_REASONS
        | _DETAILS_PARTIAL_REASONS
        | set().union(*_FAILURE_REASON_REQUIRED.values())
        | _LOCAL_HOLD_REASONS
        | _PRICING_CONTEXT_REASONS
        | set().union(*_PRICING_SELECTION_REASONS.values())
        | _SELECTED_LIMITATION_REASONS
        | {"LOCALE_UNKNOWN", "LOCALE_MISMATCH"}
    )
    assert classified == set(get_args(DigikeyReasonCode))


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("reason", ["PACKAGING_MISSING", "MPN_MISMATCH"])
def test_r7_no_exact_identity_cannot_be_relabelled_as_selection_hold(
    reason: str, json_mode: bool
) -> None:
    observation = run(
        make_request(),
        Supplier(
            pricing=pricing_payload(
                products=[pricing_product(ManufacturerProductNumber="Wrong-MPN")]
            )
        ),
    )
    assert observation.outcome == "MISMATCH"
    assert observation.pricing_exact_identity_count == 0
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {"outcome": "HOLD", "pricing_selection": "HOLD", "reasons": [reason]},
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("stage", ["pricing", "details"])
def test_r7_locale_mismatch_requires_incompatible_locale(stage: str, json_mode: bool) -> None:
    locale = {"Site": "CA", "Language": "en", "Currency": "CAD"}
    pricing, details = pricing_payload(), details_payload()
    if stage == "pricing":
        pricing["SettingsUsed"]["SearchLocale"] = locale
    else:
        details["SearchLocaleUsed"] = locale
    observation = run(make_request(), Supplier(pricing=pricing, details=details))
    assert observation.outcome == "HOLD"
    assert (
        "LOCALE_MISMATCH" if stage == "pricing" else "DETAILS_LOCALE_MISMATCH"
    ) in observation.reasons
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"region": "US", "language": "en", "currency": "USD"}, json_mode
        )


@pytest.mark.parametrize("json_mode", [False, True])
def test_r7_missing_identity_and_missing_details_locale_remain_valid(json_mode: bool) -> None:
    pricing = pricing_payload(products=[pricing_product(Manufacturer=None)])
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert observation.pricing_exact_identity_count == 0
    assert "MANUFACTURER_MISSING" in observation.reasons
    assert _r5_validate_mutation(observation, {}, json_mode) == observation

    details = details_payload()
    details.pop("SearchLocaleUsed")
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert "DETAILS_LOCALE_UNKNOWN" in observation.reasons
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


# R8: reason relationships must reflect the stage's observed facts, not just
# membership in the stage's allowed reason set.
@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    ("variations", "reason", "contradiction"),
    [
        ([], "SKU_DISAGREEMENT", "DETAILS_SKU_AMBIGUOUS"),
        ([], "SKU_DISAGREEMENT", "DETAILS_PACKAGE_DISAGREEMENT"),
        ([details_variation(), details_variation()], "DETAILS_SKU_AMBIGUOUS", "SKU_DISAGREEMENT"),
        (
            [details_variation(), details_variation()],
            "DETAILS_SKU_AMBIGUOUS",
            "DETAILS_PACKAGE_DISAGREEMENT",
        ),
        (
            [details_variation(PackageType={"Id": 3, "Name": "Tape & Reel"})],
            "DETAILS_PACKAGE_DISAGREEMENT",
            "SKU_DISAGREEMENT",
        ),
        (
            [details_variation(PackageType={"Id": 3, "Name": "Tape & Reel"})],
            "DETAILS_PACKAGE_DISAGREEMENT",
            "DETAILS_SKU_AMBIGUOUS",
        ),
    ],
)
def test_r8_details_variation_cardinality_exclusive(
    variations: list[dict[str, object]], reason: str, contradiction: str, json_mode: bool
) -> None:
    details = details_payload()
    only_details_product(details)["ProductVariations"] = variations
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "CONFLICT"
    assert observation.reasons == [reason]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"reasons": [*observation.reasons, contradiction]}, json_mode
        )


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_compound_details_identity_conflicts_preserved(json_mode: bool) -> None:
    details = details_payload()
    product = only_details_product(details)
    product.update(
        Manufacturer={"Id": 42, "Name": "Wrong Maker"},
        ManufacturerProductNumber="Wrong-MPN",
        ProductVariations=[],
        ProductUrl=PRODUCT_URL.replace(CATALOG_ID, "7654321"),
    )
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "CONFLICT"
    assert set(observation.reasons) == {
        "DETAILS_MANUFACTURER_MISMATCH",
        "DETAILS_MPN_MISMATCH",
        "SKU_DISAGREEMENT",
        "CATALOG_IDENTITY_MISMATCH",
    }
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_details_incompatible_locale_cannot_be_unknown(json_mode: bool) -> None:
    details = details_payload(locale={"Site": "CA", "Language": "en", "Currency": "CAD"})
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "HOLD"
    assert observation.reasons == ["DETAILS_LOCALE_MISMATCH"]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, {"reasons": ["DETAILS_LOCALE_UNKNOWN"]}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        (_OMIT, ("US", "en", "USD")),
        ({"Site": "CA", "Language": "en"}, ("CA", "en", None)),
    ],
)
def test_r8_details_unknown_locale_preserves_available_evidence(
    locale: object, expected: tuple[str | None, str | None, str | None], json_mode: bool
) -> None:
    observation = run(make_request(), Supplier(details=details_payload(locale=locale)))
    assert observation.outcome == "HOLD"
    assert observation.reasons == ["DETAILS_LOCALE_UNKNOWN"]
    assert (observation.region, observation.language, observation.currency) == expected
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_required_sku_rejection_requires_request(json_mode: bool) -> None:
    product = pricing_product(
        ProductVariations=[pricing_variation(PackageType={"Name": "Tape & Reel"})]
    )
    observation = run(make_request(), Supplier(pricing=pricing_payload(products=[product])))
    assert observation.outcome == "MISMATCH"
    assert observation.required_current_sku is None
    assert observation.reasons == ["PACKAGING_MISMATCH"]
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, {"reasons": ["REQUIRED_SKU_MISMATCH"]}, json_mode)
    valid = run(make_request(required_sku=OTHER_SKU), Supplier())
    assert valid.outcome == "MISMATCH"
    assert valid.reasons == ["REQUIRED_SKU_MISMATCH"]
    assert _r5_validate_mutation(valid, {}, json_mode) == valid


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_pricing_conflict_requires_sku_selection_basis(json_mode: bool) -> None:
    pricing = pricing_payload(
        products=[
            pricing_product(Manufacturer={"Name": "Other A"}),
            pricing_product(Manufacturer={"Name": "Other B"}),
        ],
        products_count=2,
    )
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "MISMATCH"
    assert observation.pricing_exact_identity_count == 0
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"outcome": "CONFLICT", "pricing_selection": "CONFLICT"}, json_mode
        )
    explicit = run(make_request(required_sku=SKU), Supplier(pricing=pricing))
    assert explicit.outcome == "CONFLICT"
    assert explicit.pricing_exact_identity_count == 0
    assert explicit.reasons == ["MANUFACTURER_MISMATCH"]
    assert _r5_validate_mutation(explicit, {}, json_mode) == explicit


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    "specific",
    [
        "PACKAGING_MISMATCH",
        "PACKAGING_MISSING",
        "CURRENT_SKU_MISSING",
        "INVALID_SKU",
        "REQUIRED_SKU_MISMATCH",
    ],
)
def test_r8_no_eligible_variation_is_only_fallback(specific: str, json_mode: bool) -> None:
    observation = run(
        make_request(required_sku=SKU),
        Supplier(pricing=pricing_payload(products=[pricing_product(ProductVariations=[])])),
    )
    assert observation.outcome == "HOLD"
    assert observation.pricing_exact_identity_count == 1
    assert observation.reasons == ["NO_ELIGIBLE_VARIATION"]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(observation, {"reasons": [*observation.reasons, specific]}, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_compound_specific_variation_rejections_preserved(json_mode: bool) -> None:
    product = pricing_product(
        ProductVariations=[
            pricing_variation(PackageType=None),
            pricing_variation(DigiKeyProductNumber=None),
        ]
    )
    observation = run(make_request(), Supplier(pricing=pricing_payload(products=[product])))
    assert observation.outcome == "HOLD"
    assert observation.pricing_exact_identity_count == 1
    assert set(observation.reasons) == {"PACKAGING_MISSING", "CURRENT_SKU_MISSING"}
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_catalog_mismatch_is_terminal(json_mode: bool) -> None:
    details = details_payload()
    only_details_product(details)["ProductUrl"] = PRODUCT_URL.replace(CATALOG_ID, "7654321")
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "CONFLICT"
    assert observation.catalog_identity == "MISMATCH"
    assert observation.reasons == ["CATALOG_IDENTITY_MISMATCH"]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {"outcome": "INVALID_RESPONSE", "http_status": 200, "reasons": ["INVALID_RESPONSE"]},
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("catalog_state", ["CONFIRMED", "MALFORMED"])
def test_r8_catalog_facts_can_precede_semantic_failure(catalog_state: str, json_mode: bool) -> None:
    details = details_payload()
    if catalog_state == "CONFIRMED":
        only_details_variation(details)["StandardPricing"] = [
            price_tier(1, "1"),
            price_tier(1, "2"),
        ]
    else:
        only_details_product(details)["ProductUrl"] = "\ud800"
    observation = run(make_request(), Supplier(details=details))
    assert observation.outcome == "INVALID_RESPONSE"
    assert observation.catalog_identity == catalog_state
    assert observation.http_status == 200
    assert observation.reasons == ["INVALID_RESPONSE"]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("count_missing", [False, True])
def test_r8_pricing_result_count_limitations_exclusive(
    count_missing: bool, json_mode: bool
) -> None:
    pricing = pricing_payload(products_count=20)
    if count_missing:
        pricing.pop("ProductsCount")
    observation = run(make_request(), Supplier(pricing=pricing))
    expected = "PRICING_COUNT_UNKNOWN" if count_missing else "PRICING_TRUNCATED"
    incompatible = "PRICING_TRUNCATED" if count_missing else "PRICING_COUNT_UNKNOWN"
    assert observation.coverage == ("UNKNOWN" if count_missing else "LIMITED")
    assert expected in observation.coverage_limitations
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {"coverage_limitations": [*observation.coverage_limitations, incompatible]},
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
def test_r8_pricing_truncation_with_independent_unknown_coverage(json_mode: bool) -> None:
    observation = run(
        make_request(), Supplier(pricing=pricing_payload(products_count=20, locale=None))
    )
    assert observation.coverage == "UNKNOWN"
    assert "PRICING_TRUNCATED" in observation.coverage_limitations
    assert "PRICING_LOCALE_UNUSABLE" in observation.coverage_limitations
    assert "PRICING_COUNT_UNKNOWN" not in observation.coverage_limitations
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("limited", [False, True])
@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("QuantityAvailableforPackageType", 0, "ZERO_QUANTITY_AVAILABLE"),
        ("QuantityAvailableforPackageType", None, "UNKNOWN_QUANTITY"),
        ("MinimumOrderQuantity", None, "UNKNOWN_MOQ"),
        ("StandardPricing", [], "UNKNOWN_PRICE"),
    ],
)
def test_r8_selected_informational_reason_required(
    field: str, value: object, reason: str, limited: bool, json_mode: bool
) -> None:
    details = details_payload()
    only_details_variation(details)[field] = value
    observation = run(
        make_request(),
        Supplier(details=details, pricing=pricing_payload(products_count=3 if limited else 1)),
    )
    assert observation.outcome == ("HOLD" if limited else "MATCHED")
    assert observation.selected_current_sku == SKU
    assert reason in observation.reasons
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation, {"reasons": [r for r in observation.reasons if r != reason]}, json_mode
        )


# R9: reconcile the observed count flags with the evaluated pricing decision
# and bind a details-locale refusal to its actual stopping stage.
@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize(
    ("coverage", "required_flags"),
    [
        ("COMPLETE", ()),
        ("LIMITED", ("PRICING_TRUNCATED",)),
        ("UNKNOWN", ("PRICING_COUNT_UNKNOWN",)),
    ],
)
@pytest.mark.parametrize(
    "proposed_flags",
    [
        (),
        ("PRICING_TRUNCATED",),
        ("PRICING_COUNT_UNKNOWN",),
        ("PRICING_TRUNCATED", "PRICING_COUNT_UNKNOWN"),
    ],
)
def test_r9_evaluated_pricing_count_limitation_matrix(
    coverage: str,
    required_flags: tuple[str, ...],
    proposed_flags: tuple[str, ...],
    selected: bool,
    json_mode: bool,
) -> None:
    pricing = pricing_payload(
        products=[pricing_product()] if selected else [],
        products_count=int(selected) if coverage == "COMPLETE" else 5,
    )
    if coverage == "UNKNOWN":
        del pricing["ProductsCount"]
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.coverage == coverage
    assert observation.pricing_selection == ("ELIGIBLE" if selected else "NO_MATCH")
    assert observation.selected_current_sku == (SKU if selected else None)
    assert observation.outcome == (
        ("MATCHED" if selected else "NO_MATCH") if coverage == "COMPLETE" else "HOLD"
    )
    count_flags = {"PRICING_TRUNCATED", "PRICING_COUNT_UNKNOWN"}
    assert set(observation.coverage_limitations) & count_flags == set(required_flags)
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    mutation = {
        "coverage_limitations": [
            *(flag for flag in observation.coverage_limitations if flag not in count_flags),
            *proposed_flags,
        ]
    }
    if proposed_flags == required_flags:
        assert _r5_validate_mutation(observation, mutation, json_mode) == observation
    else:
        with pytest.raises(ValidationError):
            _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("condition", ["truncated", "unknown_count", "filter_conflict"])
def test_r9_selected_hold_cannot_claim_details_locale_refusal(
    condition: str, json_mode: bool
) -> None:
    if condition == "truncated":
        pricing = pricing_payload(products_count=3)
    elif condition == "unknown_count":
        pricing = pricing_payload()
        del pricing["ProductsCount"]
    else:
        pricing = pricing_payload(filters={"IsInStock": True, "ExcludeMarketplace": False})
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert observation.selected_current_sku == SKU
    assert observation.catalog_identity == "CONFIRMED"
    assert (observation.region, observation.language, observation.currency) == ("US", "en", "USD")
    assert "DETAILS_LOCALE_UNUSABLE" not in observation.coverage_limitations
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {
                "coverage_limitations": [
                    *observation.coverage_limitations,
                    "DETAILS_LOCALE_UNUSABLE",
                ]
            },
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize(
    ("locale", "reason", "expected_locale"),
    [
        (
            {"Site": "CA", "Language": "en", "Currency": "CAD"},
            "DETAILS_LOCALE_MISMATCH",
            ("CA", "en", "CAD"),
        ),
        (
            {"Site": "CA", "Language": "en"},
            "DETAILS_LOCALE_UNKNOWN",
            ("CA", "en", None),
        ),
        (_OMIT, "DETAILS_LOCALE_UNKNOWN", ("US", "en", "USD")),
    ],
)
def test_r9_details_locale_hold_is_terminal(
    locale: object,
    reason: str,
    expected_locale: tuple[str | None, str | None, str | None],
    json_mode: bool,
) -> None:
    observation = run(
        make_request(),
        Supplier(pricing=pricing_payload(products_count=3), details=details_payload(locale=locale)),
    )
    assert observation.outcome == "HOLD"
    assert reason in observation.reasons
    assert observation.details_requested_sku == SKU
    assert observation.selected_current_sku is None
    assert observation.catalog_identity == "UNKNOWN"
    assert observation.lifecycle_status is None
    assert observation.coverage == "LIMITED"
    assert (observation.region, observation.language, observation.currency) == expected_locale
    assert set(observation.coverage_limitations) == {
        "NO_PAGINATION",
        "PRICING_TRUNCATED",
        "DETAILS_LOCALE_UNUSABLE",
    }
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    without_locale = [
        flag for flag in observation.coverage_limitations if flag != "DETAILS_LOCALE_UNUSABLE"
    ]
    for mutation in (
        {"coverage_limitations": without_locale},
        {"catalog_identity": "MALFORMED"},
        {"lifecycle_status": "Active"},
        {"selected_current_sku": SKU},
        {
            "coverage_limitations": [
                *observation.coverage_limitations,
                "DATASHEET_URL_UNUSABLE",
            ]
        },
    ):
        with pytest.raises(ValidationError):
            _r5_validate_mutation(observation, mutation, json_mode)


@pytest.mark.parametrize("json_mode", [False, True])
def test_r9_details_semantic_failure_cannot_claim_prior_locale_refusal(json_mode: bool) -> None:
    details = details_payload()
    only_details_variation(details)["StandardPricing"] = [
        price_tier(1, "1"),
        price_tier(1, "2"),
    ]
    observation = run(
        make_request(), Supplier(pricing=pricing_payload(products_count=3), details=details)
    )
    assert observation.outcome == "INVALID_RESPONSE"
    assert observation.catalog_identity == "CONFIRMED"
    assert observation.coverage == "LIMITED"
    assert "PRICING_TRUNCATED" in observation.coverage_limitations
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {
                "coverage_limitations": [
                    *observation.coverage_limitations,
                    "DETAILS_LOCALE_UNUSABLE",
                ]
            },
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
def test_r9_unevaluated_pricing_coverage_exceptions(json_mode: bool) -> None:
    # Before selection, either an inconsistent count or unusable locale can
    # explain UNKNOWN coverage without a missing supplier result count.
    contradiction = run(make_request(), Supplier(pricing=pricing_payload(products_count=0)))
    assert contradiction.outcome == "INVALID_RESPONSE"
    assert contradiction.pricing_selection == "NOT_EVALUATED"
    assert contradiction.coverage == "UNKNOWN"
    assert contradiction.coverage_limitations == ["NO_PAGINATION"]
    assert _r5_validate_mutation(contradiction, {}, json_mode) == contradiction

    truncated = run(
        make_request(), Supplier(pricing=pricing_payload(products_count=5, locale=None))
    )
    assert truncated.outcome == "HOLD"
    assert truncated.pricing_selection == "NOT_EVALUATED"
    assert truncated.coverage == "UNKNOWN"
    assert set(truncated.coverage_limitations) == {
        "NO_PAGINATION",
        "PRICING_TRUNCATED",
        "PRICING_LOCALE_UNUSABLE",
    }
    assert _r5_validate_mutation(truncated, {}, json_mode) == truncated


@pytest.mark.parametrize("json_mode", [False, True])
def test_r9_missing_variation_is_not_missing_count(json_mode: bool) -> None:
    pricing = pricing_payload(products=[pricing_product(ProductVariations=None)])
    observation = run(make_request(), Supplier(pricing=pricing))
    assert observation.outcome == "HOLD"
    assert observation.pricing_selection == "HOLD"
    assert observation.coverage == "COMPLETE"
    assert "COVERAGE_LIMITED" in observation.reasons
    assert observation.coverage_limitations == ["NO_PAGINATION"]
    assert _r5_validate_mutation(observation, {}, json_mode) == observation


@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("unknown_count", [False, True])
def test_r9_failed_continuation_retains_evaluated_pricing_count(
    unknown_count: bool, json_mode: bool
) -> None:
    pricing = pricing_payload(products_count=3)
    if unknown_count:
        del pricing["ProductsCount"]
    response = json_response(pricing)
    response.headers["X-RateLimit-Remaining"] = "0"
    supplier = Supplier(pricing=response)
    observation = run(make_request(), supplier)
    expected = "PRICING_COUNT_UNKNOWN" if unknown_count else "PRICING_TRUNCATED"
    assert observation.outcome == "QUOTA_EXHAUSTED"
    assert observation.pricing_selection == "ELIGIBLE"
    assert observation.details_requested_sku == SKU
    assert observation.selected_current_sku is None
    assert supplier.count("/productdetails") == 0
    assert expected in observation.coverage_limitations
    assert _r5_validate_mutation(observation, {}, json_mode) == observation
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {
                "coverage_limitations": [
                    flag for flag in observation.coverage_limitations if flag != expected
                ]
            },
            json_mode,
        )


@pytest.mark.parametrize("json_mode", [False, True])
def test_r9_details_locale_hold_cannot_claim_later_catalog_url_evaluation(json_mode: bool) -> None:
    observation = run(make_request(), Supplier(details=details_payload(locale=None)))
    assert observation.outcome == "HOLD"
    assert "DETAILS_LOCALE_UNKNOWN" in observation.reasons
    assert observation.catalog_identity == "UNKNOWN"
    with pytest.raises(ValidationError):
        _r5_validate_mutation(
            observation,
            {
                "coverage_limitations": [
                    *observation.coverage_limitations,
                    "PRODUCT_URL_UNUSABLE",
                ]
            },
            json_mode,
        )
