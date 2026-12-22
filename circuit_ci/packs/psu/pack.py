from __future__ import annotations

from decimal import MAX_EMAX, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction
from math import isfinite

from ...core.changes import apply_plan
from ...core.engine import PackMeta, RuleCheck, build_pack_result, missing
from ...core.schemas import (
    ChangePlanV1,
    ChangeReport,
    ChangeSnapshot,
    CircuitState,
    CircuitStateV2,
    Finding,
    LinterResult,
    ProposedChange,
    Severity,
    State,
    validate_state,
)

PACK = PackMeta(pack_id="electronics_psu", version="0.0.2")
PACK_V2 = PackMeta(pack_id="electronics_psu", version="0.0.3")


def _positive(value: float | str | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if isfinite(number) and number > 0 else None


def _nominal_text(value: float) -> str:
    """Keep every digit of the nominal decimal, omitting only a trailing .0."""
    return str(value).removesuffix(".0")


def _watts_text(power: Fraction, limit: Fraction) -> str:
    """Render an already established overload without hiding its direction."""
    # Use a private context for the single rounding step. Callers can set
    # traps, rounding and exponent limits even when precision is overridden.
    context = Context(
        prec=9, rounding=ROUND_HALF_EVEN, Emin=MIN_EMIN, Emax=MAX_EMAX, clamp=0, traps=[]
    )
    numerator, denominator = Decimal(power.numerator), Decimal(power.denominator)
    shown = context.divide(numerator, denominator)
    # If the display error could account for the entire excess, give the
    # exact ratio instead. Converting both sides to float can erase the gap.
    if abs(power - Fraction(shown)) >= power - limit:
        # Decimal's exact integer conversion and fixed-point formatting do
        # not depend on the caller's decimal context or int-to-string limit.
        text = format(numerator, "f")
        return text if power.denominator == 1 else f"{text}/{denominator:f}"
    return format(shown, "g")


def _part_nets(state: CircuitStateV2, part_id: str) -> set[str]:
    return {
        net
        for net, terminals in state.connectivity.nets.items()
        for terminal in terminals
        if terminal.part_id == part_id
    }


def divider_topology_supported(state: CircuitStateV2) -> bool:
    """R1 across supply/tap, R2 across tap/return, and no other tap terminal."""
    graph = state.connectivity
    first, second = _part_nets(state, "R1"), _part_nets(state, "R2")
    if len(first) != 2 or len(second) != 2:
        return False
    if graph.vin_net not in first or graph.return_net not in second:
        return False
    tap = first & second
    if len(tap) != 1 or tap & {graph.vin_net, graph.return_net}:
        return False
    terminals = graph.nets[next(iter(tap))]
    return len(terminals) == 2 and {terminal.part_id for terminal in terminals} == {"R1", "R2"}


def check_divider_resistor_dissipation(state: State) -> RuleCheck:
    """Compare nominal ideal-series DC power with supplied applicable ratings."""
    evidence = state.rule_evidence.divider
    topology_paths = (
        [
            "connectivity.nets",
            "connectivity.vin_net",
            "connectivity.return_net",
            "connectivity.source",
        ]
        if isinstance(state, CircuitStateV2)
        else []
    )
    if (
        evidence is None
        or (isinstance(state, CircuitState) and state.netlist_graph)
        or (isinstance(state, CircuitStateV2) and not divider_topology_supported(state))
    ):
        return missing(
            "PSU_DIVIDER_TOPOLOGY_UNKNOWN",
            "Require explicit ideal unloaded R1/R2 series topology across vin_v",
            "rule_evidence.divider",
            *topology_paths,
        )
    vin = _positive(state.constraints.vin_v)
    if vin is None:
        return missing("PSU_MISSING_VIN", "Require finite positive vin_v", "constraints.vin_v")

    r1, r2 = state.components.get("R1"), state.components.get("R2")
    if (
        r1 is None
        or r2 is None
        or r1.part_id != "R1"
        or r2.part_id != "R2"
        or r1.kind != "resistor"
        or r2.kind != "resistor"
    ):
        return missing(
            "PSU_DIVIDER_COMPONENTS_UNKNOWN",
            "Require matching R1 and R2 resistor facts",
            "components.R1",
            "components.R2",
        )
    r1_ohm, r2_ohm = _positive(r1.value), _positive(r2.value)
    if r1_ohm is None or r2_ohm is None:
        return missing(
            "PSU_DIVIDER_RESISTANCE_INVALID",
            "Require finite positive R1 and R2 resistance in ohms",
            "components.R1.value",
            "components.R2.value",
        )

    # Treat stored numeric values as nominal decimal inputs. Rational
    # arithmetic avoids intermediate floating-point overflow/underflow.
    first, second = Fraction(str(r1_ohm)), Fraction(str(r2_ohm))
    current = Fraction(str(vin)) / (first + second)
    findings: list[Finding] = []
    complete = True
    for part, resistance in ((r1, first), (r2, second)):
        power = current * current * resistance
        rating = _positive(part.max_power_watts)
        facts = [
            "rule_evidence.divider.topology",
            "rule_evidence.divider.source",
            "constraints.vin_v",
            "components.R1.value",
            "components.R2.value",
            f"components.{part.part_id}.max_power_watts",
            *topology_paths,
        ]
        if rating is None:
            complete = False
            findings.extend(
                missing(
                    "PSU_RESISTOR_WATTAGE_UNKNOWN",
                    f"{part.part_id}: require finite positive applicable power rating",
                    *facts,
                ).findings
            )
        elif power > (limit := Fraction(str(rating))):
            findings.append(
                Finding(
                    rule_id="PSU_RATING_RESISTOR_WATTAGE",
                    severity=Severity.HARD,
                    message=(
                        f"{part.part_id}: calculated nominal ideal DC power "
                        f"{_watts_text(power, limit)} W > supplied rating {_nominal_text(rating)} W"
                    ),
                    facts_used=facts,
                )
            )
    return RuleCheck(complete, tuple(findings))


def check_cap_voltage_rating(state: State) -> RuleCheck:
    evidence = state.rule_evidence.output_cap
    if evidence is None:
        return missing(
            "PSU_CAP_VOLTAGE_UNKNOWN",
            "Require sourced steady DC voltage across COUT terminals, not target_v_out",
            "rule_evidence.output_cap",
        )
    cap = state.components.get("COUT")
    if cap is None or cap.kind != "capacitor" or cap.part_id != "COUT":
        return missing(
            "PSU_CAP_COMPONENT_UNKNOWN",
            "Require a matching COUT capacitor fact",
            "components.COUT",
        )
    rating = _positive(cap.max_voltage)
    facts = [
        "rule_evidence.output_cap.dc_voltage_v",
        "rule_evidence.output_cap.source",
        "components.COUT.max_voltage",
    ]
    rail_check = RuleCheck(True)
    if isinstance(state, CircuitStateV2):
        graph = state.connectivity
        facts.extend(
            [
                "connectivity.nets",
                "connectivity.vin_net",
                "connectivity.return_net",
                "connectivity.source",
                "constraints.vin_v",
            ]
        )
        vin = _positive(state.constraints.vin_v)
        on_fixed_rails = _part_nets(state, "COUT") == {graph.vin_net, graph.return_net}
        if not on_fixed_rails or vin is None or evidence.dc_voltage_v != vin:
            rail_check = missing(
                "PSU_CAP_RAIL_EVIDENCE_UNKNOWN",
                "Require COUT on fixed supply/return with consistent sourced DC magnitude",
                *facts,
            )
            # A missing supply specification blocks approval but does not
            # contradict direct voltage evidence on confirmed fixed rails.
            # Explicitly inconsistent supply or uncertain wiring is different.
            if not on_fixed_rails or state.constraints.vin_v is not None or rating is None:
                return rail_check
    if rating is None:
        return missing(
            "PSU_CAP_VRATING_UNKNOWN",
            "Require finite positive applicable DC voltage rating",
            *facts,
        )
    if evidence.dc_voltage_v > rating:
        return RuleCheck(
            rail_check.complete,
            (
                *rail_check.findings,
                Finding(
                    rule_id="PSU_RATING_CAP_VOLTAGE",
                    severity=Severity.HARD,
                    message=(
                        f"COUT supplied steady DC voltage {_nominal_text(evidence.dc_voltage_v)} V "
                        f"> supplied rating {_nominal_text(rating)} V"
                    ),
                    facts_used=facts,
                ),
            ),
        )
    return rail_check


def lint(state: State, plan: ProposedChange | None = None) -> LinterResult:
    if plan is not None:
        raise NotImplementedError("ProposedChange application is not supported")
    state = validate_state(state)
    return build_pack_result(
        state,
        PACK_V2 if isinstance(state, CircuitStateV2) else PACK,
        (check_divider_resistor_dissipation(state), check_cap_voltage_rating(state)),
    )


def verify_change(state: CircuitStateV2, plan: ChangePlanV1) -> ChangeReport:
    """Apply a complete typed plan, then independently evaluate each snapshot."""
    before, after, request, edits = apply_plan(state, plan)
    return ChangeReport(
        request,
        edits,
        ChangeSnapshot(state=before, result=lint(before)),
        ChangeSnapshot(state=after, result=lint(after)),
    )
