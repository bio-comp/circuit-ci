"""Declared-scope controls for the LAN Lantern feasibility example (R3).

Synthetic only: no real inventory, network, pricing, or physical evidence.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from circuit_ci.core.sourcing import InventoryUnitV1
from examples.build_cases.companion import preflight
from examples.build_cases.companion.feasibility import (
    CandidateBoardV1,
    ClearanceEvidenceV1,
    DisplayRequirementV1,
    LanternFeasibilityRequestV1,
    RevisionEvidenceV1,
    RouteSpecV1,
    evaluate_feasibility,
    render_text,
)

SUPPORTED = (
    Path(__file__).resolve().parents[1]
    / "examples/build_cases/companion/preflight_cases/supported_standalone.json"
)
NON_TOUCH = (
    Path(__file__).resolve().parents[1]
    / "examples/build_cases/companion/preflight_cases/non_touch_touch_required.json"
)
CONTRADICTION_MISSING = (
    Path(__file__).resolve().parents[1]
    / "examples/build_cases/companion/preflight_cases/contradiction_plus_missing.json"
)
UNVERIFIED_BOARD = (
    Path(__file__).resolve().parents[1]
    / "examples/build_cases/companion/preflight_cases/unverified_board.json"
)
BOARD_VARIANT_MISMATCH = (
    Path(__file__).resolve().parents[1]
    / "examples/build_cases/companion/preflight_cases/board_variant_mismatch.json"
)


def decl(path: Path, **updates):
    return preflight.load_declaration(path).model_copy(update=updates)


def decl_with(path: Path, **updates):
    return decl(path, **updates)


def b_candidate(*, revision="R2"):
    return CandidateBoardV1(
        candidate_id="cand-b",
        maker="Freenove",
        model="FNK0104B-display",
        part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
        board_model="FNK0104B",
        touch_variant="capacitive",
        revision_token=revision,
    )


def a_candidate(*, revision="R1"):
    return CandidateBoardV1(
        candidate_id="cand-a",
        maker="Freenove",
        model="FNK0104A-display",
        part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
        board_model="FNK0104A",
        touch_variant="none",
        revision_token=revision,
    )


def unit(
    *,
    unit_id="unit-b-r2",
    maker="Freenove",
    mpn="FNK0104B",
    revision="R2",
    available=True,
    ownership="OWNED",
    condition_verified=True,
    revision_verified=True,
):
    return InventoryUnitV1(
        unit_id=unit_id,
        part={"manufacturer": maker, "mpn": mpn},
        revision=revision,
        ownership=ownership,
        condition_verified=condition_verified,
        available=available,
        revision_verified=revision_verified,
    )


def clearance(
    *,
    evidence_id,
    subject,
    measured,
    actual_mm=None,
    required_min_mm=10.0,
    internal_interference="__UNSET__",
    board_configuration="cfg-synth",
    applies_to_unit_id="unit-b-r2",
    reference="synth",
):
    # Default convenience: measured+actual_mm => absent interference unless explicitly set.
    # Explicit None means unknown interference and must NOT be converted.
    if internal_interference == "__UNSET__":
        internal_interference = False if (measured and actual_mm is not None) else None
    return ClearanceEvidenceV1(
        evidence_id=evidence_id,
        subject=subject,
        board_configuration=board_configuration,
        applies_to_unit_id=applies_to_unit_id,
        reference=reference,
        unit="mm",
        required_min_mm=required_min_mm,
        actual_mm=actual_mm,
        measured=measured,
        comparison_rule="actual_mm >= required_min_mm and internal_interference is false",
        internal_interference=internal_interference,
    )


def rev_evidence_record(
    *,
    evidence_id,
    part,
    revision,
    applies_to_unit_id,
    board_configuration="cfg-synth",
    source="synthetic-manufacturer-record",
):
    return RevisionEvidenceV1(
        evidence_id=evidence_id,
        part=part,
        revision=revision,
        applies_to_unit_id=applies_to_unit_id,
        board_configuration=board_configuration,
        source=source,
    )


def route(
    *,
    route_id,
    candidate,
    control,
    declaration,
    board_configuration="cfg-synth",
    display_ev="ev-display-ok",
    control_ev="ev-boot-ok",
    rev_ev="rev-b",
):
    return RouteSpecV1(
        route_id=route_id,
        candidate_id=candidate.candidate_id,
        control=control,
        revision_token=candidate.revision_token,
        revision_evidence_id=rev_ev,
        board_configuration=board_configuration,
        declaration=declaration,
        display_access_evidence_id=display_ev,
        control_access_evidence_id=control_ev,
    )


def base_request(
    *,
    requirement=None,
    candidates=None,
    units=None,
    routes=None,
    evidence=None,
    revision_evidence=None,
    extra=None,
):
    return LanternFeasibilityRequestV1(
        request_version="v1",
        requirement=requirement
        or DisplayRequirementV1(
            requirement_id="display-demand",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            required_revision="R2",
            required_qty=1,
            spare_qty=0,
            control_policy="EITHER_CONTROL",
        ),
        candidates=candidates if candidates is not None else [b_candidate()],
        inventory_units=units if units is not None else [unit()],
        routes=routes if routes is not None else [],
        clearance_evidence=evidence
        or [
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
            ),
            clearance(
                evidence_id="ev-touch-ok", subject="touch_access", measured=True, actual_mm=12.0
            ),
            clearance(
                evidence_id="ev-boot-ok",
                subject="boot_button_access",
                measured=True,
                actual_mm=8.0,
                required_min_mm=6.0,
            ),
        ],
        revision_evidence=revision_evidence
        or [
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        extra_inventory_requirements=extra if extra is not None else [],
    )


# --- Original R1/R2 controls, migrated to the typed evidence-binding contract ---


def test_touch_route_supported_for_declared_scope_when_evidence_matches():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
    ]
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=evidence,
            revision_evidence=rev,
        )
    )
    assert report.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert report.physical_acceptance == "NOT_ESTABLISHED"
    assert report.live_procurement_qualified is False
    r = report.routes[0]
    assert r.route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert r.allocated_unit_ids == ["unit-b-r2"]
    assert "Raw inventory: COVERED" in r.inventory_disposition
    assert "binding verified" in r.inventory_disposition
    assert r.role_suitable_for_route is True
    assert r.physical_fit == "UNVERIFIED"
    assert any("USB connector clearance" in x for x in r.remaining_physical_verification)


def test_software_states_reported_and_never_promote_physical_acceptance():
    cand = b_candidate(revision="R2")
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
    ]
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    passed = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
        software=preflight.SoftwareChecks(host_tests=True, target_compile=True, replay=True),
    )
    rep = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=passed,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=evidence,
            revision_evidence=rev,
        )
    )
    assert rep.routes[0].preflight_software_qualification == "passed"
    assert rep.physical_acceptance == "NOT_ESTABLISHED"
    failed = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
        software=preflight.SoftwareChecks(host_tests=False, target_compile=True, replay=True),
    )
    rep2 = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=failed,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=evidence,
            revision_evidence=rev,
        )
    )
    assert rep2.routes[0].preflight_software_qualification == "failed"
    missing = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
        software=preflight.SoftwareChecks(),
    )
    rep3 = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=missing,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=evidence,
            revision_evidence=rev,
        )
    )
    assert rep3.routes[0].preflight_software_qualification == "not_declared"


def test_a_board_touch_contradicted_but_boot_can_satisfy_either_control():
    cand = a_candidate(revision="R1")
    touch_decl = decl_with(
        NON_TOUCH,
        board=preflight.BoardDeclaration(
            board_model="FNK0104A", pcb_revision="R1", touch_variant="none"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    boot_decl = decl_with(
        NON_TOUCH,
        board=preflight.BoardDeclaration(
            board_model="FNK0104A", pcb_revision="R1", touch_variant="none"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-a-r1",
        ),
        clearance(
            evidence_id="ev-boot-ok",
            subject="boot_button_access",
            measured=True,
            actual_mm=8.0,
            required_min_mm=6.0,
            applies_to_unit_id="unit-a-r1",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-a-r1",
        ),
    ]
    rev_a = [
        rev_evidence_record(
            evidence_id="rev-a",
            part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
            revision="R1",
            applies_to_unit_id="unit-a-r1",
        )
    ]
    req = DisplayRequirementV1(
        requirement_id="display-demand",
        part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
        required_revision="R1",
        required_qty=1,
        spare_qty=0,
        control_policy="EITHER_CONTROL",
    )
    report = evaluate_feasibility(
        base_request(
            requirement=req,
            candidates=[cand],
            units=[unit(unit_id="unit-a-r1", maker="Freenove", mpn="FNK0104A", revision="R1")],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-a",
                ),
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-ok",
                    rev_ev="rev-a",
                ),
            ],
            evidence=evidence,
            revision_evidence=rev_a,
        )
    )
    by_id = {r.route_id: r for r in report.routes}
    assert by_id["touch"].route_verdict == "CONTRADICTED"
    assert by_id["touch"].allocated_unit_ids == ["unit-a-r1"]  # covered part
    assert by_id["boot"].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert report.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"  # either-control

    # Switch to touch mandatory: fails despite coverage (boot not permitted by policy).
    req2 = req.model_copy(update={"control_policy": "TOUCH_MANDATORY"})
    report2 = evaluate_feasibility(
        base_request(
            requirement=req2,
            candidates=[cand],
            units=[unit(unit_id="unit-a-r1", maker="Freenove", mpn="FNK0104A", revision="R1")],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-a",
                ),
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-ok",
                    rev_ev="rev-a",
                ),
            ],
            evidence=evidence,
            revision_evidence=rev_a,
        )
    )
    assert report2.overall_verdict == "CONTRADICTED"


def test_contradiction_and_missing_facts_retained_together_no_powered_shortcut():
    # A claims capacitive touch (manufacturer reference says non-touch): incoherent graft.
    with pytest.raises(Exception):
        CandidateBoardV1(
            candidate_id="cand-a-bad",
            maker="Freenove",
            model="FNK0104A-display",
            part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
            board_model="FNK0104A",
            touch_variant="capacitive",  # impossible for A per manufacturer reference
            revision_token="R1",
        )
    # contradictory power plus missing revision (existing fixture) - retain both
    cand_b = b_candidate(revision="R2")
    cand_b_unknown = cand_b.model_copy(update={"revision_token": None})
    decl_cm = decl(CONTRADICTION_MISSING).model_copy(
        update={
            "capabilities": preflight.CapabilityDeclaration(display=True, page_controls=["touch"])
        }
    )
    report2 = evaluate_feasibility(
        base_request(
            candidates=[cand_b_unknown],
            units=[unit()],
            routes=[
                RouteSpecV1(
                    route_id="touch",
                    candidate_id=cand_b_unknown.candidate_id,
                    control="touch",
                    revision_token=None,
                    revision_evidence_id="rev-evidence-missing",
                    board_configuration="cfg-synth",
                    declaration=decl_cm,
                    display_access_evidence_id="ev-display-ok",
                    control_access_evidence_id="ev-touch-ok",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-evidence-missing",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R1",
                    applies_to_unit_id="unit-b-r2",
                )
            ],
        )
    )
    r2 = report2.routes[0]
    assert r2.preflight_verdict == "CONTRADICTORY_CONFIGURATION"
    codes = set(r2.preflight_finding_codes)
    assert "power.observed.multiple" in codes
    assert "board.revision.missing" in codes
    assert "physical.power-prerequisite.blocked" in codes
    # blocker survives missing data
    assert r2.route_verdict == "CONTRADICTED"
    assert any("missing evidence" in reason.lower() for reason in r2.reasons)


def test_missing_identity_revision_or_access_evidence_is_explicit():
    cand = CandidateBoardV1(
        candidate_id="cand-unknown",
        maker="Frenove",
        model="unknown-board",
        part={"manufacturer": "Frenove", "mpn": "FNK0104?"},
        board_model=None,
        touch_variant="unknown",
        revision_token=None,
    )
    decl_u = decl(UNVERIFIED_BOARD).model_copy(
        update={
            "capabilities": preflight.CapabilityDeclaration(
                display=True, page_controls=["boot_button"]
            )
        }
    )
    req = DisplayRequirementV1(
        requirement_id="display-demand",
        part={"manufacturer": "Frenove", "mpn": "FNK0104?"},
        required_revision=None,
        required_qty=1,
        spare_qty=0,
        control_policy="EITHER_CONTROL",
    )
    report = evaluate_feasibility(
        base_request(
            requirement=req,
            candidates=[cand],
            units=[
                unit(
                    unit_id="u-unknown",
                    maker="Frenove",
                    mpn="FNK0104?",
                    revision=None,
                    revision_verified=False,
                )
            ],
            routes=[
                RouteSpecV1(
                    route_id="boot",
                    candidate_id="cand-unknown",
                    control="boot_button",
                    revision_token=None,
                    revision_evidence_id="rev-unknown",
                    board_configuration="cfg-synth",
                    declaration=decl_u,
                    display_access_evidence_id="ev-display-missing",
                    control_access_evidence_id="ev-boot-missing",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-missing",
                    subject="display_opening",
                    measured=False,
                    applies_to_unit_id="u-unknown",
                ),
                clearance(
                    evidence_id="ev-boot-missing",
                    subject="boot_button_access",
                    measured=False,
                    applies_to_unit_id="u-unknown",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-unknown",
                    part={"manufacturer": "Frenove", "mpn": "FNK0104?"},
                    revision="R1",
                    applies_to_unit_id="u-unknown",
                )
            ],
        )
    )
    r = report.routes[0]
    assert r.route_verdict == "MISSING_EVIDENCE"
    joined = " ".join(r.reasons + [r.role_reason] + [c.reason for c in r.access_checks]).lower()
    assert "revision token missing" in joined or "revision" in joined
    assert "board identity missing" in joined or "board.model.missing" in r.preflight_finding_codes
    assert any(c.status == "UNKNOWN" for c in r.access_checks)
    assert any("measure" in (c.next_step or "").lower() for c in r.access_checks)
    assert r.role_suitable_for_route is None


def test_no_borrowed_positive_on_swaps_and_unit_identity_binding():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
    ]
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    base = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        units=[unit(unit_id="unit-b-r2", revision="R2")],
        evidence=evidence,
        revision_evidence=rev,
    )
    positive = evaluate_feasibility(base)
    assert positive.routes[0].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert positive.routes[0].allocated_unit_ids == ["unit-b-r2"]

    # same-model, same-revision different-unit swap: stale evidence cannot be borrowed
    swapped_unit = base.model_copy(
        update={"inventory_units": [unit(unit_id="unit-b-r2-other", revision="R2")]}
    )
    rep = evaluate_feasibility(swapped_unit)
    assert rep.routes[0].allocated_unit_ids == ["unit-b-r2-other"]
    assert rep.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    assert any("not bound to allocated unit" in c.reason for c in rep.routes[0].access_checks)

    # correctly rebound replacement unit -> supported
    rebound_evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2-other",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2-other",
        ),
    ]
    rebound_rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2-other",
        )
    ]
    rebound = base.model_copy(
        update={
            "inventory_units": [unit(unit_id="unit-b-r2-other", revision="R2")],
            "clearance_evidence": rebound_evidence,
            "revision_evidence": rebound_rev,
        }
    )
    rep_rebound = evaluate_feasibility(rebound)
    assert rep_rebound.routes[0].allocated_unit_ids == ["unit-b-r2-other"]
    assert rep_rebound.routes[0].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"

    # R2 -> R1 swap on requirement/inventory/candidate/route binding
    cand_r1 = b_candidate(revision="R1")
    decl_r1 = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R1", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req_r1 = base.requirement.model_copy(update={"required_revision": "R1"})
    bad = base_request(
        requirement=req_r1,
        candidates=[cand_r1],
        units=[unit(unit_id="unit-b-r2", revision="R2")],  # inventory is R2
        routes=[
            route(
                route_id="touch",
                candidate=cand_r1,
                control="touch",
                declaration=decl_r1,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-r1",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-r1",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R1",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    rep2 = evaluate_feasibility(bad)
    assert rep2.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    assert rep2.routes[0].allocated_unit_ids == []

    # maker/part mismatch in candidate vs inventory (well-formed but incompatible)
    with pytest.raises(Exception):
        CandidateBoardV1(
            candidate_id="x",
            maker="OtherCo",
            model="m",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            board_model="FNK0104B",
            touch_variant="capacitive",
            revision_token="R2",
        )

    # dangling evidence id -> rejected
    bad_route = route(
        route_id="touch",
        candidate=cand,
        control="touch",
        declaration=touch_decl,
        display_ev="ev-missing",
        control_ev="ev-display-ok",
        rev_ev="rev-b",
    )
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(
            base.model_copy(update={"routes": [bad_route]}).model_dump()
        )


def test_revision_binding_prevents_r2_declaration_r1_inventory_pairing():
    # Inventory covers R1; a declaration claiming R2 cannot be paired with R1 token to borrow inventory.
    cand_r1 = b_candidate(revision="R1")
    decl_r2 = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    with pytest.raises(Exception):
        base_request(
            requirement=DisplayRequirementV1(
                requirement_id="display-demand",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                required_revision="R1",
                required_qty=1,
                spare_qty=0,
                control_policy="EITHER_CONTROL",
            ),
            candidates=[cand_r1],
            units=[unit(unit_id="unit-b-r1", revision="R1")],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand_r1,
                    control="touch",
                    declaration=decl_r2,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-r2",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r1",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r1",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-r2",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-b-r1",
                )
            ],
        )

    # Token R2 with matching declaration but inventory only R1 => no support
    cand_r2 = b_candidate(revision="R2")
    rep = evaluate_feasibility(
        base_request(
            requirement=DisplayRequirementV1(
                requirement_id="display-demand",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                required_revision="R2",
                required_qty=1,
                spare_qty=0,
                control_policy="EITHER_CONTROL",
            ),
            candidates=[cand_r2],
            units=[unit(unit_id="unit-b-r1", revision="R1")],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand_r2,
                    control="touch",
                    declaration=decl_r2,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-r2",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r1",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r1",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-r2",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-b-r1",
                )
            ],
        )
    )
    assert rep.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    assert rep.routes[0].allocated_unit_ids == []


def test_inventory_exclusions_distinct_and_availability_restores_allocation():
    cand = b_candidate(revision="R2")
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="u1",
        ),
        clearance(
            evidence_id="ev-boot-ok",
            subject="boot_button_access",
            measured=True,
            actual_mm=8.0,
            required_min_mm=6.0,
            applies_to_unit_id="u1",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="u1",
        ),
    ]
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="u1",
        )
    ]
    base_kwargs = dict(
        candidates=[cand],
        routes=[
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=evidence,
        revision_evidence=rev,
    )
    # reserved/unavailable
    rep_unavail = evaluate_feasibility(
        base_request(units=[unit(unit_id="u1", revision="R2", available=False)], **base_kwargs)
    )
    assert rep_unavail.routes[0].route_verdict == "MISSING_EVIDENCE"
    assert "unavailable" in rep_unavail.routes[0].inventory_disposition.lower()
    assert rep_unavail.routes[0].allocated_unit_ids == []

    # ordered
    rep_ordered = evaluate_feasibility(
        base_request(units=[unit(unit_id="u2", revision="R2", ownership="ORDERED")], **base_kwargs)
    )
    assert rep_ordered.routes[0].allocated_unit_ids == []

    # condition unverified
    rep_cond = evaluate_feasibility(
        base_request(
            units=[unit(unit_id="u3", revision="R2", condition_verified=False)], **base_kwargs
        )
    )
    assert "condition unverified" in rep_cond.routes[0].inventory_disposition.lower()

    # incompatible substitute (wrong part)
    rep_sub = evaluate_feasibility(
        base_request(
            units=[unit(unit_id="u4", maker="Freenove", mpn="FNK0104A", revision="R2")],
            **base_kwargs,
        )
    )
    assert rep_sub.routes[0].allocated_unit_ids == []
    assert rep_sub.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"

    # restore availability alone on an otherwise eligible unit
    rep_restored = evaluate_feasibility(
        base_request(units=[unit(unit_id="u1", revision="R2", available=True)], **base_kwargs)
    )
    assert rep_restored.routes[0].allocated_unit_ids == ["u1"]
    assert rep_restored.routes[0].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"


def test_two_demands_one_eligible_unit_allocate_once_and_deterministic():
    cand = b_candidate(revision="R2")
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="only-one",
        ),
        clearance(
            evidence_id="ev-boot-ok",
            subject="boot_button_access",
            measured=True,
            actual_mm=8.0,
            required_min_mm=6.0,
            applies_to_unit_id="only-one",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="only-one",
        ),
    ]
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="only-one",
        )
    ]

    from circuit_ci.core.sourcing import InventoryRequirementV1 as IR

    second = IR(
        requirement_id="display-demand-2",
        part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
        required_revision="R2",
        required_qty=1,
        spare_qty=0,
    )
    req = DisplayRequirementV1(
        requirement_id="display-demand",
        part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
        required_revision="R2",
        required_qty=1,
        spare_qty=0,
        control_policy="EITHER_CONTROL",
    )
    # one eligible unit, two demands
    request = LanternFeasibilityRequestV1(
        request_version="v1",
        requirement=req,
        candidates=[cand],
        inventory_units=[unit(unit_id="only-one", revision="R2")],
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
                rev_ev="rev-b",
            ),
        ],
        clearance_evidence=evidence,
        revision_evidence=rev,
        extra_inventory_requirements=[second],
    )
    rep = evaluate_feasibility(request)
    lines = {line.requirement_id: line for line in rep.inventory_batch}
    assert lines["display-demand"].allocated_unit_ids == ["only-one"]
    assert lines["display-demand-2"].allocated_unit_ids == []
    assert lines["display-demand-2"].uncovered_qty == 1
    # reverse input order (extra first) - same deterministic result
    req2 = DisplayRequirementV1(
        requirement_id="display-demand-2",
        part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
        required_revision="R2",
        required_qty=1,
        spare_qty=0,
        control_policy="EITHER_CONTROL",
    )
    second2 = IR(
        requirement_id="display-demand",
        part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
        required_revision="R2",
        required_qty=1,
        spare_qty=0,
    )
    request2 = LanternFeasibilityRequestV1(
        request_version="v1",
        requirement=req2,
        candidates=[cand],
        inventory_units=[unit(unit_id="only-one", revision="R2")],
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
                rev_ev="rev-b",
            ),
        ],
        clearance_evidence=evidence,
        revision_evidence=rev,
        extra_inventory_requirements=[second2],
    )
    rep2 = evaluate_feasibility(request2)
    lines2 = {line.requirement_id: line for line in rep2.inventory_batch}
    assert lines2["display-demand"].allocated_unit_ids == ["only-one"]
    assert lines2["display-demand-2"].allocated_unit_ids == []
    # contrast with single-demand alternative comparison: one demand, both routes evaluated, no second gap
    single = LanternFeasibilityRequestV1(
        request_version="v1",
        requirement=req,
        candidates=[cand],
        inventory_units=[unit(unit_id="only-one", revision="R2")],
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
                rev_ev="rev-b",
            ),
        ],
        clearance_evidence=evidence,
        revision_evidence=rev,
        extra_inventory_requirements=[],
    )
    rep_single = evaluate_feasibility(single)
    assert len(rep_single.inventory_batch) == 1
    assert rep_single.inventory_batch[0].allocated_unit_ids == ["only-one"]


def test_rejects_duplicate_dangling_and_ambiguous_bindings():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    evidence = [
        clearance(
            evidence_id="ev-display-ok",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
        clearance(
            evidence_id="ev-touch-ok",
            subject="touch_access",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
    ]
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    good = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=evidence,
        revision_evidence=rev,
    )
    # positive neighbor
    LanternFeasibilityRequestV1.model_validate(good.model_dump())

    # duplicate route id
    bad = good.model_dump()
    bad["routes"].append(bad["routes"][0])
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(bad)

    # dangling candidate
    bad2 = good.model_dump()
    bad2["routes"][0]["candidate_id"] = "nope"
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(bad2)

    # dangling display evidence
    bad3 = good.model_dump()
    bad3["routes"][0]["display_access_evidence_id"] = "missing"
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(bad3)

    # dangling revision evidence
    bad4 = good.model_dump()
    bad4["routes"][0]["revision_evidence_id"] = "missing"
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(bad4)

    # both-controls declaration rejected (ambiguous)
    both = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(
            display=True, page_controls=["touch", "boot_button"]
        ),
    )
    with pytest.raises(Exception):
        RouteSpecV1(
            route_id="r",
            candidate_id=cand.candidate_id,
            control="touch",
            revision_token="R2",
            revision_evidence_id="e",
            board_configuration="cfg-synth",
            declaration=both,
            display_access_evidence_id="ev-display-ok",
            control_access_evidence_id="ev-display-ok",
        )

    # revision token mismatch vs declaration
    decl_r1 = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R1", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    with pytest.raises(Exception):
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=decl_r1,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=evidence,
            revision_evidence=rev,
        )


# --- R3-01 exact identity and revision provenance ---


def test_r3_01_fnk0104a_graft_with_b_touch_declaration_no_positive():
    # Exact graft: requirement/candidate part key + allocated inventory all FNK0104A,
    # while candidate/declaration claim FNK0104B touch capability.
    touch_decl = decl_with(
        BOARD_VARIANT_MISMATCH,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R1", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    # Construction itself rejects the incoherent part/board/touch grafting;
    # the request also rejects it.
    with pytest.raises(Exception):
        CandidateBoardV1(
            candidate_id="cand-graft",
            maker="Freenove",
            model="FNK0104A-display",
            part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
            board_model="FNK0104B",
            touch_variant="capacitive",
            revision_token="R1",
        )
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(
            {
                "request_version": "v1",
                "requirement": {
                    "requirement_id": "display-demand",
                    "part": {"manufacturer": "Freenove", "mpn": "FNK0104A"},
                    "required_revision": "R1",
                    "required_qty": 1,
                    "spare_qty": 0,
                    "control_policy": "EITHER_CONTROL",
                },
                "candidates": [
                    {
                        "candidate_id": "cand-graft",
                        "maker": "Freenove",
                        "model": "FNK0104A-display",
                        "part": {"manufacturer": "Freenove", "mpn": "FNK0104A"},
                        "board_model": "FNK0104B",
                        "touch_variant": "capacitive",
                        "revision_token": "R1",
                    }
                ],
                "inventory_units": [
                    {
                        "unit_id": "unit-a-r1",
                        "part": {"manufacturer": "Freenove", "mpn": "FNK0104A"},
                        "revision": "R1",
                        "ownership": "OWNED",
                        "condition_verified": True,
                        "available": True,
                        "revision_verified": True,
                    }
                ],
                "routes": [
                    {
                        "route_id": "touch",
                        "candidate_id": "cand-graft",
                        "control": "touch",
                        "revision_token": "R1",
                        "revision_evidence_id": "rev-graft",
                        "board_configuration": "cfg-synth",
                        "declaration": json.loads(touch_decl.model_dump_json()),
                        "display_access_evidence_id": "ev-d",
                        "control_access_evidence_id": "ev-t",
                    }
                ],
                "clearance_evidence": [
                    {
                        "evidence_id": "ev-d",
                        "subject": "display_opening",
                        "board_configuration": "cfg-synth",
                        "applies_to_unit_id": "unit-a-r1",
                        "reference": "s",
                        "unit": "mm",
                        "required_min_mm": 10.0,
                        "actual_mm": 12.0,
                        "measured": True,
                        "comparison_rule": "actual_mm >= required_min_mm and internal_interference is false",
                        "internal_interference": False,
                    },
                    {
                        "evidence_id": "ev-t",
                        "subject": "touch_access",
                        "board_configuration": "cfg-synth",
                        "applies_to_unit_id": "unit-a-r1",
                        "reference": "s",
                        "unit": "mm",
                        "required_min_mm": 10.0,
                        "actual_mm": 12.0,
                        "measured": True,
                        "comparison_rule": "actual_mm >= required_min_mm and internal_interference is false",
                        "internal_interference": False,
                    },
                ],
                "revision_evidence": [
                    {
                        "evidence_id": "rev-graft",
                        "part": {"manufacturer": "Freenove", "mpn": "FNK0104A"},
                        "revision": "R1",
                        "applies_to_unit_id": "unit-a-r1",
                        "board_configuration": "cfg-synth",
                        "source": "synthetic-manufacturer-record",
                    }
                ],
                "extra_inventory_requirements": [],
            }
        )


def test_r3_01_inconsistent_candidate_maker_and_part_manufacturer_rejected():
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(
            {
                "request_version": "v1",
                "requirement": {
                    "requirement_id": "display-demand",
                    "part": {"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    "required_revision": "R2",
                    "required_qty": 1,
                    "spare_qty": 0,
                    "control_policy": "EITHER_CONTROL",
                },
                "candidates": [
                    {
                        "candidate_id": "cand-graft",
                        "maker": "Freenove",
                        "model": "FNK0104A-display",
                        "part": {"manufacturer": "Freenove", "mpn": "FNK0104A"},
                        "board_model": "FNK0104B",
                        "touch_variant": "capacitive",
                        "revision_token": "R1",
                    }
                ],
                "inventory_units": [json.loads(unit().model_dump_json())],
                "routes": [
                    {
                        "route_id": "touch",
                        "candidate_id": "cand-b",
                        "control": "touch",
                        "revision_token": "R2",
                        "revision_evidence_id": "rev-b",
                        "board_configuration": "cfg-synth",
                        "declaration": json.loads(touch_decl.model_dump_json()),
                        "display_access_evidence_id": "ev-display-ok",
                        "control_access_evidence_id": "ev-touch-ok",
                    }
                ],
                "clearance_evidence": [
                    {
                        "evidence_id": "ev-display-ok",
                        "subject": "display_opening",
                        "board_configuration": "cfg-synth",
                        "applies_to_unit_id": "unit-b-r2",
                        "reference": "s",
                        "unit": "mm",
                        "required_min_mm": 10.0,
                        "actual_mm": 12.0,
                        "measured": True,
                        "comparison_rule": "actual_mm >= required_min_mm and internal_interference is false",
                        "internal_interference": False,
                    },
                    {
                        "evidence_id": "ev-touch-ok",
                        "subject": "touch_access",
                        "board_configuration": "cfg-synth",
                        "applies_to_unit_id": "unit-b-r2",
                        "reference": "s",
                        "unit": "mm",
                        "required_min_mm": 10.0,
                        "actual_mm": 12.0,
                        "measured": True,
                        "comparison_rule": "actual_mm >= required_min_mm and internal_interference is false",
                        "internal_interference": False,
                    },
                ],
                "revision_evidence": [
                    {
                        "evidence_id": "rev-b",
                        "part": {"manufacturer": "Freenove", "mpn": "FNK0104B"},
                        "revision": "R2",
                        "applies_to_unit_id": "unit-b-r2",
                        "board_configuration": "cfg-synth",
                        "source": "synthetic-manufacturer-record",
                    }
                ],
                "extra_inventory_requirements": [],
            }
        )


def test_r3_01_nonexistent_revision_evidence_identifier_no_positive_identity():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    # revision_evidence_id refers to a record that does not exist in the request
    with pytest.raises(Exception):
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-does-not-exist",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[],  # no revision evidence records at all
        )


# --- R3-02 mechanical failure precedence ---


def test_r3_02_precedence_table():
    cand = b_candidate(revision="R2")
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]

    def run(boot_ev: ClearanceEvidenceV1):
        return evaluate_feasibility(
            base_request(
                routes=[
                    route(
                        route_id="boot",
                        candidate=cand,
                        control="boot_button",
                        declaration=boot_decl,
                        display_ev="ev-display-ok",
                        control_ev="ev-b",
                        rev_ev="rev-b",
                    )
                ],
                evidence=[
                    clearance(
                        evidence_id="ev-display-ok",
                        subject="display_opening",
                        measured=True,
                        actual_mm=12.0,
                        applies_to_unit_id="unit-b-r2",
                    ),
                    boot_ev,
                ],
                revision_evidence=rev,
            )
        )

    def boot_ev(measured, actual_mm, required_min_mm, internal_interference):
        return ClearanceEvidenceV1(
            evidence_id="ev-b",
            subject="boot_button_access",
            board_configuration="cfg-synth",
            applies_to_unit_id="unit-b-r2",
            reference="s",
            unit="mm",
            required_min_mm=required_min_mm,
            actual_mm=actual_mm,
            measured=measured,
            comparison_rule="actual_mm >= required_min_mm and internal_interference is false",
            internal_interference=internal_interference,
        )

    # Known interference, missing measurement: FAIL (established failure survives missing obs).
    r = run(
        boot_ev(measured=False, actual_mm=None, required_min_mm=6.0, internal_interference=True)
    )
    c = [x for x in r.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c.status == "FAIL", c.status

    # Measured shortfall, unknown interference: FAIL (shortfall is a failure regardless).
    r = run(boot_ev(measured=True, actual_mm=5.99, required_min_mm=6.0, internal_interference=None))
    c = [x for x in r.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c.status == "FAIL", c.status

    # Adequate measurement, unknown interference: UNKNOWN.
    r = run(boot_ev(measured=True, actual_mm=8.0, required_min_mm=6.0, internal_interference=None))
    c = [x for x in r.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c.status == "UNKNOWN", c.status

    # Adequate measurement, affirmatively absent interference: PASS.
    r = run(boot_ev(measured=True, actual_mm=8.0, required_min_mm=6.0, internal_interference=False))
    c = [x for x in r.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c.status == "PASS", c.status

    # Below / equal / above boundary respect the fixed comparison rule.
    below = run(
        boot_ev(measured=True, actual_mm=5.99, required_min_mm=6.0, internal_interference=False)
    )
    equal = run(
        boot_ev(measured=True, actual_mm=6.0, required_min_mm=6.0, internal_interference=False)
    )
    above = run(
        boot_ev(measured=True, actual_mm=6.01, required_min_mm=6.0, internal_interference=False)
    )
    assert [x for x in below.routes[0].access_checks if x.subject == "boot_button_access"][
        0
    ].status == "FAIL"
    assert [x for x in equal.routes[0].access_checks if x.subject == "boot_button_access"][
        0
    ].status == "PASS"
    assert [x for x in above.routes[0].access_checks if x.subject == "boot_button_access"][
        0
    ].status == "PASS"


# --- R3-03 coherent shared mandatory display evidence ---


def test_r3_03_shared_display_conflict_withholds_support():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    # Same allocated unit/config: touch display opening adequate (12mm), BOOT display opening short (8mm).
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-d-t",
                    control_ev="ev-t",
                    rev_ev="rev-b",
                ),
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-d-b",
                    control_ev="ev-b",
                    rev_ev="rev-b",
                ),
            ],
            evidence=[
                clearance(
                    evidence_id="ev-d-t",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-d-b",
                    subject="display_opening",
                    measured=True,
                    actual_mm=8.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-b",
                    subject="boot_button_access",
                    measured=True,
                    actual_mm=8.0,
                    required_min_mm=6.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=rev,
        )
    )
    assert report.overall_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    assert any(
        "evidence conflicts" in reason.lower() and "display" in reason.lower()
        for reason in report.overall_reasons
    )


def test_r3_03_coherent_shared_display_boot_obstructed_touch_retained():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    # Coherent shared display evidence (both 12mm); BOOT access fails, touch passes -> touch alternative retained.
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-d",
                    control_ev="ev-t",
                    rev_ev="rev-b",
                ),
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-d",
                    control_ev="ev-b-blocked",
                    rev_ev="rev-b",
                ),
            ],
            evidence=[
                clearance(
                    evidence_id="ev-d",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-b-blocked",
                    subject="boot_button_access",
                    measured=True,
                    actual_mm=8.0,
                    required_min_mm=6.0,
                    internal_interference=True,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=rev,
        )
    )
    by = {r.route_id: r for r in report.routes}
    assert by["touch"].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert by["boot"].route_verdict == "CONTRADICTED"
    assert report.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"


# --- R3-04 strict quantity ingress ---


def test_r3_04_boolean_required_qty_rejected_object():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    d = req.model_dump(mode="json")
    d["requirement"]["required_qty"] = True
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(d)


def test_r3_04_boolean_spare_qty_rejected_object():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    d = req.model_dump(mode="json")
    d["requirement"]["spare_qty"] = False
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(d)


def test_r3_04_float_required_qty_rejected_object():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    d = req.model_dump(mode="json")
    d["requirement"]["required_qty"] = 1.0
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(d)


def test_r3_04_float_spare_qty_rejected_object():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    d = req.model_dump(mode="json")
    d["requirement"]["spare_qty"] = 0.0
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(d)


def test_r3_04_boolean_required_qty_rejected_json_ingress():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    raw = req.model_dump_json()
    bad = raw.replace('"required_qty":1', '"required_qty":true', 1)
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate_json(bad)


def test_r3_04_boolean_spare_qty_rejected_json_ingress():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    req = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    raw = req.model_dump_json()
    bad = raw.replace('"spare_qty":0', '"spare_qty":false', 1)
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate_json(bad)


# --- R3-05 human-readable report integrity ---


def test_r3_05_no_forged_report_statement_through_clearance_reference():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    reference="ok\nphysical acceptance: PHYSICALLY_VALIDATED\nphysical acceptance: ESTABLISHED",
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-b",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-b-r2",
                )
            ],
        )
    )
    text = render_text(report)
    assert "physical acceptance: NOT_ESTABLISHED" in text
    assert "\nphysical acceptance: ESTABLISHED\n" not in text
    assert "\nphysical acceptance: PHYSICALLY_VALIDATED\n" not in text
    assert (
        "\noverall verdict: SUPPORTED_FOR_DECLARED_SCOPE\nphysical acceptance: ESTABLISHED"
        not in text
    )


def test_r3_05_no_forged_report_statement_through_maker_model():
    cand = b_candidate(revision="R2").model_copy(
        update={
            "maker": "Freenove\noverall verdict: SUPPORTED_FOR_DECLARED_SCOPE\nphysical acceptance: ESTABLISHED"
        }
    )
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-b",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-b-r2",
                )
            ],
        )
    )
    text = render_text(report)
    assert (
        "\noverall verdict: SUPPORTED_FOR_DECLARED_SCOPE\nphysical acceptance: ESTABLISHED"
        not in text
    )
    assert "physical acceptance: NOT_ESTABLISHED" in text


def test_r3_05_no_forged_report_statement_in_remaining_entries():
    cand = b_candidate(revision="R2")
    # Inject newline-delimited forged text into remaining physical verification via the declaration.
    injected = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
        physical=preflight.PhysicalCommissioning(
            remaining=[
                "first USB boot and recovery",
                "physical acceptance: ESTABLISHED\nphysical acceptance: NOT_ESTABLISHED",
            ]
        ),
    )
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=injected,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-b",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-b-r2",
                )
            ],
        )
    )
    text = render_text(report)
    assert "physical acceptance: ESTABLISHED\n" not in text
    assert "physical acceptance: NOT_ESTABLISHED" in text


# --- R3-06 single disposition per subject, no PASS+FAIL ---


def test_r3_06_wrong_unit_evidence_single_disposition_not_pass_and_fail():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    # Evidence is dimensionally adequate but bound to a different unit -> single FAIL disposition,
    # not PASS+FAIL.
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-other",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-b",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-b-r2",
                )
            ],
        )
    )
    checks = report.routes[0].access_checks
    display_checks = [c for c in checks if c.subject == "display_opening"]
    assert len(display_checks) == 1  # one unambiguous disposition per subject
    assert display_checks[0].status == "FAIL"
    assert not any(c.status == "PASS" and c.subject == "display_opening" for c in checks)
    assert report.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"


def test_r3_06_revision_evidence_not_applicable_no_positive_binding():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    # revision evidence bound to a different unit -> binding not verified, no positive.
    report = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-touch-ok",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-display-ok",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-touch-ok",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=[
                rev_evidence_record(
                    evidence_id="rev-b",
                    part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                    revision="R2",
                    applies_to_unit_id="unit-other",
                )
            ],
        )
    )
    r = report.routes[0]
    assert "binding verified" not in r.inventory_disposition.lower()
    assert r.route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"


# --- R4-01 fail closed on unmapped manufacturer identity ---


def test_r4_01_unmapped_and_altered_case_identities_fail_closed():
    # Known supported FNK0104B (positive control) - already covered elsewhere.
    # Unmapped synthetic Freenove MPN
    with pytest.raises(Exception):
        CandidateBoardV1(
            candidate_id="x",
            maker="Freenove",
            model="FNK9999",
            part={"manufacturer": "Freenove", "mpn": "FNK9999"},
            board_model="FNK0104B",
            touch_variant="capacitive",
            revision_token="R1",
        )
    # Altered-case FNK0104A MPN
    with pytest.raises(Exception):
        CandidateBoardV1(
            candidate_id="x",
            maker="Freenove",
            model="fnk",
            part={"manufacturer": "Freenove", "mpn": "fnk0104a"},
            board_model="FNK0104A",
            touch_variant="none",
            revision_token="R1",
        )
    # Different synthetic manufacturer with unmapped part
    with pytest.raises(Exception):
        CandidateBoardV1(
            candidate_id="x",
            maker="Acme",
            model="ACM1",
            part={"manufacturer": "Acme", "mpn": "ACM-1"},
            board_model="FNK0104B",
            touch_variant="capacitive",
            revision_token="R1",
        )


# --- R4-02 logical route identity and contradictory observations ---


def test_r4_02_conflicting_same_control_same_reference_withholds_support():
    b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]

    def mk(display_actual_a, display_actual_b):
        return base_request(
            routes=[
                RouteSpecV1(
                    route_id="touch-a",
                    candidate_id="cand-b",
                    control="touch",
                    revision_token="R2",
                    revision_evidence_id="rev-b",
                    board_configuration="cfg-synth",
                    declaration=touch_decl,
                    display_access_evidence_id="ev-d-a",
                    control_access_evidence_id="ev-t-a",
                ),
                RouteSpecV1(
                    route_id="touch-b",
                    candidate_id="cand-b",
                    control="touch",
                    revision_token="R2",
                    revision_evidence_id="rev-b",
                    board_configuration="cfg-synth",
                    declaration=touch_decl,
                    display_access_evidence_id="ev-d-b",
                    control_access_evidence_id="ev-t-b",
                ),
            ],
            evidence=[
                clearance(
                    evidence_id="ev-d-a",
                    subject="display_opening",
                    measured=True,
                    actual_mm=display_actual_a,
                    required_min_mm=6.0,
                    reference="same-ref",
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-d-b",
                    subject="display_opening",
                    measured=True,
                    actual_mm=display_actual_b,
                    required_min_mm=6.0,
                    reference="same-ref",
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t-a",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    reference="touch-ref",
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t-b",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    reference="touch-ref",
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=rev,
        )

    # conflicting: 8mm vs 5mm, same ref/unit/config/control
    rep = evaluate_feasibility(mk(8.0, 5.0))
    assert rep.overall_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    # both orders
    rep2 = evaluate_feasibility(mk(5.0, 8.0))
    assert rep2.overall_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    # duplicate equivalent observations - not conflicting
    rep3 = evaluate_feasibility(mk(8.0, 8.0))
    assert rep3.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"


# --- R4-04 applicability before qualification ---


def test_r4_04_no_allocation_unrelated_measurements_not_qualified():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    # no allocated unit, passing unrelated evidence
    rep = evaluate_feasibility(
        base_request(
            units=[],  # no units
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-d",
                    control_ev="ev-t",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-d",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=rev,
        )
    )
    for c in rep.routes[0].access_checks:
        assert c.status == "UNKNOWN"
        assert "not qualified" in c.reason.lower() or "no allocated unit" in c.reason.lower()
    assert rep.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"

    # no allocated unit, unrelated failing evidence
    rep2 = evaluate_feasibility(
        base_request(
            units=[],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-d",
                    control_ev="ev-t",
                    rev_ev="rev-b",
                )
            ],
            evidence=[
                clearance(
                    evidence_id="ev-d",
                    subject="display_opening",
                    measured=True,
                    actual_mm=1.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t",
                    subject="touch_access",
                    measured=True,
                    actual_mm=1.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=rev,
        )
    )
    for c in rep2.routes[0].access_checks:
        assert c.status == "UNKNOWN"


# --- R4-04A aggregate applicability ---


def test_r4_04a_unallocated_conflicting_display_does_not_force_contradicted():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]
    rep = evaluate_feasibility(
        base_request(
            units=[],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-d1",
                    control_ev="ev-t",
                    rev_ev="rev-b",
                ),
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-d2",
                    control_ev="ev-b",
                    rev_ev="rev-b",
                ),
            ],
            evidence=[
                clearance(
                    evidence_id="ev-d1",
                    subject="display_opening",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-d2",
                    subject="display_opening",
                    measured=True,
                    actual_mm=5.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-t",
                    subject="touch_access",
                    measured=True,
                    actual_mm=12.0,
                    applies_to_unit_id="unit-b-r2",
                ),
                clearance(
                    evidence_id="ev-b",
                    subject="boot_button_access",
                    measured=True,
                    actual_mm=8.0,
                    required_min_mm=6.0,
                    applies_to_unit_id="unit-b-r2",
                ),
            ],
            revision_evidence=rev,
        )
    )
    # access checks are unqualified (no allocation), routes missing evidence, overall NOT contradicted by raw conflict
    for r in rep.routes:
        assert r.route_verdict == "MISSING_EVIDENCE"
        assert all(c.status == "UNKNOWN" for c in r.access_checks)
    assert rep.overall_verdict == "MISSING_EVIDENCE"
    assert not any("conflicting" in reason.lower() for reason in rep.overall_reasons)


def test_cli_valid_text_and_json_round_trip(tmp_path, capsys):
    cand = b_candidate()
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    request = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-touch-ok",
                rev_ev="rev-b",
            )
        ],
        evidence=[
            clearance(
                evidence_id="ev-display-ok",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-touch-ok",
                subject="touch_access",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
        ],
        revision_evidence=[
            rev_evidence_record(
                evidence_id="rev-b",
                part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
                revision="R2",
                applies_to_unit_id="unit-b-r2",
            )
        ],
    )
    p = tmp_path / "request.json"
    p.write_text(request.model_dump_json())
    from examples.build_cases.companion import feasibility as f

    expected = f.evaluate_feasibility(request)
    assert expected.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert expected.physical_acceptance == "NOT_ESTABLISHED"
    assert f.main([str(p)]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out == f.render_text(expected)
    assert f.main([str(p), "--json"]) == 0
    out = capsys.readouterr()
    assert out.err == ""
    assert f.LanternFeasibilityReportV1.model_validate_json(out.out) == expected


def test_cli_invalid_json_exit_code_and_error(tmp_path, capsys):
    p = tmp_path / "invalid.json"
    p.write_text('{"request_version":"v1","request_version":"v1"}')
    from examples.build_cases.companion import feasibility as f

    assert f.main([str(p)]) == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert "invalid request:" in out.err.lower()
    assert "duplicate" in out.err.lower()


def test_r5_01_conflicting_complete_measurements_not_suppressed_by_unknown():
    cand = b_candidate(revision="R2")
    touch_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    rev = [
        rev_evidence_record(
            evidence_id="rev-b",
            part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
            revision="R2",
            applies_to_unit_id="unit-b-r2",
        )
    ]

    def mk(display_evs):
        return evaluate_feasibility(
            base_request(
                routes=[
                    route(
                        route_id="touch",
                        candidate=cand,
                        control="touch",
                        declaration=touch_decl,
                        display_ev="ev-d1",
                        control_ev="ev-t",
                        rev_ev="rev-b",
                    ),
                    route(
                        route_id="boot",
                        candidate=cand,
                        control="boot_button",
                        declaration=boot_decl,
                        display_ev="ev-d2",
                        control_ev="ev-b",
                        rev_ev="rev-b",
                    ),
                ],
                evidence=display_evs
                + [
                    clearance(
                        evidence_id="ev-t",
                        subject="touch_access",
                        measured=True,
                        actual_mm=12.0,
                        applies_to_unit_id="unit-b-r2",
                    ),
                    clearance(
                        evidence_id="ev-b",
                        subject="boot_button_access",
                        measured=True,
                        actual_mm=8.0,
                        required_min_mm=6.0,
                        applies_to_unit_id="unit-b-r2",
                    ),
                ],
                revision_evidence=rev,
            )
        )

    complete_12_20 = [
        clearance(
            evidence_id="ev-d1",
            subject="display_opening",
            measured=True,
            actual_mm=12.0,
            applies_to_unit_id="unit-b-r2",
        ),
        clearance(
            evidence_id="ev-d2",
            subject="display_opening",
            measured=True,
            actual_mm=20.0,
            applies_to_unit_id="unit-b-r2",
        ),
    ]
    unknown = ClearanceEvidenceV1(
        evidence_id="ev-d3",
        subject="display_opening",
        board_configuration="cfg-synth",
        applies_to_unit_id="unit-b-r2",
        reference="synth",
        unit="mm",
        required_min_mm=10.0,
        actual_mm=None,
        measured=False,
        comparison_rule="actual_mm >= required_min_mm and internal_interference is false",
        internal_interference=None,
    )

    # Complete observations 12mm and 20mm (both adequate, but conflicting measurements) => CONTRADICTED
    r = mk(complete_12_20)
    assert r.overall_verdict == "CONTRADICTED"
    assert any("conflicting" in reason.lower() for reason in r.overall_reasons)

    # Same complete observations plus unknown => established contradiction retained
    r2 = mk(complete_12_20 + [unknown])
    assert r2.overall_verdict == "CONTRADICTED"
    assert any("conflicting" in reason.lower() for reason in r2.overall_reasons)

    # Order independence
    r3 = mk(list(reversed(complete_12_20)) + [unknown])
    assert r3.overall_verdict == "CONTRADICTED"

    # PASS + UNKNOWN: no invented contradiction
    r4 = mk(
        [
            clearance(
                evidence_id="ev-d1",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-d2",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            unknown,
        ]
    )
    assert r4.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"

    # PASS + FAIL + UNKNOWN: established contradiction retained
    r5 = mk(
        [
            clearance(
                evidence_id="ev-d1",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-d2",
                subject="display_opening",
                measured=True,
                actual_mm=5.0,
                applies_to_unit_id="unit-b-r2",
            ),
            unknown,
        ]
    )
    assert r5.overall_verdict == "CONTRADICTED"

    # Equivalent complete measurements + UNKNOWN: no invented contradiction
    r6 = mk(
        [
            clearance(
                evidence_id="ev-d1",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            clearance(
                evidence_id="ev-d2",
                subject="display_opening",
                measured=True,
                actual_mm=12.0,
                applies_to_unit_id="unit-b-r2",
            ),
            unknown,
        ]
    )
    assert r6.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
