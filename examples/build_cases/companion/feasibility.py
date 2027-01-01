"""Offline feasibility check for one declared LAN Lantern display/control case.

This example-local evaluator composes the existing companion preflight and the
deterministic inventory allocator. It does not create a Circuit-CI state schema,
perform live procurement, energize hardware, or establish physical acceptance.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Literal

if __package__ in {None, ""}:
    _repo = Path(__file__).resolve().parents[3]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))


from pydantic import Field, ValidationInfo, field_validator, model_validator

from circuit_ci.core.schemas import NonblankText, StrictStateModel
from circuit_ci.core.sourcing import (
    ExactIdentifier,
    InventoryRequirementV1,
    InventoryUnitV1,
    PartKeyV1,
)
from circuit_ci.providers.digikey.inventory import (
    DigikeyInventorySourcingRequestV1,
    resolve_inventory_gaps,
)

try:
    from .preflight import Declaration, PreflightReport, evaluate
except ImportError:  # pragma: no cover - script invocation
    from examples.build_cases.companion.preflight import Declaration, PreflightReport, evaluate


ControlPolicy = Literal["EITHER_CONTROL", "TOUCH_MANDATORY"]
RouteControl = Literal["touch", "boot_button"]
RouteVerdict = Literal["SUPPORTED_FOR_DECLARED_SCOPE", "CONTRADICTED", "MISSING_EVIDENCE"]
OverallVerdict = Literal["SUPPORTED_FOR_DECLARED_SCOPE", "CONTRADICTED", "MISSING_EVIDENCE"]


_COMPARISON_RULE = "actual_mm >= required_min_mm and internal_interference is false"

# Example-local manufacturer board reference: maker + part key -> board model -> touch variant.
# FNK0104A is the non-touch model; FNK0104B is the capacitive-touch model.
MANUFACTURER_BOARD_REFERENCE: dict[tuple[str, str], tuple[str, Literal["capacitive", "none"]]] = {
    ("Freenove", "FNK0104A"): ("FNK0104A", "none"),
    ("Freenove", "FNK0104B"): ("FNK0104B", "capacitive"),
}


class RevisionEvidenceV1(StrictStateModel):
    """Typed revision evidence bound to a part, revision, unit and configuration."""

    evidence_id: ExactIdentifier
    part: PartKeyV1
    revision: ExactIdentifier
    applies_to_unit_id: ExactIdentifier
    board_configuration: ExactIdentifier
    source: NonblankText


class ClearanceEvidenceV1(StrictStateModel):
    evidence_id: ExactIdentifier
    subject: Literal["display_opening", "boot_button_access", "touch_access"]
    board_configuration: ExactIdentifier
    applies_to_unit_id: ExactIdentifier
    reference: NonblankText
    unit: Literal["mm"]
    required_min_mm: float = Field(gt=0)
    actual_mm: float | None = Field(default=None, gt=0)
    measured: bool
    comparison_rule: Literal["actual_mm >= required_min_mm and internal_interference is false"]
    internal_interference: bool | None = None
    notes: NonblankText | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "ClearanceEvidenceV1":
        if self.measured and self.actual_mm is None:
            raise ValueError("measured clearance requires actual_mm")
        if not self.measured and self.actual_mm is not None:
            raise ValueError("unmeasured clearance cannot assert actual_mm")
        return self


class CandidateBoardV1(StrictStateModel):
    candidate_id: ExactIdentifier
    maker: NonblankText
    model: NonblankText
    part: PartKeyV1
    board_model: Literal["FNK0104A", "FNK0104B"] | None = None
    touch_variant: Literal["capacitive", "none", "unknown"]
    revision_token: ExactIdentifier | None = None

    @model_validator(mode="after")
    def _coherent_identity(self) -> "CandidateBoardV1":
        # Maker must match the part manufacturer.
        if self.maker != self.part.manufacturer:
            raise ValueError(
                f"candidate maker {self.maker!r} does not match part manufacturer "
                f"{self.part.manufacturer!r}"
            )
        # Manufacturer reference binds part key to board model and touch variant.
        reference = MANUFACTURER_BOARD_REFERENCE.get((self.maker, self.part.mpn))
        if reference is None:
            # Unmapped identity: fail closed. Cannot establish board/capability from reference.
            if self.board_model is not None or self.touch_variant in ("capacitive", "none"):
                raise ValueError(
                    f"part {self.maker}/{self.part.mpn} is not in the manufacturer reference; "
                    "cannot establish declared board model/capability"
                )
        else:
            expected_model, expected_touch = reference
            if self.board_model is not None and self.board_model != expected_model:
                raise ValueError(
                    f"candidate board model {self.board_model!r} conflicts with the manufacturer "
                    f"reference for {self.part.mpn} ({expected_model!r})"
                )
            if self.touch_variant != expected_touch:
                raise ValueError(
                    f"candidate touch variant {self.touch_variant!r} conflicts with the manufacturer "
                    f"reference for {self.part.mpn} ({expected_touch!r})"
                )
        return self


class RouteSpecV1(StrictStateModel):
    route_id: ExactIdentifier
    candidate_id: ExactIdentifier
    control: RouteControl
    revision_token: ExactIdentifier | None = None
    revision_evidence_id: ExactIdentifier
    board_configuration: ExactIdentifier
    declaration: Declaration
    display_access_evidence_id: ExactIdentifier
    control_access_evidence_id: ExactIdentifier

    @model_validator(mode="after")
    def _validate_route(self) -> "RouteSpecV1":
        # Revalidate nested declaration (catches mutated/unchecked instances).
        validated = Declaration.model_validate(self.declaration.model_dump(mode="python"))
        object.__setattr__(self, "declaration", validated)
        controls = self.declaration.capabilities.page_controls
        if controls != [self.control]:
            raise ValueError("route declaration page_controls must contain only the route control")
        pcb = self.declaration.board.pcb_revision
        if self.revision_token is not None:
            if not isinstance(pcb, str) or not pcb.strip():
                raise ValueError(
                    "route declaration pcb_revision must be present when revision_token is bound"
                )
            if pcb.strip() != self.revision_token:
                raise ValueError("route declaration pcb_revision must match revision_token exactly")
        return self


class DisplayRequirementV1(StrictStateModel):
    requirement_id: ExactIdentifier
    part: PartKeyV1
    required_revision: ExactIdentifier | None
    required_qty: Literal[1]
    spare_qty: Literal[0]
    control_policy: ControlPolicy

    @field_validator("required_qty", "spare_qty", mode="before")
    @classmethod
    def _require_exact_integer(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"{info.field_name} must be an exact integer, not {type(value).__name__}"
            )
        return value


class LanternFeasibilityRequestV1(StrictStateModel):
    request_version: Literal["v1"]
    requirement: DisplayRequirementV1
    candidates: list[CandidateBoardV1]
    inventory_units: list[InventoryUnitV1]
    routes: list[RouteSpecV1]
    clearance_evidence: list[ClearanceEvidenceV1]
    # Typed revision evidence records; route revision_evidence_id must resolve to one.
    revision_evidence: list[RevisionEvidenceV1] = Field(default_factory=list)
    # Optional extra demands in the same inventory batch (e.g. two-demand control).
    extra_inventory_requirements: list[InventoryRequirementV1] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_refs(self) -> "LanternFeasibilityRequestV1":
        cand_ids = [c.candidate_id for c in self.candidates]
        if len(set(cand_ids)) != len(cand_ids):
            raise ValueError("duplicate candidate_id")
        cand_map = {c.candidate_id: c for c in self.candidates}
        route_ids = [r.route_id for r in self.routes]
        if len(set(route_ids)) != len(route_ids):
            raise ValueError("duplicate route_id")
        ev_ids = [e.evidence_id for e in self.clearance_evidence]
        if len(set(ev_ids)) != len(ev_ids):
            raise ValueError("duplicate clearance evidence_id")
        rev_ids = [e.evidence_id for e in self.revision_evidence]
        if len(set(rev_ids)) != len(rev_ids):
            raise ValueError("duplicate revision evidence_id")
        req_ids = {self.requirement.requirement_id} | {
            r.requirement_id for r in self.extra_inventory_requirements
        }
        if len(req_ids) != 1 + len(self.extra_inventory_requirements):
            raise ValueError("duplicate inventory requirement_id")
        if self.requirement.requirement_id in {
            r.requirement_id for r in self.extra_inventory_requirements
        }:
            raise ValueError("extra inventory requirement duplicates display requirement_id")
        for route in self.routes:
            if route.candidate_id not in cand_map:
                raise ValueError(f"dangling candidate_id: {route.candidate_id}")
            cand = cand_map[route.candidate_id]
            if route.revision_token != cand.revision_token:
                raise ValueError("route revision_token must match candidate revision_token")
            if route.display_access_evidence_id not in {
                e.evidence_id for e in self.clearance_evidence
            }:
                raise ValueError(
                    f"dangling display_access_evidence_id: {route.display_access_evidence_id}"
                )
            if route.control_access_evidence_id not in {
                e.evidence_id for e in self.clearance_evidence
            }:
                raise ValueError(
                    f"dangling control_access_evidence_id: {route.control_access_evidence_id}"
                )
            if route.revision_evidence_id not in {e.evidence_id for e in self.revision_evidence}:
                raise ValueError(f"dangling revision_evidence_id: {route.revision_evidence_id}")
            display_ev = next(
                e
                for e in self.clearance_evidence
                if e.evidence_id == route.display_access_evidence_id
            )
            control_ev = next(
                e
                for e in self.clearance_evidence
                if e.evidence_id == route.control_access_evidence_id
            )
            if display_ev.subject != "display_opening":
                raise ValueError(
                    "display_access_evidence_id must reference display_opening evidence"
                )
            expected_control_subject = (
                "boot_button_access" if route.control == "boot_button" else "touch_access"
            )
            if control_ev.subject != expected_control_subject:
                raise ValueError(
                    "control_access_evidence_id must reference matching control subject evidence"
                )
            if display_ev.board_configuration != route.board_configuration:
                raise ValueError("display access evidence board_configuration must match route")
            if control_ev.board_configuration != route.board_configuration:
                raise ValueError("control access evidence board_configuration must match route")
            # The route's declaration must name the same board/touch as the candidate when known.
            board = route.declaration.board
            if cand.board_model is not None and board.board_model != cand.board_model:
                raise ValueError("route declaration board_model must match candidate")
            if board.touch_variant != cand.touch_variant:
                raise ValueError("route declaration touch_variant must match candidate")
        return self


class AccessCheckV1(StrictStateModel):
    evidence_id: ExactIdentifier
    subject: Literal["display_opening", "boot_button_access", "touch_access"]
    status: Literal["PASS", "FAIL", "UNKNOWN"]
    reason: NonblankText
    next_step: NonblankText | None = None


class RouteResultV1(StrictStateModel):
    route_id: ExactIdentifier
    control: RouteControl
    candidate_id: ExactIdentifier
    maker: NonblankText
    model: NonblankText
    part: PartKeyV1
    board_model: str | None
    revision_token: ExactIdentifier | None
    revision_evidence_id: ExactIdentifier
    allocated_unit_ids: list[ExactIdentifier]
    inventory_disposition: NonblankText
    role_suitable_for_route: bool | None
    role_reason: NonblankText
    sourcing_disposition: NonblankText
    preflight_verdict: str
    preflight_software_qualification: str
    preflight_finding_codes: list[str]
    access_checks: list[AccessCheckV1]
    software_evidence: NonblankText
    remaining_physical_verification: list[str]
    physical_fit: Literal["UNVERIFIED"] = "UNVERIFIED"
    route_verdict: RouteVerdict
    reasons: list[NonblankText]
    next_steps: list[str]


class InventoryBatchLineV1(StrictStateModel):
    requirement_id: ExactIdentifier
    allocated_unit_ids: list[ExactIdentifier]
    uncovered_qty: int
    not_attempted_reason: str | None


class LanternFeasibilityReportV1(StrictStateModel):
    report_version: Literal["v1"] = "v1"
    request_version: Literal["v1"]
    requirement_id: ExactIdentifier
    control_policy: ControlPolicy
    inventory_batch: list[InventoryBatchLineV1]
    routes: list[RouteResultV1]
    overall_verdict: OverallVerdict
    overall_reasons: list[NonblankText]
    next_steps: list[str]
    physical_acceptance: Literal["NOT_ESTABLISHED"] = "NOT_ESTABLISHED"
    live_procurement_qualified: Literal[False] = False


OUTSTANDING_FIT = [
    "USB connector clearance (unexamined)",
    "Cable restraint (unexamined)",
    "Service access (unexamined)",
    "Thermal behavior in enclosure (unexamined)",
    "Other enclosure fit obligations not modeled by this check",
]


def _inventory_req(r: DisplayRequirementV1) -> InventoryRequirementV1:
    return InventoryRequirementV1(
        requirement_id=r.requirement_id,
        part=r.part,
        required_revision=r.required_revision,
        required_qty=r.required_qty,
        spare_qty=r.spare_qty,
    )


def _unit_by_id(units: list[InventoryUnitV1]) -> dict[str, InventoryUnitV1]:
    return {u.unit_id: u for u in units}


def _candidate_by_id(candidates: list[CandidateBoardV1]) -> dict[str, CandidateBoardV1]:
    return {c.candidate_id: c for c in candidates}


def _clearance_by_id(evidence: list[ClearanceEvidenceV1]) -> dict[str, ClearanceEvidenceV1]:
    return {e.evidence_id: e for e in evidence}


def _revision_evidence_by_id(
    evidence: list[RevisionEvidenceV1],
) -> dict[str, RevisionEvidenceV1]:
    return {e.evidence_id: e for e in evidence}


def _set_access_failure(
    access: list[AccessCheckV1],
    subject: Literal["display_opening", "boot_button_access", "touch_access"],
    evidence_id: ExactIdentifier,
    reason: NonblankText,
    next_step: NonblankText,
) -> None:
    """Record one unambiguous disposition per subject: a binding failure overrides any PASS."""
    for check in access:
        if check.subject == subject:
            check.status = "FAIL"
            check.reason = reason
            check.next_step = next_step
            return
    access.append(
        AccessCheckV1(
            evidence_id=evidence_id,
            subject=subject,
            status="FAIL",
            reason=reason,
            next_step=next_step,
        )
    )


def _access_check(
    ev: ClearanceEvidenceV1,
    subject: Literal["display_opening", "boot_button_access", "touch_access"],
) -> AccessCheckV1:
    # Established interference is a failure even when measurement is missing.
    if ev.internal_interference is True:
        actual = (
            f"actual {ev.actual_mm}{ev.unit}, required >= {ev.required_min_mm}{ev.unit}"
            if ev.measured and ev.actual_mm is not None
            else f"measurement missing (required >= {ev.required_min_mm}{ev.unit})"
        )
        return AccessCheckV1(
            evidence_id=ev.evidence_id,
            subject=subject,
            status="FAIL",
            reason=(
                f"{subject} fails: internal interference present ({actual}; "
                f"ref {ev.reference}; rule: {_COMPARISON_RULE})."
            ),
            next_step=f"Remove internal interference or reroute/control path for {subject}; remeasure.",
        )
    if not ev.measured or ev.actual_mm is None:
        return AccessCheckV1(
            evidence_id=ev.evidence_id,
            subject=subject,
            status="UNKNOWN",
            reason=(
                f"No measured {subject} clearance ({ev.reference}, {ev.unit}); "
                "outside envelope or drawing alone does not establish access."
            ),
            next_step=(
                f"Measure {subject} actual clearance in {ev.unit} against reference "
                f"'{ev.reference}' using rule: {_COMPARISON_RULE}."
            ),
        )
    meets = ev.actual_mm >= ev.required_min_mm
    # A measured shortfall is a failure regardless of unknown interference.
    if not meets:
        return AccessCheckV1(
            evidence_id=ev.evidence_id,
            subject=subject,
            status="FAIL",
            reason=(
                f"{subject} fails: actual {ev.actual_mm}{ev.unit} < required "
                f"{ev.required_min_mm}{ev.unit} ({ev.reference}; rule: {_COMPARISON_RULE})."
            ),
            next_step=f"Provide >= {ev.required_min_mm}{ev.unit} {subject} clearance or change control/enclosure.",
        )
    # Adequate dimensions with unknown interference cannot confirm access.
    if ev.internal_interference is None:
        return AccessCheckV1(
            evidence_id=ev.evidence_id,
            subject=subject,
            status="UNKNOWN",
            reason=(
                f"{subject} dimensions measured ({ev.actual_mm}{ev.unit} vs required "
                f"{ev.required_min_mm}{ev.unit}, ref {ev.reference}) but internal interference "
                "is unknown; complete modeled access check is unproven."
            ),
            next_step=(
                f"Record internal interference (true/false) for {subject} at reference "
                f"'{ev.reference}' using rule: {_COMPARISON_RULE}."
            ),
        )
    return AccessCheckV1(
        evidence_id=ev.evidence_id,
        subject=subject,
        status="PASS",
        reason=(
            f"{subject} passes modeled check: actual {ev.actual_mm}{ev.unit} >= required "
            f"{ev.required_min_mm}{ev.unit} ({ev.reference}; rule: {_COMPARISON_RULE}); "
            "internal interference is false."
        ),
        next_step=None,
    )


def _role_suitability(
    route: RouteSpecV1,
    candidate: CandidateBoardV1,
    allocated: list[InventoryUnitV1],
    requirement: DisplayRequirementV1,
    revision_evidence: list[RevisionEvidenceV1],
) -> tuple[bool | None, str]:
    # Check allocated units are the actual requested part and revision.
    if candidate.revision_token is None or route.revision_token is None:
        return (
            None,
            "Revision token missing; cannot bind candidate/route to an exact unit revision.",
        )
    reference = MANUFACTURER_BOARD_REFERENCE.get((candidate.maker, candidate.part.mpn))
    if reference is None:
        return (
            None,
            f"Manufacturer reference does not map {candidate.maker}/{candidate.part.mpn}; "
            "cannot establish exact board identity or capability (fail closed).",
        )
    expected_model, expected_touch = reference
    if candidate.board_model is None:
        return None, "Board identity missing; cannot confirm role suitability."
    if candidate.board_model != expected_model or candidate.touch_variant != expected_touch:
        return (
            False,
            f"Candidate identity ({candidate.board_model}/{candidate.touch_variant}) conflicts with manufacturer reference for {candidate.part.mpn} ({expected_model}/{expected_touch}).",
        )
    if not allocated:
        return None, "No eligible allocated unit; role suitability cannot be confirmed."
    problems: list[str] = []
    for unit in allocated:
        if (unit.part.manufacturer, unit.part.mpn) != (
            candidate.part.manufacturer,
            candidate.part.mpn,
        ):
            problems.append(f"allocated unit {unit.unit_id} part does not match candidate part")
        if unit.revision != candidate.revision_token:
            problems.append(
                f"allocated unit {unit.unit_id} revision {unit.revision!r} does not match candidate revision token {candidate.revision_token!r}"
            )
        if (
            requirement.required_revision is not None
            and unit.revision != requirement.required_revision
        ):
            problems.append(f"allocated unit {unit.unit_id} does not match requirement revision")
        if unit.revision != route.revision_token:
            problems.append(f"allocated unit {unit.unit_id} does not match route revision token")
    # Revision evidence must resolve to an applicable typed record bound to the part,
    # revision, allocated unit and configuration. An arbitrary identifier is not provenance.
    rev_by_id = _revision_evidence_by_id(revision_evidence)
    rev = rev_by_id.get(route.revision_evidence_id)
    if rev is None:
        problems.append(
            f"revision evidence {route.revision_evidence_id!r} does not resolve to a typed record"
        )
    else:
        if rev.part != candidate.part:
            problems.append(
                f"revision evidence part {rev.part.manufacturer} {rev.part.mpn} does not match candidate part"
            )
        if rev.revision != route.revision_token:
            problems.append(
                f"revision evidence revision {rev.revision!r} does not match route revision token {route.revision_token!r}"
            )
        if rev.board_configuration != route.board_configuration:
            problems.append(
                f"revision evidence configuration {rev.board_configuration!r} does not match route configuration {route.board_configuration!r}"
            )
        if rev.applies_to_unit_id not in [u.unit_id for u in allocated]:
            problems.append(
                f"revision evidence unit {rev.applies_to_unit_id!r} is not an allocated unit"
            )
    if problems:
        return False, "Role/identity binding failed: " + "; ".join(problems)
    if route.control == "touch":
        if candidate.touch_variant == "none":
            return False, "Candidate has no touch variant; touch route is technically unsuitable."
        # For mapped parts, touch_variant is "capacitive" here (reference enforces it).
        if candidate.board_model == "FNK0104A":
            return False, "FNK0104A is non-touch; touch route is technically unsuitable."
        return (
            True,
            "Candidate variant is touch-capable for touch route and bound to allocated unit.",
        )
    # boot button
    return True, "BOOT button route is variant-independent and bound to allocated unit."


def _route_verdict(
    preflight: PreflightReport,
    access: list[AccessCheckV1],
    role_ok: bool | None,
    inventory_covered: bool,
) -> tuple[RouteVerdict, list[str]]:
    reasons: list[str] = []
    preflight_missing = preflight.verdict == "MISSING_EVIDENCE" or any(
        f.kind == "missing_evidence" for f in preflight.findings
    )
    has_contradiction = (
        preflight.verdict == "CONTRADICTORY_CONFIGURATION"
        or any(c.status == "FAIL" for c in access)
        or role_ok is False
    )
    has_missing = (
        preflight_missing
        or any(c.status == "UNKNOWN" for c in access)
        or role_ok is None
        or not inventory_covered
    )
    # Blockers survive missing data.
    if preflight.verdict == "CONTRADICTORY_CONFIGURATION":
        reasons.append("preflight contradiction")
    for c in access:
        if c.status == "FAIL":
            reasons.append(f"access failed: {c.subject}")
    if role_ok is False:
        reasons.append("role/identity unsuitable or unbound")
    if has_contradiction:
        # still record missing
        if preflight_missing:
            reasons.append("preflight missing evidence (blocker also present)")
        for c in access:
            if c.status == "UNKNOWN":
                reasons.append(f"access unknown: {c.subject}")
        if not inventory_covered:
            reasons.append("inventory not covered")
        if role_ok is None and role_ok is not False:
            reasons.append("role suitability unknown")
        return "CONTRADICTED", reasons
    if has_missing:
        if preflight_missing:
            reasons.append("preflight missing evidence")
        for c in access:
            if c.status == "UNKNOWN":
                reasons.append(f"access unknown: {c.subject}")
        if role_ok is None:
            reasons.append("role suitability unknown")
        if not inventory_covered:
            reasons.append("inventory not covered")
        return "MISSING_EVIDENCE", reasons
    reasons.append("all declared-scope checks passed for this route")
    return "SUPPORTED_FOR_DECLARED_SCOPE", reasons


def _evidence_outcome(ev: ClearanceEvidenceV1) -> str:
    # Distinguish: established failure, affirmatively adequate, or unknown/incomplete.
    if ev.internal_interference is True:
        return "FAIL"
    if not ev.measured or ev.actual_mm is None:
        return "UNKNOWN"
    if ev.actual_mm < ev.required_min_mm:
        return "FAIL"
    if ev.internal_interference is None:
        return "UNKNOWN"
    return "PASS"


def _shared_observation_conflict(
    routes: list[RouteSpecV1],
    clearance_by_id: dict[str, ClearanceEvidenceV1],
    allocated_unit_ids: set[ExactIdentifier],
) -> str | None:
    # Reconcile applicable observations for the same (config, unit, subject, reference).
    # Unknown/absent is not contradictory by itself; affirmatively conflicting complete
    # observations are contradictory (R4-02/R4-03). Only observations bound to an
    # allocated unit are eligible for reconciliation.
    groups: dict[tuple[str, str, str, str], list[ClearanceEvidenceV1]] = {}
    seen_ids: set[ExactIdentifier] = set()
    for route in routes:
        for ev_id in (route.display_access_evidence_id, route.control_access_evidence_id):
            ev = clearance_by_id[ev_id]
            if ev.evidence_id in seen_ids:
                continue
            seen_ids.add(ev.evidence_id)
            if ev.applies_to_unit_id not in allocated_unit_ids:
                continue
            key = (ev.board_configuration, ev.applies_to_unit_id, ev.subject, ev.reference)
            groups.setdefault(key, []).append(ev)
    for (configuration, unit_id, subject, reference), evs in groups.items():
        outcomes = {_evidence_outcome(e) for e in evs}
        if "PASS" in outcomes and "FAIL" in outcomes:
            label = subject.replace("_", "-")
            return (
                f"conflicting applicable {subject} observations for configuration "
                f"{configuration}, unit {unit_id}, reference {reference} "
                f"(shared {label} evidence conflicts)"
            )
        # conflicting complete measurements (different measured values) with no unknowns
        measured_vals = {
            e.actual_mm
            for e in evs
            if e.measured and e.actual_mm is not None and e.internal_interference is False
        }
        if len(measured_vals) > 1 and "UNKNOWN" not in outcomes:
            # same reference but different adequate/actual values - treat as conflicting observation
            return (
                f"conflicting applicable {subject} observations for configuration "
                f"{configuration}, unit {unit_id}, reference {reference}"
            )
    return None


def _route_permitted(control_policy: ControlPolicy, route: RouteResultV1) -> bool:
    if control_policy == "TOUCH_MANDATORY":
        return route.control == "touch"
    return True  # EITHER_CONTROL permits touch or boot


def _overall(
    control_policy: ControlPolicy, routes: list[RouteResultV1]
) -> tuple[OverallVerdict, list[str]]:
    if not routes:
        return "MISSING_EVIDENCE", ["No routes evaluated."]
    permitted = [r for r in routes if _route_permitted(control_policy, r)]
    if not permitted:
        return "CONTRADICTED", ["No route is permitted by the control policy."]
    supported = [r for r in permitted if r.route_verdict == "SUPPORTED_FOR_DECLARED_SCOPE"]
    contradicted = [r for r in permitted if r.route_verdict == "CONTRADICTED"]
    unresolved = [r for r in permitted if r.route_verdict == "MISSING_EVIDENCE"]
    if supported:
        # narrow conditional result
        reasons = [
            f"Control policy {control_policy}: supported route(s) {[r.route_id for r in supported]} satisfy declared scope; "
            "result is narrow/conditional (physical_acceptance NOT_ESTABLISHED, live_procurement_qualified False)."
        ]
        if unresolved:
            reasons.append(
                f"Unresolved permitted route(s) remain: {[r.route_id for r in unresolved]}."
            )
        if contradicted:
            reasons.append(
                f"Contradicted permitted route(s): {[r.route_id for r in contradicted]}."
            )
        # also note non-permitted routes evaluated
        non_permitted = [r for r in routes if not _route_permitted(control_policy, r)]
        if non_permitted:
            reasons.append(
                f"Non-permitted route(s) (not satisfying policy) present: {[r.route_id for r in non_permitted]}."
            )
        return "SUPPORTED_FOR_DECLARED_SCOPE", reasons
    if contradicted and not unresolved:
        return "CONTRADICTED", [
            f"Control policy {control_policy}: every permitted route is contradicted: {[r.route_id for r in contradicted]}."
        ]
    # none supported and some unresolved
    reasons = [
        f"Control policy {control_policy}: no permitted route is supported for declared scope."
    ]
    if unresolved:
        reasons.append(
            f"Unresolved permitted route(s) withhold support: {[r.route_id for r in unresolved]}."
        )
    if contradicted:
        reasons.append(f"Contradicted permitted route(s): {[r.route_id for r in contradicted]}.")
    return "MISSING_EVIDENCE", reasons


def evaluate_feasibility(request: LanternFeasibilityRequestV1) -> LanternFeasibilityReportV1:
    req = LanternFeasibilityRequestV1.model_validate(request)
    cand_map = _candidate_by_id(req.candidates)
    clearance_by_id = _clearance_by_id(req.clearance_evidence)
    units_by_id = _unit_by_id(req.inventory_units)

    # One global allocation pass for the whole batch.
    batch_reqs = [_inventory_req(req.requirement)] + list(req.extra_inventory_requirements)
    batch = DigikeyInventorySourcingRequestV1.model_validate(
        {
            "request_version": "v1",
            "execution_mode": "OFFLINE",
            "requirements": [r.model_dump() for r in batch_reqs],
            "units": [u.model_dump() for u in req.inventory_units],
            "intents": [],
        }
    )
    inv_report = resolve_inventory_gaps(batch, None)
    batch_lines: list[InventoryBatchLineV1] = []
    alloc_by_req: dict[str, list[str]] = {}
    for line in inv_report.lines:
        batch_lines.append(
            InventoryBatchLineV1(
                requirement_id=line.gap.requirement.requirement_id,
                allocated_unit_ids=list(line.gap.allocated_unit_ids),
                uncovered_qty=line.gap.uncovered_qty,
                not_attempted_reason=line.not_attempted_reason,
            )
        )
        alloc_by_req[line.gap.requirement.requirement_id] = list(line.gap.allocated_unit_ids)

    display_alloc_ids = alloc_by_req.get(req.requirement.requirement_id, [])
    display_alloc_units = [units_by_id[u] for u in display_alloc_ids if u in units_by_id]
    inventory_covered = len(display_alloc_ids) == (
        req.requirement.required_qty + req.requirement.spare_qty
    ) and all(u in units_by_id for u in display_alloc_ids)
    display_line = next(
        (line for line in batch_lines if line.requirement_id == req.requirement.requirement_id),
        None,
    )
    sourcing_disposition = (
        f"not attempted ({display_line.not_attempted_reason}); live_procurement_qualified=False; "
        f"stock result describes requested part only ({req.requirement.part.manufacturer} {req.requirement.part.mpn})."
        if display_line
        else "unknown"
    )

    # Shared configuration coherence across alternative controls.
    shared_conflicts: list[str] = []
    if req.routes:
        first = req.routes[0].declaration
        for route in req.routes[1:]:
            d = route.declaration
            if d.edition != first.edition:
                shared_conflicts.append("edition differs across routes")
            if d.power.model_dump() != first.power.model_dump():
                shared_conflicts.append("power facts differ across routes")
            if d.u138.model_dump() != first.u138.model_dump():
                shared_conflicts.append("u138 power/UART facts differ across routes")
    # Shared/applicable observations must be evidence-consistent (R4-02/R4-03).
    observation_conflict = _shared_observation_conflict(
        req.routes, clearance_by_id, set(display_alloc_ids)
    )
    if observation_conflict is not None:
        shared_conflicts.append(observation_conflict)
    shared_conflicts = list(dict.fromkeys(shared_conflicts))

    route_results: list[RouteResultV1] = []
    for route in req.routes:
        candidate = cand_map[route.candidate_id]
        display_ev = clearance_by_id[route.display_access_evidence_id]
        control_ev = clearance_by_id[route.control_access_evidence_id]
        # Explicit clearances: display opening and selected control.
        control_subject: Literal["touch_access", "boot_button_access"] = (
            "boot_button_access" if route.control == "boot_button" else "touch_access"
        )
        # Applicability first: do not qualify geometry before subject/unit/config and allocation apply.
        access: list[AccessCheckV1] = []
        bindings: list[
            tuple[
                ClearanceEvidenceV1,
                Literal["display_opening", "boot_button_access", "touch_access"],
            ]
        ] = [
            (display_ev, "display_opening"),
            (control_ev, control_subject),
        ]
        for ev, subj in bindings:
            raw = (
                f"raw observation: measured={ev.measured}, actual_mm={ev.actual_mm}, "
                f"interference={ev.internal_interference}, ref={ev.reference}"
            )
            if ev.subject != subj or ev.board_configuration != route.board_configuration:
                access.append(
                    AccessCheckV1(
                        evidence_id=ev.evidence_id,
                        subject=subj,
                        status="UNKNOWN",
                        reason=(
                            f"{subj} evidence is inapplicable to the evaluated alternative "
                            f"(subject/config mismatch); {raw}."
                        ),
                        next_step="Provide evidence bound to the correct subject and board/enclosure configuration.",
                    )
                )
                continue
            if not inventory_covered:
                access.append(
                    AccessCheckV1(
                        evidence_id=ev.evidence_id,
                        subject=subj,
                        status="UNKNOWN",
                        reason=(
                            f"No allocated unit; {subj} measurement is not qualified for this route; {raw}."
                        ),
                        next_step="Allocate an eligible unit before qualifying access measurements.",
                    )
                )
                continue
            if ev.applies_to_unit_id not in display_alloc_ids:
                access.append(
                    AccessCheckV1(
                        evidence_id=ev.evidence_id,
                        subject=subj,
                        status="FAIL",
                        reason=(
                            f"{subj} evidence is bound to unit {ev.applies_to_unit_id}, not bound to allocated unit(s) "
                            f"{display_alloc_ids}; stale/wrong-unit measurement is not applicable; {raw}."
                        ),
                        next_step="Rebind evidence to the actual allocated physical unit or remeasure that unit.",
                    )
                )
                continue
            access.append(_access_check(ev, subj))
        preflight_report = evaluate(route.declaration)
        role_ok, role_reason = _role_suitability(
            route, candidate, display_alloc_units, req.requirement, req.revision_evidence
        )
        # inventory disposition (raw coverage preserved separately from route suitability/binding)
        if inventory_covered:
            if role_ok is True:
                inv_disp = f"Raw inventory: COVERED by allocated unit(s) {display_alloc_ids}. Route revision/identity binding verified for allocated unit(s)."
            else:
                inv_disp = f"Raw inventory: COVERED by allocated unit(s) {display_alloc_ids}; route suitability/binding is NOT verified (see role/access checks)."
        else:
            reasons_not = []
            # explain exclusions
            for u in req.inventory_units:
                if (u.part.manufacturer, u.part.mpn) != (
                    req.requirement.part.manufacturer,
                    req.requirement.part.mpn,
                ):
                    continue
                if not u.available:
                    reasons_not.append(f"{u.unit_id}: unavailable (known not available)")
                if u.ownership != "OWNED":
                    reasons_not.append(
                        f"{u.unit_id}: ownership {u.ownership} (not usable as owned stock)"
                    )
                if not u.condition_verified:
                    reasons_not.append(f"{u.unit_id}: condition unverified")
                if not u.revision_verified:
                    reasons_not.append(f"{u.unit_id}: revision unverified")
                if (
                    req.requirement.required_revision is not None
                    and u.revision != req.requirement.required_revision
                ):
                    reasons_not.append(f"{u.unit_id}: revision mismatch ({u.revision!r})")
            inv_disp = (
                f"NOT COVERED (uncovered_qty={display_line.uncovered_qty if display_line else 'unknown'}). "
                "Missing usable stock leaves reuse path unresolved, not technically impossible. "
                + (
                    "Exclusions: " + "; ".join(reasons_not)
                    if reasons_not
                    else "No eligible matching unit."
                )
            )
        verdict, reasons = _route_verdict(preflight_report, access, role_ok, inventory_covered)
        next_steps: list[str] = []
        for f in preflight_report.findings:
            if f.next_step and f.next_step not in next_steps:
                next_steps.append(f.next_step)
        for c in access:
            if c.next_step and c.next_step not in next_steps:
                next_steps.append(c.next_step)
        if not inventory_covered:
            next_steps.append(
                "Obtain/verify a usable unit with exact part and revision token before claiming reuse."
            )
        # remaining physical verification
        remaining = (
            list(route.declaration.physical.remaining or [])
            if route.declaration.physical.remaining is not None
            else ["physical commissioning not declared"]
        )
        for item in OUTSTANDING_FIT:
            if item not in remaining:
                remaining.append(item)
        route_results.append(
            RouteResultV1(
                route_id=route.route_id,
                control=route.control,
                candidate_id=candidate.candidate_id,
                maker=candidate.maker,
                model=candidate.model,
                part=candidate.part,
                board_model=candidate.board_model,
                revision_token=route.revision_token,
                revision_evidence_id=route.revision_evidence_id,
                allocated_unit_ids=display_alloc_ids,
                inventory_disposition=inv_disp,
                role_suitable_for_route=role_ok,
                role_reason=role_reason
                + " Preflight pcb_revision text is not a revision binding; exact token binding was checked.",
                sourcing_disposition=sourcing_disposition,
                preflight_verdict=preflight_report.verdict,
                preflight_software_qualification=preflight_report.software_qualification,
                preflight_finding_codes=[f.code for f in preflight_report.findings],
                access_checks=access,
                software_evidence=(
                    f"Declared software qualification: {preflight_report.software_qualification}. "
                    "Software checks do not establish physical acceptance."
                ),
                remaining_physical_verification=remaining,
                physical_fit="UNVERIFIED",
                route_verdict=verdict,
                reasons=reasons,
                next_steps=next_steps,
            )
        )

    # Overall
    overall_verdict, overall_reasons = _overall(req.requirement.control_policy, route_results)
    if shared_conflicts:
        # Shared electrical contradictions cannot be concealed by another control alternative;
        # verdict and reasons must remain mutually consistent (no support-satisfies reason).
        overall_verdict = "CONTRADICTED"
        overall_reasons = [
            "Shared standalone facts are not coherent across routes: " + "; ".join(shared_conflicts)
        ] + [
            r
            for r in overall_reasons
            if "satisfy declared scope" not in r and "supported route(s)" not in r
        ]
    overall_next = []
    for rr in route_results:
        for s in rr.next_steps:
            if s not in overall_next:
                overall_next.append(s)
    if shared_conflicts:
        overall_next.insert(
            0,
            "Resolve conflicting shared facts across alternative routes before comparing controls.",
        )
    # keep deterministic
    return LanternFeasibilityReportV1(
        request_version=req.request_version,
        requirement_id=req.requirement.requirement_id,
        control_policy=req.requirement.control_policy,
        inventory_batch=batch_lines,
        routes=route_results,
        overall_verdict=overall_verdict,
        overall_reasons=overall_reasons,
        next_steps=overall_next,
        physical_acceptance="NOT_ESTABLISHED",
        live_procurement_qualified=False,
    )


def _route_permitted_local(control_policy: ControlPolicy, route: RouteResultV1) -> bool:
    if control_policy == "TOUCH_MANDATORY":
        return route.control == "touch"
    return True


def load_request(path: Path) -> LanternFeasibilityRequestV1:
    return LanternFeasibilityRequestV1.model_validate_json(path.read_bytes())


def _safe_line(value: object) -> str:
    # Prevent report-statement injection in human-readable output.
    out: list[str] = []
    for char in str(value):
        code = ord(char)
        if char in {"\n", "\r", "\t"} or code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            out.append(" ")
        elif code in (0x2028, 0x2029):
            out.append(" ")
        elif char == "\x1b":
            out.append(" ")
        else:
            out.append(char)
    return " ".join("".join(out).split())


def render_text(report: LanternFeasibilityReportV1) -> str:
    lines = [
        "LAN Lantern feasibility (declared scope only)",
        f"requirement: {_safe_line(report.requirement_id)}",
        f"control policy: {_safe_line(report.control_policy)}",
        f"overall verdict: {_safe_line(report.overall_verdict)}",
        f"physical acceptance: {_safe_line(report.physical_acceptance)}",
        f"live procurement qualified: {report.live_procurement_qualified}",
        "",
        "Inventory batch (single allocator pass):",
    ]
    for line in report.inventory_batch:
        lines.append(
            f"- {_safe_line(line.requirement_id)}: allocated={line.allocated_unit_ids} "
            f"uncovered={line.uncovered_qty} not_attempted={_safe_line(str(line.not_attempted_reason))}"
        )
    for route in report.routes:
        lines.extend(
            [
                "",
                f"[ROUTE {_safe_line(route.route_id)}] control={_safe_line(route.control)} candidate={_safe_line(route.candidate_id)} verdict={_safe_line(route.route_verdict)}",
                f"  part: {_safe_line(route.part.manufacturer)} {_safe_line(route.part.mpn)} model={_safe_line(route.model)} maker={_safe_line(route.maker)}",
                f"  revision token: {_safe_line(str(route.revision_token))} (evidence {_safe_line(route.revision_evidence_id)})",
                f"  allocated units: {route.allocated_unit_ids}",
                f"  inventory: {_safe_line(route.inventory_disposition)}",
                f"  role suitable: {route.role_suitable_for_route} ({_safe_line(route.role_reason)})",
                f"  sourcing: {_safe_line(route.sourcing_disposition)}",
                f"  preflight: {_safe_line(route.preflight_verdict)} / software={_safe_line(route.preflight_software_qualification)}",
                f"  preflight codes: {', '.join(_safe_line(c) for c in route.preflight_finding_codes)}",
                f"  software evidence: {_safe_line(route.software_evidence)}",
            ]
        )
        for check in route.access_checks:
            lines.append(
                f"  access[{_safe_line(check.subject)}] {_safe_line(check.status)}: {_safe_line(check.reason)}"
            )
        lines.append("  remaining physical verification:")
        for item in route.remaining_physical_verification:
            lines.append(f"    - {_safe_line(item)}")
        lines.append("  reasons:")
        for reason in route.reasons:
            lines.append(f"    - {_safe_line(reason)}")
    if report.overall_reasons:
        lines.extend(["", "Overall reasons:"])
        for reason in report.overall_reasons:
            lines.append(f"- {_safe_line(reason)}")
    if report.next_steps:
        lines.extend(["", "Next steps:"])
        for step in report.next_steps:
            lines.append(f"- {_safe_line(step)}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="sanitized feasibility request JSON")
    parser.add_argument("--json", action="store_true", dest="as_json", help="emit JSON report")
    args = parser.parse_args(argv)
    try:
        request = load_request(args.request)
    except Exception as error:  # noqa: BLE001 - CLI boundary
        print(f"invalid request: {error}", file=sys.stderr)
        return 2
    report = evaluate_feasibility(request)
    out = report.model_dump_json(indent=2) + "\n" if args.as_json else render_text(report)
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
