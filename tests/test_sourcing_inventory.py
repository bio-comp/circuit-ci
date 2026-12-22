"""Independent controls for deterministic inventory-gap allocation."""

from __future__ import annotations

import copy
import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from circuit_ci.core.schemas import StrictStateModel
from circuit_ci.core.sourcing import (
    InventoryGapV1,
    InventoryRequirementV1,
    InventoryUnitV1,
    SourcingInputError,
    SourcingRequestV1,
    compute_inventory_gaps,
)

PART = {"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-A"}
REVISION = "fixture-rev-A"
OWNERSHIP_VALUES = ("OWNED", "ORDERED", "PLANNED", "UNVERIFIED")


def requirement(
    requirement_id: str = "req-A",
    *,
    part: dict[str, str] = PART,
    required_revision: str | None = None,
    required_qty: int = 1,
    spare_qty: int = 0,
) -> InventoryRequirementV1:
    return InventoryRequirementV1.model_validate(
        {
            "requirement_id": requirement_id,
            "part": part,
            "required_revision": required_revision,
            "required_qty": required_qty,
            "spare_qty": spare_qty,
        }
    )


def unit(
    unit_id: str = "unit-1",
    *,
    part: dict[str, str] = PART,
    revision: str | None = REVISION,
    ownership: str = "OWNED",
    condition_verified: bool = True,
    available: bool = True,
    revision_verified: bool = True,
) -> InventoryUnitV1:
    return InventoryUnitV1.model_validate(
        {
            "unit_id": unit_id,
            "part": part,
            "revision": revision,
            "ownership": ownership,
            "condition_verified": condition_verified,
            "available": available,
            "revision_verified": revision_verified,
        }
    )


@pytest.mark.parametrize(
    "requirement_kwargs,units,expected",
    [
        ({}, [unit()], 0),
        ({}, [], 1),
        ({}, [unit(available=False)], 1),
        ({}, [unit(ownership="ORDERED")], 1),
        ({}, [unit(ownership="PLANNED")], 1),
        ({}, [unit(condition_verified=False)], 1),
        ({}, [unit(revision=None)], 1),
        ({}, [unit(revision_verified=False)], 1),
        (
            {"required_revision": "fixture-rev-A"},
            [unit(revision="fixture-rev-B")],
            1,
        ),
        ({}, [unit(part={"manufacturer": "Other Manufacturer", "mpn": "FIXTURE-260-A"})], 1),
        ({}, [unit(part={"manufacturer": "Fixture Manufacturer", "mpn": "FIXTURE-260-AX"})], 1),
        (
            {"required_qty": 2, "spare_qty": 1},
            [unit("unit-1"), unit("unit-2")],
            1,
        ),
    ],
)
def test_single_requirement_cases(
    requirement_kwargs: dict[str, object],
    units: list[InventoryUnitV1],
    expected: int,
) -> None:
    gaps = compute_inventory_gaps([requirement(**requirement_kwargs)], units)
    assert [gap.uncovered_qty for gap in gaps] == [expected]
    assert gaps[0].requirement == requirement(**requirement_kwargs)
    assert len(gaps[0].allocated_unit_ids) + gaps[0].uncovered_qty == (
        gaps[0].requirement.required_qty + gaps[0].requirement.spare_qty
    )


def test_zero_width_gap_keeps_its_original_requirement() -> None:
    original = requirement(required_qty=1)
    gaps = compute_inventory_gaps([original], [unit()])
    assert gaps[0].requirement == original
    assert gaps[0].allocated_unit_ids == ["unit-1"]
    assert gaps[0].uncovered_qty == 0


@pytest.mark.parametrize(
    "requirements",
    [
        [requirement("req-A"), requirement("req-B")],
        [requirement("req-B"), requirement("req-A")],
    ],
)
def test_shared_unit_is_allocated_once_in_sorted_requirement_order(
    requirements: list[InventoryRequirementV1],
) -> None:
    gaps = compute_inventory_gaps(requirements, [unit("unit-1")])
    assert [(gap.requirement.requirement_id, gap.uncovered_qty) for gap in gaps] == [
        ("req-A", 0),
        ("req-B", 1),
    ]
    assert gaps[0].allocated_unit_ids == ["unit-1"]
    assert gaps[1].allocated_unit_ids == []


def test_duplicate_requirement_identities_raise() -> None:
    with pytest.raises(SourcingInputError):
        compute_inventory_gaps([requirement("req-A"), requirement("req-A")], [])


def test_duplicate_unit_identities_raise() -> None:
    with pytest.raises(SourcingInputError):
        compute_inventory_gaps([requirement()], [unit("unit-1"), unit("unit-1")])


def test_zero_gap_is_rejected_by_the_sourcing_request() -> None:
    gap = InventoryGapV1(
        requirement=requirement(),
        allocated_unit_ids=["unit-1"],
        uncovered_qty=0,
    )
    with pytest.raises(ValidationError):
        SourcingRequestV1.model_validate(
            {
                "request_version": "v1",
                "gap": gap,
                "specification": {
                    "contact_count": 260,
                    "pitch_um": 500,
                    "profile_um": 4000,
                    "orientation": "STANDARD_TOP",
                    "mounting": "SMT",
                },
                "target_supplier": "Fixture Supplier",
                "target_sku": "FIXTURE-CT",
                "target_packaging": "CUT_TAPE",
                "region": "US",
                "currency": "USD",
                "evaluated_at": "2026-12-22T12:00:00Z",
                "required_by": "2026-12-24T12:00:00Z",
                "ttl_seconds": 7200,
            }
        )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.__setitem__("required_qty", 0),
        lambda raw: raw.__setitem__("required_qty", -1),
        lambda raw: raw.__setitem__("required_qty", True),
        lambda raw: raw.__setitem__("required_qty", "1"),
        lambda raw: raw.__setitem__("spare_qty", -1),
        lambda raw: raw.__setitem__("requirement_id", " "),
        lambda raw: raw.__setitem__("requirement_id", " req-A"),
        lambda raw: raw.__setitem__("typo", 1),
        lambda raw: raw["part"].__setitem__("mpn", " FIXTURE-260-A"),
    ],
)
def test_malformed_requirement_is_rejected(mutate) -> None:
    raw: dict[str, object] = {
        "requirement_id": "req-A",
        "part": dict(PART),
        "required_revision": None,
        "required_qty": 1,
        "spare_qty": 0,
    }
    mutate(raw)
    with pytest.raises(ValidationError):
        compute_inventory_gaps([InventoryRequirementV1.model_validate(raw)], [])


def test_bypass_constructed_requirement_is_revalidated() -> None:
    valid = requirement()
    unchecked = InventoryRequirementV1.model_construct(
        requirement_id=valid.requirement_id,
        part=valid.part,
        required_revision=valid.required_revision,
        required_qty=0,
        spare_qty=valid.spare_qty,
    )
    with pytest.raises(ValidationError):
        compute_inventory_gaps([unchecked], [])
    mutated = requirement()
    object.__setattr__(mutated, "required_qty", -3)
    with pytest.raises(ValidationError):
        compute_inventory_gaps([mutated], [])


def test_bypass_constructed_unit_is_revalidated() -> None:
    valid = unit()
    unchecked = InventoryUnitV1.model_construct(
        unit_id=valid.unit_id,
        part=valid.part,
        revision=valid.revision,
        ownership="NOT_A_LIFECYCLE",
        condition_verified=valid.condition_verified,
        available=valid.available,
        revision_verified=valid.revision_verified,
    )
    with pytest.raises(ValidationError):
        compute_inventory_gaps([requirement()], [unchecked])


def test_inputs_are_not_mutated() -> None:
    requirements = [requirement("req-B"), requirement("req-A")]
    units = [unit("unit-2"), unit("unit-1")]
    before = copy.deepcopy((requirements, units))
    compute_inventory_gaps(requirements, units)
    assert (requirements, units) == before


@given(
    req_count=st.integers(min_value=1, max_value=4),
    unit_flags=st.lists(
        st.tuples(
            st.sampled_from(OWNERSHIP_VALUES),
            st.booleans(),
            st.booleans(),
            st.booleans(),
            st.booleans(),
        ),
        max_size=6,
    ),
)
@settings(max_examples=50, deadline=None)
def test_allocations_are_unique_and_conserved(req_count, unit_flags) -> None:
    requirements = [requirement(f"req-{index:02d}") for index in range(req_count)]
    units = [
        unit(
            f"unit-{index:02d}",
            ownership=ownership,
            available=available,
            condition_verified=condition,
            revision_verified=revision_verified,
            revision=REVISION if revision_known else None,
        )
        for index, (
            ownership,
            available,
            condition,
            revision_verified,
            revision_known,
        ) in enumerate(unit_flags)
    ]
    gaps = compute_inventory_gaps(requirements, units)
    allocated = [unit_id for gap in gaps for unit_id in gap.allocated_unit_ids]
    assert len(allocated) == len(set(allocated))
    for gap in gaps:
        total = gap.requirement.required_qty + gap.requirement.spare_qty
        assert len(gap.allocated_unit_ids) + gap.uncovered_qty == total
        assert gap.uncovered_qty >= 0


def test_requirement_processing_order_is_stable() -> None:
    shuffled = [requirement("req-C"), requirement("req-A"), requirement("req-B")]
    units = [unit("unit-3"), unit("unit-1"), unit("unit-2")]
    gaps = compute_inventory_gaps(shuffled, units)
    assert [gap.requirement.requirement_id for gap in gaps] == ["req-A", "req-B", "req-C"]
    assert gaps[0].allocated_unit_ids == ["unit-1"]
    assert gaps[1].allocated_unit_ids == ["unit-2"]
    assert gaps[2].allocated_unit_ids == ["unit-3"]


def test_unknown_fields_are_rejected_at_every_level() -> None:
    with pytest.raises(ValidationError):
        InventoryUnitV1.model_validate(
            {
                "unit_id": "unit-1",
                "part": {**PART, "typo": "x"},
                "revision": REVISION,
                "ownership": "OWNED",
                "condition_verified": True,
                "available": True,
                "revision_verified": True,
            }
        )


def test_gap_rejects_duplicate_or_inconsistent_allocation() -> None:
    with pytest.raises(ValidationError):
        InventoryGapV1(
            requirement=requirement(required_qty=2),
            allocated_unit_ids=["unit-1", "unit-1"],
            uncovered_qty=0,
        )
    with pytest.raises(ValidationError):
        InventoryGapV1(
            requirement=requirement(required_qty=2),
            allocated_unit_ids=["unit-1"],
            uncovered_qty=0,
        )


def test_explicit_local_randomness_does_not_influence_allocation() -> None:
    requirements = [requirement("req-A"), requirement("req-B")]
    units = [unit("unit-1"), unit("unit-2")]
    first = compute_inventory_gaps(requirements, units)
    random.Random(1234).shuffle(units)
    second = compute_inventory_gaps(requirements, units)
    assert first == second


def test_gap_is_a_strict_state_model() -> None:
    assert issubclass(InventoryGapV1, StrictStateModel)
    assert InventoryGapV1.model_config["extra"] == "forbid"


# ---------------------------------------------------------------------------
# R1 corrections
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field,value",
    [
        ("required_revision", " fixture-rev-A"),
        ("required_revision", "fixture-rev-A "),
    ],
)
def test_r1_requirement_revision_rejects_padding(field: str, value: str) -> None:
    raw = requirement().model_dump()
    raw[field] = value
    with pytest.raises(ValidationError):
        InventoryRequirementV1.model_validate(raw)


@pytest.mark.parametrize("value", [" fixture-rev-A", "fixture-rev-A "])
def test_r1_unit_revision_rejects_padding(value: str) -> None:
    raw = unit().model_dump()
    raw["revision"] = value
    with pytest.raises(ValidationError):
        InventoryUnitV1.model_validate(raw)


def test_r1_matching_padded_revisions_cannot_allocate_a_stock_unit():
    requirement_record = requirement()
    unit_record = unit()
    object.__setattr__(requirement_record, "required_revision", " fixture-rev-A")
    object.__setattr__(unit_record, "revision", " fixture-rev-A")
    with pytest.raises(ValidationError):
        compute_inventory_gaps([requirement_record], [unit_record])


def test_r1_bypass_constructed_revision_is_rejected_at_the_public_boundary():
    unit_record = unit()
    object.__setattr__(unit_record, "revision", " fixture-rev-A")
    with pytest.raises(ValidationError):
        compute_inventory_gaps([requirement()], [unit_record])


@pytest.mark.parametrize(
    "unsupported",
    [
        {},
        ("unit-1",),
        "unit-1",
        iter(["unit-1"]),
        None,
        7,
    ],
)
def test_r1_inventory_collections_must_be_lists(unsupported: object) -> None:
    with pytest.raises(SourcingInputError):
        compute_inventory_gaps(unsupported, [])  # type: ignore[arg-type]
    with pytest.raises(SourcingInputError):
        compute_inventory_gaps([], unsupported)  # type: ignore[arg-type]


def test_r1_two_empty_lists_still_return_no_gaps():
    assert compute_inventory_gaps([], []) == []


def test_r1_exact_revision_inventory_reuse_continues():
    gaps = compute_inventory_gaps(
        [requirement(required_revision="fixture-rev-A")],
        [unit(revision="fixture-rev-A")],
    )
    assert gaps[0].uncovered_qty == 0
    assert gaps[0].allocated_unit_ids == ["unit-1"]
