from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from math import isfinite
from typing import Annotated, Any, Dict, List, Literal, Optional, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    ValidationInfo,
    field_validator,
    model_validator,
)


class Severity(str, Enum):
    HARD = "HARD"
    SOFT = "SOFT"
    CONFLICT = "CONFLICT"
    MISSING_DATA = "MISSING_DATA"


class Status(str, Enum):
    AUTO_PASS = "AUTO_PASS"
    HARD_FAIL = "HARD_FAIL"
    CONFLICT_REQUIRES_REVIEW = "CONFLICT_REQUIRES_REVIEW"
    MISSING_DATA = "MISSING_DATA"
    MARGINAL_REVIEW = "MARGINAL_REVIEW"  # soft findings require review


# Decimal scalar syntax, not engineering suffixes or implicit units.
_DECIMAL = re.compile(
    r"[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE][+-]?\d(?:_?\d)*)?"
)
_NONFINITE_TEXT = re.compile(r"[+-]?(?:nan|inf(?:inity)?)", re.IGNORECASE)


def _finite_number(value: object) -> float:
    """Normalize the supported numeric scalar domain to finite binary64."""
    if type(value) is str:
        text = value.strip()
        if _DECIMAL.fullmatch(text) is None:
            raise ValueError("expected a decimal numeric string without units")
        try:
            decimal = Decimal(text)
            number = float(decimal)
        except (InvalidOperation, OverflowError) as error:
            raise ValueError("quantity outside binary64 range") from error
        if number == 0 and decimal != 0:
            raise ValueError("nonzero numeric string underflows binary64")
    elif isinstance(value, (int, float)) and type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError as error:
            raise ValueError("quantity outside binary64 range") from error
    else:
        raise ValueError("expected a finite number, not a boolean or other scalar")
    if not isfinite(number):
        raise ValueError("quantity must be finite")
    return 0.0 if number == 0 else number


def _strict_number(value: object) -> float:
    if type(value) not in (int, float):
        raise ValueError("expected a finite numeric scalar")
    return _finite_number(value)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_timestamp(value: object) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware ISO 8601 or datetime")
    try:
        return value.astimezone(UTC)
    except OverflowError as error:
        raise ValueError("timestamp outside supported UTC range") from error


def _utf8_text(value: str) -> str:
    value.encode("utf-8")
    return value


class StateJsonInputError(ValueError):
    """Malformed or ambiguous UTF-8 JSON, before schema validation."""


def _unique_json_mapping(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON mapping key: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant: {value}")


def load_json_data(json_data: str | bytes | bytearray) -> object:
    """Decode JSON without silently losing duplicate keys or numeric evidence."""
    try:
        raw = json_data if isinstance(json_data, str) else json_data.decode("utf-8")
        return json.loads(
            raw,
            object_pairs_hook=_unique_json_mapping,
            parse_float=_finite_number,
            parse_constant=_reject_json_constant,
        )
    except ValueError as error:
        raise StateJsonInputError(str(error)) from error


class UnsupportedStateVersion(ValueError):
    """The requested state schema is not supported."""


def _require_closed_validation(
    strict: bool | None,
    extra: Literal["allow", "ignore", "forbid"] | None,
    from_attributes: bool | None = None,
) -> None:
    if strict is False or extra not in (None, "forbid") or from_attributes:
        raise ValueError("permissive or attribute-based state validation is unsupported")


Utf8Text = Annotated[str, AfterValidator(_utf8_text)]


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("expected nonblank text")
    return value


NonblankText = Annotated[Utf8Text, AfterValidator(_nonblank)]
Quantity = Annotated[float, BeforeValidator(_finite_number)]
Magnitude = Annotated[Quantity, Field(ge=0)]
UtcTimestamp = Annotated[datetime, BeforeValidator(_utc_timestamp)]


class StrictStateModel(BaseModel):
    """Shared closed schema for all state facts, including nested instances."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        validate_assignment=True,
        validate_default=True,
        revalidate_instances="always",
    )

    @classmethod
    def model_validate(
        cls,
        obj: object,
        *,
        strict: bool | None = None,
        extra: Literal["allow", "ignore", "forbid"] | None = None,
        from_attributes: bool | None = None,
        context: object = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Self:
        _require_closed_validation(strict, extra, from_attributes)
        if by_alias is not None or by_name is not None:
            return super().model_validate(
                obj,
                strict=True,
                from_attributes=False,
                context=context,
                by_alias=by_alias,
                by_name=by_name,
            )
        # The closed config already forbids extra fields. Keep ordinary
        # validation compatible with the declared Pydantic v2 dependency range.
        return super().model_validate(obj, strict=True, from_attributes=False, context=context)

    @classmethod
    def model_validate_json(
        cls,
        json_data: str | bytes | bytearray,
        *,
        strict: bool | None = None,
        extra: Literal["allow", "ignore", "forbid"] | None = None,
        context: object = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Self:
        _require_closed_validation(strict, extra)
        data = load_json_data(json_data)
        return cls.model_validate(data, context=context, by_alias=by_alias, by_name=by_name)

    @classmethod
    def model_validate_strings(
        cls,
        obj: object,
        *,
        strict: bool | None = None,
        extra: Literal["allow", "ignore", "forbid"] | None = None,
        context: object = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Self:
        raise ValueError("string-only coercion is unsupported for state validation")

    @classmethod
    def model_construct(cls, _fields_set: set[str] | None = None, **values: object) -> Self:
        # Pydantic's unchecked constructor discards unknown values for
        # extra='forbid'; reject before that information can disappear.
        unknown = values.keys() - cls.model_fields.keys()
        if unknown:
            raise ValueError(f"unknown fields in unchecked construction: {sorted(unknown)}")
        return super().model_construct(_fields_set, **values)


class ComponentFact(StrictStateModel):
    part_id: Utf8Text
    kind: Utf8Text  # resistor, capacitor, diode, regulator, opamp, etc.
    value: float | Utf8Text
    tolerance_pct: Magnitude | None = None
    max_voltage: Magnitude | None = None
    max_current: Magnitude | None = None
    max_power_watts: Magnitude | None = None
    notes: Utf8Text | None = None

    @field_validator("value", mode="before")
    @classmethod
    def normalize_value(cls, value: object, info: ValidationInfo) -> float | str:
        if isinstance(value, str):
            if info.data.get("kind") == "resistor":
                text = value.strip()
                if _DECIMAL.fullmatch(text) or _NONFINITE_TEXT.fullmatch(text):
                    return _finite_number(value)
            return value
        return _strict_number(value)


class CircuitConstraints(StrictStateModel):
    vin_v: Quantity | None = None
    target_v_out: Quantity | None = None
    target_i_out: Quantity | None = None
    max_ripple_mv: Magnitude | None = None
    target_gain_db: Quantity | None = None
    target_fc_hz: Magnitude | None = None
    min_phase_margin_deg: Quantity | None = None


class ScopedEvidence(StrictStateModel):
    """Caller-supplied, not independently authenticated, rule evidence."""

    model_config = ConfigDict(str_strip_whitespace=True)
    source: Utf8Text = Field(min_length=1)


class DividerEvidence(ScopedEvidence):
    topology: Literal["ideal_unloaded_series_r1_r2_across_vin"]


class OutputCapEvidence(ScopedEvidence):
    # Only a steady DC operating point, not a target or transient envelope.
    dc_voltage_v: Annotated[float, BeforeValidator(_strict_number), Field(ge=0)]


class OpampEvidence(ScopedEvidence):
    # Scope: all required decoupling and DC bias-return paths of this op amp.
    decoupling: Literal["connected", "absent", "unknown"] = "unknown"
    decoupling_capacitors: list[Utf8Text] = Field(default_factory=list)
    bias_return: Literal["present", "absent", "unknown"] = "unknown"


class RuleEvidence(StrictStateModel):
    divider: DividerEvidence | None = None
    output_cap: OutputCapEvidence | None = None
    opamps: dict[Utf8Text, OpampEvidence] = Field(default_factory=dict)


class CircuitState(StrictStateModel):
    schema_version: Literal["v1"] = "v1"  # omission is the bounded legacy migration
    design_intent: Utf8Text
    generated_at: UtcTimestamp = Field(default_factory=_utc_now)
    version: Utf8Text  # opaque caller label, not a content identity

    constraints: CircuitConstraints = Field(default_factory=CircuitConstraints)
    components: Dict[Utf8Text, ComponentFact] = Field(default_factory=dict)

    # minimal connectivity placeholder for v0
    # Later: pin-level connections and/or imported netlist
    netlist_graph: Dict[Utf8Text, List[Utf8Text]] = Field(default_factory=dict)

    missing_prerequisites: List[Utf8Text] = Field(default_factory=list)
    rule_evidence: RuleEvidence = Field(default_factory=RuleEvidence)


class Terminal(StrictStateModel):
    part_id: NonblankText
    pin: Literal["1", "2"]


class Connectivity(StrictStateModel):
    source: NonblankText
    vin_net: NonblankText
    return_net: NonblankText
    nets: dict[NonblankText, list[Terminal]]

    @model_validator(mode="after")
    def validate_nets(self) -> Self:
        if self.vin_net == self.return_net:
            raise ValueError("supply and return must be distinct nets")
        if self.vin_net not in self.nets or self.return_net not in self.nets:
            raise ValueError("supply and return must refer to declared nets")
        seen: set[tuple[str, str]] = set()
        for terminals in self.nets.values():
            for terminal in terminals:
                endpoint = (terminal.part_id, terminal.pin)
                if endpoint in seen:
                    raise ValueError("a terminal may be assigned only once")
                seen.add(endpoint)
        return self


class CircuitStateV2(StrictStateModel):
    """Opt-in PSU profile; missing terminal assignments are incomplete evidence."""

    schema_version: Literal["v2"]
    design_intent: Utf8Text
    generated_at: UtcTimestamp = Field(default_factory=_utc_now)
    version: Utf8Text
    constraints: CircuitConstraints = Field(default_factory=CircuitConstraints)
    components: dict[NonblankText, ComponentFact] = Field(default_factory=dict)
    connectivity: Connectivity
    missing_prerequisites: list[Utf8Text] = Field(default_factory=list)
    rule_evidence: RuleEvidence = Field(default_factory=RuleEvidence)

    @model_validator(mode="after")
    def validate_profile(self) -> Self:
        for key, part in self.components.items():
            if key != part.part_id:
                raise ValueError("component key must exactly match part_id")
            if part.kind not in ("resistor", "capacitor"):
                raise ValueError("v2 supports only resistor and capacitor facts")
        for terminals in self.connectivity.nets.values():
            for terminal in terminals:
                if terminal.part_id not in self.components:
                    raise ValueError("terminal must refer to a declared component")
        if self.rule_evidence.opamps:
            raise ValueError("v2 PSU profile does not support op-amp declarations")
        return self


State = CircuitState | CircuitStateV2


def validate_state(data: object) -> State:
    """Dispatch explicitly; omission is the v1 migration, never a v2 fallback."""
    if isinstance(data, CircuitStateV2):
        return CircuitStateV2.model_validate(data)
    if isinstance(data, CircuitState):
        return CircuitState.model_validate(data)
    if isinstance(data, dict):
        version = data.get("schema_version", "v1")
        if type(version) is not str or version not in ("v1", "v2"):
            raise UnsupportedStateVersion("unsupported state schema_version")
        if version == "v2":
            return CircuitStateV2.model_validate(data)
    return CircuitState.model_validate(data)


class SetValueEdit(StrictStateModel):
    action: Literal["SET_VALUE"]
    target_part_id: Literal["R1", "R2"]
    new_value: Annotated[Quantity, Field(gt=0)]


class RewireEdit(StrictStateModel):
    action: Literal["REWIRE"]
    target_part_id: Literal["R1", "R2"]
    pin: Literal["1", "2"]
    from_net: NonblankText
    to_net: NonblankText


def _plan_action(value: object) -> str | None:
    # Strict from_attributes=False rejects a model at the field-based
    # discriminator in the locked runtime. Select only the known typed
    # variants or raw dictionaries, then let their closed schemas revalidate.
    if isinstance(value, dict):
        action = value.get("action")
    elif isinstance(value, (SetValueEdit, RewireEdit)):
        action = getattr(value, "action", None)
    else:
        return None
    return action if type(action) is str else None


PlanEdit = Annotated[
    Annotated[SetValueEdit, Tag("SET_VALUE")] | Annotated[RewireEdit, Tag("REWIRE")],
    Discriminator(_plan_action),
]


class ChangePlanV1(StrictStateModel):
    edit_version: Literal["v1"]
    base_state_version: str = Field(pattern=r"^sha256:v2:[0-9a-f]{64}$")
    source: NonblankText
    edits: list[PlanEdit] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        seen: set[tuple[str, str, str | None]] = set()
        for edit in self.edits:
            key = (
                edit.target_part_id,
                edit.action,
                edit.pin if isinstance(edit, RewireEdit) else None,
            )
            if key in seen:
                raise ValueError("repeated write to the same value or terminal")
            seen.add(key)
        return self


class CircuitEdit(BaseModel):
    action: Literal["SET_VALUE", "SWAP_PART", "ADD_PART", "REWIRE"]
    target_part_id: str
    new_value: float | str | None = None
    params: Dict[str, Any] = Field(default_factory=dict)
    intent: Optional[str] = None


class ProposedChange(BaseModel):
    edits: List[CircuitEdit]


class Finding(BaseModel):
    rule_id: str
    severity: Severity
    message: str
    facts_used: List[str] = Field(default_factory=list)


class AuditPacket(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        validate_assignment=True,
        validate_default=True,
        revalidate_instances="always",
    )

    state_version: str = Field(pattern=r"^sha256:v[12]:[0-9a-f]{64}$")
    caller_version: Utf8Text
    pack_id: str
    pack_version: str
    generated_at: UtcTimestamp = Field(default_factory=_utc_now)


class LinterResult(BaseModel):
    status: Status
    findings: List[Finding] = Field(default_factory=list)
    audit: AuditPacket


class AppliedSetValue(StrictStateModel):
    action: Literal["SET_VALUE"] = "SET_VALUE"
    target_part_id: Literal["R1", "R2"]
    old_value: float | Utf8Text
    new_value: Annotated[Quantity, Field(gt=0)]
    outcome: Literal["CHANGED", "NO_OP"]


class AppliedRewire(StrictStateModel):
    action: Literal["REWIRE"] = "REWIRE"
    target_part_id: Literal["R1", "R2"]
    pin: Literal["1", "2"]
    old_net: NonblankText
    new_net: NonblankText
    outcome: Literal["CHANGED", "NO_OP"]


def _applied_action(value: object) -> str | None:
    if isinstance(value, dict):
        action = value.get("action")
    elif isinstance(value, (AppliedSetValue, AppliedRewire)):
        action = value.action
    else:
        return None
    return action if type(action) is str else None


AppliedEdit = Annotated[
    Annotated[AppliedSetValue, Tag("SET_VALUE")] | Annotated[AppliedRewire, Tag("REWIRE")],
    Discriminator(_applied_action),
]


class ChangeSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: CircuitStateV2
    result: LinterResult


class _ChangeReportPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_version: Literal["v1"] = "v1"
    plan: ChangePlanV1
    edits: list[AppliedEdit]
    before: ChangeSnapshot
    after: ChangeSnapshot


@dataclass(frozen=True, slots=True, init=False)
class ChangeReport:
    """Capture a typed paired report as immutable UTF-8 JSON.

    Each accessor returns a fresh decoded copy. The serialized report is
    content-bound evidence, not an authenticated statement.
    """

    _encoded: bytes

    def __init__(
        self,
        plan: ChangePlanV1,
        edits: list[AppliedEdit],
        before: ChangeSnapshot,
        after: ChangeSnapshot,
    ) -> None:
        payload = _ChangeReportPayload(plan=plan, edits=edits, before=before, after=after)
        object.__setattr__(self, "_encoded", payload.model_dump_json().encode("utf-8"))

    def _decode(self) -> _ChangeReportPayload:
        return _ChangeReportPayload.model_validate_json(self._encoded)

    @property
    def report_version(self) -> Literal["v1"]:
        return self._decode().report_version

    @property
    def plan(self) -> ChangePlanV1:
        return self._decode().plan

    @property
    def edits(self) -> list[AppliedEdit]:
        return self._decode().edits

    @property
    def before(self) -> ChangeSnapshot:
        return self._decode().before

    @property
    def after(self) -> ChangeSnapshot:
        return self._decode().after

    def model_dump_json(self) -> str:
        return self._encoded.decode("utf-8")


class MeasurementStep(BaseModel):
    step_id: str
    tool: str  # DMM, scope, function_generator
    setup: str
    stimulus: Optional[str] = None
    probe: str
    pass_condition: str
    fail_condition: str
    next_if_pass: Optional[str] = None
    next_if_fail: Optional[str] = None


class MeasurementPlan(BaseModel):
    plan_id: str
    goal: str
    steps: List[MeasurementStep]
