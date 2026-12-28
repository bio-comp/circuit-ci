"""Bounded synchronous DigiKey Product Information V4 HTTP client.

The client speaks only to the fixed production origin, performs only the
two-legged OAuth token request and the two selected product reads, keeps the
token in memory, never follows redirects and never enables environment proxies.
A caller-supplied mock transport is the only injectable alternative; live
access requires an explicit constructor opt-in. Requests fail closed when
wire-level HTTP logging is enabled.

Documented quota fields follow DigiKey's developer FAQ:
https://developer.digikey.com/faq/api-response-unexpected-response-and-error-codes
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from types import TracebackType
from typing import ClassVar, Generic, Literal, Self, TypeVar
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, ValidationError

from .models import (
    DigikeyAttemptEvidenceV1,
    DigikeyAttemptResult,
    DigikeyDiagnosticV1,
    DigikeyEndpoint,
    DigikeyPricingResponseV1,
    DigikeyProductDetailsResponseV1,
    DigikeyQuotaEvidenceV1,
    DigikeySettings,
    DigikeyTokenResponseV1,
    _NegativeZeroInt,
)

DIGIKEY_ORIGIN = "https://api.digikey.com"
TOKEN_PATH = "/v1/oauth2/token"
PRODUCT_PRICING_PATH = "/products/v4/search/{product_number}/pricing"
PRODUCT_DETAILS_PATH = "/products/v4/search/{product_number}/productdetails"
MAX_RESPONSE_BODY_BYTES = 2 * 1024 * 1024
MAX_JSON_NESTING_DEPTH = 64
MAX_NUMERIC_MANTISSA_DIGITS = 128
MAX_NUMERIC_EXPONENT_ABS = 128
TOKEN_EXPIRY_SAFETY_SECONDS = 60
MAX_PRODUCT_NUMBER_LENGTH = 200
MAX_PROVIDER_INTEGER = 2_147_483_647
REQUEST_TIMEOUT = httpx2.Timeout(connect=8.0, read=25.0, write=8.0, pool=8.0)
_FORBIDDEN_IDENTIFIER_CHARACTERS = frozenset("/\\?#%")
_WIRE_LOGGER_LEVELS: tuple[tuple[str, int], ...] = (
    ("httpx2", logging.INFO),
    ("httpcore2", logging.DEBUG),
    ("httpcore2.connection", logging.DEBUG),
    ("httpcore2.http11", logging.DEBUG),
    ("httpcore2.http2", logging.DEBUG),
    ("httpcore2.proxy", logging.DEBUG),
    ("httpcore2.socks", logging.DEBUG),
)


class DigikeyClientError(RuntimeError):
    """Sanitized base error for DigiKey client operations."""

    operation: DigikeyEndpoint | None = None

    def at_operation(self, operation: DigikeyEndpoint) -> Self:
        """Attach only the actual failed endpoint, never a payload or request."""
        self.operation = operation
        return self


class DigikeyLiveAccessNotEnabled(DigikeyClientError):
    """Live network access was not explicitly enabled."""


class DigikeyUnauthorized(DigikeyClientError):
    """The provider rejected authentication."""


class DigikeyForbidden(DigikeyClientError):
    """The provider refused the authenticated operation."""


class DigikeyNotFound(DigikeyClientError):
    """The provider has no resource for the requested identifier."""


class DigikeyRateLimited(DigikeyClientError):
    """The provider reported a rate limit; no retry is attempted."""

    def __init__(self, retry_after_seconds: int | None) -> None:
        super().__init__("DigiKey rate limit exceeded")
        self.retry_after_seconds = retry_after_seconds


class DigikeyTimeout(DigikeyClientError):
    """The provider request timed out."""

    def __init__(self, http_status: int | None = None) -> None:
        super().__init__("DigiKey request timed out")
        self.http_status = http_status


class DigikeyUnavailable(DigikeyClientError):
    """The provider could not be reached or the client is closed."""

    def __init__(self, http_status: int | None = None) -> None:
        super().__init__("DigiKey unavailable")
        self.http_status = http_status


class DigikeyInvalidResponse(DigikeyClientError):
    """The provider response was malformed or violated the consumed schema."""

    def __init__(self, http_status: int | None = None) -> None:
        super().__init__("invalid DigiKey response")
        self.http_status = http_status


class DigikeyUnexpectedStatus(DigikeyClientError):
    """The provider returned an unsupported HTTP status."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"unexpected DigiKey HTTP status {status_code}")
        self.status_code = status_code


class DigikeyRedirectRejected(DigikeyClientError):
    """The provider attempted an HTTP redirect, which is never followed."""

    def __init__(self, http_status: int | None = None) -> None:
        super().__init__("DigiKey redirect rejected")
        self.http_status = http_status


class DigikeyResponseTooLarge(DigikeyClientError):
    """The decoded provider response exceeded the bounded body size."""

    def __init__(self, http_status: int | None = None) -> None:
        super().__init__("DigiKey response too large")
        self.http_status = http_status


class DigikeyQuotaExhausted(DigikeyClientError):
    """Observed provider quota exhaustion; no further product data is requested."""


class DigikeyRequestBudgetExceeded(DigikeyClientError):
    """The fixed per-requirement request budget was exhausted."""


class DigikeyInvalidIdentifier(DigikeyClientError):
    """A product identifier cannot be used safely as one URL path segment."""


class DigikeyUnsafeWireLogging(DigikeyClientError):
    """Wire-level HTTP logging is enabled, so the request is refused."""


def _unsafe_wire_logging() -> bool:
    """Report whether the locked HTTP stack would log request/response wire data."""
    return any(logging.getLogger(name).isEnabledFor(level) for name, level in _WIRE_LOGGER_LEVELS)


class RequestBudget:
    """Per-requirement request accounting with no automatic retry policy.

    One requirement permits two normal product GETs, one additional product
    retry after HTTP 401 and two OAuth requests including any refresh. The
    maximums are fixed class constants, not caller-configurable fields.
    """

    MAX_PRODUCT_REQUESTS: ClassVar[int] = 2
    MAX_PRODUCT_RETRIES: ClassVar[int] = 1
    MAX_OAUTH_REQUESTS: ClassVar[int] = 2
    _product_requests: int
    _product_retries: int
    _oauth_requests: int
    quota_exhausted: bool
    attempted_endpoints: list[DigikeyEndpoint]
    attempt_history: list[DigikeyAttemptEvidenceV1]
    quota_observations: list[DigikeyQuotaEvidenceV1]
    _COUNTER_NAMES: ClassVar[frozenset[str]] = frozenset(
        {
            "product_requests",
            "product_retries",
            "oauth_requests",
            "_product_requests",
            "_product_retries",
            "_oauth_requests",
            "MAX_PRODUCT_REQUESTS",
            "MAX_PRODUCT_RETRIES",
            "MAX_OAUTH_REQUESTS",
        }
    )

    def __init__(
        self,
        product_requests: int = 0,
        product_retries: int = 0,
        oauth_requests: int = 0,
    ) -> None:
        object.__setattr__(
            self,
            "_product_requests",
            self._validate_counter(
                "product_requests", product_requests, type(self).MAX_PRODUCT_REQUESTS
            ),
        )
        object.__setattr__(
            self,
            "_product_retries",
            self._validate_counter(
                "product_retries", product_retries, type(self).MAX_PRODUCT_RETRIES
            ),
        )
        object.__setattr__(
            self,
            "_oauth_requests",
            self._validate_counter("oauth_requests", oauth_requests, type(self).MAX_OAUTH_REQUESTS),
        )
        self.quota_exhausted = False
        self.attempted_endpoints: list[DigikeyEndpoint] = []
        self.attempt_history: list[DigikeyAttemptEvidenceV1] = []
        self.quota_observations: list[DigikeyQuotaEvidenceV1] = []

    @staticmethod
    def _validate_counter(name: str, value: object, maximum: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an int")
        if value != 0:
            raise ValueError(f"{name} must start at 0")
        return value

    def __setattr__(self, name: str, value: object) -> None:
        if name in type(self)._COUNTER_NAMES:
            raise AttributeError(f"{name} is read-only")
        object.__setattr__(self, name, value)

    def __repr__(self) -> str:
        return (
            "RequestBudget("
            f"product_requests={self._product_requests}, "
            f"product_retries={self._product_retries}, "
            f"oauth_requests={self._oauth_requests}, "
            f"quota_exhausted={self.quota_exhausted}, "
            f"attempted_endpoints={self.attempted_endpoints!r}, "
            f"quota_observations={self.quota_observations!r})"
        )

    @property
    def product_requests(self) -> int:
        return self._product_requests

    @property
    def product_retries(self) -> int:
        return self._product_retries

    @property
    def oauth_requests(self) -> int:
        return self._oauth_requests

    def consume_product(self) -> None:
        if self._product_requests >= type(self).MAX_PRODUCT_REQUESTS:
            raise DigikeyRequestBudgetExceeded()
        object.__setattr__(self, "_product_requests", self._product_requests + 1)

    def consume_retry(self) -> None:
        if self._product_retries >= type(self).MAX_PRODUCT_RETRIES:
            raise DigikeyRequestBudgetExceeded()
        object.__setattr__(self, "_product_retries", self._product_retries + 1)

    def consume_oauth(self) -> None:
        if self._oauth_requests >= type(self).MAX_OAUTH_REQUESTS:
            raise DigikeyRequestBudgetExceeded()
        object.__setattr__(self, "_oauth_requests", self._oauth_requests + 1)


@dataclass
class _AccessToken:
    value: str = field(repr=False)
    expires_at: float


_ModelT = TypeVar("_ModelT", bound=BaseModel)


@dataclass(frozen=True)
class DigikeyResponse(Generic[_ModelT]):
    """Validated provider payload with the observed HTTP status.

    The payload is excluded from the representation so provider data does not
    leak into logs or error rendering.
    """

    status_code: int
    payload: _ModelT = field(repr=False)


def _unique_mapping(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON mapping key: {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant: {value}")


def _check_json_depth(text: str, maximum: int = MAX_JSON_NESTING_DEPTH) -> None:
    depth = 0
    in_string = False
    escape = False
    for character in text:
        if escape:
            escape = False
            continue
        if in_string:
            if character == "\\":
                escape = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > maximum:
                raise ValueError("JSON nesting too deep")
        elif character in "]}":
            depth -= 1


def _parse_bounded_int(value: str) -> int:
    stripped = value.lstrip("-+")
    digits = stripped.lstrip("0") or "0"
    if len(digits) > MAX_NUMERIC_MANTISSA_DIGITS:
        raise ValueError("integer mantissa too large")
    return _NegativeZeroInt(0) if value == "-0" else int(value)


def _parse_bounded_decimal(value: str) -> Decimal:
    match = re.fullmatch(r"[+-]?(\d+(?:\.\d*)?|\.\d+)([eE][+-]?(\d+))?", value)
    if not match:
        raise ValueError("invalid number")
    mantissa_digits = sum(1 for character in match.group(1) if character.isdigit())
    if mantissa_digits > MAX_NUMERIC_MANTISSA_DIGITS:
        raise ValueError("numeric mantissa too large")
    exponent_group = match.group(3)
    if exponent_group is not None and abs(int(exponent_group)) > MAX_NUMERIC_EXPONENT_ABS:
        raise ValueError("numeric exponent too large")
    decimal = Decimal(value)
    if not decimal.is_finite():
        raise ValueError("non-finite decimal")
    digits = decimal.as_tuple().digits
    if len(digits) > MAX_NUMERIC_MANTISSA_DIGITS:
        raise ValueError("normalized mantissa too large")
    if (
        decimal != 0
        and abs(decimal.adjusted()) > MAX_NUMERIC_EXPONENT_ABS + MAX_NUMERIC_MANTISSA_DIGITS
    ):
        raise ValueError("normalized exponent too large")
    return decimal


def validate_product_number(value: str) -> str:
    if not isinstance(value, str):
        raise DigikeyInvalidIdentifier()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise DigikeyInvalidIdentifier() from None
    if not value or value != value.strip() or len(value) > MAX_PRODUCT_NUMBER_LENGTH:
        raise DigikeyInvalidIdentifier()
    if value in (".", ".."):
        raise DigikeyInvalidIdentifier()
    if _FORBIDDEN_IDENTIFIER_CHARACTERS & set(value):
        raise DigikeyInvalidIdentifier()
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise DigikeyInvalidIdentifier()
    return value


def _bounded_header_int(value: str | None, maximum: int = MAX_PROVIDER_INTEGER) -> int | None:
    """Parse a bounded ASCII-decimal nonnegative header without huge-int risk."""
    if value is None:
        return None
    text = value.strip()
    if not text or not text.isascii() or not text.isdigit():
        return None
    digits = text.lstrip("0") or "0"
    if len(digits) > len(str(maximum)):
        return None
    number = int(digits)
    return number if number <= maximum else None


def _header_int(
    headers: httpx2.Headers, name: str, maximum: int = MAX_PROVIDER_INTEGER
) -> int | None:
    """Read one numeric header, treating malformed or conflicting values as unknown."""
    parsed: set[int] = set()
    for value in headers.get_list(name):
        number = _bounded_header_int(value, maximum)
        if number is None:
            return None
        parsed.add(number)
    if len(parsed) != 1:
        return None
    return parsed.pop()


def _quota_evidence(headers: httpx2.Headers, operation: DigikeyEndpoint) -> DigikeyQuotaEvidenceV1:
    return DigikeyQuotaEvidenceV1(
        operation=operation,
        rate_limit=_header_int(headers, "X-RateLimit-Limit"),
        rate_remaining=_header_int(headers, "X-RateLimit-Remaining"),
        burst_limit=_header_int(headers, "X-BurstLimit-Limit"),
        burst_remaining=_header_int(headers, "X-BurstLimit-Remaining"),
        retry_after=_header_int(headers, "Retry-After"),
    )


def _retry_after(headers: httpx2.Headers) -> int | None:
    return _header_int(headers, "Retry-After")


def _content_length(headers: httpx2.Headers) -> int | None:
    return _header_int(headers, "Content-Length")


class DigikeyClient:
    """Synchronous context-managed DigiKey Product Information V4 client."""

    def __init__(
        self,
        settings: DigikeySettings,
        *,
        transport: httpx2.BaseTransport | None = None,
        live: bool = False,
        clock: Callable[[], float] = time.monotonic,
        diagnostics: Callable[[DigikeyDiagnosticV1], None] | None = None,
    ) -> None:
        if not isinstance(live, bool):
            raise TypeError("live must be an explicit bool")
        if transport is not None and live is True:
            raise ValueError("an injected transport and live access are mutually exclusive")
        if transport is not None and not isinstance(transport, httpx2.MockTransport):
            raise ValueError("only an httpx2.MockTransport may be injected")
        # Revalidate even a settings instance made using unchecked copying,
        # and keep the validated immutable instance rather than a caller alias.
        self._settings = settings.validated_snapshot()
        self._transport = transport
        self._live = live is True
        self._clock = clock
        self._diagnostics = diagnostics
        self._http: httpx2.Client | None = None
        self._token: _AccessToken | None = None
        self._quota_exhausted = False
        self._closed = False

    @property
    def execution_mode(self) -> Literal["MOCK", "LIVE", "OFFLINE"]:
        if self._transport is not None:
            return "MOCK"
        return "LIVE" if self._live else "OFFLINE"

    def new_budget(self) -> RequestBudget:
        return RequestBudget()

    def __enter__(self) -> DigikeyClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self.close()
        except DigikeyClientError:
            if exc is None:
                raise
            exc.add_note("DigiKey client shutdown also failed")

    def close(self) -> None:
        self._closed = True
        self._token = None
        http, self._http = self._http, None
        if http is not None:
            failure = False
            try:
                http.close()
            except httpx2.HTTPError:
                failure = True
            if failure:
                raise DigikeyUnavailable()

    def _get_http(self) -> httpx2.Client:
        if self._closed:
            raise DigikeyUnavailable()
        if self._http is None:
            if self._transport is None and not self._live:
                raise DigikeyLiveAccessNotEnabled()
            self._http = httpx2.Client(
                base_url=DIGIKEY_ORIGIN,
                transport=self._transport,
                timeout=REQUEST_TIMEOUT,
                trust_env=False,
                follow_redirects=False,
                verify=True,
            )
        return self._http

    def _emit(
        self,
        operation: DigikeyEndpoint,
        http_status: int | None,
        outcome: Literal["SUCCESS", "REJECTED", "UNAVAILABLE"],
        reason_code: DigikeyAttemptResult | Literal["UNSAFE_WIRE_LOGGING"],
        headers: httpx2.Headers | None = None,
        *,
        budget: RequestBudget | None = None,
    ) -> None:
        if budget is not None and reason_code != "UNSAFE_WIRE_LOGGING":
            budget.attempt_history[-1] = DigikeyAttemptEvidenceV1(
                operation=operation, http_status=http_status, result=reason_code
            )
        if self._diagnostics is None:
            return
        self._diagnostics(
            DigikeyDiagnosticV1(
                operation=operation,
                http_status=http_status,
                outcome=outcome,
                reason_code=reason_code,
                quota=None if headers is None else _quota_evidence(headers, operation),
            )
        )

    def _product_headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "X-DIGIKEY-Client-Id": self._settings.client_id.get_secret_value(),
            "X-DIGIKEY-Account-Id": self._settings.account_id.get_secret_value(),
            "X-DIGIKEY-Locale-Site": "US",
            "X-DIGIKEY-Locale-Language": "en",
            "X-DIGIKEY-Locale-Currency": "USD",
        }

    def _record_quota(
        self, headers: httpx2.Headers, budget: RequestBudget, operation: DigikeyEndpoint
    ) -> DigikeyQuotaEvidenceV1:
        evidence = _quota_evidence(headers, operation)
        budget.quota_observations.append(evidence)
        if evidence.rate_remaining == 0 or evidence.burst_remaining == 0:
            budget.quota_exhausted = True
            self._quota_exhausted = True
        return evidence

    def _send(
        self,
        method: Literal["GET", "POST"],
        path: str,
        *,
        operation: DigikeyEndpoint,
        budget: RequestBudget,
        headers: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[int, httpx2.Headers, bytes]:
        if _unsafe_wire_logging():
            self._emit(operation, None, "UNAVAILABLE", "UNSAFE_WIRE_LOGGING")
            raise DigikeyUnsafeWireLogging()
        http = self._get_http()
        if operation not in budget.attempted_endpoints:
            budget.attempted_endpoints.append(operation)
        budget.attempt_history.append(DigikeyAttemptEvidenceV1(operation=operation))
        status: int | None = None
        response_headers: httpx2.Headers | None = None
        result: tuple[int, httpx2.Headers, bytes] | None = None
        decided_failure: DigikeyClientError | None = None
        transport_failure: (
            tuple[
                DigikeyClientError,
                Literal["SUCCESS", "REJECTED", "UNAVAILABLE"],
                DigikeyAttemptResult,
            ]
            | None
        ) = None
        try:
            with http.stream(method, path, headers=headers, data=data, params=params) as response:
                status = response.status_code
                response_headers = response.headers
                budget.attempt_history[-1] = DigikeyAttemptEvidenceV1(
                    operation=operation, http_status=status
                )
                self._record_quota(response_headers, budget, operation)
                if status == 429:
                    budget.quota_exhausted = True
                    self._quota_exhausted = True
                if 300 <= status < 400:
                    self._emit(
                        operation,
                        status,
                        "REJECTED",
                        "REDIRECT_REJECTED",
                        response_headers,
                        budget=budget,
                    )
                    decided_failure = DigikeyRedirectRejected(status)
                elif status != 200:
                    # Never decode an error body: status and safe headers classify it.
                    result = (status, response_headers, b"")
                else:
                    declared = _content_length(response_headers)
                    if declared is not None and declared > MAX_RESPONSE_BODY_BYTES:
                        self._emit(
                            operation,
                            status,
                            "REJECTED",
                            "RESPONSE_TOO_LARGE",
                            response_headers,
                            budget=budget,
                        )
                        decided_failure = DigikeyResponseTooLarge(status)
                    else:
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in response.iter_bytes():
                            total += len(chunk)
                            if total > MAX_RESPONSE_BODY_BYTES:
                                self._emit(
                                    operation,
                                    status,
                                    "REJECTED",
                                    "RESPONSE_TOO_LARGE",
                                    response_headers,
                                    budget=budget,
                                )
                                decided_failure = DigikeyResponseTooLarge(status)
                                break
                            chunks.append(chunk)
                        if decided_failure is None:
                            result = (status, response_headers, b"".join(chunks))
        except httpx2.TimeoutException:
            if result is None and decided_failure is None:
                transport_failure = (DigikeyTimeout(status), "UNAVAILABLE", "TIMEOUT")
        except httpx2.DecodingError:
            if result is None and decided_failure is None:
                transport_failure = (DigikeyInvalidResponse(status), "REJECTED", "INVALID_RESPONSE")
        except UnicodeEncodeError:
            if result is None and decided_failure is None:
                transport_failure = (DigikeyInvalidResponse(status), "REJECTED", "INVALID_RESPONSE")
        except httpx2.RequestError:
            # A close/read error after a complete response decision must not mask
            # the already-latched status/quota outcome.
            if result is None and decided_failure is None:
                transport_failure = (
                    DigikeyUnavailable(status),
                    "UNAVAILABLE",
                    "TRANSPORT_UNAVAILABLE",
                )
        if decided_failure is not None:
            raise decided_failure.at_operation(operation)
        if transport_failure is not None:
            error, outcome, reason = transport_failure
            self._emit(operation, status, outcome, reason, response_headers, budget=budget)
            raise error.at_operation(operation)
        if result is None:
            self._emit(
                operation,
                status,
                "UNAVAILABLE",
                "TRANSPORT_UNAVAILABLE",
                response_headers,
                budget=budget,
            )
            raise DigikeyUnavailable(status).at_operation(operation)
        return result

    def _classify_failure(
        self,
        status: int,
        headers: httpx2.Headers,
        operation: DigikeyEndpoint,
        budget: RequestBudget,
    ) -> None:
        if status == 401:
            self._emit(operation, status, "REJECTED", "UNAUTHORIZED", headers, budget=budget)
            raise DigikeyUnauthorized().at_operation(operation)
        if status == 403:
            self._emit(operation, status, "REJECTED", "FORBIDDEN", headers, budget=budget)
            raise DigikeyForbidden().at_operation(operation)
        if status == 404:
            self._emit(operation, status, "REJECTED", "NOT_FOUND", headers, budget=budget)
            raise DigikeyNotFound().at_operation(operation)
        if status == 429:
            budget.quota_exhausted = True
            self._quota_exhausted = True
            self._emit(operation, status, "REJECTED", "RATE_LIMITED", headers, budget=budget)
            raise DigikeyRateLimited(_retry_after(headers)).at_operation(operation)
        self._emit(operation, status, "REJECTED", "UNEXPECTED_HTTP_STATUS", headers, budget=budget)
        raise DigikeyUnexpectedStatus(status).at_operation(operation)

    def _parse_json(self, body: bytes) -> object:
        decode_failure: DigikeyInvalidResponse | None = None
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            decode_failure = DigikeyInvalidResponse()
        if decode_failure is not None:
            raise decode_failure

        parse_failure: DigikeyInvalidResponse | None = None
        try:
            _check_json_depth(text)
            return json.loads(
                text,
                object_pairs_hook=_unique_mapping,
                parse_int=_parse_bounded_int,
                parse_float=_parse_bounded_decimal,
                parse_constant=_reject_constant,
            )
        except (RecursionError, ValueError, OverflowError):
            parse_failure = DigikeyInvalidResponse()
        if parse_failure is not None:
            raise parse_failure
        raise DigikeyInvalidResponse()  # pragma: no cover - defensive

    def _access_token(self, budget: RequestBudget) -> str:
        token = self._token
        if token is not None and self._clock() < token.expires_at:
            return token.value
        if self._quota_exhausted or budget.quota_exhausted:
            raise DigikeyQuotaExhausted()
        budget.consume_oauth()
        form = {
            "grant_type": "client_credentials",
            "client_id": self._settings.client_id.get_secret_value(),
            "client_secret": self._settings.client_secret.get_secret_value(),
        }
        request_start = self._clock()
        status, headers, body = self._send(
            "POST",
            TOKEN_PATH,
            operation="OAUTH2_TOKEN",
            budget=budget,
            headers={"Accept": "application/json"},
            data=form,
        )
        if status != 200:
            self._classify_failure(status, headers, "OAUTH2_TOKEN", budget)
        parse_failure: DigikeyInvalidResponse | None = None
        try:
            parsed = DigikeyTokenResponseV1.model_validate(self._parse_json(body))
        except (DigikeyInvalidResponse, ValidationError):
            parse_failure = DigikeyInvalidResponse(status)
        if parse_failure is not None:
            self._emit(
                "OAUTH2_TOKEN", status, "REJECTED", "INVALID_RESPONSE", headers, budget=budget
            )
            raise parse_failure.at_operation("OAUTH2_TOKEN")
        expires_in = parsed.expires_in
        if expires_in <= TOKEN_EXPIRY_SAFETY_SECONDS or expires_in > MAX_PROVIDER_INTEGER:
            self._emit(
                "OAUTH2_TOKEN", status, "REJECTED", "INVALID_RESPONSE", headers, budget=budget
            )
            raise DigikeyInvalidResponse(status).at_operation("OAUTH2_TOKEN")
        deadline = request_start + expires_in - TOKEN_EXPIRY_SAFETY_SECONDS
        if self._clock() >= deadline:
            self._emit(
                "OAUTH2_TOKEN", status, "REJECTED", "INVALID_RESPONSE", headers, budget=budget
            )
            raise DigikeyInvalidResponse(status).at_operation("OAUTH2_TOKEN")
        self._token = _AccessToken(
            value=parsed.access_token.get_secret_value(),
            expires_at=deadline,
        )
        self._emit("OAUTH2_TOKEN", status, "SUCCESS", "OK", headers, budget=budget)
        return self._token.value

    def _product_request(
        self,
        product_number: str,
        model: type[_ModelT],
        budget: RequestBudget,
        operation: Literal["PRODUCT_PRICING", "PRODUCT_DETAILS"],
        path_template: str,
        params: dict[str, str] | None = None,
    ) -> DigikeyResponse[_ModelT]:
        identifier = validate_product_number(product_number)
        if self._quota_exhausted or budget.quota_exhausted:
            raise DigikeyQuotaExhausted()
        path = path_template.format(product_number=quote(identifier, safe=""))
        budget.consume_product()
        token = self._access_token(budget)
        if self._quota_exhausted or budget.quota_exhausted:
            raise DigikeyQuotaExhausted()
        status, headers, body = self._send(
            "GET",
            path,
            operation=operation,
            budget=budget,
            headers=self._product_headers(token),
            params=params,
        )
        if status == 401:
            self._emit(operation, status, "REJECTED", "UNAUTHORIZED", headers, budget=budget)
            if self._quota_exhausted or budget.quota_exhausted:
                raise DigikeyQuotaExhausted()
            self._token = None
            budget.consume_retry()
            token = self._access_token(budget)
            if self._quota_exhausted or budget.quota_exhausted:
                raise DigikeyQuotaExhausted()
            status, headers, body = self._send(
                "GET",
                path,
                operation=operation,
                budget=budget,
                headers=self._product_headers(token),
                params=params,
            )
        if status != 200:
            self._classify_failure(status, headers, operation, budget)
        parse_failure: DigikeyInvalidResponse | None = None
        try:
            payload = model.model_validate(self._parse_json(body))
        except (DigikeyInvalidResponse, ValidationError):
            parse_failure = DigikeyInvalidResponse(status)
        if parse_failure is not None:
            self._emit(operation, status, "REJECTED", "INVALID_RESPONSE", headers, budget=budget)
            raise parse_failure.at_operation(operation)
        self._emit(operation, status, "SUCCESS", "OK", headers, budget=budget)
        return DigikeyResponse(status_code=status, payload=payload)

    def fetch_pricing(
        self,
        product_number: str,
        budget: RequestBudget | None = None,
    ) -> DigikeyResponse[DigikeyPricingResponseV1]:
        scope = budget if budget is not None else self.new_budget()
        return self._product_request(
            product_number,
            DigikeyPricingResponseV1,
            scope,
            "PRODUCT_PRICING",
            PRODUCT_PRICING_PATH,
            params={
                "limit": "10",
                "offset": "0",
                "inStock": "false",
                "excludeMarketplace": "false",
                "excludeTariff": "false",
            },
        )

    def fetch_product_details(
        self,
        product_number: str,
        budget: RequestBudget | None = None,
    ) -> DigikeyResponse[DigikeyProductDetailsResponseV1]:
        scope = budget if budget is not None else self.new_budget()
        return self._product_request(
            product_number,
            DigikeyProductDetailsResponseV1,
            scope,
            "PRODUCT_DETAILS",
            PRODUCT_DETAILS_PATH,
        )
