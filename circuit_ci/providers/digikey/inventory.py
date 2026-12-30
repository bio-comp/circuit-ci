"""Synthetic-only composition of the existing inventory and DigiKey contracts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, Self

from pydantic import field_validator, model_validator

from circuit_ci.core.schemas import StrictStateModel
from circuit_ci.core.sourcing import (
    ExactIdentifier,
    InventoryGapV1,
    InventoryRequirementV1,
    InventoryUnitV1,
    Packaging,
    compute_inventory_gaps,
)

from .adapter import resolve_gap
from .client import DigikeyClient, DigikeyInvalidIdentifier, validate_product_number
from .models import DigikeyGapRequestV1, DigikeyObservationV1, _reject_duplicate_pairs

ExecutionMode = Literal["MOCK", "OFFLINE"]
NotAttemptedReason = Literal[
    "COVERED", "MISSING_INTENT", "UNSUPPORTED_PACKAGING", "NO_CLIENT", "AUTHORIZATION_BLOCKED"
]
_MAX_DISPATCHES = 2


class DigikeySourcingIntentV1(StrictStateModel):
    """Explicit supplier variant intent, indexed by inventory requirement."""

    requirement_id: ExactIdentifier
    requested_packaging: Packaging
    required_current_sku: ExactIdentifier | None = None
    historical_sku_hint: ExactIdentifier | None = None


class DigikeyInventorySourcingRequestV1(StrictStateModel):
    """Complete declarative batch; callers cannot supply allocations."""

    request_version: Literal["v1"]
    execution_mode: ExecutionMode
    requirements: list[InventoryRequirementV1]
    units: list[InventoryUnitV1]
    intents: list[DigikeySourcingIntentV1]

    @model_validator(mode="after")
    def _validate_identities(self) -> Self:
        req_ids = {requirement.requirement_id for requirement in self.requirements}
        if len(req_ids) != len(self.requirements):
            raise ValueError("duplicate inventory requirement identifier")
        if len({unit.unit_id for unit in self.units}) != len(self.units):
            raise ValueError("duplicate physical inventory unit identifier")
        intent_ids = {intent.requirement_id for intent in self.intents}
        if len(intent_ids) != len(self.intents):
            raise ValueError("duplicate sourcing intent identifier")
        if not intent_ids <= req_ids:
            raise ValueError("sourcing intent must refer to a batch requirement")
        return self


class DigikeyInventorySourcingLineV1(StrictStateModel):
    """Preserved gap plus exactly one observation or no-attempt reason."""

    gap: InventoryGapV1
    supplier_request: DigikeyGapRequestV1 | None
    observation: DigikeyObservationV1 | None
    not_attempted_reason: NotAttemptedReason | None

    @model_validator(mode="after")
    def _exclusive_disposition(self) -> Self:
        if self.not_attempted_reason is None:
            if self.supplier_request is None or self.observation is None:
                raise ValueError("observation requires its supplier request")
        elif self.supplier_request is not None or self.observation is not None:
            raise ValueError("not-attempted line cannot carry supplier evidence")
        return self


def _plan(
    request: DigikeyInventorySourcingRequestV1,
) -> list[tuple[InventoryGapV1, DigikeySourcingIntentV1 | None]]:
    # One global allocation pass; no per-requirement reallocation.
    gaps = compute_inventory_gaps(request.requirements, request.units)
    intents = {intent.requirement_id: intent for intent in request.intents}
    plan = [(gap, intents.get(gap.requirement.requirement_id)) for gap in gaps]
    if (
        sum(
            gap.uncovered_qty > 0
            and intent is not None
            and intent.requested_packaging == "CUT_TAPE"
            for gap, intent in plan
        )
        > _MAX_DISPATCHES
    ):
        raise ValueError("batch exceeds two eligible positive supplier dispatches")
    return plan


def _not_attempted(
    gap: InventoryGapV1,
    intent: DigikeySourcingIntentV1 | None,
    client_available: bool,
    authorization_blocked: bool,
) -> NotAttemptedReason | None:
    if gap.uncovered_qty == 0:
        return "COVERED"
    if intent is None:
        return "MISSING_INTENT"
    if intent.requested_packaging != "CUT_TAPE":
        return "UNSUPPORTED_PACKAGING"
    if not client_available:
        return "NO_CLIENT"
    if authorization_blocked:
        return "AUTHORIZATION_BLOCKED"
    return None


def _supplier_request(
    gap: InventoryGapV1,
    intent: DigikeySourcingIntentV1,
) -> DigikeyGapRequestV1:
    return DigikeyGapRequestV1(
        request_version="v1",
        gap=gap,
        requested_packaging=intent.requested_packaging,
        required_current_sku=intent.required_current_sku,
        historical_sku_hint=intent.historical_sku_hint,
    )


def _quota_latched(observation: DigikeyObservationV1) -> bool:
    return (
        observation.outcome in ("RATE_LIMITED", "QUOTA_EXHAUSTED")
        or any(attempt.http_status == 429 for attempt in observation.attempt_history)
        or any(
            quota.rate_remaining == 0 or quota.burst_remaining == 0
            for quota in observation.quota_evidence
        )
    )


def _authorization_blocked(observation: DigikeyObservationV1) -> bool:
    # A terminal 401 can also end in a local budget/quota refusal, with its
    # original outcome retained. An earlier, recovered 401 is not terminal.
    return bool(
        observation.attempt_history
        and observation.attempt_history[-1].result in ("UNAUTHORIZED", "FORBIDDEN")
    )


@dataclass
class _SharedClientEvidence:
    """Facts established by a report prefix, not inspection of the actual client.

    Initial quota and cached-token state are unknown. A previously usable
    token can expire, so possibility (not guaranteed availability) is enough
    to admit reuse. Closure is recorded only when local refusal establishes it.
    """

    quota: Literal["UNKNOWN", "UNLATCHED", "LATCHED"] = "UNKNOWN"
    token_may_be_available: bool = True
    closed: bool = False

    def observe(self, observation: DigikeyObservationV1) -> None:
        # Pricing always checks the exact MPN before even a pre-existing quota
        # latch. An invalid identifier reveals nothing about shared state.
        history = observation.attempt_history
        try:
            validate_product_number(observation.mpn)
        except DigikeyInvalidIdentifier:
            if (
                observation.outcome != "HOLD"
                or observation.reasons != ["INVALID_IDENTIFIER"]
                or history
            ):
                raise ValueError(
                    "invalid pricing identifier requires local identifier refusal"
                ) from None
            return
        if "INVALID_IDENTIFIER" in observation.reasons:
            raise ValueError("valid pricing identifier cannot claim local identifier refusal")
        if self.quota == "LATCHED" and (history or observation.outcome != "QUOTA_EXHAUSTED"):
            raise ValueError("later observation contradicts latched supplier quota")
        if not history and observation.outcome == "QUOTA_EXHAUSTED":
            if self.quota == "UNLATCHED":
                raise ValueError("quota exhaustion requires an initial or observed latch")
            self.quota = "LATCHED"
            return

        # Every other valid-identifier path passed the initial quota check.
        # Only a recorded response can latch it subsequently, not the absence
        # of headers, an attempted transport failure, or a local refusal.
        self.quota = "LATCHED" if _quota_latched(observation) else "UNLATCHED"
        budget_exhausted = "REQUEST_BUDGET_EXHAUSTED" in observation.reasons
        if not history and budget_exhausted:
            raise ValueError("fresh per-requirement budget cannot be exhausted before attempts")
        if (
            observation.transport_mode == "MOCK"
            and "LIVE_ACCESS_NOT_ENABLED" in observation.reasons
        ):
            raise ValueError("mock transport cannot claim live access is disabled")

        # _send checks logging before _get_http, which refuses a closed client
        # before appending any attempt. The logging refusal can therefore also
        # occur after closure. Actual attempted transport errors do not prove it.
        if self.closed and (
            history
            or observation.outcome != "UNAVAILABLE"
            or not {"TRANSPORT_UNAVAILABLE", "UNSAFE_WIRE_LOGGING"}.intersection(
                observation.reasons
            )
        ):
            raise ValueError("later observation contradicts established client closure")
        local_transport_refusal = (
            observation.outcome == "UNAVAILABLE"
            and "TRANSPORT_UNAVAILABLE" in observation.reasons
            and observation.http_status is None
            and (not history or history[-1].result != "TRANSPORT_UNAVAILABLE")
        )

        if history:
            # The accepted per-observation validator already checks refresh and
            # retry ordering. Only the first attempt needs a cross-line token
            # precondition. Failed acquisition leaves no usable cached token
            # under the monotonic-clock contract, including expiry or refresh.
            if history[0].operation != "OAUTH2_TOKEN" and not self.token_may_be_available:
                raise ValueError("product attempt requires token reacquisition after prior refusal")
            last = history[-1]
            self.token_may_be_available = last.operation != "OAUTH2_TOKEN" or last.payload_validated
        # A budget refusal comes from expired/unavailable token acquisition or
        # exhausted retry after invalidation. Neither can leave a usable token.
        # A terminal 401/403 is independently handled by authorization stopping.
        if budget_exhausted or local_transport_refusal:
            self.token_may_be_available = False
        self.closed = self.closed or local_transport_refusal


def _require_observation_binding(
    observation: DigikeyObservationV1,
    supplier_request: DigikeyGapRequestV1,
    mode: ExecutionMode,
) -> None:
    gap = supplier_request.gap
    part = gap.requirement.part
    if (
        observation.requirement_id != gap.requirement.requirement_id
        or observation.uncovered_qty != gap.uncovered_qty
        or observation.manufacturer != part.manufacturer
        or observation.mpn != part.mpn
        or observation.requested_packaging != supplier_request.requested_packaging
        or observation.required_current_sku != supplier_request.required_current_sku
        or observation.historical_sku_hint != supplier_request.historical_sku_hint
        or observation.transport_mode != mode
    ):
        raise ValueError("supplier observation does not bind to exact request and mode")


def _reject_json_number(value: str) -> object:
    # All real-valued normalized money is represented by Decimal strings.
    # There are no legitimate fractional JSON numbers anywhere in the report.
    raise ValueError(f"unsupported JSON numeric token: {value!r}")


class DigikeyInventorySourcingReportV1(StrictStateModel):
    """Internally consistent declaration and synthetic observations, not attestation."""

    report_version: Literal["v1"] = "v1"
    request: DigikeyInventorySourcingRequestV1
    client_available: bool
    lines: list[DigikeyInventorySourcingLineV1]
    live_procurement_qualified: Literal[False] = False
    physical_fit: Literal["UNVERIFIED"] = "UNVERIFIED"

    @field_validator("live_procurement_qualified", mode="before")
    @classmethod
    def _false_only(cls, value: object) -> Literal[False]:
        if value is not False:
            raise ValueError("live_procurement_qualified must be Boolean false")
        return False

    @model_validator(mode="after")
    def _validate_report(self) -> Self:
        # Verification is a separate deterministic replay of the allocation,
        # including when reading previously serialized, untrusted reports.
        plan = _plan(self.request)
        if len(self.lines) != len(plan):
            raise ValueError("report must cover exactly the declared requirements")
        authorization_blocked = False
        client_evidence = _SharedClientEvidence()
        for line, (gap, intent) in zip(self.lines, plan, strict=True):
            if line.gap != gap:
                raise ValueError("report gap differs from deterministic batch allocation")
            reason = _not_attempted(gap, intent, self.client_available, authorization_blocked)
            if line.not_attempted_reason != reason:
                raise ValueError("report disposition differs from batch state")
            if reason is not None:
                continue
            if intent is None or line.supplier_request is None or line.observation is None:
                raise ValueError("eligible gap requires bound supplier request and observation")
            expected = _supplier_request(gap, intent)
            if line.supplier_request != expected:
                raise ValueError("supplier request differs from gap and sourcing intent")
            observation = line.observation
            _require_observation_binding(observation, expected, self.request.execution_mode)
            client_evidence.observe(observation)
            authorization_blocked = _authorization_blocked(observation)
        return self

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
        if strict is False or extra not in (None, "forbid"):
            raise ValueError("permissive report JSON validation is unsupported")
        raw = json_data if isinstance(json_data, str) else json_data.decode("utf-8")
        data = json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_float=_reject_json_number,
            parse_constant=_reject_json_number,
        )
        if isinstance(data, dict) and isinstance(data.get("lines"), list):
            for line in data["lines"]:
                if isinstance(line, dict) and line.get("observation") is not None:
                    # Use the already-qualified observation-specific decoder.
                    # No accepted monetary scalar is converted to binary64.
                    line["observation"] = DigikeyObservationV1.model_validate_json(
                        json.dumps(line["observation"])
                    )
        return cls.model_validate(data, context=context, by_alias=by_alias, by_name=by_name)


def resolve_inventory_gaps(
    request: DigikeyInventorySourcingRequestV1,
    client: DigikeyClient | None = None,
) -> DigikeyInventorySourcingReportV1:
    """Validate the batch, allocate once, then dispatch serially through one client.

    No client is constructed or closed here. Neither live access, supplier-stock
    reservation, nor physical inventory/fit verification is supported.
    """
    validated = DigikeyInventorySourcingRequestV1.model_validate(request)
    if client is not None and client.execution_mode != validated.execution_mode:
        raise ValueError("client must match the requested non-live execution mode")
    plan = _plan(validated)
    # Materialize every eligible supplier request before any adapter activity.
    dispatches = {
        gap.requirement.requirement_id: _supplier_request(gap, intent)
        for gap, intent in plan
        if intent is not None and gap.uncovered_qty > 0 and intent.requested_packaging == "CUT_TAPE"
    }
    lines: list[DigikeyInventorySourcingLineV1] = []
    authorization_blocked = False
    for gap, intent in plan:
        reason = _not_attempted(gap, intent, client is not None, authorization_blocked)
        if reason is not None:
            lines.append(
                DigikeyInventorySourcingLineV1(
                    gap=gap, supplier_request=None, observation=None, not_attempted_reason=reason
                )
            )
            continue
        assert client is not None
        supplier_request = dispatches[gap.requirement.requirement_id]
        observation = resolve_gap(supplier_request, client)
        authorization_blocked = _authorization_blocked(observation)
        lines.append(
            DigikeyInventorySourcingLineV1(
                gap=gap,
                supplier_request=supplier_request,
                observation=observation,
                not_attempted_reason=None,
            )
        )
    return DigikeyInventorySourcingReportV1(
        request=validated,
        client_available=client is not None,
        lines=lines,
    )
