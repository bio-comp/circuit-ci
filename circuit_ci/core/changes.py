"""Bounded, atomic edits of an isolated typed PSU state."""

from __future__ import annotations

from .identity import state_identity
from .schemas import (
    AppliedEdit,
    AppliedRewire,
    AppliedSetValue,
    ChangePlanV1,
    CircuitStateV2,
    RewireEdit,
    SetValueEdit,
    Terminal,
)


class ChangePlanError(ValueError):
    """A validated plan cannot be applied to its requested base."""


def _matches(terminal: Terminal, edit: RewireEdit) -> bool:
    return terminal.part_id == edit.target_part_id and terminal.pin == edit.pin


def _check_targets(base: CircuitStateV2, plan: ChangePlanV1) -> None:
    """Check every target against the same isolated base before applying any edit."""
    for edit in plan.edits:
        part = base.components.get(edit.target_part_id)
        if part is None or part.part_id != edit.target_part_id or part.kind != "resistor":
            raise ChangePlanError("edit target must be a matching R1 or R2 resistor")
        if isinstance(edit, RewireEdit):
            nets = base.connectivity.nets
            if edit.from_net not in nets or edit.to_net not in nets:
                raise ChangePlanError("rewire requires declared old and new nets")
            if not any(_matches(terminal, edit) for terminal in nets[edit.from_net]):
                raise ChangePlanError("rewire requires the terminal's actual assigned old net")


def apply_plan(
    state: CircuitStateV2,
    plan: ChangePlanV1,
) -> tuple[CircuitStateV2, CircuitStateV2, ChangePlanV1, list[AppliedEdit]]:
    """Return validated before/after snapshots and a normalized, ordered edit record."""
    base = CircuitStateV2.model_validate(state)
    request = ChangePlanV1.model_validate(plan)
    if state_identity(base) != request.base_state_version:
        raise ChangePlanError("change plan does not match the full base state identity")
    _check_targets(base, request)

    after = CircuitStateV2.model_validate(base)
    applied: list[AppliedEdit] = []
    rewired = False
    for edit in request.edits:
        if isinstance(edit, SetValueEdit):
            part = after.components[edit.target_part_id]
            old_value = part.value
            changed = old_value != edit.new_value
            if changed:
                part.value = edit.new_value
            applied.append(
                AppliedSetValue(
                    target_part_id=edit.target_part_id,
                    old_value=old_value,
                    new_value=edit.new_value,
                    outcome="CHANGED" if changed else "NO_OP",
                )
            )
        else:
            changed = edit.from_net != edit.to_net
            if changed:
                nets = after.connectivity.nets
                terminal = next(t for t in nets[edit.from_net] if _matches(t, edit))
                nets[edit.from_net].remove(terminal)
                nets[edit.to_net].append(terminal)
                rewired = True
            applied.append(
                AppliedRewire(
                    target_part_id=edit.target_part_id,
                    pin=edit.pin,
                    old_net=edit.from_net,
                    new_net=edit.to_net,
                    outcome="CHANGED" if changed else "NO_OP",
                )
            )
    if rewired:
        after.connectivity.source = request.source
        after.rule_evidence.divider = None
    return base, CircuitStateV2.model_validate(after), request, applied
