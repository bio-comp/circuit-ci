"""Synthetic LAN Lantern inventory-to-observation composition controls.

All quantities, revisions, identities, prices and responses are invented.
The existing supplier mock is the transport boundary, not the allocator,
adapter, client or report validators.
"""

from __future__ import annotations

import json
import logging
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


# R1 controls use the actual qualified client and transport. Mutations below
# must pass the independently qualified observation validator before the report
# is asked to reject a contradictory invocation history.
def _r1_validate(report, payload, ingress):
    if ingress == "json":
        return type(report).model_validate_json(json.dumps(payload))
    return type(report).model_validate(payload)


def _r1_dump(model, ingress):
    return model.model_dump(mode="json" if ingress == "json" else "python")


def _r1_verify_observation(payload, ingress):
    if ingress == "json":
        return DigikeyObservationV1.model_validate_json(json.dumps(payload))
    return DigikeyObservationV1.model_validate(payload)


def _r1_sequence(*, terminal):
    supplier = Supplier()

    def respond(call):
        response = supplier(call)
        if call.url.path.endswith("/pricing") and supplier.count("/pricing") == 1:
            return httpx2.Response(401)
        if (
            terminal
            and call.url.path.endswith("/productdetails")
            and supplier.count("/productdetails") == 1
        ):
            return httpx2.Response(401)
        return response

    with DigikeyClient(settings(), transport=httpx2.MockTransport(respond)) as client:
        report = digikey.resolve_inventory_gaps(request(), client)
    return report, [path.rsplit("/", 1)[-1] for path in supplier.paths]


def test_r1_retry_budget_terminal_authentication_wire():
    report, calls = _r1_sequence(terminal=True)
    first = report.lines[1].observation
    assert first.outcome == "HOLD"
    assert "REQUEST_BUDGET_EXHAUSTED" in first.reasons
    assert [
        (attempt.operation, attempt.http_status, attempt.result)
        for attempt in first.attempt_history
    ] == [
        ("OAUTH2_TOKEN", 200, "OK"),
        ("PRODUCT_PRICING", 401, "UNAUTHORIZED"),
        ("OAUTH2_TOKEN", 200, "OK"),
        ("PRODUCT_PRICING", 200, "OK"),
        ("PRODUCT_DETAILS", 401, "UNAUTHORIZED"),
    ]
    assert calls == ["token", "pricing", "token", "pricing", "productdetails"]
    assert report.lines[2].not_attempted_reason == "AUTHORIZATION_BLOCKED"
    assert report.lines[2].observation is None


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r1_retry_budget_terminal_authentication_report(ingress):
    report, _ = _r1_sequence(terminal=True)
    payload = _r1_dump(report, ingress)
    payload["lines"][2].update(
        observation=None, supplier_request=None, not_attempted_reason="AUTHORIZATION_BLOCKED"
    )
    restored = _r1_validate(report, payload, ingress)
    assert restored.lines[1].observation == report.lines[1].observation
    assert restored.lines[2].not_attempted_reason == "AUTHORIZATION_BLOCKED"
    matched, _ = run()
    payload["lines"][2] = _r1_dump(matched.lines[2], ingress)
    with pytest.raises(ValueError):
        _r1_validate(report, payload, ingress)


def test_r1_recovered_401_does_not_block_next_gap():
    report, calls = _r1_sequence(terminal=False)
    assert [line.observation.outcome for line in report.lines[1:]] == ["MATCHED", "MATCHED"]
    assert calls == [
        "token",
        "pricing",
        "token",
        "pricing",
        "productdetails",
        "pricing",
        "productdetails",
    ]
    assert type(report).model_validate_json(report.model_dump_json()) == report


@pytest.mark.parametrize("stage", ["pricing", "details"])
@pytest.mark.parametrize("status", [401, 403])
def test_r1_auth_refusal_takes_precedence_over_latched_quota(stage, status):
    refusal = httpx2.Response(status, headers={"X-RateLimit-Remaining": "0"})
    supplier = Supplier(**{stage: refusal})
    report, _ = run(supplier=supplier)
    first = report.lines[1].observation
    assert first.outcome == ("QUOTA_EXHAUSTED" if status == 401 else "FORBIDDEN")
    assert first.attempt_history[-1].http_status == status
    assert first.quota_evidence[-1].rate_remaining == 0
    assert report.lines[2].not_attempted_reason == "AUTHORIZATION_BLOCKED"
    assert supplier.count("/token") == 1
    assert supplier.count("/pricing") == 1
    assert supplier.count("/productdetails") == (1 if stage == "details" else 0)
    assert type(report).model_validate_json(report.model_dump_json()) == report


def _r1_invalid_request(*, first=False):
    data = lantern_data()
    target = "lantern-02" if first else "lantern-03"
    for index, original in enumerate(data["requirements"]):
        if original.requirement_id == target:
            raw = original.model_dump()
            raw["part"]["mpn"] = "bad/path"
            data["requirements"][index] = InventoryRequirementV1.model_validate(raw)
    return data


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("first", [False, True])
def test_r1_invalid_pricing_identifier_never_has_product_attempts(ingress, first):
    data = _r1_invalid_request(first=first)
    report, supplier = run(data)
    index = 1 if first else 2
    actual = report.lines[index].observation
    assert actual.outcome == "HOLD" and actual.reasons == ["INVALID_IDENTIFIER"]
    assert not actual.attempt_history
    assert supplier.count("/pricing") == 1 and supplier.count("/productdetails") == 1
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
    # Match the quantity/identity exactly, with independent successful evidence
    # otherwise conforming to the 7C.1 schema. Invalid pricing path is the only
    # deterministic contradiction tested here.
    matched, _ = run()
    observation = _r1_dump(matched.lines[index].observation, ingress)
    observation.update(mpn="bad/path", observed_mpn="bad/path", uncovered_qty=actual.uncovered_qty)
    _r1_verify_observation(observation, ingress)
    payload = _r1_dump(report, ingress)
    payload["lines"][index]["observation"] = observation
    with pytest.raises(ValueError):
        _r1_validate(report, payload, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("latched", [False, True])
def test_r1_valid_pricing_identifier_cannot_claim_local_identifier_refusal(ingress, latched):
    supplier = Supplier(pricing=httpx2.Response(429)) if latched else Supplier()
    report, _ = run(supplier=supplier)
    invalid, _ = run(
        _r1_invalid_request(),
        supplier=Supplier(pricing=httpx2.Response(429)) if latched else Supplier(),
    )
    observation = _r1_dump(invalid.lines[2].observation, ingress)
    observation["mpn"] = MPN
    _r1_verify_observation(observation, ingress)
    payload = _r1_dump(report, ingress)
    payload["lines"][2]["observation"] = observation
    with pytest.raises(ValueError):
        _r1_validate(report, payload, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r1_identifier_validation_precedes_quota_even_after_latch(ingress):
    report, supplier = run(_r1_invalid_request(), supplier=Supplier(pricing=httpx2.Response(429)))
    assert report.lines[1].observation.outcome == "RATE_LIMITED"
    assert report.lines[2].observation.reasons == ["INVALID_IDENTIFIER"]
    assert not report.lines[2].observation.attempt_history
    assert supplier.count("/token") == 1 and supplier.count("/pricing") == 1
    assert supplier.count("/productdetails") == 0
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
    valid, _ = run(supplier=Supplier(pricing=httpx2.Response(429)))
    observation = _r1_dump(valid.lines[2].observation, ingress)
    observation["mpn"] = "bad/path"
    _r1_verify_observation(observation, ingress)
    payload = _r1_dump(report, ingress)
    payload["lines"][2]["observation"] = observation
    with pytest.raises(ValueError):
        _r1_validate(report, payload, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r1_fresh_budget_cannot_be_exhausted_without_attempts(ingress):
    report, _ = run()
    invalid, _ = run(_r1_invalid_request(first=True))
    observation = _r1_dump(invalid.lines[1].observation, ingress)
    observation.update(
        mpn=MPN,
        uncovered_qty=report.lines[1].gap.uncovered_qty,
        reasons=["REQUEST_BUDGET_EXHAUSTED"],
    )
    _r1_verify_observation(observation, ingress)
    payload = _r1_dump(report, ingress)
    payload["lines"][1]["observation"] = observation
    with pytest.raises(ValueError):
        _r1_validate(report, payload, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r1_existing_client_latch_and_fresh_budget_are_distinct(ingress):
    supplier = Supplier(pricing=httpx2.Response(429))
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        digikey.resolve_inventory_gaps(request(), client)
        report = digikey.resolve_inventory_gaps(request(_r1_invalid_request()), client)
    assert supplier.count("/token") == 1 and supplier.count("/pricing") == 1
    assert report.lines[1].observation.outcome == "QUOTA_EXHAUSTED"
    assert report.lines[2].observation.reasons == ["INVALID_IDENTIFIER"]
    assert all(not line.observation.attempt_history for line in report.lines[1:])
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("mode", ["MOCK", "OFFLINE"])
@pytest.mark.parametrize("closed", [False, True])
def test_r1_adjacent_local_unavailability(ingress, mode, closed):
    data = lantern_data()
    data["execution_mode"] = mode
    supplier = Supplier()
    transport = httpx2.MockTransport(supplier) if mode == "MOCK" else None
    with DigikeyClient(settings(), transport=transport) as client:
        if closed:
            client.close()
        report = digikey.resolve_inventory_gaps(request(data), client)
    expected = "TRANSPORT_UNAVAILABLE" if closed else "LIVE_ACCESS_NOT_ENABLED"
    if mode == "MOCK" and not closed:
        assert [line.observation.outcome for line in report.lines[1:]] == ["MATCHED", "MATCHED"]
    else:
        assert not supplier.requests
        assert all(line.observation.reasons == [expected] for line in report.lines[1:])
        assert all(not line.observation.attempt_history for line in report.lines[1:])
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r1_mock_cannot_claim_live_disabled_refusal(ingress):
    data = lantern_data()
    data["execution_mode"] = "OFFLINE"
    with DigikeyClient(settings()) as client:
        offline = digikey.resolve_inventory_gaps(request(data), client)
    report, _ = run()
    observation = _r1_dump(offline.lines[1].observation, ingress)
    observation["transport_mode"] = "MOCK"
    _r1_verify_observation(observation, ingress)
    payload = _r1_dump(report, ingress)
    payload["lines"][1]["observation"] = observation
    with pytest.raises(ValueError):
        _r1_validate(report, payload, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r1_non_auth_budget_refusal_does_not_block_fresh_next_budget(ingress):
    now = 0.0
    supplier = Supplier()

    def respond(call):
        nonlocal now
        response = supplier(call)
        if call.url.path.endswith("/pricing"):
            if supplier.count("/pricing") == 1:
                return httpx2.Response(401)
            if supplier.count("/pricing") == 2:
                now += 301  # The refreshed token expires before details.
        return response

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(respond), clock=lambda: now
    ) as client:
        report = digikey.resolve_inventory_gaps(request(), client)
    first = report.lines[1].observation
    assert first.outcome == "HOLD" and "REQUEST_BUDGET_EXHAUSTED" in first.reasons
    assert [(a.operation, a.result) for a in first.attempt_history] == [
        ("OAUTH2_TOKEN", "OK"),
        ("PRODUCT_PRICING", "UNAUTHORIZED"),
        ("OAUTH2_TOKEN", "OK"),
        ("PRODUCT_PRICING", "OK"),
    ]
    assert report.lines[2].observation.outcome == "MATCHED"
    assert [path.rsplit("/", 1)[-1] for path in supplier.paths] == [
        "token",
        "pricing",
        "token",
        "pricing",
        "token",
        "pricing",
        "productdetails",
    ]
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("mode", ["MOCK", "OFFLINE"])
def test_r1_unsafe_wire_logging_is_reachable_local_refusal(ingress, mode, caplog):
    data = lantern_data()
    data["execution_mode"] = mode
    supplier = Supplier()
    transport = httpx2.MockTransport(supplier) if mode == "MOCK" else None
    with (
        caplog.at_level(logging.DEBUG, logger="httpcore2.connection"),
        DigikeyClient(settings(), transport=transport) as client,
    ):
        report = digikey.resolve_inventory_gaps(request(data), client)
    assert not supplier.requests
    assert [line.observation.reasons for line in report.lines[1:]] == [
        ["UNSAFE_WIRE_LOGGING"],
        ["UNSAFE_WIRE_LOGGING"],
    ]
    assert all(not line.observation.attempt_history for line in report.lines[1:])
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


# R2 grafts independently obtained, reachable observations with exact binding.
def _r2_reject_graft(report, donor, ingress):
    line = _r1_dump(donor.lines[2], ingress)
    assert donor.lines[2].supplier_request == report.lines[2].supplier_request
    _r1_verify_observation(line["observation"], ingress)
    forged = _r1_dump(report, ingress)
    forged["lines"][2] = line
    with pytest.raises(ValueError):
        _r1_validate(report, forged, ingress)


def _r2_quota_donor():
    report, _ = run(supplier=Supplier(pricing=httpx2.Response(429)))
    assert report.lines[2].observation.outcome == "QUOTA_EXHAUSTED"
    assert not report.lines[2].observation.attempt_history
    return report


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize(
    "headers", [{"X-RateLimit-Remaining": "17", "X-BurstLimit-Remaining": "4"}, {}]
)
def test_r2_unexplained_quota_after_match(ingress, headers):
    supplier = Supplier(
        details=httpx2.Response(200, text=encode(details_payload()), headers=headers)
    )
    report, supplier = run(supplier=supplier)
    first = report.lines[1].observation
    assert first.outcome == "MATCHED"
    assert all(attempt.result == "OK" for attempt in first.attempt_history)
    assert first.quota_evidence[-1].rate_remaining == (17 if headers else None)
    assert first.quota_evidence[-1].burst_remaining == (4 if headers else None)
    assert supplier.count("/productdetails") == 2
    _r2_reject_graft(report, _r2_quota_donor(), ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("header", ["X-RateLimit-Remaining", "X-BurstLimit-Remaining"])
def test_r2_terminal_success_can_latch_quota(ingress, header):
    supplier = Supplier(
        details=httpx2.Response(200, text=encode(details_payload()), headers={header: "0"})
    )
    report, supplier = run(supplier=supplier)
    assert report.lines[1].observation.outcome == "MATCHED"
    assert report.lines[2].observation.outcome == "QUOTA_EXHAUSTED"
    assert not report.lines[2].observation.attempt_history
    assert [p.rsplit("/", 1)[-1] for p in supplier.paths] == ["token", "pricing", "productdetails"]
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("invalid_first", [False, True])
@pytest.mark.parametrize("closed", [False, True])
def test_r2_initial_latch_is_unknown_until_valid_identifier(ingress, invalid_first, closed):
    supplier = Supplier(pricing=httpx2.Response(429))
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        digikey.resolve_inventory_gaps(request(), client)
        if closed:
            client.close()
        report = digikey.resolve_inventory_gaps(
            request(_r1_invalid_request(first=True) if invalid_first else None), client
        )
    assert supplier.count("/token") == 1 and supplier.count("/pricing") == 1
    assert report.lines[1].observation.reasons == (
        ["INVALID_IDENTIFIER"] if invalid_first else ["QUOTA_EXHAUSTED"]
    )
    assert report.lines[2].observation.outcome == "QUOTA_EXHAUSTED"
    assert all(not line.observation.attempt_history for line in report.lines[1:])
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_invalid_first_does_not_establish_token_or_quota(ingress):
    report, supplier = run(_r1_invalid_request(first=True))
    assert report.lines[1].observation.reasons == ["INVALID_IDENTIFIER"]
    assert report.lines[2].observation.outcome == "MATCHED"
    assert [p.rsplit("/", 1)[-1] for p in supplier.paths] == ["token", "pricing", "productdetails"]
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_local_logging_refusal_excludes_latched_quota(ingress, caplog):
    donor = _r2_quota_donor()
    with caplog.at_level(logging.DEBUG, logger="httpcore2.connection"):
        report, supplier = run()
    assert not supplier.requests
    assert report.lines[1].observation.reasons == ["UNSAFE_WIRE_LOGGING"]
    assert not report.lines[1].observation.attempt_history
    _r2_reject_graft(report, donor, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize(
    "failure", ["http", "transport", "invalid-payload", "refresh-http", "expired-http"]
)
def test_r2_failed_oauth_requires_reacquisition(ingress, failure):
    now = 0.0
    supplier = Supplier()
    fail_token = 2 if failure in ("refresh-http", "expired-http") else 1

    def respond(call):
        response = supplier(call)
        if call.url.path.endswith("/token") and supplier.count("/token") == fail_token:
            if failure == "transport":
                raise httpx2.ConnectError("synthetic connection refusal")
            if failure == "invalid-payload":
                return httpx2.Response(200, json={})
            return httpx2.Response(503)
        if (
            failure == "refresh-http"
            and call.url.path.endswith("/pricing")
            and supplier.count("/pricing") == 1
        ):
            return httpx2.Response(401)
        return response

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(respond), clock=lambda: now
    ) as client:
        if failure == "expired-http":
            warmed = digikey.resolve_inventory_gaps(request(), client)
            assert warmed.lines[2].observation.outcome == "MATCHED"
            now += 301
        report = digikey.resolve_inventory_gaps(request(), client)
    first, second = (line.observation for line in report.lines[1:])
    assert first.attempt_history[-1].operation == "OAUTH2_TOKEN"
    assert not first.attempt_history[-1].payload_validated
    assert second.outcome == "MATCHED"
    assert [a.operation for a in second.attempt_history] == [
        "OAUTH2_TOKEN",
        "PRODUCT_PRICING",
        "PRODUCT_DETAILS",
    ]
    assert supplier.count("/token") == fail_token + 1
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
    cached, _ = run()
    assert [a.operation for a in cached.lines[2].observation.attempt_history] == [
        "PRODUCT_PRICING",
        "PRODUCT_DETAILS",
    ]
    _r2_reject_graft(report, cached, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("expire", [False, True])
def test_r2_cached_token_or_expiry_and_reacquisition(ingress, warm, expire):
    now = 0.0
    supplier = Supplier()
    advance_after = 3 if warm else 1

    def respond(call):
        nonlocal now
        result = supplier(call)
        if (
            expire
            and call.url.path.endswith("/productdetails")
            and supplier.count("/productdetails") == advance_after
        ):
            now += 301
        return result

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(respond), clock=lambda: now
    ) as client:
        if warm:
            digikey.resolve_inventory_gaps(request(), client)
        report = digikey.resolve_inventory_gaps(request(), client)
    assert all(line.observation.outcome == "MATCHED" for line in report.lines[1:])
    assert [a.operation for a in report.lines[1].observation.attempt_history] == (
        ([] if warm else ["OAUTH2_TOKEN"]) + ["PRODUCT_PRICING", "PRODUCT_DETAILS"]
    )
    assert [a.operation for a in report.lines[2].observation.attempt_history] == (
        (["OAUTH2_TOKEN"] if expire else []) + ["PRODUCT_PRICING", "PRODUCT_DETAILS"]
    )
    assert supplier.count("/token") == 1 + expire
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("closure", ["initial", "after-pricing"])
def test_r2_closed_client_cannot_resume(ingress, closure):
    supplier = Supplier()

    def diagnose(event):
        if (
            closure == "after-pricing"
            and event.operation == "PRODUCT_PRICING"
            and event.reason_code == "OK"
        ):
            client.close()

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(supplier), diagnostics=diagnose
    ) as client:
        if closure == "initial":
            client.close()
        report = digikey.resolve_inventory_gaps(request(), client)
    assert [line.observation.outcome for line in report.lines[1:]] == ["UNAVAILABLE", "UNAVAILABLE"]
    assert all("TRANSPORT_UNAVAILABLE" in line.observation.reasons for line in report.lines[1:])
    assert not report.lines[2].observation.attempt_history
    assert [p.rsplit("/", 1)[-1] for p in supplier.paths] == (
        [] if closure == "initial" else ["token", "pricing"]
    )
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
    cached, _ = run()
    _r2_reject_graft(report, cached, ingress)
    _r2_reject_graft(report, _r2_quota_donor(), ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
@pytest.mark.parametrize("stage", ["pricing", "productdetails"])
def test_r2_attempted_transport_failure_can_recover(ingress, stage):
    supplier = Supplier()

    def respond(call):
        response = supplier(call)
        if call.url.path.endswith("/" + stage) and supplier.count("/" + stage) == 1:
            raise httpx2.ConnectError("synthetic connection refusal")
        return response

    with DigikeyClient(settings(), transport=httpx2.MockTransport(respond)) as client:
        report = digikey.resolve_inventory_gaps(request(), client)
    first, second = (line.observation for line in report.lines[1:])
    assert first.outcome == "UNAVAILABLE"
    assert first.attempt_history[-1].result == "TRANSPORT_UNAVAILABLE"
    assert second.outcome == "MATCHED"
    assert [a.operation for a in second.attempt_history] == ["PRODUCT_PRICING", "PRODUCT_DETAILS"]
    assert supplier.count("/token") == 1
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
    # Transport failure is recoverable, but does not itself latch quota.
    _r2_reject_graft(report, _r2_quota_donor(), ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_logging_refusal_can_recover_with_cached_token(ingress, caplog):
    supplier = Supplier()
    logger = logging.getLogger("httpcore2.connection")

    def diagnose(event):
        if event.reason_code == "UNSAFE_WIRE_LOGGING":
            logger.setLevel(logging.WARNING)

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(supplier), diagnostics=diagnose
    ) as client:
        digikey.resolve_inventory_gaps(request(), client)
        with caplog.at_level(logging.DEBUG, logger="httpcore2.connection"):
            report = digikey.resolve_inventory_gaps(request(), client)
    assert report.lines[1].observation.reasons == ["UNSAFE_WIRE_LOGGING"]
    assert report.lines[2].observation.outcome == "MATCHED"
    assert [a.operation for a in report.lines[2].observation.attempt_history] == [
        "PRODUCT_PRICING",
        "PRODUCT_DETAILS",
    ]
    assert supplier.count("/token") == 1
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_exhausted_oauth_budget_requires_new_token(ingress):
    now = 0.0
    supplier = Supplier()

    def respond(call):
        nonlocal now
        result = supplier(call)
        if call.url.path.endswith("/pricing"):
            if supplier.count("/pricing") == 1:
                return httpx2.Response(401)
            if supplier.count("/pricing") == 2:
                now += 301
        return result

    with DigikeyClient(
        settings(), transport=httpx2.MockTransport(respond), clock=lambda: now
    ) as client:
        report = digikey.resolve_inventory_gaps(request(), client)
    first, second = (line.observation for line in report.lines[1:])
    assert "REQUEST_BUDGET_EXHAUSTED" in first.reasons
    assert first.attempt_history[-1].result == "OK"
    assert supplier.count("/token") == 3
    assert second.attempt_history[0].operation == "OAUTH2_TOKEN"
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
    cached, _ = run()
    _r2_reject_graft(report, cached, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_closed_client_rejects_even_new_oauth(ingress):
    supplier = Supplier()
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        client.close()
        report = digikey.resolve_inventory_gaps(request(), client)
    assert not supplier.requests
    donor_supplier = Supplier()

    def respond(call):
        result = donor_supplier(call)
        if call.url.path.endswith("/token") and donor_supplier.count("/token") == 1:
            return httpx2.Response(503)
        return result

    with DigikeyClient(settings(), transport=httpx2.MockTransport(respond)) as client:
        donor = digikey.resolve_inventory_gaps(request(), client)
    assert donor.lines[2].observation.outcome == "MATCHED"
    assert donor.lines[2].observation.attempt_history[0].operation == "OAUTH2_TOKEN"
    _r2_reject_graft(report, donor, ingress)


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_closed_client_preserves_identifier_precedence(ingress):
    supplier = Supplier()
    with DigikeyClient(settings(), transport=httpx2.MockTransport(supplier)) as client:
        client.close()
        report = digikey.resolve_inventory_gaps(request(_r1_invalid_request()), client)
    assert not supplier.requests
    assert report.lines[1].observation.reasons == ["TRANSPORT_UNAVAILABLE"]
    assert report.lines[2].observation.reasons == ["INVALID_IDENTIFIER"]
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report


@pytest.mark.parametrize("ingress", ["python", "json"])
def test_r2_logging_refusal_can_precede_closed_client_check(ingress, caplog):
    supplier = Supplier()
    logger = logging.getLogger("httpcore2.connection")
    ticks = 0

    def clock():
        nonlocal ticks
        ticks += 1
        if ticks == 2:
            logger.setLevel(logging.DEBUG)
        return 0.0

    with caplog.at_level(logging.WARNING, logger="httpcore2.connection"):
        with DigikeyClient(
            settings(), transport=httpx2.MockTransport(supplier), clock=clock
        ) as client:
            client.close()
            report = digikey.resolve_inventory_gaps(request(), client)
    assert not supplier.requests
    assert report.lines[1].observation.reasons == ["TRANSPORT_UNAVAILABLE"]
    assert report.lines[2].observation.reasons == ["UNSAFE_WIRE_LOGGING"]
    assert _r1_validate(report, _r1_dump(report, ingress), ingress) == report
