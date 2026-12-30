"""Declared-scope controls for the LAN Lantern feasibility example.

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
    RouteSpecV1,
    evaluate_feasibility,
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


def decl(path: Path) -> preflight.Declaration:
    return preflight.load_declaration(path)


def decl_with(path: Path, **updates):
    return decl(path).model_copy(update=updates)


def b_candidate(*, revision="R2", candidate_id="cand-b"):
    return CandidateBoardV1(
        candidate_id=candidate_id,
        maker="Freenove",
        model="FNK0104B-display",
        part={"manufacturer": "Freenove", "mpn": "FNK0104B"},
        board_model="FNK0104B",
        touch_variant="capacitive",
        revision_token=revision,
    )


def a_candidate(*, revision="R1", candidate_id="cand-a"):
    return CandidateBoardV1(
        candidate_id=candidate_id,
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
    evidence_id,
    *,
    measured,
    actual_mm=None,
    required_min_mm=10.0,
    internal_interference=None,
    reference="synthetic-enclosure-ref",
):
    return ClearanceEvidenceV1(
        evidence_id=evidence_id,
        reference=reference,
        unit="mm",
        required_min_mm=required_min_mm,
        actual_mm=actual_mm,
        measured=measured,
        comparison_rule="actual_mm >= required_min_mm and no internal interference",
        internal_interference=internal_interference,
    )


def route(
    *,
    route_id,
    candidate,
    control,
    declaration,
    revision_token="__USE_CANDIDATE__",
    display_ev="ev-display-ok",
    control_ev=None,
):
    tok = candidate.revision_token if revision_token == "__USE_CANDIDATE__" else revision_token
    return RouteSpecV1(
        route_id=route_id,
        candidate_id=candidate.candidate_id,
        control=control,
        revision_token=tok,
        revision_evidence_id=f"rev-evidence-{candidate.candidate_id}",
        declaration=declaration,
        display_access_evidence_id=display_ev,
        control_access_evidence_id=control_ev
        or ("ev-boot-ok" if control == "boot_button" else display_ev),
    )


def base_request(
    *, requirement=None, candidates=None, units=None, routes=None, evidence=None, extra=None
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
        candidates=candidates or [b_candidate()],
        inventory_units=units or [unit()],
        routes=routes or [],
        clearance_evidence=evidence
        or [
            clearance("ev-display-ok", measured=True, actual_mm=12.0),
            clearance("ev-boot-ok", measured=True, actual_mm=8.0, required_min_mm=6.0),
        ],
        extra_inventory_requirements=extra or [],
    )


def test_touch_route_supported_for_declared_scope_when_evidence_matches():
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
                control_ev="ev-display-ok",
            )
        ],
        evidence=[clearance("ev-display-ok", measured=True, actual_mm=12.0)],
    )
    report = evaluate_feasibility(req)
    assert report.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert report.physical_acceptance == "NOT_ESTABLISHED"
    assert report.live_procurement_qualified is False
    r = report.routes[0]
    assert r.route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert r.allocated_unit_ids == ["unit-b-r2"]
    assert "COVERED" in r.inventory_disposition
    assert "not attempted" in r.sourcing_disposition.lower()
    assert (
        "MISSING_INTENT" in str(report.inventory_batch[0].not_attempted_reason)
        or report.inventory_batch[0].not_attempted_reason == "COVERED"
    )
    # batch shows covered, no supplier attempt
    assert report.inventory_batch[0].not_attempted_reason == "COVERED"
    assert report.inventory_batch[0].uncovered_qty == 0
    assert any("USB connector clearance" in x for x in r.remaining_physical_verification)
    assert r.software_evidence.startswith("Declared software qualification: not_declared")


def test_software_states_reported_and_never_promote_physical_acceptance():
    cand = b_candidate(revision="R2")
    evidence = [clearance("ev-display-ok", measured=True, actual_mm=12.0)]
    # passed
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
                    control_ev="ev-display-ok",
                )
            ],
            evidence=evidence,
        )
    )
    assert rep.routes[0].preflight_software_qualification == "passed"
    assert rep.physical_acceptance == "NOT_ESTABLISHED"
    # failed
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
                    control_ev="ev-display-ok",
                )
            ],
            evidence=evidence,
        )
    )
    assert rep2.routes[0].preflight_software_qualification == "failed"
    # missing/none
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
                    control_ev="ev-display-ok",
                )
            ],
            evidence=evidence,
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
        clearance("ev-display-ok", measured=True, actual_mm=12.0),
        clearance("ev-boot-ok", measured=True, actual_mm=8.0, required_min_mm=6.0),
    ]
    req = DisplayRequirementV1(
        requirement_id="display-demand",
        part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
        required_revision="R1",
        required_qty=1,
        spare_qty=0,
        control_policy="EITHER_CONTROL",
    )
    request = base_request(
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
                control_ev="ev-display-ok",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
            ),
        ],
        evidence=evidence,
    )
    report = evaluate_feasibility(request)
    by_id = {r.route_id: r for r in report.routes}
    assert by_id["touch"].route_verdict == "CONTRADICTED"
    assert "capabilities.touch.unsupported" in by_id["touch"].preflight_finding_codes
    assert by_id["touch"].allocated_unit_ids == ["unit-a-r1"]  # covered part
    assert by_id["boot"].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert report.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"  # either-control

    # Switch to touch mandatory: fails despite coverage
    req2 = req.model_copy(update={"control_policy": "TOUCH_MANDATORY"})
    report2 = evaluate_feasibility(request.model_copy(update={"requirement": req2}))
    assert report2.overall_verdict == "CONTRADICTED"
    by_id2 = {r.route_id: r for r in report2.routes}
    assert (
        by_id2["boot"].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    )  # route itself still works
    assert (
        "not satisfying policy" in " ".join(report2.overall_reasons).lower()
        or "permitted" in " ".join(report2.overall_reasons).lower()
    )


def test_contradiction_and_missing_facts_retained_together_no_powered_shortcut():
    # A claims capacitive touch
    cand = CandidateBoardV1(
        candidate_id="cand-a-bad",
        maker="Freenove",
        model="FNK0104A-display",
        part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
        board_model="FNK0104A",
        touch_variant="capacitive",  # impossible for A
        revision_token="R1",
    )
    decl_a_touch = decl(
        Path(str(NON_TOUCH).replace("non_touch_touch_required.json", "board_variant_mismatch.json"))
    ).model_copy(
        update={
            "board": preflight.BoardDeclaration(
                board_model="FNK0104A", pcb_revision="R1", touch_variant="capacitive"
            ),
            "capabilities": preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
        }
    )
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
            units=[unit(unit_id="u1", maker="Freenove", mpn="FNK0104A", revision="R1")],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand,
                    control="touch",
                    declaration=decl_a_touch,
                    display_ev="ev-display-ok",
                    control_ev="ev-display-ok",
                )
            ],
            evidence=[clearance("ev-display-ok", measured=True, actual_mm=12.0)],
        )
    )
    r = report.routes[0]
    assert r.route_verdict == "CONTRADICTED"
    assert "board.variant.mismatch" in r.preflight_finding_codes
    # contradictory power plus missing revision (existing fixture) - retain both
    cand_b = b_candidate(revision="R2")
    # missing revision: candidate/route token unknown, declaration pcb_revision missing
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
                    declaration=decl_cm,
                    display_access_evidence_id="ev-display-ok",
                    control_access_evidence_id="ev-display-ok",
                )
            ],
            evidence=[clearance("ev-display-ok", measured=True, actual_mm=12.0)],
        )
    )
    r2 = report2.routes[0]
    assert r2.preflight_verdict == "CONTRADICTORY_CONFIGURATION"
    codes = set(r2.preflight_finding_codes)
    assert "power.observed.multiple" in codes
    assert "board.revision.missing" in codes
    # no powered shortcut - power prerequisite blocked
    assert "physical.power-prerequisite.blocked" in codes
    # blocker survives missing data
    assert r2.route_verdict == "CONTRADICTED"
    assert any("missing evidence" in reason.lower() for reason in r2.reasons)


def test_missing_identity_revision_or_access_evidence_is_explicit():
    cand = CandidateBoardV1(
        candidate_id="cand-unknown",
        maker="Freenove",
        model="unknown-board",
        part={"manufacturer": "Freenove", "mpn": "FNK0104?"},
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
        part={"manufacturer": "Freenove", "mpn": "FNK0104?"},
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
                unit(unit_id="u-unknown", mpn="FNK0104?", revision=None, revision_verified=False)
            ],
            routes=[
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=decl_u,
                    display_ev="ev-display-missing",
                    control_ev="ev-boot-missing",
                )
            ],
            evidence=[
                clearance("ev-display-missing", measured=False),
                clearance("ev-boot-missing", measured=False),
            ],
        )
    )
    r = report.routes[0]
    assert r.route_verdict == "MISSING_EVIDENCE"
    # missing facts identified
    joined = " ".join(r.reasons + [r.role_reason] + [c.reason for c in r.access_checks]).lower()
    assert "revision token missing" in joined or "revision" in joined
    assert "board identity missing" in joined or "board.model.missing" in r.preflight_finding_codes
    assert any(c.status == "UNKNOWN" for c in r.access_checks)
    assert any("measure" in (c.next_step or "").lower() for c in r.access_checks)
    # no inferred match or clearance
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
    evidence = [clearance("ev-display-ok", measured=True, actual_mm=12.0)]
    base = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-display-ok",
            )
        ],
        units=[unit(unit_id="unit-b-r2", revision="R2")],
        evidence=evidence,
    )
    positive = evaluate_feasibility(base)
    assert positive.routes[0].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert positive.routes[0].allocated_unit_ids == ["unit-b-r2"]

    # same-model, same-revision different-unit swap -> allocates different unit, no borrowed old unit id
    swapped_unit = base.model_copy(
        update={"inventory_units": [unit(unit_id="unit-b-r2-other", revision="R2")]}
    )
    rep = evaluate_feasibility(swapped_unit)
    assert rep.routes[0].allocated_unit_ids == ["unit-b-r2-other"]
    assert rep.routes[0].allocated_unit_ids != ["unit-b-r2"]
    assert rep.routes[0].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"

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
                control_ev="ev-display-ok",
            )
        ],
        evidence=evidence,
    )
    rep2 = evaluate_feasibility(bad)
    assert rep2.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    assert rep2.routes[0].allocated_unit_ids == []

    # maker/part mismatch in candidate vs inventory (well-formed but incompatible) -> no positive
    wrong_maker = b_candidate(revision="R2").model_copy(
        update={"part": {"manufacturer": "OtherCo", "mpn": "FNK0104B"}}
    )
    bad2 = base.model_copy(
        update={
            "candidates": [wrong_maker],
            "routes": [
                route(
                    route_id="touch",
                    candidate=wrong_maker,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-display-ok",
                )
            ],
        }
    )
    rep3 = evaluate_feasibility(bad2)
    assert rep3.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"

    # enclosure binding swap (dangling evidence id) -> reject
    bad_route = route(
        route_id="touch",
        candidate=cand,
        control="touch",
        declaration=touch_decl,
        display_ev="ev-missing",
        control_ev="ev-display-ok",
    )
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(
            base.model_copy(update={"routes": [bad_route]}).model_dump()
        )


def test_boot_internal_interference_fails_while_touch_remains_accessible():
    cand_b = b_candidate(revision="R2")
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
    evidence = [
        clearance("ev-display-ok", measured=True, actual_mm=12.0, required_min_mm=10.0),
        clearance(
            "ev-boot-blocked",
            measured=True,
            actual_mm=12.0,
            required_min_mm=6.0,
            internal_interference=True,
            reference="synthetic-boot-cutout",
        ),
    ]
    rep = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="touch",
                    candidate=cand_b,
                    control="touch",
                    declaration=touch_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-display-ok",
                ),
                route(
                    route_id="boot",
                    candidate=cand_b,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-blocked",
                ),
            ],
            evidence=evidence,
        )
    )
    by = {r.route_id: r for r in rep.routes}
    assert by["touch"].route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert by["boot"].route_verdict == "CONTRADICTED"
    boot_access = [c for c in by["boot"].access_checks if c.subject == "boot_button_access"][0]
    assert boot_access.status == "FAIL"
    assert "interference" in boot_access.reason.lower()
    assert rep.overall_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"  # either-control, touch works

    # same situation but only A/no-touch board => no viable route
    cand_a = a_candidate(revision="R1")
    boot_a = decl_with(
        NON_TOUCH,
        board=preflight.BoardDeclaration(
            board_model="FNK0104A", pcb_revision="R1", touch_variant="none"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    touch_a = decl_with(
        NON_TOUCH,
        board=preflight.BoardDeclaration(
            board_model="FNK0104A", pcb_revision="R1", touch_variant="none"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["touch"]),
    )
    rep2 = evaluate_feasibility(
        base_request(
            requirement=DisplayRequirementV1(
                requirement_id="display-demand",
                part={"manufacturer": "Freenove", "mpn": "FNK0104A"},
                required_revision="R1",
                required_qty=1,
                spare_qty=0,
                control_policy="EITHER_CONTROL",
            ),
            candidates=[cand_a],
            units=[unit(unit_id="u-a", maker="Freenove", mpn="FNK0104A", revision="R1")],
            routes=[
                route(
                    route_id="touch",
                    candidate=cand_a,
                    control="touch",
                    declaration=touch_a,
                    display_ev="ev-display-ok",
                    control_ev="ev-display-ok",
                ),
                route(
                    route_id="boot",
                    candidate=cand_a,
                    control="boot_button",
                    declaration=boot_a,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-blocked",
                ),
            ],
            evidence=evidence,
        )
    )
    assert rep2.overall_verdict == "CONTRADICTED"


def test_access_boundary_missing_and_below_threshold():
    cand = b_candidate(revision="R2")
    boot_decl = decl_with(
        SUPPORTED,
        board=preflight.BoardDeclaration(
            board_model="FNK0104B", pcb_revision="R2", touch_variant="capacitive"
        ),
        capabilities=preflight.CapabilityDeclaration(display=True, page_controls=["boot_button"]),
    )
    # missing geometry
    rep_missing = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-missing",
                )
            ],
            evidence=[
                clearance("ev-display-ok", measured=True, actual_mm=12.0),
                clearance("ev-boot-missing", measured=False, required_min_mm=6.0),
            ],
        )
    )
    c = [x for x in rep_missing.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c.status == "UNKNOWN"
    # exact boundary
    rep_exact = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-exact",
                )
            ],
            evidence=[
                clearance("ev-display-ok", measured=True, actual_mm=12.0),
                clearance("ev-boot-exact", measured=True, actual_mm=6.0, required_min_mm=6.0),
            ],
        )
    )
    c2 = [x for x in rep_exact.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c2.status == "PASS"
    # just below
    rep_below = evaluate_feasibility(
        base_request(
            routes=[
                route(
                    route_id="boot",
                    candidate=cand,
                    control="boot_button",
                    declaration=boot_decl,
                    display_ev="ev-display-ok",
                    control_ev="ev-boot-below",
                )
            ],
            evidence=[
                clearance("ev-display-ok", measured=True, actual_mm=12.0),
                clearance("ev-boot-below", measured=True, actual_mm=5.99, required_min_mm=6.0),
            ],
        )
    )
    c3 = [x for x in rep_below.routes[0].access_checks if x.subject == "boot_button_access"][0]
    assert c3.status == "FAIL"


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
        clearance("ev-display-ok", measured=True, actual_mm=12.0),
        clearance("ev-boot-ok", measured=True, actual_mm=8.0, required_min_mm=6.0),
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
            )
        ],
        evidence=evidence,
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
    assert (
        "ordered" in rep_ordered.routes[0].inventory_disposition.lower()
        or rep_ordered.routes[0].allocated_unit_ids == []
    )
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
        clearance("ev-display-ok", measured=True, actual_mm=12.0),
        clearance("ev-boot-ok", measured=True, actual_mm=8.0, required_min_mm=6.0),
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
                control_ev="ev-display-ok",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
            ),
        ],
        clearance_evidence=evidence,
        extra_inventory_requirements=[second],
    )
    rep = evaluate_feasibility(request)
    lines = {line.requirement_id: line for line in rep.inventory_batch}
    assert lines["display-demand"].allocated_unit_ids == ["only-one"]
    assert lines["display-demand-2"].allocated_unit_ids == []
    assert lines["display-demand-2"].uncovered_qty == 1
    # reverse input order (extra first in list? we can reverse by swapping which is extra) - same deterministic result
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
                control_ev="ev-display-ok",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
            ),
        ],
        clearance_evidence=evidence,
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
                control_ev="ev-display-ok",
            ),
            route(
                route_id="boot",
                candidate=cand,
                control="boot_button",
                declaration=boot_decl,
                display_ev="ev-display-ok",
                control_ev="ev-boot-ok",
            ),
        ],
        clearance_evidence=evidence,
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
    evidence = [clearance("ev-display-ok", measured=True, actual_mm=12.0)]
    good = base_request(
        routes=[
            route(
                route_id="touch",
                candidate=cand,
                control="touch",
                declaration=touch_decl,
                display_ev="ev-display-ok",
                control_ev="ev-display-ok",
            )
        ],
        evidence=evidence,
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

    # dangling evidence
    bad3 = good.model_dump()
    bad3["routes"][0]["display_access_evidence_id"] = "missing"
    with pytest.raises(Exception):
        LanternFeasibilityRequestV1.model_validate(bad3)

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
                    control_ev="ev-display-ok",
                )
            ],
            evidence=evidence,
        )


def test_revision_binding_prevents_r2_declaration_r1_inventory_pairing():
    # Inventory covers R1
    inv_r1 = [unit(unit_id="unit-b-r1", revision="R1")]
    # A declaration claiming R2 cannot be paired with R1 token to "borrow" inventory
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
            units=inv_r1,
            routes=[
                route(
                    route_id="touch",
                    candidate=cand_r1,
                    control="touch",
                    declaration=decl_r2,
                    display_ev="ev-display-ok",
                    control_ev="ev-display-ok",
                )
            ],
            evidence=[clearance("ev-display-ok", measured=True, actual_mm=12.0)],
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
            units=inv_r1,
            routes=[
                route(
                    route_id="touch",
                    candidate=cand_r2,
                    control="touch",
                    declaration=decl_r2,
                    display_ev="ev-display-ok",
                    control_ev="ev-display-ok",
                )
            ],
            evidence=[clearance("ev-display-ok", measured=True, actual_mm=12.0)],
        )
    )
    assert rep.routes[0].route_verdict != "SUPPORTED_FOR_DECLARED_SCOPE"
    assert rep.routes[0].allocated_unit_ids == []


def test_cli_json_and_text_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    cand = b_candidate(revision="R2")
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
                control_ev="ev-display-ok",
            )
        ],
        evidence=[clearance("ev-display-ok", measured=True, actual_mm=12.0)],
    )
    path = tmp_path / "req.json"
    path.write_text(request.model_dump_json(indent=2), encoding="utf-8")
    from examples.build_cases.companion import feasibility

    assert feasibility.main([str(path), "--json"]) == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["overall_verdict"] == "SUPPORTED_FOR_DECLARED_SCOPE"
    assert payload["physical_acceptance"] == "NOT_ESTABLISHED"
    assert payload["live_procurement_qualified"] is False

    assert feasibility.main([str(path)]) == 0
    text = capsys.readouterr().out
    assert "LAN Lantern feasibility" in text
    assert "SUPPORTED_FOR_DECLARED_SCOPE" in text

    # invalid request
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert feasibility.main([str(bad)]) == 2
    err = capsys.readouterr().err
    assert "invalid request" in err
