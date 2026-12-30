"""Synthetic LAN Lantern inventory-to-observation composition controls.

All quantities, revisions, identities, prices and responses are invented.
The existing supplier mock is the transport boundary, not the allocator,
adapter, client or report validators.
"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx2
import pytest
from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from pydantic import ValidationError
from test_digikey_adapter import (
    HISTORICAL_SKU,
    MANUFACTURER,
    MPN,
    SKU,
    Supplier,
    details_payload,
    encode,
    only_details_variation,
    price_tier,
    pricing_payload,
    pricing_product,
    pricing_variation,
    settings,
)

from circuit_ci.core.schemas import StrictStateModel
from circuit_ci.core.sourcing import InventoryRequirementV1, InventoryUnitV1
from circuit_ci.providers import digikey
from circuit_ci.providers.digikey import DigikeyClient, DigikeyObservationV1


def requirement(identifier, *, required=1, spare=0):
    return InventoryRequirementV1.model_validate(
        dict(
            requirement_id=identifier,
            part=dict(manufacturer=MANUFACTURER, mpn=MPN),
            required_revision="fixture-R1",
            required_qty=required,
            spare_qty=spare,
        )
    )


def unit(identifier, **overrides):
    data = dict(
        unit_id=identifier,
        part=dict(manufacturer=MANUFACTURER, mpn=MPN),
        revision="fixture-R1",
        ownership="OWNED",
        condition_verified=True,
        available=True,
        revision_verified=True,
    )
    data.update(overrides)
    return InventoryUnitV1.model_validate(data)


def intent(identifier, **overrides):
    data = dict(
        requirement_id=identifier,
        requested_packaging="CUT_TAPE",
        required_current_sku=SKU,
        historical_sku_hint=HISTORICAL_SKU,
    )
    data.update(overrides)
    return data


def lantern_data():
    return dict(
        request_version="v1",
        execution_mode="MOCK",
        requirements=[
            requirement("lantern-03", required=4),
            requirement("lantern-01"),
            requirement("lantern-02", required=2, spare=1),
        ],
        units=[
            unit("fixture-b"),
            unit("fixture-a"),
            unit("unavailable", available=False),
            unit("wrong-revision", revision="fixture-R2"),
            unit("unknown-revision", revision=None, revision_verified=False),
            unit("ordered", ownership="ORDERED"),
            unit("unqualified", condition_verified=False),
        ],
        intents=[intent("lantern-01"), intent("lantern-02"), intent("lantern-03")],
    )


def request(data=None):
    assert hasattr(digikey, "DigikeyInventorySourcingRequestV1"), "composition API missing"
    return digikey.DigikeyInventorySourcingRequestV1.model_validate(
        lantern_data() if data is None else data
    )


def run(data=None, supplier=None):
    supplier = Supplier() if supplier is None else supplier
    prepared = request(data)
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        report = digikey.resolve_inventory_gaps(prepared, client)
    return report, supplier


def test_lantern_allocation_and_real_wire_sequence():
    report, supplier = run()
    assert [
        (line.gap.requirement.requirement_id, line.gap.allocated_unit_ids, line.gap.uncovered_qty)
        for line in report.lines
    ] == [
        ("lantern-01", ["fixture-a"], 0),
        ("lantern-02", ["fixture-b"], 2),
        ("lantern-03", [], 4),
    ]
    assert report.lines[0].not_attempted_reason == "COVERED"
    assert report.lines[0].observation is None
    assert [line.observation.outcome for line in report.lines[1:]] == ["MATCHED", "MATCHED"]
    assert supplier.count("/token") == 1
    assert supplier.count("/pricing") == 2
    assert supplier.count("/productdetails") == 2
    assert len(supplier.requests) == 5
    for line, quantity in zip(report.lines[1:], [2, 4], strict=True):
        assert line.observation.uncovered_qty == quantity
        assert line.observation.requirement_id == line.gap.requirement.requirement_id
        assert line.observation.selected_current_sku == SKU
        assert line.observation.standard_pricing[0].unit_price == Decimal("0.0123")
        assert line.observation.physical_fit == "UNVERIFIED"
        assert line.observation.live_procurement_qualified is False
        assert line.observation.landed_cost is None
        assert line.observation.order_increment is None
        assert line.observation.committed_delivery_date is None
        assert line.observation.shipping_cost is None
        assert line.observation.tax_cost is None
        assert line.observation.available_quantity == 500
    assert report.lines[1].observation.endpoint_provenance == [
        "OAUTH2_TOKEN",
        "PRODUCT_PRICING",
        "PRODUCT_DETAILS",
    ]
    assert report.lines[2].observation.endpoint_provenance == ["PRODUCT_PRICING", "PRODUCT_DETAILS"]


@given(st.permutations([0, 1, 2]), st.permutations(list(range(7))), st.permutations([0, 1, 2]))
@hypothesis_settings(max_examples=20, deadline=None)
def test_permutation_conservation(requirements, units, intents):
    data = lantern_data()
    for key, order in [("requirements", requirements), ("units", units), ("intents", intents)]:
        data[key] = [data[key][i] for i in order]
    report = digikey.resolve_inventory_gaps(request(data))
    assert [(line.gap.allocated_unit_ids, line.gap.uncovered_qty) for line in report.lines] == [
        (["fixture-a"], 0),
        (["fixture-b"], 2),
        ([], 4),
    ]
    assert [line.not_attempted_reason for line in report.lines] == [
        "COVERED",
        "NO_CLIENT",
        "NO_CLIENT",
    ]


@pytest.mark.parametrize("kind", ["empty", "covered", "missing", "unsupported"])
def test_non_dispatch(kind):
    data = lantern_data()
    data["requirements"] = [] if kind == "empty" else [requirement("lantern-01")]
    data["units"] = [unit("fixture-a")] if kind == "covered" else []
    data["intents"] = (
        [intent("lantern-01", requested_packaging="REEL")] if kind == "unsupported" else []
    )
    report, supplier = run(data)
    assert not supplier.requests
    assert len(report.lines) == (0 if kind == "empty" else 1)
    if report.lines:
        assert (
            report.lines[0].not_attempted_reason
            == {
                "covered": "COVERED",
                "missing": "MISSING_INTENT",
                "unsupported": "UNSUPPORTED_PACKAGING",
            }[kind]
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate-req",
        "duplicate-unit",
        "duplicate-intent",
        "unknown-intent",
        "bad-last-unit",
        "bound",
        "live",
    ],
)
def test_whole_batch_rejected_before_wire(mutation):
    data = lantern_data()
    if mutation == "duplicate-req":
        data["requirements"].append(data["requirements"][0])
    elif mutation == "duplicate-unit":
        data["units"].append(data["units"][0])
    elif mutation == "duplicate-intent":
        data["intents"].append(data["intents"][0])
    elif mutation == "unknown-intent":
        data["intents"].append(intent("not-in-batch"))
    elif mutation == "bad-last-unit":
        data["units"].append(unit("late").model_copy(update={"available": "true"}))
    elif mutation == "bound":
        data["units"] = []
    else:
        data["execution_mode"] = "LIVE"
    supplier = Supplier()
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        with pytest.raises(ValueError):
            digikey.resolve_inventory_gaps(request(data), client)
    assert not supplier.requests


def test_reject_live_client_even_for_empty_batch():
    data = dict(request_version="v1", execution_mode="MOCK", requirements=[], units=[], intents=[])
    with DigikeyClient(settings(), live=True) as client:
        with pytest.raises(ValueError):
            digikey.resolve_inventory_gaps(request(data), client)


def test_offline_without_client_and_with_offline_client():
    data = lantern_data()
    data["execution_mode"] = "OFFLINE"
    report = digikey.resolve_inventory_gaps(request(data))
    assert report.lines[1].not_attempted_reason == "NO_CLIENT"
    with DigikeyClient(settings()) as client:
        report = digikey.resolve_inventory_gaps(request(data), client)
    assert [line.observation.outcome for line in report.lines[1:]] == ["UNAVAILABLE", "UNAVAILABLE"]
    assert all(not line.observation.attempt_history for line in report.lines[1:])
    assert all(line.observation.transport_mode == "OFFLINE" for line in report.lines[1:])


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("identity", "MISMATCH"),
        ("package", "MISMATCH"),
        ("coverage", "HOLD"),
        ("locale", "HOLD"),
        ("selected-held", "HOLD"),
        ("zero", "MATCHED"),
        ("missing-stock", "MATCHED"),
    ],
)
def test_independent_provider_observations(kind, expected):
    pricing = pricing_payload()
    details = details_payload()
    if kind == "identity":
        pricing = pricing_payload(products=[pricing_product(ManufacturerProductNumber="OTHER")])
    elif kind == "package":
        pricing = pricing_payload(
            products=[
                pricing_product(
                    ProductVariations=[
                        pricing_variation(PackageType={"Id": 1, "Name": "Tape & Reel (TR)"})
                    ]
                )
            ]
        )
    elif kind == "coverage":
        pricing = pricing_payload(products=[], products_count=2)
    elif kind == "locale":
        pricing = pricing_payload(locale={"Site": "CA", "Language": "en", "Currency": "CAD"})
    elif kind == "selected-held":
        pricing = pricing_payload(products_count=2)
    elif kind in ("zero", "missing-stock"):
        variation = only_details_variation(details)
        if kind == "zero":
            variation["QuantityAvailableforPackageType"] = 0
        else:
            variation.pop("QuantityAvailableforPackageType")
    report, supplier = run(supplier=Supplier(pricing=pricing, details=details))
    for line in report.lines[1:]:
        obs = line.observation
        assert obs.outcome == expected
        if kind == "selected-held":
            assert obs.selected_current_sku == SKU
        if kind == "zero":
            assert obs.available_quantity == 0
        if kind == "missing-stock":
            assert obs.available_quantity is None
    assert supplier.count("/pricing") == 2
    assert supplier.count("/token") == 1


@pytest.mark.parametrize(
    "status,headers,first",
    [
        (429, {}, "RATE_LIMITED"),
        (200, {"X-RateLimit-Remaining": "0"}, "QUOTA_EXHAUSTED"),
    ],
)
def test_client_quota_is_shared_across_gaps(status, headers, first):
    supplier = Supplier(
        pricing=httpx2.Response(status, text=encode(pricing_payload()), headers=headers)
    )
    report, supplier = run(supplier=supplier)
    assert report.lines[1].observation.outcome == first
    assert report.lines[2].observation.outcome == "QUOTA_EXHAUSTED"
    assert not report.lines[2].observation.attempt_history
    assert supplier.count("/token") == 1
    assert supplier.count("/pricing") == 1
    assert len(supplier.requests) == 2


@pytest.mark.parametrize("status", [401, 403])
def test_terminal_authorization_blocks_later_dispatch(status):
    supplier = Supplier(pricing=httpx2.Response(status))
    report, supplier = run(supplier=supplier)
    assert report.lines[1].observation.outcome == {401: "UNAUTHORIZED", 403: "FORBIDDEN"}[status]
    assert report.lines[2].not_attempted_reason == "AUTHORIZATION_BLOCKED"
    assert report.lines[2].observation is None
    assert supplier.count("/pricing") == (2 if status == 401 else 1)
    assert supplier.count("/token") == (2 if status == 401 else 1)


def test_known_bad_naive_envelope_and_exact_roundtrip():
    report, _ = run()

    class Naive(StrictStateModel):
        observation: DigikeyObservationV1

    naive = Naive(observation=report.lines[1].observation)
    with pytest.raises(ValidationError):
        Naive.model_validate_json(naive.model_dump_json())
    cls = type(report)
    assert cls.model_validate(report.model_dump()) == report
    encoded = report.model_dump_json()
    decoded = cls.model_validate_json(encoded)
    assert decoded == report
    assert (
        decoded.lines[1].observation.standard_pricing[1].unit_price.as_tuple()
        == Decimal("0.0100").as_tuple()
    )
    assert "fixture-secret" not in encoded and "fixture-token" not in encoded


@pytest.mark.parametrize(
    "kind",
    [
        "id",
        "quantity",
        "manufacturer",
        "mpn",
        "packaging",
        "current-sku",
        "historical-sku",
        "swapped",
        "duplicate",
        "missing",
        "overlap",
        "mode",
        "qualified",
        "fit",
        "false-as-int",
        "reason",
        "request",
    ],
)
@pytest.mark.parametrize("json_mode", [False, True])
def test_report_cannot_accept_altered_relationship(kind, json_mode):
    report, _ = run()
    data = json.loads(report.model_dump_json()) if json_mode else report.model_dump()
    lines = data["lines"]
    obs = lines[1]["observation"]
    if kind == "id":
        obs["requirement_id"] = "lantern-03"
    elif kind == "quantity":
        obs["uncovered_qty"] = 999
    elif kind == "manufacturer":
        obs["manufacturer"] = "Other"
    elif kind == "mpn":
        obs["mpn"] = "Other"
    elif kind == "packaging":
        obs["requested_packaging"] = "BULK"
    elif kind == "current-sku":
        obs["required_current_sku"] = "OTHER"
    elif kind == "historical-sku":
        obs["historical_sku_hint"] = "UNRELATED"
    elif kind == "swapped":
        lines[1]["observation"], lines[2]["observation"] = lines[2]["observation"], obs
    elif kind == "duplicate":
        lines.append(lines[0])
    elif kind == "missing":
        lines.pop()
    elif kind == "overlap":
        lines[1]["gap"]["allocated_unit_ids"] = ["fixture-a"]
        lines[1]["supplier_request"]["gap"]["allocated_unit_ids"] = ["fixture-a"]
    elif kind == "mode":
        obs["transport_mode"] = "LIVE"
    elif kind == "qualified":
        data["live_procurement_qualified"] = True
    elif kind == "fit":
        data["physical_fit"] = "VERIFIED"
    elif kind == "false-as-int":
        data["live_procurement_qualified"] = 0
    elif kind == "reason":
        lines[0]["not_attempted_reason"] = "NO_CLIENT"
    else:
        lines[1]["supplier_request"]["required_current_sku"] = "OTHER"
    with pytest.raises(ValueError):
        if json_mode:
            type(report).model_validate_json(json.dumps(data))
        else:
            type(report).model_validate(data)


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1", "1e9999", "0.1x", 0.01, True, None])
def test_nested_json_malformed_prices_are_rejected(bad):
    report, _ = run()
    data = json.loads(report.model_dump_json())
    data["lines"][1]["observation"]["standard_pricing"][0]["unit_price"] = bad
    with pytest.raises(ValueError):
        type(report).model_validate_json(json.dumps(data))


def test_duplicate_nested_json_and_python_coercion_rejected():
    report, _ = run()
    encoded = report.model_dump_json()
    corrupted = encoded.replace(
        '"unit_price":"0.0123"', '"unit_price":"0.0123","unit_price":"0.0123"', 1
    )
    assert corrupted != encoded
    with pytest.raises(ValueError):
        type(report).model_validate_json(corrupted)
    data = report.model_dump()
    data["lines"][1]["observation"]["standard_pricing"][0]["unit_price"] = "0.0123"
    with pytest.raises(ValueError):
        type(report).model_validate(data)


def test_unchecked_nested_instances_are_revalidated():
    report, _ = run()
    bad = report.lines[1].observation.model_copy(update={"uncovered_qty": "2"})
    line = report.lines[1].model_copy(update={"observation": bad})
    candidate = report.model_copy(update={"lines": [report.lines[0], line, report.lines[2]]})
    with pytest.raises(ValueError):
        type(report).model_validate(candidate)


@pytest.mark.parametrize("first_status", [404, 503])
def test_failure_does_not_discard_later_independent_observation(first_status):
    supplier = Supplier()

    def mixed_transport(call):
        if call.url.path.endswith("/pricing") and not supplier.requests:
            # The token precedes product requests, so test via pricing count below.
            raise AssertionError("token missing")
        if call.url.path.endswith("/pricing") and supplier.count("/pricing") == 0:
            supplier.requests.append(call)
            return httpx2.Response(first_status)
        return supplier(call)

    with DigikeyClient(settings(), transport=httpx2.MockTransport(mixed_transport)) as client:
        report = digikey.resolve_inventory_gaps(request(), client)
    assert (
        report.lines[1].observation.outcome
        == {404: "NOT_FOUND", 503: "UNEXPECTED_STATUS"}[first_status]
    )
    assert report.lines[2].observation.outcome == "MATCHED"
    assert supplier.count("/pricing") == 2
    assert supplier.count("/productdetails") == 1
    assert supplier.count("/token") == 1


@pytest.mark.parametrize("status", [401, 403])
def test_oauth_refusal_blocks_future_requirements(status):
    calls = []

    def refuse(call):
        calls.append(call.url.path)
        assert call.url.path.endswith("/token")
        return httpx2.Response(status)

    with DigikeyClient(settings(), transport=httpx2.MockTransport(refuse)) as client:
        report = digikey.resolve_inventory_gaps(request(), client)
    assert report.lines[1].observation.outcome == {401: "UNAUTHORIZED", 403: "FORBIDDEN"}[status]
    assert report.lines[2].not_attempted_reason == "AUTHORIZATION_BLOCKED"
    assert calls == ["/v1/oauth2/token"]


def test_quota_on_successful_response_retains_that_observation():
    supplier = Supplier(
        pricing=httpx2.Response(
            200,
            text=encode(pricing_payload(products=[], products_count=0)),
            headers={"X-BurstLimit-Remaining": "0"},
        )
    )
    report, supplier = run(supplier=supplier)
    assert report.lines[1].observation.outcome == "NO_MATCH"
    assert report.lines[2].observation.outcome == "QUOTA_EXHAUSTED"
    assert supplier.count("/pricing") == 1
    assert supplier.count("/productdetails") == 0
    assert supplier.count("/token") == 1
    # A separately valid second observation cannot be grafted onto a latched batch.
    successful, _ = run()
    forged = report.model_dump()
    forged["lines"][2] = successful.lines[2].model_dump()
    with pytest.raises(ValueError):
        type(report).model_validate(forged)


def test_terminal_refusal_cannot_be_followed_by_independently_valid_match():
    report, _ = run(supplier=Supplier(pricing=httpx2.Response(403)))
    successful, _ = run()
    forged = report.model_dump()
    forged["lines"][2] = successful.lines[2].model_dump()
    with pytest.raises(ValueError):
        type(report).model_validate(forged)


def test_no_client_is_explicit_and_not_forgeable_into_client_execution():
    report = digikey.resolve_inventory_gaps(request())
    assert [line.not_attempted_reason for line in report.lines] == [
        "COVERED",
        "NO_CLIENT",
        "NO_CLIENT",
    ]
    assert report.client_available is False
    with pytest.raises(ValueError):
        type(report).model_validate(report.model_copy(update={"client_available": True}))


@pytest.mark.parametrize("mode", ["LIVE", "OFFLINE"])
def test_injected_client_mode_mismatch_rejected_without_wire(mode):
    supplier = Supplier()
    data = lantern_data()
    data["execution_mode"] = "MOCK" if mode == "LIVE" else "OFFLINE"
    if mode == "LIVE":
        client = DigikeyClient(settings(), live=True)
    else:
        client = DigikeyClient(settings(), transport=httpx2.MockTransport(supplier))
    with client, pytest.raises(ValueError):
        digikey.resolve_inventory_gaps(request(data), client)
    assert not supplier.requests


@pytest.mark.parametrize(
    "price",
    [
        "0",
        "-0.000",
        "1E-128",
        "0.00012300",
        "1.234567890123456789012345678901234567890123456789",
        "1E+128",
    ],
)
def test_exact_decimal_representation_preserved(price):
    details = details_payload()
    only_details_variation(details)["StandardPricing"] = [price_tier(1, price, price)]
    report, _ = run(supplier=Supplier(details=details))
    raw = report.model_dump_json()
    decoded = type(report).model_validate_json(raw)
    actual = decoded.lines[1].observation.standard_pricing[0]
    assert actual.unit_price.as_tuple() == Decimal(price).as_tuple()
    assert actual.total_price.as_tuple() == Decimal(price).as_tuple()
    assert type(report).model_validate(report.model_dump()) == report


def test_invalid_nested_json_object_and_relaxed_validation_rejected():
    report, _ = run()
    data = json.loads(report.model_dump_json())
    data["lines"][1]["observation"] = ["not-an-observation"]
    with pytest.raises(ValueError):
        type(report).model_validate_json(json.dumps(data))
    with pytest.raises(ValueError):
        type(report).model_validate_json(report.model_dump_json(), strict=False)
    with pytest.raises(ValueError):
        type(report).model_validate_json(report.model_dump_json(), extra="ignore")


def test_spd_inspector_exact_identity_historical_hint_only():
    # Public reference part identifier; all supplier data below is invented.
    manufacturer = "TE Connectivity"
    mpn = "2309407-1"
    historical = "A126758CT-ND"
    synthetic_sku = "111-ND"
    product_url = "https://www.digikey.com/product-detail/en/fixture/2309407-1/111-ND/1234567"
    pricing = pricing_payload(
        products=[
            pricing_product(
                ManufacturerProductNumber=mpn,
                Manufacturer={"Id": 1, "Name": manufacturer},
                OtherNames=[historical],
                ProductUrl=product_url,
            )
        ]
    )
    details = details_payload()
    details["Product"].update(
        ManufacturerProductNumber=mpn,
        Manufacturer={"Id": 1, "Name": manufacturer},
        ProductUrl=product_url,
    )
    req = requirement("spd-socket").model_copy(
        update={"part": {"manufacturer": manufacturer, "mpn": mpn}}
    )
    data = dict(
        request_version="v1",
        execution_mode="MOCK",
        requirements=[req],
        units=[],
        intents=[intent("spd-socket", required_current_sku=None, historical_sku_hint=historical)],
    )
    report, supplier = run(data, Supplier(pricing=pricing, details=details))
    obs = report.lines[0].observation
    assert obs.outcome == "MATCHED"
    assert obs.mpn == mpn
    assert obs.manufacturer == manufacturer
    assert obs.selected_current_sku == synthetic_sku
    assert obs.historical_sku_hint == historical
    assert obs.historical_alias_evidence == "OBSERVED"
    assert obs.physical_fit == "UNVERIFIED"
    assert supplier.count("/pricing") == supplier.count("/productdetails") == 1


@pytest.mark.parametrize("mutation", ["unchecked-unit", "unchecked-intent", "unchecked-mode"])
def test_workflow_revalidates_unchecked_request_before_transport(mutation):
    prepared = request()
    if mutation == "unchecked-unit":
        prepared = prepared.model_copy(
            update={
                "units": [*prepared.units, unit("late").model_copy(update={"available": "yes"})]
            }
        )
    elif mutation == "unchecked-intent":
        prepared = prepared.model_copy(
            update={"intents": [*prepared.intents, prepared.intents[-1]]}
        )
    else:
        prepared = prepared.model_copy(update={"execution_mode": "LIVE"})
    supplier = Supplier()
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        with pytest.raises(ValueError):
            digikey.resolve_inventory_gaps(prepared, client)
    assert not supplier.requests


def test_mixed_missing_and_unsupported_intents_do_not_consume_dispatches():
    data = lantern_data()
    data["requirements"].extend([requirement("lantern-04"), requirement("lantern-05")])
    data["intents"].append(intent("lantern-05", requested_packaging="TRAY"))
    report, supplier = run(data)
    assert [line.not_attempted_reason for line in report.lines] == [
        "COVERED",
        None,
        None,
        "MISSING_INTENT",
        "UNSUPPORTED_PACKAGING",
    ]
    assert len(supplier.requests) == 5


def test_invalid_nested_intent_unknown_key_rejected_before_dispatch():
    data = lantern_data()
    data["intents"][-1]["unrecognized"] = "should not disappear"
    supplier = Supplier()
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        with pytest.raises(ValueError):
            digikey.resolve_inventory_gaps(request(data), client)
    assert not supplier.requests


def test_report_matches_independent_allocation_even_if_locally_balanced():
    report, _ = run()
    forged = report.model_dump()
    # Move the two units to the wrong requirements while keeping individual
    # quantities conserved. Both InventoryGapV1 objects remain valid alone.
    forged["lines"][0]["gap"]["allocated_unit_ids"] = ["fixture-b"]
    forged["lines"][1]["gap"]["allocated_unit_ids"] = ["fixture-a"]
    forged["lines"][1]["supplier_request"]["gap"]["allocated_unit_ids"] = ["fixture-a"]
    with pytest.raises(ValueError):
        type(report).model_validate(forged)


def test_no_client_empty_batch_without_credentials():
    data = dict(
        request_version="v1", execution_mode="OFFLINE", requirements=[], units=[], intents=[]
    )
    report = digikey.resolve_inventory_gaps(request(data))
    assert report.lines == []
    assert report.client_available is False
    assert type(report).model_validate_json(report.model_dump_json()) == report
