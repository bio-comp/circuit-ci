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
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from types import TracebackType
from typing import ClassVar, Generic, Literal, TypeVar
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, ValidationError

from .models import (
    DigikeyDiagnosticReason,
    DigikeyDiagnosticV1,
    DigikeyEndpoint,
    DigikeyPricingResponseV1,
    DigikeyProductDetailsResponseV1,
    DigikeyQuotaEvidenceV1,
    DigikeySettings,
    DigikeyTokenResponseV1,
)

DIGIKEY_ORIGIN = "https://api.digikey.com"
TOKEN_PATH = "/v1/oauth2/token"
PRODUCT_PRICING_PATH = "/products/v4/search/{product_number}/pricing"
PRODUCT_DETAILS_PATH = "/products/v4/search/{product_number}/productdetails"
MAX_RESPONSE_BODY_BYTES = 2 * 1024 * 1024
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


class DigikeyUnavailable(DigikeyClientError):
    """The provider could not be reached or the client is closed."""


class DigikeyInvalidResponse(DigikeyClientError):
    """The provider response was malformed or violated the consumed schema."""


class DigikeyUnexpectedStatus(DigikeyClientError):
    """The provider returned an unsupported HTTP status."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"unexpected DigiKey HTTP status {status_code}")
        self.status_code = status_code


class DigikeyRedirectRejected(DigikeyClientError):
    """The provider attempted an HTTP redirect, which is never followed."""


class DigikeyResponseTooLarge(DigikeyClientError):
    """The decoded provider response exceeded the bounded body size."""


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


@dataclass
class RequestBudget:
    """Per-requirement request accounting with no automatic retry policy.

    One requirement permits two normal product GETs, one additional product
    retry after HTTP 401 and two OAuth requests including any refresh. The
    maximums are fixed class constants, not caller-configurable fields.
    """

    product_requests: int = 0
    product_retries: int = 0
    oauth_requests: int = 0
    quota_exhausted: bool = False
    attempted_endpoints: list[DigikeyEndpoint] = field(default_factory=list)
    quota_observations: list[DigikeyQuotaEvidenceV1] = field(default_factory=list)

    MAX_PRODUCT_REQUESTS: ClassVar[int] = 2
    MAX_PRODUCT_RETRIES: ClassVar[int] = 1
    MAX_OAUTH_REQUESTS: ClassVar[int] = 2

    def consume_product(self) -> None:
        if self.product_requests >= self.MAX_PRODUCT_REQUESTS:
            raise DigikeyRequestBudgetExceeded()
        self.product_requests += 1

    def consume_retry(self) -> None:
        if self.product_retries >= self.MAX_PRODUCT_RETRIES:
            raise DigikeyRequestBudgetExceeded()
        self.product_retries += 1

    def consume_oauth(self) -> None:
        if self.oauth_requests >= self.MAX_OAUTH_REQUESTS:
            raise DigikeyRequestBudgetExceeded()
        self.oauth_requests += 1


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
        if transport is not None and live:
            raise ValueError("an injected transport and live access are mutually exclusive")
        if transport is not None and not isinstance(transport, httpx2.MockTransport):
            raise ValueError("only an httpx2.MockTransport may be injected")
        self._settings = settings
        self._transport = transport
        self._live = live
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
        self.close()

    def close(self) -> None:
        self._closed = True
        self._token = None
        http, self._http = self._http, None
        if http is not None:
            http.close()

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
        reason_code: DigikeyDiagnosticReason,
        headers: httpx2.Headers | None = None,
    ) -> None:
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

    def _note_quota(
        self, headers: httpx2.Headers, budget: RequestBudget, operation: DigikeyEndpoint
    ) -> None:
        evidence = _quota_evidence(headers, operation)
        budget.quota_observations.append(evidence)
        if evidence.rate_remaining == 0 or evidence.burst_remaining == 0:
            budget.quota_exhausted = True
            self._quota_exhausted = True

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
        try:
            with http.stream(method, path, headers=headers, data=data, params=params) as response:
                status = response.status_code
                response_headers = response.headers
                if 300 <= status < 400:
                    self._emit(operation, status, "REJECTED", "REDIRECT_REJECTED", response_headers)
                    raise DigikeyRedirectRejected()
                if status != 200:
                    # Never decode an error body: status and safe headers classify it.
                    return status, response_headers, b""
                declared = _content_length(response_headers)
                if declared is not None and declared > MAX_RESPONSE_BODY_BYTES:
                    self._emit(
                        operation, status, "REJECTED", "RESPONSE_TOO_LARGE", response_headers
                    )
                    raise DigikeyResponseTooLarge()
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE_BODY_BYTES:
                        self._emit(
                            operation, status, "REJECTED", "RESPONSE_TOO_LARGE", response_headers
                        )
                        raise DigikeyResponseTooLarge()
                    chunks.append(chunk)
        except httpx2.TimeoutException:
            self._emit(operation, None, "UNAVAILABLE", "TIMEOUT")
            raise DigikeyTimeout() from None
        except httpx2.DecodingError:
            self._emit(operation, None, "REJECTED", "INVALID_RESPONSE")
            raise DigikeyInvalidResponse() from None
        except httpx2.RequestError:
            self._emit(operation, None, "UNAVAILABLE", "TRANSPORT_UNAVAILABLE")
            raise DigikeyUnavailable() from None
        return status, response_headers, b"".join(chunks)

    def _classify_failure(
        self,
        status: int,
        headers: httpx2.Headers,
        operation: DigikeyEndpoint,
        budget: RequestBudget,
    ) -> None:
        if status == 401:
            self._emit(operation, status, "REJECTED", "UNAUTHORIZED", headers)
            raise DigikeyUnauthorized()
        if status == 403:
            self._emit(operation, status, "REJECTED", "FORBIDDEN", headers)
            raise DigikeyForbidden()
        if status == 404:
            self._emit(operation, status, "REJECTED", "NOT_FOUND", headers)
            raise DigikeyNotFound()
        if status == 429:
            budget.quota_exhausted = True
            self._quota_exhausted = True
            self._emit(operation, status, "REJECTED", "RATE_LIMITED", headers)
            raise DigikeyRateLimited(_retry_after(headers))
        self._emit(operation, status, "REJECTED", "UNEXPECTED_HTTP_STATUS", headers)
        raise DigikeyUnexpectedStatus(status)

    def _parse_json(self, body: bytes, operation: DigikeyEndpoint) -> object:
        try:
            text = body.decode("utf-8")
            return json.loads(
                text,
                object_pairs_hook=_unique_mapping,
                parse_float=Decimal,
                parse_constant=_reject_constant,
            )
        except (UnicodeDecodeError, ValueError):
            self._emit(operation, None, "REJECTED", "INVALID_RESPONSE")
            raise DigikeyInvalidResponse() from None

    def _access_token(self, budget: RequestBudget) -> str:
        token = self._token
        if token is not None and self._clock() < token.expires_at:
            return token.value
        budget.consume_oauth()
        form = {
            "grant_type": "client_credentials",
            "client_id": self._settings.client_id.get_secret_value(),
            "client_secret": self._settings.client_secret.get_secret_value(),
        }
        status, headers, body = self._send(
            "POST",
            TOKEN_PATH,
            operation="OAUTH2_TOKEN",
            budget=budget,
            headers={"Accept": "application/json"},
            data=form,
        )
        self._note_quota(headers, budget, "OAUTH2_TOKEN")
        if status != 200:
            self._classify_failure(status, headers, "OAUTH2_TOKEN", budget)
        try:
            parsed = DigikeyTokenResponseV1.model_validate(self._parse_json(body, "OAUTH2_TOKEN"))
        except ValidationError:
            self._emit("OAUTH2_TOKEN", status, "REJECTED", "INVALID_RESPONSE", headers)
            raise DigikeyInvalidResponse() from None
        if parsed.expires_in <= TOKEN_EXPIRY_SAFETY_SECONDS:
            self._emit("OAUTH2_TOKEN", status, "REJECTED", "INVALID_RESPONSE", headers)
            raise DigikeyInvalidResponse()
        self._token = _AccessToken(
            value=parsed.access_token.get_secret_value(),
            expires_at=self._clock() + parsed.expires_in - TOKEN_EXPIRY_SAFETY_SECONDS,
        )
        self._emit("OAUTH2_TOKEN", status, "SUCCESS", "OK", headers)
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
        self._note_quota(headers, budget, operation)
        if status == 401:
            self._emit(operation, status, "REJECTED", "UNAUTHORIZED", headers)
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
            self._note_quota(headers, budget, operation)
        if status != 200:
            self._classify_failure(status, headers, operation, budget)
        try:
            payload = model.model_validate(self._parse_json(body, operation))
        except ValidationError:
            self._emit(operation, status, "REJECTED", "INVALID_RESPONSE", headers)
            raise DigikeyInvalidResponse() from None
        self._emit(operation, status, "SUCCESS", "OK", headers)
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
