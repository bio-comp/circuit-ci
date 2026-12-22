"""Independent controls for bounded offline sourcing-evidence qualification.

Fixtures are either deliberately invented synthetic data or frozen historical
reference declarations, and each test says which. No test contacts a supplier,
reads real inventory or claims that a part is orderable. Expected values are
specified independently of the production evaluation helpers.
"""

from __future__ import annotations

import copy
import itertools
import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from circuit_ci.core.sourcing import (
    PartKeyV1,
    SearchObservationV1,
    SourcingInputError,
    SourcingReportV1,
    SourcingRequestV1,
    SupplyEvidenceV1,
    evaluate_sourcing,
)

EVALUATED_AT = "2026-12-22T12:00:00Z"
REQUIRED_BY = "2026-12-24T12:00:00Z"
PART = {"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-A"}
SPEC = {
    "contact_count": 260,
    "pitch_um": 500,
    "profile_um": 4000,
    "orientation": "STANDARD_TOP",
    "mounting": "SMT",
}
AXES = (
    "identity",
    "variant",
    "document",
    "specification",
    "search_coverage",
    "freshness",
    "lifecycle",
    "quantity",
    "delivery",
    "landed_cost",
)


def requirement_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "requirement_id": "fixture-connector",
        "part": dict(PART),
        "required_revision": None,
        "required_qty": 2,
        "spare_qty": 1,
    }
    payload.update(overrides)
    return payload


def gap_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "requirement": requirement_payload(),
        "allocated_unit_ids": [],
        "uncovered_qty": 3,
    }
    payload.update(overrides)
    return payload


def request_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_version": "v1",
        "gap": gap_payload(),
        "specification": dict(SPEC),
        "target_supplier": "Fixture Supplier",
        "target_sku": "FIXTURE-CT",
        "target_packaging": "CUT_TAPE",
        "region": "US",
        "currency": "USD",
        "evaluated_at": EVALUATED_AT,
        "required_by": REQUIRED_BY,
        "ttl_seconds": 7200,
    }
    payload.update(overrides)
    return payload


def document_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "part": dict(PART),
        "source_kind": "SYNTHETIC_MANUFACTURER",
        "source_locator": "synthetic://fixture/document",
        "document_id": "fixture-doc-1",
        "document_revision": "fixture-r1",
        "document_section": "sheet 1",
        "download_success": True,
        "content_verification": "APPLICABLE",
        "specification": dict(SPEC),
    }
    payload.update(overrides)
    return payload


def supply_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "part": dict(PART),
        "supplier": "Fixture Supplier",
        "sku": "FIXTURE-CT",
        "packaging": "CUT_TAPE",
        "source_locator": "synthetic://fixture/offer",
        "data_as_of": "2026-12-22T11:00:00Z",
        "observed_at": "2026-12-22T11:05:00Z",
        "price_as_of": "2026-12-22T11:00:00Z",
        "region": "US",
        "currency": "USD",
        "lifecycle": "ACTIVE",
        "available_qty": 4,
        "moq": 2,
        "order_increment": 2,
        "proposed_order_qty": 4,
        "delivery_by": REQUIRED_BY,
        "delivery_basis": "DATED_ON_HAND",
        "unit_price_minor": 175,
        "shipping_minor": 500,
        "tax_minor": 80,
        "other_fees_minor": 20,
    }
    payload.update(overrides)
    return payload


def candidate_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "candidate_id": "candidate-1",
        "part": dict(PART),
        "supplier": "Fixture Supplier",
        "sku": "FIXTURE-CT",
        "packaging": "CUT_TAPE",
        "document": document_payload(),
        "supply": supply_payload(),
    }
    payload.update(overrides)
    return payload


def observation_payload(
    candidates: list[dict[str, object]] | None = None,
    **overrides: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "observation_version": "v1",
        "requirement_id": "fixture-connector",
        "query_part": dict(PART),
        "provider": "Fixture Provider",
        "source_locator": "synthetic://fixture/search",
        "source_kind": "SYNTHETIC_DIRECT",
        "snapshot_as_of": None,
        "observed_at": "2026-12-22T11:10:00Z",
        "requested_min_stock": 0,
        "applied_min_stock": 0,
        "coverage": "COMPLETE",
        "warnings": [],
        "diagnostics_complete": True,
        "diagnostic_reason": None,
        "outcome": "RESULTS",
        "candidates": [candidate_payload()] if candidates is None else candidates,
    }
    payload.update(overrides)
    return payload


def run(
    request: dict[str, object] | None = None,
    observation: dict[str, object] | None = None,
):
    validated_request = SourcingRequestV1.model_validate(request or request_payload())
    validated_observation = SearchObservationV1.model_validate(observation or observation_payload())
    return evaluate_sourcing(validated_request, validated_observation)


def only_candidate(report):
    assert len(report.candidate_results) == 1
    return report.candidate_results[0]


def assert_reason(axis, code: str) -> None:
    assert code in axis.reason_codes, axis.reason_codes


# ---------------------------------------------------------------------------
# Fixed acceptance fixture A and independent cost arithmetic
# ---------------------------------------------------------------------------


def test_fixture_a_all_ten_axes_pass_with_independent_cost_arithmetic():
    report = run()
    candidate = only_candidate(report)
    for name in AXES:
        axis = getattr(candidate, name)
        assert axis.status == "PASS", (name, axis.reason_codes)
        assert axis.reason_codes == []
    assert candidate.disposition == "FIXTURE_QUALIFIED"
    assert report.request.gap.uncovered_qty == 3
    assert candidate.declared_order_qty == 4
    # Independent arithmetic, not a production helper.
    assert 4 * 175 == 700
    assert 700 + 500 + 80 + 20 == 1300
    assert candidate.extended_item_cost_minor == 700
    assert candidate.landed_cost_minor == 1300
    assert candidate.physical_fit == "UNVERIFIED"
    assert report.live_procurement_qualified is False


def test_report_preserves_the_original_request_and_observation():
    request = request_payload()
    observation = observation_payload()
    report = run(request, observation)
    assert report.request == SourcingRequestV1.model_validate(request)
    assert report.observation == SearchObservationV1.model_validate(observation)
    assert report.search_outcome == "RESULTS"
    assert report.report_version == "v1"


def test_repeated_evaluation_is_deterministic_and_does_not_mutate_inputs():
    request = SourcingRequestV1.model_validate(request_payload())
    observation = SearchObservationV1.model_validate(observation_payload())
    request_before = copy.deepcopy(request)
    observation_before = copy.deepcopy(observation)
    first = evaluate_sourcing(request, observation)
    second = evaluate_sourcing(request, observation)
    assert first == second
    assert first.model_dump() == second.model_dump()
    assert request == request_before
    assert observation == observation_before


# ---------------------------------------------------------------------------
# Identity and variant
# ---------------------------------------------------------------------------


def test_candidate_mpn_suffix_is_not_a_prefix_match():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
                    document=document_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
                    ),
                    supply=supply_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
                    ),
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.identity.status == "FAIL"
    assert_reason(candidate.identity, "PART_IDENTITY_MISMATCH")
    assert candidate.disposition == "OFFLINE_FAIL"


def test_candidate_manufacturer_must_match_exactly():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    part={"manufacturer": "Other Manufacturer", "mpn": "FIXTURE-260-A"},
                    document=document_payload(
                        part={"manufacturer": "Other Manufacturer", "mpn": "FIXTURE-260-A"}
                    ),
                    supply=supply_payload(
                        part={"manufacturer": "Other Manufacturer", "mpn": "FIXTURE-260-A"}
                    ),
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.identity.status == "FAIL"
    assert_reason(candidate.identity, "PART_IDENTITY_MISMATCH")


def test_sku_mismatch_fails_the_variant_axis():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(sku="OTHER-CT", supply=supply_payload(sku="OTHER-CT"))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.identity.status == "PASS"
    assert candidate.variant.status == "FAIL"
    assert_reason(candidate.variant, "VARIANT_MISMATCH")


def test_packaging_mismatch_fails_the_variant_axis():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(packaging="REEL", supply=supply_payload(packaging="REEL"))
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.variant.status == "FAIL"
    assert_reason(candidate.variant, "VARIANT_MISMATCH")


def test_unknown_packaging_holds_the_variant_axis():
    report = run(
        observation=observation_payload(candidates=[candidate_payload(packaging=None, supply=None)])
    )
    candidate = only_candidate(report)
    assert candidate.variant.status == "HOLD"
    assert_reason(candidate.variant, "VARIANT_UNKNOWN")


def test_identity_failure_with_matching_variant_requires_identity():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
                    document=document_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
                    ),
                    supply=supply_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
                    ),
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.variant.status == "HOLD"
    assert_reason(candidate.variant, "IDENTITY_REQUIRED")


def test_near_match_cannot_change_the_exact_candidate_disposition():
    near = candidate_payload(
        candidate_id="candidate-0-near",
        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
        document=document_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
        supply=supply_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
    )
    exact = candidate_payload(candidate_id="candidate-1-exact")
    forward = run(observation=observation_payload(candidates=[near, exact]))
    reverse = run(observation=observation_payload(candidates=[exact, near]))
    by_id = {result.candidate_id: result for result in forward.candidate_results}
    assert by_id["candidate-0-near"].identity.status == "FAIL"
    assert by_id["candidate-1-exact"].disposition == "FIXTURE_QUALIFIED"
    assert [result.candidate_id for result in forward.candidate_results] == [
        "candidate-0-near",
        "candidate-1-exact",
    ]
    assert [result.model_dump() for result in forward.candidate_results] == [
        result.model_dump() for result in reverse.candidate_results
    ]


# ---------------------------------------------------------------------------
# Document and specification
# ---------------------------------------------------------------------------


def test_absent_document_holds_document_and_specification():
    report = run(observation=observation_payload(candidates=[candidate_payload(document=None)]))
    candidate = only_candidate(report)
    assert candidate.document.status == "HOLD"
    assert_reason(candidate.document, "DOCUMENT_MISSING")
    assert candidate.specification.status == "HOLD"
    assert_reason(candidate.specification, "APPLICABLE_SPEC_REQUIRED")


@pytest.mark.parametrize(
    "document_overrides,expected_status,expected_reason",
    [
        (
            {"part": {"manufacturer": "Fixture Manufacturer", "mpn": "OTHER-MPN"}},
            "FAIL",
            "DOCUMENT_WRONG",
        ),
        ({"content_verification": "WRONG"}, "FAIL", "DOCUMENT_WRONG"),
        ({"content_verification": "UNVERIFIED"}, "HOLD", "DOCUMENT_UNVERIFIED"),
        ({"download_success": False}, "HOLD", "DOCUMENT_UNVERIFIED"),
        ({"document_revision": None}, "HOLD", "DOCUMENT_UNVERIFIED"),
    ],
)
def test_document_axis_controls(
    document_overrides: dict[str, object],
    expected_status: str,
    expected_reason: str,
) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(document=document_payload(**document_overrides))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.document.status == expected_status
    assert_reason(candidate.document, expected_reason)


def test_successful_download_alone_never_passes_the_document_axis():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    document=document_payload(content_verification="WRONG", download_success=True)
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.document.status == "FAIL"
    assert candidate.specification.status == "HOLD"
    assert_reason(candidate.specification, "APPLICABLE_SPEC_REQUIRED")


@pytest.mark.parametrize(
    "spec_overrides,expected_status,expected_reason",
    [
        ({"orientation": "REVERSE_BOTTOM"}, "FAIL", "SPECIFICATION_MISMATCH"),
        ({"pitch_um": 1000}, "FAIL", "SPECIFICATION_MISMATCH"),
        ({"profile_um": None}, "HOLD", "SPECIFICATION_INCOMPLETE"),
        (
            {"orientation": "REVERSE_BOTTOM", "pitch_um": None},
            "FAIL",
            "SPECIFICATION_MISMATCH",
        ),
        ({"contact_count": None}, "HOLD", "SPECIFICATION_INCOMPLETE"),
    ],
)
def test_specification_axis_controls(
    spec_overrides: dict[str, object],
    expected_status: str,
    expected_reason: str,
) -> None:
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    document=document_payload(specification={**SPEC, **spec_overrides})
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.specification.status == expected_status
    assert_reason(candidate.specification, expected_reason)


def test_absent_document_specification_is_explicitly_missing():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(document=document_payload(specification=None))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.document.status == "PASS"
    assert candidate.specification.status == "HOLD"
    assert_reason(candidate.specification, "SPECIFICATION_MISSING")


def test_wrong_document_dimensions_are_not_reported_as_the_requested_part():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    document=document_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": "OTHER-MPN"},
                        specification={
                            "contact_count": 100,
                            "pitch_um": 1000,
                            "profile_um": 9000,
                            "orientation": "REVERSE_BOTTOM",
                            "mounting": "THROUGH_HOLE",
                        },
                    )
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.document.status == "FAIL"
    assert candidate.specification.status == "HOLD"
    assert_reason(candidate.specification, "APPLICABLE_SPEC_REQUIRED")


# ---------------------------------------------------------------------------
# Search coverage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "observation_overrides,expected_reason",
    [
        ({"source_kind": "CATALOG_SNAPSHOT"}, "SNAPSHOT_ONLY"),
        ({"applied_min_stock": 10}, "FILTER_MISMATCH"),
        ({"requested_min_stock": None}, "FILTER_UNKNOWN"),
        ({"applied_min_stock": None}, "FILTER_UNKNOWN"),
        ({"coverage": "LIMITED", "warnings": []}, "COVERAGE_LIMITED"),
        ({"coverage": "UNKNOWN"}, "COVERAGE_UNKNOWN"),
        ({"warnings": ["catalog coverage limited"]}, "WARNINGS_PRESENT"),
        ({"warnings": None}, "WARNING_EVIDENCE_UNKNOWN"),
        ({"diagnostics_complete": False}, "DIAGNOSTICS_INCOMPLETE"),
        ({"diagnostics_complete": None}, "DIAGNOSTICS_INCOMPLETE"),
    ],
)
def test_search_coverage_controls(
    observation_overrides: dict[str, object],
    expected_reason: str,
) -> None:
    report = run(observation=observation_payload(**observation_overrides))
    candidate = only_candidate(report)
    assert candidate.search_coverage.status == "HOLD"
    assert_reason(candidate.search_coverage, expected_reason)
    assert candidate.disposition != "FIXTURE_QUALIFIED"


def test_snapshot_can_never_produce_a_fixture_qualified_candidate():
    report = run(
        observation=observation_payload(
            source_kind="CATALOG_SNAPSHOT", snapshot_as_of="2026-12-22T11:00:00Z"
        )
    )
    candidate = only_candidate(report)
    assert candidate.search_coverage.status == "HOLD"
    assert_reason(candidate.search_coverage, "SNAPSHOT_ONLY")
    assert candidate.disposition == "HOLD"


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------


def test_stock_data_at_the_exact_ttl_boundary_is_fresh():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(data_as_of="2026-12-22T10:00:00Z"))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "PASS"
    assert candidate.quantity.status == "PASS"


def test_stock_data_one_second_beyond_the_ttl_is_stale():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(data_as_of="2026-12-22T09:59:59Z"))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "STALE_EVIDENCE")
    assert candidate.quantity.status == "HOLD"
    assert_reason(candidate.quantity, "QUALIFIED_STOCK_REQUIRED")


def test_stale_price_holds_cost_but_not_a_fresh_stock_quantity():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(supply=supply_payload(price_as_of="2026-12-22T09:59:59Z"))
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "STALE_EVIDENCE")
    assert candidate.quantity.status == "PASS"
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "QUALIFIED_PRICE_REQUIRED")
    assert candidate.landed_cost_minor is None


def test_refreshing_the_receipt_time_does_not_refresh_older_stock_data():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    supply=supply_payload(
                        data_as_of="2026-12-22T09:00:00Z",
                        observed_at="2026-12-22T12:00:00Z",
                    )
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "STALE_EVIDENCE")
    assert candidate.quantity.status == "HOLD"


def test_source_timestamp_after_evaluation_is_invalid_order():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    supply=supply_payload(
                        data_as_of="2026-12-22T12:00:01Z",
                        observed_at="2026-12-22T12:00:02Z",
                    )
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "INVALID_TIME_ORDER")


def test_missing_price_timestamp_is_unknown_freshness():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(price_as_of=None))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "FRESHNESS_UNKNOWN")
    assert candidate.quantity.status == "PASS"


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "supply_overrides,expected_reason",
    [
        ({"lifecycle": "UNKNOWN"}, "LIFECYCLE_UNKNOWN"),
        ({"lifecycle": "NOT_ACTIVE"}, "LIFECYCLE_REVIEW_REQUIRED"),
    ],
)
def test_lifecycle_controls(supply_overrides: dict[str, object], expected_reason: str) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(**supply_overrides))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.lifecycle.status == "HOLD"
    assert_reason(candidate.lifecycle, expected_reason)


def test_absent_supply_leaves_lifecycle_unknown():
    report = run(observation=observation_payload(candidates=[candidate_payload(supply=None)]))
    candidate = only_candidate(report)
    assert candidate.lifecycle.status == "HOLD"
    assert_reason(candidate.lifecycle, "LIFECYCLE_UNKNOWN")


# ---------------------------------------------------------------------------
# Quantity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "supply_overrides,expected_status,expected_reasons",
    [
        ({"available_qty": 0}, "FAIL", ["INSUFFICIENT_STOCK"]),
        ({"available_qty": 3}, "FAIL", ["INSUFFICIENT_STOCK"]),
        ({"available_qty": None}, "HOLD", ["QUANTITY_EVIDENCE_UNKNOWN"]),
        ({"proposed_order_qty": 2}, "FAIL", ["ORDER_QUANTITY_TOO_SMALL"]),
        ({"moq": 5}, "FAIL", ["MOQ_NOT_MET"]),
        ({"order_increment": 3}, "FAIL", ["ORDER_INCREMENT_NOT_MET"]),
        ({"proposed_order_qty": None}, "HOLD", ["QUANTITY_EVIDENCE_UNKNOWN"]),
    ],
)
def test_quantity_controls(
    supply_overrides: dict[str, object],
    expected_status: str,
    expected_reasons: list[str],
) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(**supply_overrides))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.quantity.status == expected_status
    for reason in expected_reasons:
        assert_reason(candidate.quantity, reason)


def test_explicit_zero_stock_is_a_real_insufficiency_not_an_empty_search():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(available_qty=0))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.declared_available_qty == 0
    assert candidate.quantity.status == "FAIL"
    assert_reason(candidate.quantity, "INSUFFICIENT_STOCK")


def test_missing_stock_with_complete_fresh_price_keeps_conditional_cost():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(available_qty=None))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.quantity.status == "HOLD"
    assert_reason(candidate.quantity, "QUANTITY_EVIDENCE_UNKNOWN")
    assert candidate.landed_cost.status == "PASS"
    assert candidate.extended_item_cost_minor == 700
    assert candidate.landed_cost_minor == 1300


def test_insufficient_stock_survives_missing_tax():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(available_qty=0, tax_minor=None))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.quantity.status == "FAIL"
    assert_reason(candidate.quantity, "INSUFFICIENT_STOCK")
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "COST_INCOMPLETE")
    assert candidate.landed_cost_minor is None
    assert candidate.disposition == "OFFLINE_FAIL"


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "supply_overrides,expected_status,expected_reason",
    [
        ({"region": "CA"}, "FAIL", "REGION_MISMATCH"),
        ({"region": None}, "HOLD", "REGION_UNKNOWN"),
        ({"delivery_by": "2026-12-24T12:00:01Z"}, "FAIL", "DELIVERY_TOO_LATE"),
        ({"delivery_basis": "GENERIC_LEAD_TIME"}, "HOLD", "DELIVERY_UNVERIFIED"),
        ({"delivery_basis": "INBOUND"}, "HOLD", "DELIVERY_UNVERIFIED"),
        ({"delivery_by": None}, "HOLD", "DELIVERY_UNVERIFIED"),
    ],
)
def test_delivery_controls(
    supply_overrides: dict[str, object], expected_status: str, expected_reason: str
) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(**supply_overrides))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.delivery.status == expected_status
    assert_reason(candidate.delivery, expected_reason)


def test_exact_deadline_delivery_is_accepted():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(delivery_by=REQUIRED_BY))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.delivery.status == "PASS"


# ---------------------------------------------------------------------------
# Landed cost
# ---------------------------------------------------------------------------


def test_currency_mismatch_holds_cost():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(currency="CAD"))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "CURRENCY_MISMATCH")
    assert candidate.landed_cost_minor is None


def test_matching_but_unsupported_currency_holds_cost():
    report = run(
        request=request_payload(currency="CAD"),
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(currency="CAD"))]
        ),
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "CURRENCY_UNSUPPORTED")
    assert candidate.landed_cost_minor is None


@pytest.mark.parametrize(
    "supply_overrides",
    [
        {"shipping_minor": None},
        {"tax_minor": None},
        {"other_fees_minor": None},
        {"unit_price_minor": None},
        {"proposed_order_qty": None},
    ],
)
def test_incomplete_monetary_evidence_has_no_total(supply_overrides: dict[str, object]) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(**supply_overrides))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "COST_INCOMPLETE")
    assert candidate.extended_item_cost_minor is None
    assert candidate.landed_cost_minor is None


def test_explicit_zero_charges_produce_the_item_total():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    supply=supply_payload(shipping_minor=0, tax_minor=0, other_fees_minor=0)
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "PASS"
    assert candidate.extended_item_cost_minor == 700
    assert candidate.landed_cost_minor == 700


# ---------------------------------------------------------------------------
# Aggregate precedence
# ---------------------------------------------------------------------------


def test_wrong_identity_plus_missing_document_is_offline_fail_not_hold():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
                    document=None,
                    supply=supply_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
                    ),
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.identity.status == "FAIL"
    assert candidate.document.status == "HOLD"
    assert candidate.disposition == "OFFLINE_FAIL"


def test_no_result_outcomes_preserve_the_outcome_without_candidates():
    for outcome in ("EMPTY", "UNAUTHORIZED", "RATE_LIMITED", "UNAVAILABLE"):
        report = run(observation=observation_payload(candidates=[], outcome=outcome))
        assert report.search_outcome == outcome
        assert report.observation.outcome == outcome
        assert report.candidate_results == []


def test_empty_filtered_search_does_not_establish_zero_stock():
    report = run(
        observation=observation_payload(
            candidates=[],
            outcome="EMPTY",
            requested_min_stock=50000,
            applied_min_stock=None,
            diagnostics_complete=False,
            diagnostic_reason="budget_exhausted_or_busy",
        )
    )
    assert report.candidate_results == []
    assert report.observation.requested_min_stock == 50000
    assert report.observation.applied_min_stock is None
    assert report.observation.diagnostics_complete is False
    assert report.observation.diagnostic_reason == "budget_exhausted_or_busy"
    assert "available_qty" not in report.model_dump_json()


TE_PART = {"manufacturer": "TE Connectivity", "mpn": "2309407-1"}
TE_SPEC = {
    "contact_count": 260,
    "pitch_um": 500,
    "profile_um": 4000,
    "orientation": "STANDARD_TOP",
    "mounting": "SMT",
}
TE_ISSUE_LOCATOR = "https://github.com/bio-comp/circuit-ci/issues/7"


def te_request_payload(**overrides: object) -> dict[str, object]:
    return request_payload(
        gap=gap_payload(
            requirement=requirement_payload(part=TE_PART),
            uncovered_qty=3,
        ),
        specification=dict(TE_SPEC),
        target_supplier="LCSC",
        target_sku="C592559",
        target_packaging="CUT_TAPE",
        **overrides,
    )


def te_document_payload(**overrides: object) -> dict[str, object]:
    """Frozen declaration of the historically inspected TE drawing.

    Not a retrieval: the document facts are the technical director's retained
    reference evidence, and the declared download/verification fields model
    that historical record only.
    """
    payload: dict[str, object] = {
        "part": dict(TE_PART),
        "source_kind": "PINNED_MANUFACTURER",
        "source_locator": "https://www.te.com/en/product-2309407-1.html",
        "document_id": "ENG_CD_2309407_5.pdf",
        "document_revision": "5",
        "document_section": "sheets 1-3, including recommended top footprint on sheet 2",
        "download_success": True,
        "content_verification": "APPLICABLE",
        "specification": dict(TE_SPEC),
    }
    payload.update(overrides)
    return payload


_UNSET_DOCUMENT = object()


def te_observation_payload(
    document: object = _UNSET_DOCUMENT,
    **overrides: object,
) -> dict[str, object]:
    """Frozen December 22 catalog observation with an optional document record."""
    document_payload = te_document_payload() if document is _UNSET_DOCUMENT else document
    candidate = candidate_payload(
        part=TE_PART,
        supplier="LCSC",
        sku="C592559",
        packaging=None,
        document=None,  # type: ignore[arg-type]
        supply=None,
    )
    candidate["document"] = document_payload
    payload: dict[str, object] = {
        "observation_version": "v1",
        "requirement_id": "fixture-connector",
        "query_part": TE_PART,
        "provider": "PCB Parts MCP",
        "source_locator": TE_ISSUE_LOCATOR,
        "source_kind": "CATALOG_SNAPSHOT",
        "snapshot_as_of": "2026-12-21T12:03:32Z",
        "observed_at": None,
        "requested_min_stock": 0,
        "applied_min_stock": 10,
        "coverage": "LIMITED",
        "warnings": ["catalog coverage limited"],
        "diagnostics_complete": None,
        "diagnostic_reason": None,
        "outcome": "RESULTS",
        "candidates": [candidate],
    }
    payload.update(overrides)
    return payload


def test_r1_historical_manufacturer_document_control():
    # Frozen historical references, not a new retrieval or current quote.
    report = run(te_request_payload(), te_observation_payload())
    result = only_candidate(report)
    assert result.identity.status == "PASS"
    assert result.document.status == "PASS"
    assert result.specification.status == "PASS"
    assert result.variant.status == "HOLD"
    assert result.search_coverage.status == "HOLD"
    assert result.quantity.status == "HOLD"
    assert result.delivery.status == "HOLD"
    assert result.landed_cost.status == "HOLD"
    assert result.landed_cost_minor is None
    assert result.disposition == "HOLD"
    assert result.physical_fit == "UNVERIFIED"
    assert report.live_procurement_qualified is False


@pytest.mark.parametrize(
    "document,expected_document,expected_specification",
    [
        # Deliberately modified negative controls, not historical facts.
        (
            te_document_payload(part={"manufacturer": "TE Connectivity", "mpn": "2309407-2"}),
            "FAIL",
            "HOLD",
        ),
        (
            te_document_payload(specification={**TE_SPEC, "orientation": "REVERSE_BOTTOM"}),
            "PASS",
            "FAIL",
        ),
        (
            te_document_payload(specification={**TE_SPEC, "pitch_um": None}),
            "PASS",
            "HOLD",
        ),
        (None, "HOLD", "HOLD"),
    ],
)
def test_r1_historical_document_negative_controls(
    document: object,
    expected_document: str,
    expected_specification: str,
) -> None:
    report = run(te_request_payload(), te_observation_payload(document=document))
    result = only_candidate(report)
    assert result.document.status == expected_document
    assert result.specification.status == expected_specification
    if expected_document == "FAIL":
        assert_reason(result.document, "DOCUMENT_WRONG")
        assert_reason(result.specification, "APPLICABLE_SPEC_REQUIRED")
    elif expected_document == "HOLD":
        assert_reason(result.document, "DOCUMENT_MISSING")
    elif expected_specification == "FAIL":
        assert_reason(result.specification, "SPECIFICATION_MISMATCH")
    else:
        assert_reason(result.specification, "SPECIFICATION_INCOMPLETE")


def test_historical_catalog_fixture_cannot_qualify_live_supply():
    # Frozen December 22, 2026 catalog observation. Do not refresh it.
    candidate = candidate_payload(
        part=TE_PART,
        supplier="LCSC",
        sku="C592559",
        packaging=None,
        document=None,
        supply=None,
    )
    observation = observation_payload(
        requirement_id="fixture-connector",
        query_part=TE_PART,
        provider="PCB Parts MCP",
        source_locator=TE_ISSUE_LOCATOR,
        source_kind="CATALOG_SNAPSHOT",
        snapshot_as_of="2026-12-21T12:03:32Z",
        observed_at=None,
        requested_min_stock=0,
        applied_min_stock=10,
        coverage="LIMITED",
        warnings=["catalog coverage limited"],
        diagnostics_complete=None,
        outcome="RESULTS",
        candidates=[candidate],
    )
    report = run(te_request_payload(), observation)
    result = only_candidate(report)
    assert result.identity.status == "PASS"
    assert result.variant.status == "HOLD"
    assert_reason(result.variant, "VARIANT_UNKNOWN")
    assert result.packaging is None
    assert result.search_coverage.status == "HOLD"
    assert_reason(result.search_coverage, "SNAPSHOT_ONLY")
    assert_reason(result.search_coverage, "FILTER_MISMATCH")
    assert result.quantity.status == "HOLD"
    assert result.delivery.status == "HOLD"
    assert result.landed_cost.status == "HOLD"
    assert result.landed_cost_minor is None
    assert result.disposition == "HOLD"
    assert result.physical_fit == "UNVERIFIED"
    assert report.live_procurement_qualified is False


def test_historical_empty_search_preserves_incomplete_diagnostics():
    observation = observation_payload(
        requirement_id="fixture-connector",
        query_part=TE_PART,
        provider="PCB Parts MCP",
        source_locator=TE_ISSUE_LOCATOR,
        source_kind="CATALOG_SNAPSHOT",
        snapshot_as_of="2026-12-21T12:03:32Z",
        observed_at=None,
        requested_min_stock=50000,
        applied_min_stock=None,
        coverage="UNKNOWN",
        warnings=None,
        diagnostics_complete=False,
        diagnostic_reason="budget_exhausted_or_busy",
        outcome="EMPTY",
        candidates=[],
    )
    report = run(te_request_payload(), observation)
    assert report.candidate_results == []
    assert report.search_outcome == "EMPTY"
    assert report.observation.requested_min_stock == 50000
    assert report.observation.diagnostics_complete is False
    assert report.observation.diagnostic_reason == "budget_exhausted_or_busy"
    assert "available_qty" not in report.model_dump_json()


# ---------------------------------------------------------------------------
# Structural invalidity: no report is returned
# ---------------------------------------------------------------------------


def test_incorrect_requirement_binding_raises():
    with pytest.raises(SourcingInputError):
        run(observation=observation_payload(requirement_id="other-requirement"))


def test_incorrect_query_part_binding_raises():
    with pytest.raises(SourcingInputError):
        run(
            observation=observation_payload(
                query_part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
            )
        )


@pytest.mark.parametrize(
    "supply_overrides",
    [
        {"sku": "OTHER-SKU"},
        {"part": {"manufacturer": "Other Manufacturer", "mpn": "FIXTURE-260-A"}},
        {"supplier": "Other Supplier"},
        {"packaging": "REEL"},
    ],
)
def test_supply_bound_to_another_candidate_identity_raises(
    supply_overrides: dict[str, object],
) -> None:
    with pytest.raises(SourcingInputError):
        run(
            observation=observation_payload(
                candidates=[candidate_payload(supply=supply_payload(**supply_overrides))]
            )
        )


def test_duplicate_candidate_identifiers_raise():
    first = candidate_payload(candidate_id="same")
    second = candidate_payload(candidate_id="same", sku="OTHER", supply=supply_payload(sku="OTHER"))
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(observation_payload(candidates=[first, second]))


def test_duplicate_complete_candidate_identities_raise():
    first = candidate_payload(candidate_id="a")
    second = candidate_payload(candidate_id="b")
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(observation_payload(candidates=[first, second]))


@pytest.mark.parametrize(
    "model,payload,mutate",
    [
        (SourcingRequestV1, request_payload, lambda raw: raw.__setitem__("typo", 1)),
        (SourcingRequestV1, request_payload, lambda raw: raw["gap"].__setitem__("typo", 1)),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["specification"].__setitem__("typo", 1),
        ),
        (SearchObservationV1, observation_payload, lambda raw: raw.__setitem__("typo", 1)),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0].__setitem__("typo", 1),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["document"].__setitem__("typo", 1),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("typo", 1),
        ),
    ],
)
def test_unknown_model_fields_are_rejected(model, payload, mutate) -> None:
    raw = payload()
    mutate(raw)
    with pytest.raises(ValidationError):
        model.model_validate(raw)


@pytest.mark.parametrize(
    "model,payload,mutate",
    [
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("available_qty", -1),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("moq", 0),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("unit_price_minor", -1),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["gap"].__setitem__("uncovered_qty", -1),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["gap"]["requirement"].__setitem__("required_qty", 0),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["specification"].__setitem__("contact_count", 0),
        ),
    ],
)
def test_negative_or_nonpositive_quantities_are_rejected(model, payload, mutate) -> None:
    raw = payload()
    mutate(raw)
    with pytest.raises(ValidationError):
        model.model_validate(raw)


@pytest.mark.parametrize(
    "model,payload,mutate",
    [
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("available_qty", True),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("proposed_order_qty", True),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["gap"].__setitem__("uncovered_qty", True),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["specification"].__setitem__("pitch_um", True),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("available_qty", "4"),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["gap"].__setitem__("uncovered_qty", "3"),
        ),
        (
            SourcingRequestV1,
            request_payload,
            lambda raw: raw["specification"].__setitem__("contact_count", "260"),
        ),
        (
            SearchObservationV1,
            observation_payload,
            lambda raw: raw["candidates"][0]["supply"].__setitem__("available_qty", 4.0),
        ),
    ],
)
def test_boolean_or_string_quantities_are_rejected(model, payload, mutate) -> None:
    raw = payload()
    mutate(raw)
    with pytest.raises(ValidationError):
        model.model_validate(raw)


@pytest.mark.parametrize(
    "field",
    ["evaluated_at", "required_by"],
)
def test_naive_request_timestamps_are_rejected(field: str) -> None:
    raw = request_payload()
    raw[field] = "2026-12-22T12:00:00"
    with pytest.raises(ValidationError):
        SourcingRequestV1.model_validate(raw)


def test_naive_supply_timestamp_is_rejected() -> None:
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(
            observation_payload(
                candidates=[
                    candidate_payload(supply=supply_payload(data_as_of="2026-12-22T11:00:00"))
                ]
            )
        )


def test_required_by_before_evaluated_at_is_rejected():
    with pytest.raises(ValidationError):
        SourcingRequestV1.model_validate(request_payload(required_by="2026-12-22T11:59:59Z"))


@pytest.mark.parametrize(
    "payload,mutate",
    [
        (request_payload, lambda raw: raw.__setitem__("request_version", "v2")),
        (observation_payload, lambda raw: raw.__setitem__("observation_version", "v2")),
    ],
)
def test_unsupported_schema_versions_are_rejected(payload, mutate) -> None:
    raw = payload()
    mutate(raw)
    model = SourcingRequestV1 if payload is request_payload else SearchObservationV1
    with pytest.raises(ValidationError):
        model.model_validate(raw)


@pytest.mark.parametrize(
    "value",
    ["", " ", " Fixture Manufacturer", "Fixture Manufacturer "],
)
def test_empty_and_padded_identifiers_are_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        PartKeyV1.model_validate({"manufacturer": value, "mpn": "FIXTURE-260-A"})
    with pytest.raises(ValidationError):
        PartKeyV1.model_validate({"manufacturer": "Fixture Manufacturer", "mpn": value})


def test_padded_candidate_identifier_is_rejected():
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(
            observation_payload(candidates=[candidate_payload(candidate_id=" candidate-1")])
        )


def test_bypass_constructed_nested_models_are_revalidated():
    request = SourcingRequestV1.model_validate(request_payload())
    observation = SearchObservationV1.model_validate(observation_payload())
    candidate = observation.candidates[0]
    bad_supply = SupplyEvidenceV1.model_construct(
        **{**candidate.supply.model_dump(), "available_qty": -1}
    )
    mutated_candidate = candidate.model_copy(update={"supply": bad_supply})
    mutated_observation = observation.model_copy(update={"candidates": [mutated_candidate]})
    with pytest.raises(ValidationError):
        evaluate_sourcing(request, mutated_observation)
    unchecked_request = SourcingRequestV1.model_construct(
        **{**request.model_dump(), "ttl_seconds": 0}
    )
    with pytest.raises(ValidationError):
        evaluate_sourcing(unchecked_request, observation)
    object.__setattr__(candidate, "packaging", 5)
    with pytest.raises(ValidationError):
        evaluate_sourcing(request, observation)


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------


@given(
    first=st.booleans(),
    uncovered=st.integers(min_value=1, max_value=6),
)
@settings(max_examples=25, deadline=None)
def test_permuting_candidates_cannot_change_results_by_candidate_id(
    first: bool, uncovered: int
) -> None:
    exact = candidate_payload(candidate_id="candidate-exact")
    near = candidate_payload(
        candidate_id="candidate-near",
        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
        document=document_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
        supply=supply_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
    )
    ordering = [near, exact] if first else [exact, near]
    report = run(
        request=request_payload(
            gap=gap_payload(
                requirement=requirement_payload(required_qty=uncovered, spare_qty=0),
                uncovered_qty=uncovered,
            )
        ),
        observation=observation_payload(candidates=ordering),
    )
    by_id = {result.candidate_id: result for result in report.candidate_results}
    assert set(by_id) == {"candidate-near", "candidate-exact"}
    assert by_id["candidate-exact"].identity.status == "PASS"
    assert by_id["candidate-near"].identity.status == "FAIL"


@given(
    proposed=st.integers(min_value=1, max_value=8),
    extra=st.integers(min_value=0, max_value=8),
)
@settings(max_examples=25, deadline=None)
def test_increasing_uncovered_above_proposed_never_turns_failure_into_pass(
    proposed: int, extra: int
) -> None:
    uncovered = proposed + 1 + extra
    report = run(
        request=request_payload(
            gap=gap_payload(
                requirement=requirement_payload(required_qty=uncovered, spare_qty=0),
                uncovered_qty=uncovered,
            )
        ),
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    supply=supply_payload(
                        proposed_order_qty=proposed,
                        available_qty=proposed,
                        moq=1,
                        order_increment=1,
                    )
                )
            ]
        ),
    )
    candidate = only_candidate(report)
    assert candidate.quantity.status == "FAIL"
    assert_reason(candidate.quantity, "ORDER_QUANTITY_TOO_SMALL")


@given(
    proposed=st.integers(min_value=1, max_value=8),
    shortfall=st.integers(min_value=1, max_value=4),
)
@settings(max_examples=25, deadline=None)
def test_raising_fresh_stock_to_proposed_resolves_the_stock_only_failure(
    proposed: int, shortfall: int
) -> None:
    available = max(0, proposed - shortfall)

    def quantity_for(stock: int):
        report = run(
            request=request_payload(
                gap=gap_payload(
                    requirement=requirement_payload(required_qty=1, spare_qty=0),
                    uncovered_qty=1,
                )
            ),
            observation=observation_payload(
                candidates=[
                    candidate_payload(
                        supply=supply_payload(
                            proposed_order_qty=proposed,
                            available_qty=stock,
                            moq=1,
                            order_increment=1,
                        )
                    )
                ]
            ),
        )
        return only_candidate(report).quantity

    insufficient = quantity_for(available)
    assert insufficient.status == "FAIL"
    assert_reason(insufficient, "INSUFFICIENT_STOCK")
    assert quantity_for(proposed).status == "PASS"


@given(
    qty=st.integers(min_value=1, max_value=20),
    unit_price=st.integers(min_value=0, max_value=1000),
    shipping=st.integers(min_value=0, max_value=1000),
    tax=st.integers(min_value=0, max_value=1000),
    other=st.integers(min_value=0, max_value=1000),
)
@settings(max_examples=25, deadline=None)
def test_monetary_results_match_independent_integer_arithmetic(
    qty: int, unit_price: int, shipping: int, tax: int, other: int
) -> None:
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    supply=supply_payload(
                        proposed_order_qty=qty,
                        unit_price_minor=unit_price,
                        shipping_minor=shipping,
                        tax_minor=tax,
                        other_fees_minor=other,
                    )
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "PASS"
    expected_extended = qty * unit_price
    assert candidate.extended_item_cost_minor == expected_extended
    assert candidate.landed_cost_minor == expected_extended + shipping + tax + other


# ---------------------------------------------------------------------------
# Executed known-bad controls
#
# Each control implements the incorrect alternative and demonstrates that it
# disagrees with the independently specified expected result.
# ---------------------------------------------------------------------------


def test_known_bad_prefix_identity_would_accept_the_suffix_variant():
    requested = "FIXTURE-260-A"
    returned = "FIXTURE-260-AX"
    # Incorrect alternative: prefix matching, as the pinned upstream does.
    assert returned.upper().startswith(requested.upper()) is True
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    part={"manufacturer": "Fixture Manufacturer", "mpn": returned},
                    document=document_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": returned}
                    ),
                    supply=supply_payload(
                        part={"manufacturer": "Fixture Manufacturer", "mpn": returned}
                    ),
                )
            ]
        )
    )
    assert only_candidate(report).identity.status == "FAIL"


def test_known_bad_first_result_selection_would_qualify_the_near_match():
    near = candidate_payload(
        candidate_id="candidate-0-near",
        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
        document=document_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
        supply=supply_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
    )
    exact = candidate_payload(candidate_id="candidate-1-exact")
    report = run(observation=observation_payload(candidates=[near, exact]))
    # Incorrect alternative: trust the first search result.
    first_result = report.observation.candidates[0]
    assert first_result.candidate_id == "candidate-0-near"
    by_id = {result.candidate_id: result for result in report.candidate_results}
    assert by_id[first_result.candidate_id].identity.status == "FAIL"
    assert by_id["candidate-1-exact"].disposition == "FIXTURE_QUALIFIED"


def test_known_bad_download_success_would_ignore_a_wrong_document():
    download_success = True
    content_verification = "WRONG"
    # Incorrect alternative: treat a successful download as document success.
    assert download_success is True
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    document=document_payload(
                        download_success=download_success,
                        content_verification=content_verification,
                    )
                )
            ]
        )
    )
    assert only_candidate(report).document.status == "FAIL"


def test_known_bad_receipt_age_would_replace_data_age():
    evaluated_at = "2026-12-22T12:00:00Z"
    data_as_of = "2026-12-22T09:00:00Z"
    observed_at = "2026-12-22T12:00:00Z"
    # Incorrect alternative: judge freshness from receipt time only.
    assert observed_at == evaluated_at
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(
                    supply=supply_payload(data_as_of=data_as_of, observed_at=observed_at)
                )
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "STALE_EVIDENCE")


def test_known_bad_empty_result_would_be_read_as_zero_stock():
    report = run(observation=observation_payload(candidates=[], outcome="EMPTY"))
    # Incorrect alternative: an empty result list means zero on-hand stock.
    alternative_zero_stock = 0 if not report.observation.candidates else None
    assert alternative_zero_stock == 0
    assert report.candidate_results == []
    payload = report.model_dump()
    assert payload["candidate_results"] == []
    assert "available_qty" not in report.model_dump_json()


def test_known_bad_shared_inventory_double_counting_disagrees_with_conservation():
    from circuit_ci.core.sourcing import compute_inventory_gaps
    from tests.test_sourcing_inventory import requirement, unit

    requirements = [requirement("req-A"), requirement("req-B")]
    units = [unit("unit-1")]
    gaps = compute_inventory_gaps(requirements, units)
    # Incorrect alternative: give the shared unit to every requirement.
    alternative = {gap.requirement.requirement_id: 0 for gap in gaps}
    assert alternative == {"req-A": 0, "req-B": 0}
    assert [(gap.requirement.requirement_id, gap.uncovered_qty) for gap in gaps] == [
        ("req-A", 0),
        ("req-B", 1),
    ]


def test_known_bad_unknown_charges_as_zero_would_report_a_total():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(tax_minor=None))]
        )
    )
    candidate = only_candidate(report)
    # Incorrect alternative: replace an unknown charge with zero.
    alternative_total = 4 * 175 + 500 + 0 + 20
    assert alternative_total == 1220
    assert candidate.landed_cost.status == "HOLD"
    assert candidate.landed_cost_minor is None


def test_candidate_orderings_enumerate_to_the_same_mapping():
    near = candidate_payload(
        candidate_id="candidate-near",
        part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"},
        document=document_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
        supply=supply_payload(
            part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"}
        ),
    )
    exact = candidate_payload(candidate_id="candidate-exact")
    outcomes = []
    for permutation in itertools.permutations([near, exact]):
        report = run(observation=observation_payload(candidates=list(permutation)))
        outcomes.append(
            {result.candidate_id: result.model_dump() for result in report.candidate_results}
        )
    assert all(outcome == outcomes[0] for outcome in outcomes)


def test_region_and_currency_are_exact_uppercase_codes():
    for region in ("us", "USA", "U1", " U"):
        with pytest.raises(ValidationError):
            SourcingRequestV1.model_validate(request_payload(region=region))
    for currency in ("usd", "US", "USDD", "U$D"):
        with pytest.raises(ValidationError):
            SourcingRequestV1.model_validate(request_payload(currency=currency))


def test_requirement_specification_must_be_complete():
    raw = request_payload()
    raw["specification"]["orientation"] = None
    with pytest.raises(ValidationError):
        SourcingRequestV1.model_validate(raw)


def test_results_and_nonresults_enforce_their_candidate_lists():
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(observation_payload(candidates=[]))
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(observation_payload(outcome="EMPTY"))


def test_axis_result_requires_a_reason_when_nonpassing():
    from circuit_ci.core.sourcing import AxisResultV1

    with pytest.raises(ValidationError):
        AxisResultV1(status="HOLD", reason_codes=[])
    result = AxisResultV1(status="HOLD", reason_codes=["STALE_EVIDENCE"])
    assert result.reason_codes == ["STALE_EVIDENCE"]


def test_report_rejects_inconsistent_projection():
    from circuit_ci.core.sourcing import SourcingReportV1

    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(candidate_id="a"),
                candidate_payload(
                    candidate_id="b", sku="OTHER", supply=supply_payload(sku="OTHER")
                ),
            ]
        )
    )
    payload = report.model_dump()
    payload["search_outcome"] = "EMPTY"
    with pytest.raises(ValidationError):
        SourcingReportV1.model_validate(payload)
    payload = report.model_dump()
    payload["candidate_results"] = list(reversed(payload["candidate_results"]))
    with pytest.raises(ValidationError):
        SourcingReportV1.model_validate(payload)
    payload = report.model_dump()
    payload["candidate_results"] = payload["candidate_results"][:1]
    with pytest.raises(ValidationError):
        SourcingReportV1.model_validate(payload)
    payload = report.model_dump()
    payload["candidate_results"] = [payload["candidate_results"][0]] * 2
    with pytest.raises(ValidationError):
        SourcingReportV1.model_validate(payload)


# ---------------------------------------------------------------------------
# R1 corrections
# ---------------------------------------------------------------------------


def test_r1_report_semantic_validation_accepts_genuine_reports():
    report = run()
    assert SourcingReportV1.model_validate(report.model_dump()) == report
    assert SourcingReportV1.model_validate_json(report.model_dump_json()) == report


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload["observation"].__setitem__("source_kind", "CATALOG_SNAPSHOT"),
        lambda payload: payload["observation"].__setitem__("requirement_id", "other-requirement"),
        lambda payload: payload["observation"]["query_part"].__setitem__("mpn", "FIXTURE-260-AX"),
        lambda payload: payload["request"].__setitem__("ttl_seconds", 1),
        lambda payload: payload["candidate_results"][0].__setitem__("landed_cost_minor", 1),
        lambda payload: payload["candidate_results"][0].__setitem__(
            "identity", {"status": "HOLD", "reason_codes": ["PART_IDENTITY_MISMATCH"]}
        ),
        lambda payload: payload["candidate_results"][0].__setitem__(
            "quantity", {"status": "HOLD", "reason_codes": ["QUANTITY_EVIDENCE_UNKNOWN"]}
        ),
        lambda payload: payload["candidate_results"][0].__setitem__(
            "variant", {"status": "HOLD", "reason_codes": ["VARIANT_UNKNOWN"]}
        ),
        lambda payload: payload["candidate_results"][0].__setitem__(
            "identity", {"status": "PASS", "reason_codes": ["STALE_EVIDENCE"]}
        ),
        lambda payload: payload["candidate_results"][0].__setitem__("disposition", "HOLD"),
    ],
)
def test_r1_report_semantic_validation_rejects_tampering(mutate) -> None:
    payload = run().model_dump()
    mutate(payload)
    with pytest.raises(ValidationError):
        SourcingReportV1.model_validate(payload)


def test_r1_report_semantic_validation_preserves_valid_outcomes():
    hold = run(observation=observation_payload(source_kind="CATALOG_SNAPSHOT"))
    fail = run(
        observation=observation_payload(
            candidates=[candidate_payload(sku="OTHER-CT", supply=supply_payload(sku="OTHER-CT"))]
        )
    )
    empty = run(observation=observation_payload(candidates=[], outcome="EMPTY"))
    assert hold.candidate_results[0].disposition == "HOLD"
    assert fail.candidate_results[0].disposition == "OFFLINE_FAIL"
    assert empty.candidate_results == []
    for report in (hold, fail, empty):
        assert SourcingReportV1.model_validate(report.model_dump()) == report
        assert SourcingReportV1.model_validate_json(report.model_dump_json()) == report


@pytest.mark.parametrize("document_revision", [None, "fixture-r1", "fixture-rev-A"])
def test_r1_required_physical_revision_holds_the_variant_axis(
    document_revision: str | None,
) -> None:
    request = request_payload(
        gap=gap_payload(requirement=requirement_payload(required_revision="fixture-rev-A"))
    )
    document = (
        document_payload()
        if document_revision is None
        else document_payload(document_revision=document_revision)
    )
    report = run(request, observation_payload(candidates=[candidate_payload(document=document)]))
    candidate = only_candidate(report)
    assert candidate.variant.status == "HOLD"
    assert_reason(candidate.variant, "REVISION_EVIDENCE_REQUIRED")
    assert candidate.disposition == "HOLD"


def test_r1_required_physical_revision_keeps_a_known_variant_mismatch_failing():
    request = request_payload(
        gap=gap_payload(requirement=requirement_payload(required_revision="fixture-rev-A"))
    )
    observation = observation_payload(
        candidates=[candidate_payload(sku="OTHER-CT", supply=supply_payload(sku="OTHER-CT"))]
    )
    candidate = only_candidate(run(request, observation))
    assert candidate.variant.status == "FAIL"
    assert_reason(candidate.variant, "VARIANT_MISMATCH")


def test_r1_absent_required_revision_still_qualifies():
    candidate = only_candidate(run())
    assert candidate.variant.status == "PASS"
    assert candidate.disposition == "FIXTURE_QUALIFIED"


@pytest.mark.parametrize(
    "delivery_by,expected_status,expected_reason",
    [
        ("2026-12-22T12:00:00Z", "PASS", None),
        ("2026-12-22T11:59:59.999999Z", "HOLD", "DELIVERY_DATE_IN_PAST"),
        ("2026-12-23T12:00:00Z", "PASS", None),
        ("2026-12-24T12:00:00Z", "PASS", None),
        ("2026-12-24T12:00:00.000001Z", "FAIL", "DELIVERY_TOO_LATE"),
    ],
)
def test_r1_delivery_temporal_bounds(
    delivery_by: str,
    expected_status: str,
    expected_reason: str | None,
) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(delivery_by=delivery_by))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.delivery.status == expected_status
    if expected_reason is not None:
        assert_reason(candidate.delivery, expected_reason)


def test_r1_cost_requires_a_matching_known_region():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(region="CA"))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "REGION_MISMATCH")
    assert candidate.extended_item_cost_minor is None
    assert candidate.landed_cost_minor is None
    assert candidate.delivery.status == "FAIL"
    assert_reason(candidate.delivery, "REGION_MISMATCH")


def test_r1_cost_requires_a_known_region():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(region=None))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.landed_cost.status == "HOLD"
    assert_reason(candidate.landed_cost, "REGION_UNKNOWN")
    assert candidate.extended_item_cost_minor is None
    assert candidate.landed_cost_minor is None
    assert candidate.delivery.status == "HOLD"
    assert_reason(candidate.delivery, "REGION_UNKNOWN")


def test_r1_cost_passes_with_matching_region_despite_quantity_failure():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(available_qty=0))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.quantity.status == "FAIL"
    assert candidate.landed_cost.status == "PASS"
    assert candidate.extended_item_cost_minor == 700
    assert candidate.landed_cost_minor == 1300


def test_r1_cost_remains_independent_of_stale_stock():
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(data_as_of="2026-12-22T09:00:00Z"))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.quantity.status == "HOLD"
    assert candidate.landed_cost.status == "PASS"
    assert candidate.extended_item_cost_minor == 700
    assert candidate.landed_cost_minor == 1300


def test_r1_large_ttl_does_not_overflow():
    report = run(request=request_payload(ttl_seconds=10**20))
    candidate = only_candidate(report)
    assert candidate.freshness.status == "PASS"
    assert candidate.disposition == "FIXTURE_QUALIFIED"


@pytest.mark.parametrize("field", ["data_as_of", "price_as_of"])
def test_r1_ttl_boundary_plus_one_microsecond_is_stale(field: str) -> None:
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(supply=supply_payload(**{field: "2026-12-22T09:59:59.999999Z"}))
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "STALE_EVIDENCE")


def test_r1_future_receipt_timestamp_remains_invalid_order():
    report = run(
        observation=observation_payload(
            candidates=[
                candidate_payload(supply=supply_payload(observed_at="2026-12-22T12:00:01Z"))
            ]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "INVALID_TIME_ORDER")


@pytest.mark.parametrize(
    "field,value",
    [
        ("document_id", " fixture-doc"),
        ("document_id", "fixture-doc "),
        ("document_revision", " fixture-r1"),
        ("document_revision", "fixture-r1 "),
    ],
)
def test_r1_document_identifiers_reject_padding(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        SearchObservationV1.model_validate(
            observation_payload(
                candidates=[candidate_payload(document=document_payload(**{field: value}))]
            )
        )


@pytest.mark.parametrize("variant_overrides", [{"sku": "OTHER-CT"}, {"packaging": "REEL"}])
def test_r1_required_revision_retains_each_known_variant_mismatch(
    variant_overrides: dict[str, object],
) -> None:
    request = request_payload(
        gap=gap_payload(requirement=requirement_payload(required_revision="fixture-rev-A"))
    )
    observation = observation_payload(
        candidates=[
            candidate_payload(
                **variant_overrides,
                supply=supply_payload(**variant_overrides),
            )
        ]
    )
    candidate = only_candidate(run(request, observation))
    assert candidate.variant.status == "FAIL"
    assert_reason(candidate.variant, "VARIANT_MISMATCH")


@pytest.mark.parametrize("field", ["data_as_of", "price_as_of"])
def test_r1_ttl_exact_boundary_passes_for_both_freshness_components(field: str) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(**{field: "2026-12-22T10:00:00Z"}))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "PASS"
    assert candidate.disposition == "FIXTURE_QUALIFIED"


@pytest.mark.parametrize("field", ["data_as_of", "price_as_of"])
def test_r1_missing_timestamp_is_unknown_for_both_freshness_components(field: str) -> None:
    report = run(
        observation=observation_payload(
            candidates=[candidate_payload(supply=supply_payload(**{field: None}))]
        )
    )
    candidate = only_candidate(report)
    assert candidate.freshness.status == "HOLD"
    assert_reason(candidate.freshness, "FRESHNESS_UNKNOWN")


# ---------------------------------------------------------------------------
# R2 strict sentinel correction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,accepted",
    [
        (False, True),
        (0, False),
        (0.0, False),
        (-0.0, False),
        (True, False),
        (1, False),
        ("false", False),
        ("0", False),
        (None, False),
    ],
)
def test_r2_live_procurement_qualified_accepts_only_boolean_false(
    value: object, accepted: bool
) -> None:
    payload = json.loads(run().model_dump_json())
    payload["live_procurement_qualified"] = value
    if accepted:
        assert SourcingReportV1.model_validate(payload).live_procurement_qualified is False
        assert (
            SourcingReportV1.model_validate_json(json.dumps(payload)).live_procurement_qualified
            is False
        )
    else:
        with pytest.raises(ValidationError):
            SourcingReportV1.model_validate(payload)
        with pytest.raises(ValidationError):
            SourcingReportV1.model_validate_json(json.dumps(payload))


def test_r2_live_procurement_qualified_omitted_defaults_to_boolean_false() -> None:
    payload = json.loads(run().model_dump_json())
    del payload["live_procurement_qualified"]
    assert SourcingReportV1.model_validate(payload).live_procurement_qualified is False
    assert (
        SourcingReportV1.model_validate_json(json.dumps(payload)).live_procurement_qualified
        is False
    )
