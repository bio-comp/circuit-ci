"""Strict DigiKey Product Information V4 models, settings and observations.

Provider wire models are closed over consumed fields but tolerate additive
unconsumed JSON members. Normalized request and observation models are strict
Circuit-CI state models. Settings never load a ``.env`` file implicitly, the
macOS Keychain loader is never invoked at import time, and credential values
are held in ``SecretStr`` fields with hidden validation inputs.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from ...core.schemas import NonblankText, StrictStateModel, UtcTimestamp
from ...core.sourcing import ExactIdentifier, InventoryGapV1, NonnegativeInt, Packaging

_CUT_TAPE_NAMES = frozenset({"Cut Tape", "Cut Tape (CT)"})
_SUPPORTED_LOCALE = ("US", "en", "USD")
_MAX_CATALOG_IDENTIFIER_LENGTH = 18
_FORBIDDEN_IDENTIFIER_CHARACTERS = frozenset("/\\?#%")


@dataclass(frozen=True)
class DigikeyCatalogIdentity:
    kind: Literal["VALID", "MISSING", "MALFORMED"]
    item_id: int | None = None


def parse_digikey_product_url(url: str | None) -> DigikeyCatalogIdentity:
    """Validate a DigiKey product-detail URL before accepting catalog evidence."""
    if url is None:
        return DigikeyCatalogIdentity("MISSING")
    if not isinstance(url, str):
        return DigikeyCatalogIdentity("MALFORMED")
    if url != url.strip() or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return DigikeyCatalogIdentity("MALFORMED")
    try:
        url.encode("utf-8")
    except UnicodeEncodeError:
        return DigikeyCatalogIdentity("MALFORMED")
    if "?" in url or "#" in url:
        return DigikeyCatalogIdentity("MALFORMED")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return DigikeyCatalogIdentity("MALFORMED")
    if (
        parsed.scheme != "https"
        or host not in ("www.digikey.com", "digikey.com")
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
    ):
        return DigikeyCatalogIdentity("MALFORMED")
    if ":" in parsed.netloc:
        return DigikeyCatalogIdentity("MALFORMED")
    raw_path = parsed.path
    if not raw_path.startswith("/") or "//" in raw_path or parsed.query or parsed.fragment:
        return DigikeyCatalogIdentity("MALFORMED")
    if "%" in raw_path:
        i = 0
        while i < len(raw_path):
            if raw_path[i] == "%":
                if i + 2 >= len(raw_path):
                    return DigikeyCatalogIdentity("MALFORMED")
                if not all(c in "0123456789ABCDEFabcdef" for c in raw_path[i + 1 : i + 3]):
                    return DigikeyCatalogIdentity("MALFORMED")
                escaped = int(raw_path[i + 1 : i + 3], 16)
                if escaped < 0x20 or escaped == 0x7F:
                    return DigikeyCatalogIdentity("MALFORMED")
                i += 3
                continue
            i += 1
    raw_segments = raw_path.split("/")
    if not raw_segments or raw_segments[0] != "":
        return DigikeyCatalogIdentity("MALFORMED")
    segments = raw_segments[1:]
    if len(segments) != 6 or any(segment == "" for segment in segments):
        return DigikeyCatalogIdentity("MALFORMED")
    if segments[0] != "product-detail":
        return DigikeyCatalogIdentity("MALFORMED")
    locale = segments[1]
    if locale != "en":
        return DigikeyCatalogIdentity("MALFORMED")
    for segment in segments:
        if segment in (".", ".."):
            return DigikeyCatalogIdentity("MALFORMED")
        upper = segment.upper()
        if "%2E" in upper or "%2F" in upper or "%5C" in upper or "%00" in upper:
            return DigikeyCatalogIdentity("MALFORMED")
        if "\\" in segment:
            return DigikeyCatalogIdentity("MALFORMED")
    catalog = segments[-1]
    if (
        len(catalog) > _MAX_CATALOG_IDENTIFIER_LENGTH
        or not catalog.isascii()
        or not catalog.isdigit()
    ):
        return DigikeyCatalogIdentity("MALFORMED")
    if len(catalog) > 1 and catalog.startswith("0"):
        return DigikeyCatalogIdentity("MALFORMED")
    item_id = int(catalog)
    if item_id <= 0:
        return DigikeyCatalogIdentity("MALFORMED")
    return DigikeyCatalogIdentity("VALID", item_id)


class DigikeyWireModel(BaseModel):
    """Provider wire schema: consumed fields are validated, extras ignored."""

    model_config = ConfigDict(
        extra="ignore",
        strict=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


class _NegativeZeroInt(int):
    """JSON integer -0: preserve lexical sign for monetary fields only."""


def _decimal_from_exact_int(value: object) -> object:
    """Keep JSON decimals exact: convert only an exact integer to Decimal.

    The client ingests JSON with ``parse_float=Decimal``. Binary floats and
    numeric strings are never silently converted here; strict validation
    rejects them instead.
    """
    if isinstance(value, _NegativeZeroInt):
        return Decimal("-0")
    if type(value) is int:
        return Decimal(value)
    return value


ExactDecimal = Annotated[Decimal, BeforeValidator(_decimal_from_exact_int)]
NonnegativeDecimal = Annotated[ExactDecimal, Field(ge=0)]
MAX_PROVIDER_INT32 = 2_147_483_647


def _reject_bool_int(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("boolean is not a valid integer field")
    return value


ProviderInt32 = Annotated[
    int, BeforeValidator(_reject_bool_int), Field(ge=0, le=MAX_PROVIDER_INT32)
]
PositiveProviderInt32 = Annotated[
    int, BeforeValidator(_reject_bool_int), Field(gt=0, le=MAX_PROVIDER_INT32)
]


class DigikeyManufacturerV1(DigikeyWireModel):
    Id: ProviderInt32 | None = Field(default=None)
    Name: str | None = None


class DigikeyDescriptionV1(DigikeyWireModel):
    ProductDescription: str | None = None
    DetailedDescription: str | None = None


class DigikeyPackageTypeV1(DigikeyWireModel):
    Id: ProviderInt32 | None = Field(default=None)
    Name: str | None = None


class DigikeySupplierV1(DigikeyWireModel):
    Id: ProviderInt32 | None = Field(default=None)
    Name: str | None = None


class DigikeyPriceBreakV1(DigikeyWireModel):
    BreakQuantity: PositiveProviderInt32
    UnitPrice: NonnegativeDecimal
    TotalPrice: NonnegativeDecimal | None = None


class DigikeyPricingVariationV1(DigikeyWireModel):
    DigiKeyProductNumber: str | None = None
    PackageType: DigikeyPackageTypeV1 | None = None
    QuantityAvailableforPackageType: ProviderInt32 | None = Field(default=None)
    MinimumOrderQuantity: ProviderInt32 | None = Field(default=None)
    MaxQuantityForDistribution: ProviderInt32 | None = Field(default=None)
    MarketPlace: bool | None = None
    StandardPricing: list[DigikeyPriceBreakV1] | None = None
    IsTariffActive: bool | None = None


class DigikeyProductPricingV1(DigikeyWireModel):
    ManufacturerProductNumber: str | None = None
    Manufacturer: DigikeyManufacturerV1 | None = None
    Description: DigikeyDescriptionV1 | None = None
    QuantityAvailable: ProviderInt32 | None = Field(default=None)
    ProductUrl: str | None = None
    IsDiscontinued: bool | None = None
    IsObsolete: bool | None = None
    IsEndOfLife: bool | None = None
    ManufacturerLeadWeeks: str | None = None
    OtherNames: list[str] | None = None
    ProductVariations: list[DigikeyPricingVariationV1] | None = None


class DigikeyFiltersV1(DigikeyWireModel):
    IsInStock: bool | None = None
    ExcludeMarketplace: bool | None = None
    ExcludeTariff: bool | None = None


class DigikeySearchLocaleV1(DigikeyWireModel):
    Site: str | None = None
    Language: str | None = None
    Currency: str | None = None


class DigikeySettingsUsedV1(DigikeyWireModel):
    SearchLocale: DigikeySearchLocaleV1 | None = None
    Filters: DigikeyFiltersV1 | None = None


class DigikeyPricingResponseV1(DigikeyWireModel):
    ProductPricings: list[DigikeyProductPricingV1]
    ProductsCount: ProviderInt32 | None = Field(default=None)
    SettingsUsed: DigikeySettingsUsedV1 | None = None


class DigikeyProductStatusV1(DigikeyWireModel):
    Id: ProviderInt32 | None = Field(default=None)
    Status: str | None = None


class DigikeyProductVariationV1(DigikeyWireModel):
    DigiKeyProductNumber: str | None = None
    PackageType: DigikeyPackageTypeV1 | None = None
    StandardPricing: list[DigikeyPriceBreakV1] | None = None
    MarketPlace: bool | None = None
    TariffActive: bool | None = None
    Supplier: DigikeySupplierV1 | None = None
    QuantityAvailableforPackageType: ProviderInt32 | None = Field(default=None)
    MaxQuantityForDistribution: ProviderInt32 | None = Field(default=None)
    MinimumOrderQuantity: ProviderInt32 | None = Field(default=None)
    StandardPackage: ProviderInt32 | None = Field(default=None)


class DigikeyProductV1(DigikeyWireModel):
    ManufacturerProductNumber: str | None = None
    Manufacturer: DigikeyManufacturerV1 | None = None
    ProductUrl: str | None = None
    DatasheetUrl: str | None = None
    ManufacturerLeadWeeks: str | None = None
    OtherNames: list[str] | None = None
    ProductStatus: DigikeyProductStatusV1 | None = None
    ProductVariations: list[DigikeyProductVariationV1] | None = None
    Discontinued: bool | None = None
    EndOfLife: bool | None = None


class DigikeyProductDetailsResponseV1(DigikeyWireModel):
    SearchLocaleUsed: DigikeySearchLocaleV1 | None = None
    Product: DigikeyProductV1


def _token_characters(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if not raw:
        raise ValueError("access token must be nonempty")
    for character in raw:
        code = ord(character)
        if character.isspace() or code < 0x20 or code == 0x7F or code > 0x7E:
            raise ValueError("access token must be printable ASCII without whitespace")
    return value


class DigikeyTokenResponseV1(DigikeyWireModel):
    access_token: SecretStr
    token_type: str
    expires_in: PositiveProviderInt32

    @field_validator("access_token")
    @classmethod
    def _nonempty_token(cls, value: SecretStr) -> SecretStr:
        return _token_characters(value)

    @field_validator("token_type")
    @classmethod
    def _bearer_type(cls, value: str) -> str:
        # RFC 6749 section 7.1 makes the token type case insensitive; the
        # normalized evidence records the documented spelling.
        if value.lower() != "bearer":
            raise ValueError("unsupported token type")
        return "Bearer"


KEYCHAIN_SERVICES: tuple[tuple[str, str], ...] = (
    ("client_id", "circuit-ci.digikey.production.client-id"),
    ("client_secret", "circuit-ci.digikey.production.client-secret"),
    ("account_id", "circuit-ci.digikey.production.account-id"),
)
SECURITY_BINARY = "/usr/bin/security"
KEYCHAIN_TIMEOUT_SECONDS = 5.0
KeychainRunner = Callable[..., subprocess.CompletedProcess[str]]


class DigikeyCredentialError(RuntimeError):
    """Sanitized failure to obtain caller-authorized DigiKey configuration."""


def _require_credential(value: SecretStr, *, header_value: bool) -> SecretStr:
    raw = value.get_secret_value()
    if not raw or raw != raw.strip():
        raise ValueError("credential must be nonempty without surrounding whitespace")
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("credential must be UTF-8 encodable")
    for character in raw:
        code = ord(character)
        if code < 0x20 or code == 0x7F:
            raise ValueError("credential must not contain control characters")
        if header_value and code > 0x7E:
            raise ValueError("credential must be ASCII-compatible for HTTP headers")
    return value


@dataclass(frozen=True)
class _CredentialSnapshot:
    """Validated transport configuration, detached from caller-owned settings."""

    client_id: SecretStr
    client_secret: SecretStr
    account_id: SecretStr


class DigikeySettings(BaseSettings):
    """Caller-supplied DigiKey configuration from ``CCI_DIGIKEY_*`` variables.

    No ``.env`` file is loaded automatically. Explicit construction arguments
    take precedence over the environment. Every credential is a ``SecretStr``
    and invalid configuration raises a fixed, sanitized
    :class:`DigikeyCredentialError` instead of rendering raw inputs.
    """

    model_config = SettingsConfigDict(
        env_prefix="CCI_DIGIKEY_",
        env_file=None,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    client_id: SecretStr
    client_secret: SecretStr
    account_id: SecretStr

    def __init__(self, **values: Any) -> None:
        # Settings input is genuinely opaque (environment strings or explicit
        # caller values) until Pydantic validates it; raw inputs are never
        # rendered because failures are translated to a fixed message.
        failure: DigikeyCredentialError | None = None
        try:
            super().__init__(**values)
        except ValidationError:
            failure = DigikeyCredentialError("invalid DigiKey credential configuration")
        if failure is not None:
            raise failure

    @field_validator("client_id")
    @classmethod
    def _client_id(cls, value: SecretStr) -> SecretStr:
        return _require_credential(value, header_value=True)

    @field_validator("account_id")
    @classmethod
    def _account_id(cls, value: SecretStr) -> SecretStr:
        return _require_credential(value, header_value=True)

    @field_validator("client_secret")
    @classmethod
    def _client_secret(cls, value: SecretStr) -> SecretStr:
        return _require_credential(value, header_value=False)

    def validated_snapshot(self) -> _CredentialSnapshot:
        """Revalidate explicit settings without consulting environment or Keychain."""
        snapshot: _CredentialSnapshot | None = None
        try:
            values = (self.client_id, self.client_secret, self.account_id)
            if not all(isinstance(value, SecretStr) for value in values):
                raise ValueError("invalid credential representation")
            snapshot = _CredentialSnapshot(
                SecretStr(
                    _require_credential(self.client_id, header_value=True).get_secret_value()
                ),
                SecretStr(
                    _require_credential(self.client_secret, header_value=False).get_secret_value()
                ),
                SecretStr(
                    _require_credential(self.account_id, header_value=True).get_secret_value()
                ),
            )
        except (AttributeError, TypeError, ValueError):
            pass
        if snapshot is None:
            raise DigikeyCredentialError("invalid DigiKey credential configuration")
        return snapshot


def load_keychain_settings(
    *,
    allow_keychain_access: bool = False,
    runner: KeychainRunner | None = None,
) -> DigikeySettings:
    """Read DigiKey configuration from the macOS Keychain on explicit request.

    This function never runs on import or during ordinary tests. Callers must
    opt in, and the executed ``/usr/bin/security`` command is injectable so the
    behavior can be tested from synthetic subprocess results alone. Retrieved
    values are returned only inside the settings object; they are never
    printed or persisted elsewhere.
    """
    if not isinstance(allow_keychain_access, bool):
        raise TypeError("allow_keychain_access must be an explicit bool")
    if allow_keychain_access is not True:
        raise DigikeyCredentialError("explicit Keychain access opt-in is required")
    execute = runner if runner is not None else subprocess.run
    values: dict[str, str] = {}
    for field_name, service in KEYCHAIN_SERVICES:
        command = (SECURITY_BINARY, "find-generic-password", "-s", service, "-w")
        failure: DigikeyCredentialError | None = None
        completed: subprocess.CompletedProcess[str] | None = None
        try:
            completed = execute(
                command,
                capture_output=True,
                text=True,
                timeout=KEYCHAIN_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            failure = DigikeyCredentialError(f"Keychain lookup failed for {service}")
        if failure is not None:
            raise failure
        assert completed is not None
        if completed.returncode != 0:
            raise DigikeyCredentialError(f"Keychain lookup failed for {service}")
        value = completed.stdout.rstrip("\r\n")
        if not value.strip():
            raise DigikeyCredentialError(f"Keychain lookup returned no value for {service}")
        values[field_name] = value
    return DigikeySettings(
        client_id=values["client_id"],
        client_secret=values["client_secret"],
        account_id=values["account_id"],
    )


DigikeyEndpoint = Literal["OAUTH2_TOKEN", "PRODUCT_PRICING", "PRODUCT_DETAILS"]

DigikeyOutcome = Literal[
    "NOT_NEEDED",
    "MATCHED",
    "NO_MATCH",
    "MISMATCH",
    "AMBIGUOUS",
    "HOLD",
    "CONFLICT",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "NOT_FOUND",
    "RATE_LIMITED",
    "TIMEOUT",
    "UNAVAILABLE",
    "INVALID_RESPONSE",
    "UNEXPECTED_STATUS",
    "REDIRECT_REJECTED",
    "RESPONSE_TOO_LARGE",
    "QUOTA_EXHAUSTED",
]

DigikeyReasonCode = Literal[
    "PACKAGING_UNSUPPORTED",
    "EMPTY_SEARCH",
    "NO_ELIGIBLE_VARIATION",
    "MULTIPLE_ELIGIBLE_VARIATIONS",
    "MANUFACTURER_MISMATCH",
    "MANUFACTURER_MISSING",
    "MPN_MISMATCH",
    "MPN_MISSING",
    "PACKAGING_MISMATCH",
    "PACKAGING_MISSING",
    "CURRENT_SKU_MISSING",
    "INVALID_SKU",
    "REQUIRED_SKU_MISMATCH",
    "LOCALE_MISMATCH",
    "LOCALE_UNKNOWN",
    "APPLIED_FILTER_CONFLICT",
    "APPLIED_FILTER_UNKNOWN",
    "TARIFF_FILTER_UNKNOWN",
    "COVERAGE_LIMITED",
    "COVERAGE_UNKNOWN",
    "CATALOG_IDENTITY_MISMATCH",
    "CATALOG_IDENTITY_UNKNOWN",
    "CATALOG_IDENTITY_MALFORMED",
    "SKU_DISAGREEMENT",
    "DETAILS_NOT_FOUND",
    "DETAILS_PACKAGE_DISAGREEMENT",
    "DETAILS_MANUFACTURER_MISMATCH",
    "DETAILS_MPN_MISMATCH",
    "DETAILS_LOCALE_MISMATCH",
    "DETAILS_LOCALE_UNKNOWN",
    "DETAILS_SKU_AMBIGUOUS",
    "LIFECYCLE_CONFLICT",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "NOT_FOUND",
    "RATE_LIMITED",
    "TIMEOUT",
    "TRANSPORT_UNAVAILABLE",
    "INVALID_RESPONSE",
    "UNEXPECTED_HTTP_STATUS",
    "REDIRECT_REJECTED",
    "RESPONSE_TOO_LARGE",
    "QUOTA_EXHAUSTED",
    "REQUEST_BUDGET_EXHAUSTED",
    "LIVE_ACCESS_NOT_ENABLED",
    "INVALID_IDENTIFIER",
    "UNSAFE_WIRE_LOGGING",
    "UNKNOWN_QUANTITY",
    "UNKNOWN_MOQ",
    "UNKNOWN_PRICE",
    "UNKNOWN_DELIVERY",
    "UNKNOWN_SHIPPING",
    "UNKNOWN_LANDED_COST",
    "UNKNOWN_ORDER_INCREMENT",
    "ZERO_QUANTITY_AVAILABLE",
]

# The pricing decision is distinct from the final outcome: a negative
# decision can become HOLD for incomplete search evidence, and an eligible
# decision can be followed by an operational or semantic failure.
DigikeyPricingSelection = Literal[
    "NOT_EVALUATED", "NO_MATCH", "MISMATCH", "AMBIGUOUS", "HOLD", "CONFLICT", "ELIGIBLE"
]

DigikeyDiagnosticReason = DigikeyReasonCode | Literal["OK"]

DigikeyCoverageLimitation = Literal[
    "PRICING_TRUNCATED",
    "PRICING_COUNT_UNKNOWN",
    "APPLIED_FILTERS_UNKNOWN",
    "TARIFF_FILTER_UNKNOWN",
    "PRICING_LOCALE_UNUSABLE",
    "DETAILS_LOCALE_UNUSABLE",
    "PRODUCT_URL_UNUSABLE",
    "DATASHEET_URL_UNUSABLE",
    "NO_PAGINATION",
]


class DigikeyFilterSetV1(StrictStateModel):
    """Requested or applied search filters; ``None`` means not echoed."""

    is_in_stock: bool | None = None
    exclude_marketplace: bool | None = None
    exclude_tariff: bool | None = None


def _reject_duplicate_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON mapping key: {key!r}")
        result[key] = value
    return result


_MAX_NUMERIC_MANTISSA_DIGITS = 128
_MAX_NUMERIC_EXPONENT_ABS = 128


def _require_normalized_decimal(value: Decimal) -> Decimal:
    """Bound the exact coefficient and exponent without rounding or rescaling."""
    if not value.is_finite():
        raise ValueError("decimal must be finite")
    components = value.as_tuple()
    if len(components.digits) > _MAX_NUMERIC_MANTISSA_DIGITS:
        raise ValueError("normalized mantissa too large")
    exponent_bound = _MAX_NUMERIC_EXPONENT_ABS + _MAX_NUMERIC_MANTISSA_DIGITS
    if (
        not isinstance(components.exponent, int)
        or abs(components.exponent) > exponent_bound
        or abs(value.adjusted()) > exponent_bound
    ):
        raise ValueError("normalized exponent too large")
    return value


def _parse_canonical_decimal_string(value: str) -> Decimal:
    match = re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value)
    if not match:
        raise ValueError("decimal string must be a canonical finite decimal")
    try:
        decimal = Decimal(value)
    except InvalidOperation:
        raise ValueError("invalid decimal string") from None
    return _require_normalized_decimal(decimal)


def _coerce_price_tier_money(data: object) -> None:
    if not isinstance(data, dict):
        return
    for key in ("unit_price", "total_price"):
        value = data.get(key)
        if isinstance(value, str):
            data[key] = _parse_canonical_decimal_string(value)


def _coerce_observation_money(data: object) -> None:
    if not isinstance(data, dict):
        return
    pricing = data.get("standard_pricing")
    if isinstance(pricing, list):
        for tier in pricing:
            _coerce_price_tier_money(tier)


class DigikeyPriceTierV1(StrictStateModel):
    break_quantity: PositiveProviderInt32
    unit_price: Annotated[Decimal, Field(ge=0)]
    total_price: Annotated[Decimal, Field(ge=0)] | None = None

    @field_validator("unit_price", "total_price")
    @classmethod
    def _bounded_money(cls, value: Decimal | None) -> Decimal | None:
        return None if value is None else _require_normalized_decimal(value)

    @classmethod
    def model_validate_json(
        cls,
        json_data: str | bytes | bytearray,
        *,
        strict: bool | None = None,
        context: Any = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
        extra: Literal["allow", "ignore", "forbid"] | None = None,
    ) -> "DigikeyPriceTierV1":
        if strict is False:
            raise ValueError("strict JSON validation cannot be disabled")
        if extra not in (None, "forbid"):
            raise ValueError("extra fields are forbidden")
        raw = json_data.decode("utf-8") if isinstance(json_data, (bytes, bytearray)) else json_data
        data = json.loads(raw, object_pairs_hook=_reject_duplicate_pairs)
        _coerce_price_tier_money(data)
        if by_alias is not None or by_name is not None:
            return cls.model_validate(
                data, strict=True, context=context, by_alias=by_alias, by_name=by_name
            )
        return cls.model_validate(data, strict=True, context=context)


class DigikeyQuotaEvidenceV1(StrictStateModel):
    """Only documented quota fields from one observed provider response."""

    operation: DigikeyEndpoint
    rate_limit: ProviderInt32 | None = None
    rate_remaining: ProviderInt32 | None = None
    burst_limit: ProviderInt32 | None = None
    burst_remaining: ProviderInt32 | None = None
    retry_after: ProviderInt32 | None = None


DigikeyAttemptResult = Literal[
    "OK",
    "UNAUTHORIZED",
    "FORBIDDEN",
    "NOT_FOUND",
    "RATE_LIMITED",
    "TIMEOUT",
    "TRANSPORT_UNAVAILABLE",
    "INVALID_RESPONSE",
    "UNEXPECTED_HTTP_STATUS",
    "REDIRECT_REJECTED",
    "RESPONSE_TOO_LARGE",
]

_ATTEMPT_STATUS = {
    "OK": 200,
    "UNAUTHORIZED": 401,
    "FORBIDDEN": 403,
    "NOT_FOUND": 404,
    "RATE_LIMITED": 429,
    "RESPONSE_TOO_LARGE": 200,
}

_ATTEMPT_OUTCOME: dict[DigikeyAttemptResult, DigikeyOutcome] = {
    "UNAUTHORIZED": "UNAUTHORIZED",
    "FORBIDDEN": "FORBIDDEN",
    "NOT_FOUND": "NOT_FOUND",
    "RATE_LIMITED": "RATE_LIMITED",
    "TIMEOUT": "TIMEOUT",
    "TRANSPORT_UNAVAILABLE": "UNAVAILABLE",
    "INVALID_RESPONSE": "INVALID_RESPONSE",
    "UNEXPECTED_HTTP_STATUS": "UNEXPECTED_STATUS",
    "REDIRECT_REJECTED": "REDIRECT_REJECTED",
    "RESPONSE_TOO_LARGE": "RESPONSE_TOO_LARGE",
}


class DigikeyAttemptEvidenceV1(StrictStateModel):
    """One actual attempt, including pre-header failure and consumed-body validation.

    Quota values stay in quota_evidence, positionally paired with attempts
    that received headers. This preserves identical headers on distinct retries.
    Result is unset only while the internal attempt is in progress.
    """

    operation: DigikeyEndpoint
    http_status: int | None = None
    result: DigikeyAttemptResult | None = None

    @property
    def payload_validated(self) -> bool:
        return self.result == "OK"

    @model_validator(mode="after")
    def _result_status(self) -> Self:
        result, status = self.result, self.http_status
        if result in _ATTEMPT_STATUS and _ATTEMPT_STATUS[result] != status:
            raise ValueError("attempt result disagrees with its HTTP status")
        if result == "REDIRECT_REJECTED" and (status is None or not 300 <= status < 400):
            raise ValueError("redirect attempt requires a redirect response")
        if result == "UNEXPECTED_HTTP_STATUS" and (
            status is None or status in {200, 401, 403, 404, 429} or 300 <= status < 400
        ):
            raise ValueError("unclassified attempt requires an unexpected HTTP status")
        if result in {"TIMEOUT", "TRANSPORT_UNAVAILABLE", "INVALID_RESPONSE"} and status not in (
            None,
            200,
        ):
            raise ValueError("body or transport failure cannot claim a classified HTTP status")
        return self


@dataclass(frozen=True)
class _AttemptHistory:
    completed: set[DigikeyEndpoint]
    last_was_retry: bool
    quota_latched: bool
    retry_used: bool
    oauth_count: int


class DigikeyGapRequestV1(StrictStateModel):
    """One uncovered inventory requirement and optional exact SKU constraints."""

    request_version: Literal["v1"]
    gap: InventoryGapV1
    requested_packaging: Packaging
    required_current_sku: ExactIdentifier | None = None
    historical_sku_hint: ExactIdentifier | None = None


class DigikeyDiagnosticV1(StrictStateModel):
    """Sanitized operational event; never carries payloads or credentials."""

    operation: DigikeyEndpoint
    http_status: int | None = None
    outcome: Literal["SUCCESS", "REJECTED", "UNAVAILABLE"]
    reason_code: DigikeyDiagnosticReason
    quota: DigikeyQuotaEvidenceV1 | None = None


_MATCH_INCOMPATIBLE_REASONS = frozenset(
    {
        "APPLIED_FILTER_CONFLICT",
        "CATALOG_IDENTITY_MALFORMED",
        "CATALOG_IDENTITY_MISMATCH",
        "CATALOG_IDENTITY_UNKNOWN",
        "COVERAGE_LIMITED",
        "COVERAGE_UNKNOWN",
        "CURRENT_SKU_MISSING",
        "DETAILS_LOCALE_MISMATCH",
        "DETAILS_LOCALE_UNKNOWN",
        "DETAILS_MANUFACTURER_MISMATCH",
        "DETAILS_MPN_MISMATCH",
        "DETAILS_NOT_FOUND",
        "DETAILS_PACKAGE_DISAGREEMENT",
        "DETAILS_SKU_AMBIGUOUS",
        "EMPTY_SEARCH",
        "FORBIDDEN",
        "INVALID_IDENTIFIER",
        "INVALID_RESPONSE",
        "INVALID_SKU",
        "LIFECYCLE_CONFLICT",
        "LIVE_ACCESS_NOT_ENABLED",
        "LOCALE_MISMATCH",
        "LOCALE_UNKNOWN",
        "MANUFACTURER_MISMATCH",
        "MANUFACTURER_MISSING",
        "MPN_MISMATCH",
        "MPN_MISSING",
        "MULTIPLE_ELIGIBLE_VARIATIONS",
        "NO_ELIGIBLE_VARIATION",
        "NOT_FOUND",
        "PACKAGING_MISMATCH",
        "PACKAGING_MISSING",
        "PACKAGING_UNSUPPORTED",
        "QUOTA_EXHAUSTED",
        "RATE_LIMITED",
        "REDIRECT_REJECTED",
        "REQUIRED_SKU_MISMATCH",
        "REQUEST_BUDGET_EXHAUSTED",
        "RESPONSE_TOO_LARGE",
        "SKU_DISAGREEMENT",
        "TIMEOUT",
        "TRANSPORT_UNAVAILABLE",
        "UNAUTHORIZED",
        "UNEXPECTED_HTTP_STATUS",
        "UNSAFE_WIRE_LOGGING",
    }
)

_FAILURE_OUTCOMES = {
    "UNAUTHORIZED",
    "FORBIDDEN",
    "NOT_FOUND",
    "RATE_LIMITED",
    "TIMEOUT",
    "UNAVAILABLE",
    "INVALID_RESPONSE",
    "UNEXPECTED_STATUS",
    "REDIRECT_REJECTED",
    "RESPONSE_TOO_LARGE",
    "QUOTA_EXHAUSTED",
}

_NEGATIVE_OUTCOMES = {"NO_MATCH", "MISMATCH"}

# Field ownership follows the resolution lifecycle; the same groups apply
# to every outcome, including partial and failed observations.
_DETAILS_LIFECYCLE_FIELDS = (
    "lifecycle_status",
    "product_discontinued",
    "product_end_of_life",
    "pricing_is_discontinued",
    "pricing_is_obsolete",
    "pricing_is_end_of_life",
)
_DETAILS_VARIANT_FIELDS = (
    "selected_current_sku",
    "packaging_name",
    "packaging",
    "supplier_name",
    "observed_manufacturer",
    "observed_mpn",
    "marketplace",
    "tariff_active",
    "available_quantity",
    "standard_package_quantity",
    "minimum_order_quantity",
    "max_distribution_quantity",
    "manufacturer_lead_weeks",
    "datasheet_url",
)


_FAILURE_REASON_REQUIRED: dict[str, set[str]] = {
    "UNAUTHORIZED": {"UNAUTHORIZED"},
    "FORBIDDEN": {"FORBIDDEN"},
    "NOT_FOUND": {"NOT_FOUND", "DETAILS_NOT_FOUND"},
    "RATE_LIMITED": {"RATE_LIMITED"},
    "TIMEOUT": {"TIMEOUT"},
    "UNAVAILABLE": {"TRANSPORT_UNAVAILABLE", "LIVE_ACCESS_NOT_ENABLED", "UNSAFE_WIRE_LOGGING"},
    "INVALID_RESPONSE": {"INVALID_RESPONSE"},
    "UNEXPECTED_STATUS": {"UNEXPECTED_HTTP_STATUS"},
    "REDIRECT_REJECTED": {"REDIRECT_REJECTED"},
    "RESPONSE_TOO_LARGE": {"RESPONSE_TOO_LARGE"},
    "QUOTA_EXHAUSTED": {"QUOTA_EXHAUSTED"},
}


def _is_valid_product_number(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if not value or value != value.strip() or len(value) > 200:
        return False
    if value in (".", ".."):
        return False
    if _FORBIDDEN_IDENTIFIER_CHARACTERS & set(value):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    return True


_PRICING_CONTEXT_REASONS = frozenset(
    {
        "APPLIED_FILTER_CONFLICT",
        "APPLIED_FILTER_UNKNOWN",
        "TARIFF_FILTER_UNKNOWN",
        "COVERAGE_LIMITED",
        "COVERAGE_UNKNOWN",
    }
)
_SELECTED_LIMITATION_REASONS = frozenset(
    {
        "UNKNOWN_QUANTITY",
        "ZERO_QUANTITY_AVAILABLE",
        "UNKNOWN_MOQ",
        "UNKNOWN_PRICE",
        "UNKNOWN_DELIVERY",
        "UNKNOWN_SHIPPING",
        "UNKNOWN_LANDED_COST",
        "UNKNOWN_ORDER_INCREMENT",
    }
)


def selected_variant_outcome(
    coverage: Literal["COMPLETE", "LIMITED", "UNKNOWN"], applied: DigikeyFilterSetV1
) -> Literal["MATCHED", "HOLD"]:
    """The fixed unfiltered query permits a selected match only without conflicts."""
    if coverage != "COMPLETE" or any(
        value is True
        for value in (applied.is_in_stock, applied.exclude_marketplace, applied.exclude_tariff)
    ):
        return "HOLD"
    return "MATCHED"


_PRICING_MISMATCH_REASONS = frozenset(
    {
        "MANUFACTURER_MISMATCH",
        "MPN_MISMATCH",
        "PACKAGING_MISMATCH",
        "REQUIRED_SKU_MISMATCH",
    }
)
_PRICING_IDENTITY_REASONS = frozenset(
    {
        "MANUFACTURER_MISMATCH",
        "MANUFACTURER_MISSING",
        "MPN_MISMATCH",
        "MPN_MISSING",
    }
)
_PRICING_CONFLICT_REASONS = frozenset(
    {
        "MANUFACTURER_MISMATCH",
        "MPN_MISMATCH",
        "PACKAGING_MISMATCH",
        "CATALOG_IDENTITY_MALFORMED",
        "CATALOG_IDENTITY_MISMATCH",
    }
)
_PRICING_VARIATION_REJECTION_REASONS = frozenset(
    {
        "PACKAGING_MISMATCH",
        "PACKAGING_MISSING",
        "CURRENT_SKU_MISSING",
        "INVALID_SKU",
        "REQUIRED_SKU_MISMATCH",
    }
)
_PRICING_SELECTION_REASONS: dict[DigikeyPricingSelection, frozenset[str]] = {
    "NOT_EVALUATED": frozenset(),
    "NO_MATCH": frozenset({"EMPTY_SEARCH"}),
    "MISMATCH": _PRICING_MISMATCH_REASONS | _PRICING_IDENTITY_REASONS,
    "AMBIGUOUS": frozenset({"MULTIPLE_ELIGIBLE_VARIATIONS"}),
    "HOLD": _PRICING_IDENTITY_REASONS
    | _PRICING_VARIATION_REJECTION_REASONS
    | frozenset({"NO_ELIGIBLE_VARIATION"}),
    "CONFLICT": _PRICING_CONFLICT_REASONS,
    "ELIGIBLE": frozenset(),
}
_DETAILS_SKU_CARDINALITY_REASONS = frozenset(
    {"SKU_DISAGREEMENT", "DETAILS_SKU_AMBIGUOUS", "DETAILS_PACKAGE_DISAGREEMENT"}
)
_DETAILS_CONFLICT_REASONS = _DETAILS_SKU_CARDINALITY_REASONS | frozenset(
    {"DETAILS_MANUFACTURER_MISMATCH", "DETAILS_MPN_MISMATCH", "CATALOG_IDENTITY_MISMATCH"}
)
_DETAILS_LOCALE_REASONS = frozenset({"DETAILS_LOCALE_MISMATCH", "DETAILS_LOCALE_UNKNOWN"})
_DETAILS_PARTIAL_REASONS = _DETAILS_LOCALE_REASONS | frozenset(
    {
        "CATALOG_IDENTITY_MALFORMED",
        "CATALOG_IDENTITY_UNKNOWN",
        "LIFECYCLE_CONFLICT",
    }
)
_LOCAL_HOLD_REASONS = frozenset(
    {
        "PACKAGING_UNSUPPORTED",
        "INVALID_IDENTIFIER",
        "REQUEST_BUDGET_EXHAUSTED",
    }
)


class DigikeyObservationV1(StrictStateModel):
    """Observed supplier information for one gap; not a procurement verdict.

    The observation preserves exact provider evidence and its limitations. It
    never establishes engineering feasibility, physical fit, delivered cost or
    live procurement qualification. A caller-constructed instance is an
    unauthenticated record, never independently authenticated evidence.
    """

    observation_version: Literal["v1"] = "v1"
    outcome: DigikeyOutcome
    reasons: list[DigikeyReasonCode] = Field(default_factory=list)
    requirement_id: ExactIdentifier
    uncovered_qty: NonnegativeInt
    manufacturer: ExactIdentifier
    mpn: ExactIdentifier
    requested_packaging: Packaging
    required_current_sku: ExactIdentifier | None = None
    historical_sku_hint: ExactIdentifier | None = None
    historical_alias_evidence: Literal["OBSERVED", "NOT_OBSERVED", "UNKNOWN"] = "UNKNOWN"
    historical_alias_population_inspected: bool = False
    pricing_selection: DigikeyPricingSelection = "NOT_EVALUATED"
    pricing_exact_identity_count: Annotated[int, Field(ge=0, le=10)] | None = None
    selected_current_sku: ExactIdentifier | None = None
    details_requested_sku: ExactIdentifier | None = None
    packaging_name: NonblankText | None = None
    packaging: Literal["CUT_TAPE"] | None = None
    provider: Literal["DigiKey"] = "DigiKey"
    supplier_name: NonblankText | None = None
    observed_manufacturer: NonblankText | None = None
    observed_mpn: NonblankText | None = None
    marketplace: bool | None = None
    tariff_active: bool | None = None
    region: NonblankText | None = None
    language: NonblankText | None = None
    currency: NonblankText | None = None
    available_quantity: ProviderInt32 | None = None
    standard_package_quantity: ProviderInt32 | None = None
    minimum_order_quantity: ProviderInt32 | None = None
    max_distribution_quantity: ProviderInt32 | None = None
    standard_pricing: list[DigikeyPriceTierV1] = Field(default_factory=list)
    lifecycle_status: NonblankText | None = None
    product_discontinued: bool | None = None
    product_end_of_life: bool | None = None
    pricing_is_discontinued: bool | None = None
    pricing_is_obsolete: bool | None = None
    pricing_is_end_of_life: bool | None = None
    manufacturer_lead_weeks: NonblankText | None = None
    product_url: NonblankText | None = None
    datasheet_url: NonblankText | None = None
    catalog_identity: Literal["CONFIRMED", "UNKNOWN", "MALFORMED", "MISMATCH"] = "UNKNOWN"
    catalog_item_id: int | None = Field(default=None, ge=0)
    requested_filters: DigikeyFilterSetV1 = Field(default_factory=DigikeyFilterSetV1)
    applied_filters: DigikeyFilterSetV1 = Field(default_factory=DigikeyFilterSetV1)
    coverage: Literal["COMPLETE", "LIMITED", "UNKNOWN"] = "UNKNOWN"
    coverage_limitations: list[DigikeyCoverageLimitation] = Field(default_factory=list)
    endpoint_provenance: list[DigikeyEndpoint] = Field(default_factory=list)
    attempt_history: list[DigikeyAttemptEvidenceV1] = Field(default_factory=list)
    quota_evidence: list[DigikeyQuotaEvidenceV1] = Field(default_factory=list)
    transport_mode: Literal["MOCK", "LIVE", "OFFLINE"]
    http_status: int | None = None
    retry_after_seconds: ProviderInt32 | None = None
    observed_at: UtcTimestamp

    # Explicitly unobserved evidence: never inferred from MOQ, packaging or
    # generic manufacturer lead time.
    committed_delivery_date: Literal[None] = None
    shipping_cost: Literal[None] = None
    tax_cost: Literal[None] = None
    landed_cost: Literal[None] = None
    order_increment: Literal[None] = None

    live_procurement_qualified: Literal[False] = False
    physical_fit: Literal["UNVERIFIED"] = "UNVERIFIED"

    @classmethod
    def model_validate_json(
        cls,
        json_data: str | bytes | bytearray,
        *,
        strict: bool | None = None,
        context: Any = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
        extra: Literal["allow", "ignore", "forbid"] | None = None,
    ) -> "DigikeyObservationV1":
        if strict is False:
            raise ValueError("strict JSON validation cannot be disabled")
        if extra not in (None, "forbid"):
            raise ValueError("extra fields are forbidden")
        raw = json_data.decode("utf-8") if isinstance(json_data, (bytes, bytearray)) else json_data
        data = json.loads(raw, object_pairs_hook=_reject_duplicate_pairs)
        _coerce_observation_money(data)
        if by_alias is not None or by_name is not None:
            return cls.model_validate(
                data, strict=True, context=context, by_alias=by_alias, by_name=by_name
            )
        return cls.model_validate(data, strict=True, context=context)

    @field_validator("live_procurement_qualified", mode="before")
    @classmethod
    def _require_literal_false(cls, value: object) -> Literal[False]:
        if value is not False:
            raise ValueError("live_procurement_qualified must be Boolean false")
        return False

    def _require_no_supplier_evidence(self) -> None:
        """No-wire outcomes cannot claim attempts, response headers or status.

        The shared stage validator checks all supplier fact groups, regardless
        of whether the no-wire observation is MOCK, LIVE or OFFLINE.
        """
        if self.endpoint_provenance or self.quota_evidence or self.attempt_history:
            raise ValueError("unobserved supplier request evidence is forbidden")
        if self.http_status is not None or self.retry_after_seconds is not None:
            raise ValueError("unobserved HTTP response evidence is forbidden")

    @model_validator(mode="after")
    def _evidence_consistent(self) -> Self:
        if self.outcome == "NOT_NEEDED":
            if self.uncovered_qty != 0:
                raise ValueError("NOT_NEEDED requires a zero uncovered quantity")
        elif self.uncovered_qty <= 0:
            raise ValueError("a positive uncovered quantity is required for supplier work")

        if (
            self.outcome == "NOT_NEEDED"
            or self.transport_mode == "OFFLINE"
            or not self.attempt_history
        ):
            self._require_no_supplier_evidence()
        if self.outcome == "HOLD" and not self.reasons:
            raise ValueError("HOLD requires an applicable reason")
        if self.outcome == "NOT_NEEDED" and self.reasons:
            raise ValueError("NOT_NEEDED cannot carry supplier-search reasons")
        if self.transport_mode == "OFFLINE" and self.outcome != "NOT_NEEDED":
            offline_reasons = {
                "HOLD": {"PACKAGING_UNSUPPORTED", "INVALID_IDENTIFIER"},
                "UNAVAILABLE": {
                    "LIVE_ACCESS_NOT_ENABLED",
                    "UNSAFE_WIRE_LOGGING",
                    "TRANSPORT_UNAVAILABLE",
                },
            }
            allowed = offline_reasons.get(self.outcome)
            if allowed is None or not self.reasons or not set(self.reasons) <= allowed:
                raise ValueError("offline outcome cannot claim supplier evidence")

        if self.outcome not in _FAILURE_OUTCOMES and self.http_status is not None:
            raise ValueError("nonfailure outcomes cannot carry HTTP failure status")
        if self.outcome != "RATE_LIMITED" and self.retry_after_seconds is not None:
            raise ValueError("retry interval requires a rate-limited outcome")

        if self.packaging is not None and self.packaging_name is None:
            raise ValueError("normalized packaging requires its provider name")
        if self.packaging_name is not None and self.packaging is None:
            raise ValueError("packaging name requires normalized packaging")

        break_quantities = [tier.break_quantity for tier in self.standard_pricing]
        if break_quantities != sorted(set(break_quantities)):
            raise ValueError("price tiers require unique ascending break quantities")
        self._require_informational_reason_consistency()
        if (
            self.requested_filters.is_in_stock,
            self.requested_filters.exclude_marketplace,
            self.requested_filters.exclude_tariff,
        ) != (False, False, False):
            raise ValueError("requested filters must match the fixed 7C.1 query")

        history = self._validate_attempt_history()
        self._require_stage_evidence(history.completed)
        self._require_terminal_consistency(history)
        self._require_resolution_semantics(history)
        quota_ops = {evidence.operation for evidence in self.quota_evidence}

        self._require_pricing_coverage_consistency()

        if self.selected_current_sku is not None and not _is_valid_product_number(
            self.selected_current_sku
        ):
            raise ValueError("selected_current_sku must be a valid current SKU")
        if self.details_requested_sku is not None and not _is_valid_product_number(
            self.details_requested_sku
        ):
            raise ValueError("details_requested_sku must be a valid current SKU")

        if (
            self.product_url is not None
            and parse_digikey_product_url(self.product_url).kind != "VALID"
        ):
            raise ValueError("product URL must meet the catalog acceptance policy")
        if self.catalog_identity != "CONFIRMED" and self.catalog_item_id is not None:
            raise ValueError("unconfirmed catalog identity cannot carry a confirmed item id")
        if self.catalog_identity == "CONFIRMED":
            if self.product_url is not None and self.catalog_item_id is not None:
                identity = parse_digikey_product_url(self.product_url)
                if identity.kind != "VALID" or identity.item_id != self.catalog_item_id:
                    raise ValueError("confirmed catalog identity must match product URL")
            else:
                raise ValueError("confirmed catalog identity requires URL and item id")

        if self.outcome == "MATCHED":
            self._require_matched_evidence()
        elif self.outcome in _NEGATIVE_OUTCOMES:
            self._require_negative_evidence()
        elif self.outcome in _FAILURE_OUTCOMES:
            allowed = _FAILURE_REASON_REQUIRED.get(self.outcome, set())
            if not allowed.intersection(self.reasons):
                raise ValueError("failure outcomes require the applicable failure reason")
            if not self.endpoint_provenance and self.outcome not in {
                "UNAVAILABLE",
                "QUOTA_EXHAUSTED",
                "TIMEOUT",
            }:
                raise ValueError("failure outcomes require attempted endpoint provenance")
            self._require_failure_evidence(quota_ops)
        return self

    def _require_pricing_coverage_consistency(self) -> None:
        """Bind count limitations to coverage at the completed pricing-selection stage."""
        limitations = set(self.coverage_limitations)
        count_limitations = limitations & {"PRICING_TRUNCATED", "PRICING_COUNT_UNKNOWN"}
        if self.pricing_selection != "NOT_EVALUATED":
            expected = {
                "COMPLETE": set(),
                "LIMITED": {"PRICING_TRUNCATED"},
                "UNKNOWN": {"PRICING_COUNT_UNKNOWN"},
            }[self.coverage]
            if count_limitations != expected:
                raise ValueError(
                    "evaluated pricing coverage contradicts reported count limitations"
                )
        else:
            # Before selection, semantic failure or unusable locale may leave
            # coverage unknown despite a known count, or before count evidence.
            if len(count_limitations) > 1:
                raise ValueError("reported pricing count cannot be both known and unknown")
            if self.coverage == "COMPLETE" and count_limitations:
                raise ValueError("complete coverage contradicts coverage limitations")
        if self.coverage == "COMPLETE" and "PRICING_LOCALE_UNUSABLE" in limitations:
            raise ValueError("complete coverage contradicts unusable pricing locale")

    def _require_informational_reason_consistency(self) -> None:
        """Selected observations must disclose each applicable missing or zero fact."""
        applicable = {
            "UNKNOWN_QUANTITY": self.available_quantity is None,
            "ZERO_QUANTITY_AVAILABLE": self.available_quantity == 0,
            "UNKNOWN_MOQ": self.minimum_order_quantity is None,
            "UNKNOWN_PRICE": not self.standard_pricing,
        }
        reasons = set(self.reasons)
        completed_variant = self.selected_current_sku is not None and self.outcome in {
            "MATCHED",
            "HOLD",
        }
        for reason, applies in applicable.items():
            if reason in reasons and not applies:
                raise ValueError(f"{reason} contradicts observed facts")
            if completed_variant and applies and reason not in reasons:
                raise ValueError(f"selected variant must retain {reason}")

    def _validate_attempt_history(self) -> _AttemptHistory:
        """Replay the bounded wire protocol, with quota paired at header arrival."""
        history = self.attempt_history
        if len(history) > 5:
            raise ValueError("attempt history exceeds bounded request budget")
        if (
            list(dict.fromkeys(attempt.operation for attempt in history))
            != self.endpoint_provenance
        ):
            raise ValueError("endpoint provenance must reflect first-attempt order")
        received = [attempt.operation for attempt in history if attempt.http_status is not None]
        if received != [quota.operation for quota in self.quota_evidence]:
            raise ValueError("quota evidence must follow actual received-response order")

        expected: DigikeyEndpoint | None = "PRODUCT_PRICING"
        completed: set[DigikeyEndpoint] = set()
        previous: DigikeyEndpoint | None = None
        retry_pending = False
        refreshed = False
        retry_used = False
        oauth_count = 0
        terminal = False
        last_was_retry = False
        quota_latched = False
        quotas = iter(self.quota_evidence)
        for attempt in history:
            if terminal or expected is None:
                raise ValueError("attempt after terminal response or completed resolution")
            if attempt.result is None:
                raise ValueError("normalized attempt must have a terminal result")
            operation = attempt.operation
            last_was_retry = False
            if operation == "OAUTH2_TOKEN":
                oauth_count += 1
                if oauth_count > 2 or previous == "OAUTH2_TOKEN":
                    raise ValueError("invalid OAuth acquisition sequence")
                if retry_pending:
                    refreshed = attempt.payload_validated
                if not attempt.payload_validated:
                    terminal = True
            else:
                if operation != expected:
                    raise ValueError("product attempts must follow pricing then details")
                if retry_pending:
                    if not refreshed or retry_used:
                        raise ValueError("product retry requires intervening validated OAuth")
                    retry_used = True
                    last_was_retry = True
                    retry_pending = False
                    refreshed = False
                if attempt.payload_validated:
                    expected = "PRODUCT_DETAILS" if operation == "PRODUCT_PRICING" else None
                elif attempt.http_status == 401 and not retry_used:
                    retry_pending = True
                    refreshed = False
                else:
                    terminal = True
            if attempt.payload_validated:
                completed.add(operation)
            if attempt.http_status is not None:
                quota = next(quotas)
                if (
                    attempt.http_status == 429
                    or quota.rate_remaining == 0
                    or quota.burst_remaining == 0
                ):
                    terminal = True
                    quota_latched = True
            previous = operation
        return _AttemptHistory(completed, last_was_retry, quota_latched, retry_used, oauth_count)

    def _require_stage_evidence(self, completed: set[DigikeyEndpoint]) -> None:
        """Admit facts only after the stage that actually produces them."""
        pricing = "PRODUCT_PRICING" in completed
        details = "PRODUCT_DETAILS" in completed
        local_reasons = {
            "PACKAGING_UNSUPPORTED",
            "INVALID_IDENTIFIER",
            "REQUEST_BUDGET_EXHAUSTED",
        } | set().union(*_FAILURE_REASON_REQUIRED.values())
        if not pricing:
            if set(self.reasons) - local_reasons:
                raise ValueError("supplier observation reasons require validated pricing evidence")
            if (
                self.details_requested_sku is not None
                or any(value is not None for value in (self.region, self.language, self.currency))
                or self.coverage != "UNKNOWN"
                or self.coverage_limitations
                or self.historical_alias_population_inspected
                or any(
                    value is not None
                    for value in (
                        self.applied_filters.is_in_stock,
                        self.applied_filters.exclude_marketplace,
                        self.applied_filters.exclude_tariff,
                    )
                )
            ):
                raise ValueError("pricing facts require a validated pricing payload")
        if self.historical_alias_population_inspected != (
            self.historical_alias_evidence != "UNKNOWN"
        ):
            raise ValueError("alias evidence requires an inspected applicable alias population")
        if self.historical_alias_population_inspected and (
            self.historical_sku_hint is None
            or not self.pricing_exact_identity_count
            or (self.pricing_selection != "ELIGIBLE" and self.pricing_exact_identity_count != 1)
        ):
            raise ValueError("alias inspection requires an applicable exact-identity population")
        if "PRODUCT_DETAILS" in self.endpoint_provenance and self.details_requested_sku is None:
            raise ValueError("details attempt requires a pricing-selected candidate SKU")
        if self.details_requested_sku is not None and (
            self.required_current_sku is not None
            and self.details_requested_sku != self.required_current_sku
        ):
            raise ValueError("details candidate must respect required current SKU")

        if (
            self.details_requested_sku is not None
            and "PRODUCT_DETAILS" not in self.endpoint_provenance
        ):
            # Candidate selection precedes the details call, which can be refused
            # locally or fail during OAuth. A pricing-stage semantic conclusion
            # alone does not establish this candidate evidence.
            if not (
                self.outcome in _FAILURE_OUTCOMES - {"INVALID_RESPONSE"}
                or (
                    self.outcome == "INVALID_RESPONSE"
                    and self.attempt_history[-1].operation == "OAUTH2_TOKEN"
                )
                or (self.outcome == "HOLD" and "REQUEST_BUDGET_EXHAUSTED" in self.reasons)
            ):
                raise ValueError("details candidate requires a reachable details acquisition")
        if not details and {
            "DETAILS_LOCALE_MISMATCH",
            "DETAILS_LOCALE_UNKNOWN",
            "DETAILS_MANUFACTURER_MISMATCH",
            "DETAILS_MPN_MISMATCH",
            "DETAILS_PACKAGE_DISAGREEMENT",
            "DETAILS_SKU_AMBIGUOUS",
            "SKU_DISAGREEMENT",
            "CATALOG_IDENTITY_UNKNOWN",
            "LIFECYCLE_CONFLICT",
            "UNKNOWN_QUANTITY",
            "ZERO_QUANTITY_AVAILABLE",
            "UNKNOWN_MOQ",
            "UNKNOWN_PRICE",
            "UNKNOWN_DELIVERY",
            "UNKNOWN_SHIPPING",
            "UNKNOWN_LANDED_COST",
            "UNKNOWN_ORDER_INCREMENT",
        }.intersection(self.reasons):
            raise ValueError("details-derived reasons require validated details evidence")

        # The adapter may retain catalog evidence before selected variant facts,
        # and lifecycle evidence before final quantity/price normalization.
        has_lifecycle = any(getattr(self, name) is not None for name in _DETAILS_LIFECYCLE_FIELDS)
        has_variant = any(
            getattr(self, name) is not None for name in _DETAILS_VARIANT_FIELDS
        ) or bool(self.standard_pricing)
        has_catalog = (
            self.catalog_identity != "UNKNOWN"
            or self.catalog_item_id is not None
            or self.product_url is not None
        )
        if not details and (
            has_lifecycle
            or has_variant
            or has_catalog
            or "DETAILS_LOCALE_UNUSABLE" in self.coverage_limitations
            or "DATASHEET_URL_UNUSABLE" in self.coverage_limitations
        ):
            raise ValueError("details facts require a validated details payload")
        # A details-locale refusal is terminal before catalog, lifecycle or
        # variant normalization. The reverse relation is checked by
        # _require_locale_hold at its semantic decision.
        if "DETAILS_LOCALE_UNUSABLE" in self.coverage_limitations:
            if self.outcome != "HOLD" or not _DETAILS_LOCALE_REASONS.intersection(self.reasons):
                raise ValueError("details locale limitation requires an applicable locale hold")
            if (
                has_catalog
                or has_lifecycle
                or has_variant
                or {"PRODUCT_URL_UNUSABLE", "DATASHEET_URL_UNUSABLE"}.intersection(
                    self.coverage_limitations
                )
            ):
                raise ValueError("details locale refusal precedes later details evaluation")
        if (has_variant or has_lifecycle) and self.catalog_identity != "CONFIRMED":
            raise ValueError("selected details facts require confirmed catalog identity")
        if has_variant:
            self._require_selected_identity()
        # Pricing conflicts may report a malformed/mismatched candidate URL
        # without a details catalog evaluation. After details validation the
        # meaning is different: each asserted catalog reason must agree with
        # the actual evaluated catalog state, even for a partial conclusion.
        if details:
            for state in ("MISMATCH", "MALFORMED", "UNKNOWN"):
                if f"CATALOG_IDENTITY_{state}" in self.reasons and self.catalog_identity != state:
                    raise ValueError("catalog reason contradicts evaluated catalog identity")

        if (
            self.outcome in {"MATCHED", "NO_MATCH", "MISMATCH", "AMBIGUOUS", "CONFLICT"}
            and not pricing
        ):
            raise ValueError("supplier conclusion requires validated pricing evidence")
        if self.outcome == "MATCHED" and not details:
            raise ValueError("matched observation requires validated details evidence")
        if (
            self.outcome in {"NO_MATCH", "MISMATCH", "AMBIGUOUS"}
            and self.details_requested_sku is not None
        ):
            raise ValueError("unselected pricing conclusion cannot claim a details candidate")
        if self.outcome == "CONFLICT" and not details and self.details_requested_sku is not None:
            raise ValueError("pricing conflict cannot claim a selected details candidate")

    def _require_terminal_consistency(self, history: _AttemptHistory) -> None:
        """Bind the conclusion to the terminal attempt or a reachable local refusal."""
        if not self.attempt_history:
            if self.outcome not in {"NOT_NEEDED", "HOLD", "UNAVAILABLE", "QUOTA_EXHAUSTED"}:
                raise ValueError("supplier outcome requires an actual attempt")
            if self.outcome == "HOLD" and (
                not self.reasons
                or not set(self.reasons)
                <= {
                    "PACKAGING_UNSUPPORTED",
                    "INVALID_IDENTIFIER",
                    "REQUEST_BUDGET_EXHAUSTED",
                }
            ):
                raise ValueError("no-request hold cannot claim observed supplier reasons")
            return

        last = self.attempt_history[-1]
        # Only these responses leave a possible next attempt: a validated body
        # before resolution completes, or an ordinary product 401 before refresh.
        ordinary_401 = (
            last.result == "UNAUTHORIZED"
            and last.operation != "OAUTH2_TOKEN"
            and not history.last_was_retry
        )
        # A completed pricing search is not necessarily an unfinished
        # resolution. Only an eligible, retained candidate requires details.
        # Before pricing succeeds, OAuth success or an ordinary 401 can still
        # require the pricing request/retry.
        need_product = "PRODUCT_PRICING" not in history.completed or (
            "PRODUCT_DETAILS" not in history.completed
            and self.pricing_selection == "ELIGIBLE"
            and self.details_requested_sku is not None
        )
        can_continue = need_product and (last.payload_validated or ordinary_401)
        if self.outcome == "QUOTA_EXHAUSTED":
            if not can_continue or not history.quota_latched:
                raise ValueError("local exhaustion requires a reachable latched-quota refusal")
            return
        if self.outcome == "HOLD" and "REQUEST_BUDGET_EXHAUSTED" in self.reasons:
            if (
                not can_continue
                or history.quota_latched
                or not (history.oauth_count == 2 or (ordinary_401 and history.retry_used))
            ):
                raise ValueError("request-budget refusal requires exhausted applicable budget")
            return
        if (
            self.outcome == "UNAVAILABLE"
            and self.http_status is None
            and last.http_status is not None
        ):
            if not can_continue or history.quota_latched:
                raise ValueError("local refusal cannot replace a terminal response")
            return

        if last.payload_validated:
            if self.outcome in _FAILURE_OUTCOMES:
                if (
                    self.outcome != "INVALID_RESPONSE"
                    or self.http_status != 200
                    or last.operation == "OAUTH2_TOKEN"
                ):
                    raise ValueError("validated payload cannot represent a wire failure")
            elif last.operation == "OAUTH2_TOKEN":
                raise ValueError("OAuth success cannot establish a product conclusion")
            return

        # All actual failed attempts have their sanitized disposition recorded.
        # A first product 401 must transition to refresh or an explicit local
        # refusal, rather than being silently treated as the terminal retry.
        if ordinary_401:
            raise ValueError("ordinary product 401 requires refresh or an explicit local refusal")
        result = last.result
        if result is None or result == "OK" or self.outcome != _ATTEMPT_OUTCOME[result]:
            raise ValueError("terminal outcome must match the actual failed attempt")
        if self.http_status != last.http_status:
            raise ValueError("terminal status must match the actual failed attempt")
        if result == "NOT_FOUND":
            expected_reason = (
                "DETAILS_NOT_FOUND" if last.operation == "PRODUCT_DETAILS" else "NOT_FOUND"
            )
            if expected_reason not in self.reasons or (
                {"DETAILS_NOT_FOUND", "NOT_FOUND"} - {expected_reason}
            ).intersection(self.reasons):
                raise ValueError("not-found reason must identify the terminal failed operation")
        elif result not in self.reasons:
            raise ValueError("terminal reason must match the actual failed attempt")

    def _require_selected_identity(self) -> None:
        """Selected variant facts have identical prerequisites for all outcomes."""
        if self.outcome not in {"MATCHED", "HOLD"}:
            raise ValueError("only completed variant normalization can carry selected facts")
        if (
            self.selected_current_sku is None
            or self.selected_current_sku != self.details_requested_sku
            or self.requested_packaging != "CUT_TAPE"
            or self.packaging != "CUT_TAPE"
            or self.packaging_name not in _CUT_TAPE_NAMES
            or self.observed_manufacturer != self.manufacturer
            or self.observed_mpn != self.mpn
            or (self.region, self.language, self.currency) != _SUPPORTED_LOCALE
        ):
            raise ValueError(
                "selected variant requires exact supplier identity and supported packaging/locale"
            )
        if self._lifecycle_contradiction():
            raise ValueError("selected variant cannot retain contradictory lifecycle facts")

    def _require_resolution_semantics(self, history: _AttemptHistory) -> None:
        """Check semantic progress, separately from the ordered wire protocol.

        Each branch admits only the reasons emitted at that decision point.
        Pricing context can survive later failures, but cannot itself establish
        a selection, details conflict, or completed variant. The explicit
        pricing decision and exact-identity population are produced by the
        selection step, not inferred from the final outcome.
        """
        reasons = set(self.reasons)
        semantic = reasons - _PRICING_CONTEXT_REASONS
        pricing = "PRODUCT_PRICING" in history.completed
        details = "PRODUCT_DETAILS" in history.completed
        selection = self.pricing_selection
        count = self.pricing_exact_identity_count
        candidate = self.details_requested_sku is not None
        selected = self.selected_current_sku is not None

        if self.uncovered_qty and self.requested_packaging != "CUT_TAPE":
            if (
                self.outcome != "HOLD"
                or reasons != {"PACKAGING_UNSUPPORTED"}
                or self.attempt_history
            ):
                raise ValueError("unsupported packaging must stop before supplier work")
        elif "PACKAGING_UNSUPPORTED" in reasons:
            raise ValueError("supported or unnecessary request cannot claim unsupported packaging")

        if selection == "NOT_EVALUATED":
            if count is not None or candidate or self.historical_alias_population_inspected:
                raise ValueError("unevaluated pricing cannot claim evaluated product evidence")
        elif not pricing or count is None:
            raise ValueError("pricing selection requires validated pricing and identity population")
        if selection == "NO_MATCH" and count != 0:
            raise ValueError("empty pricing result cannot contain an exact identity")
        if selection in {"ELIGIBLE", "AMBIGUOUS"} and not count:
            raise ValueError("eligible selection requires an exact identity")
        if selection == "CONFLICT" and not count and self.required_current_sku is None:
            raise ValueError("pricing conflict requires an exact identity or required SKU")
        if "REQUIRED_SKU_MISMATCH" in semantic and self.required_current_sku is None:
            raise ValueError("required SKU mismatch requires an explicit SKU requirement")
        if "NO_ELIGIBLE_VARIATION" in semantic and semantic & _PRICING_VARIATION_REJECTION_REASONS:
            raise ValueError("no eligible variation is a fallback, not a specific rejection")
        if selection != "NOT_EVALUATED":
            self._require_pricing_context_consistency(selected=selected)
            if "PRICING_LOCALE_UNUSABLE" in self.coverage_limitations or (
                not details and (self.region, self.language, self.currency) != _SUPPORTED_LOCALE
            ):
                raise ValueError("pricing selection requires supported pricing locale")
        if candidate and selection != "ELIGIBLE":
            raise ValueError("only eligible pricing can establish a details candidate")
        if (
            candidate
            and ({"EMPTY_SEARCH"} | _PRICING_MISMATCH_REASONS | _PRICING_IDENTITY_REASONS)
            & semantic
        ):
            raise ValueError("candidate contradicts terminal pricing rejection")
        if self.historical_alias_population_inspected and not count:
            raise ValueError(
                "alias evidence cannot originate in an inapplicable product population"
            )

        if not self.attempt_history:
            if self.outcome == "HOLD" and not reasons <= _LOCAL_HOLD_REASONS:
                raise ValueError("no-wire hold requires a local refusal reason")
            if self.outcome in _FAILURE_OUTCOMES and (
                len(reasons) != 1 or not reasons <= _FAILURE_REASON_REQUIRED[self.outcome]
            ):
                raise ValueError("local failure cannot retain supplier reasons")
            return

        # Wire failures and local refusals have exactly one reason category;
        # previously established pricing limitations are independent context.
        refusal = self.outcome == "HOLD" and "REQUEST_BUDGET_EXHAUSTED" in semantic
        if self.outcome in _FAILURE_OUTCOMES or refusal:
            allowed = (
                {"REQUEST_BUDGET_EXHAUSTED"} if refusal else _FAILURE_REASON_REQUIRED[self.outcome]
            )
            if len(semantic) != 1 or not semantic <= allowed:
                raise ValueError(
                    "failure must retain only its actual terminal reason and pricing context"
                )
            if selected:
                raise ValueError("failure cannot retain completed variant normalization")
            if pricing:
                last = self.attempt_history[-1]
                semantic_pricing_failure = (
                    last.operation == "PRODUCT_PRICING"
                    and last.payload_validated
                    and self.outcome == "INVALID_RESPONSE"
                    and not candidate
                    and selection in {"NOT_EVALUATED", "ELIGIBLE"}
                )
                if not semantic_pricing_failure and (selection != "ELIGIBLE" or not candidate):
                    raise ValueError(
                        "failure after pricing evaluation requires an eligible continuation"
                    )
            if details:
                if self.outcome != "INVALID_RESPONSE" or self.http_status != 200:
                    raise ValueError("validated details can end only in a semantic failure")
                if self.catalog_identity == "MISMATCH":
                    raise ValueError(
                        "semantic invalid response cannot skip a prior catalog conflict"
                    )
                if self._lifecycle_contradiction():
                    raise ValueError(
                        "semantic invalid response cannot skip a prior lifecycle conflict"
                    )
            return

        if selection == "NOT_EVALUATED":
            if self.outcome == "NOT_NEEDED":
                return
            if (
                not pricing
                or details
                or self.outcome != "HOLD"
                or semantic not in ({"LOCALE_UNKNOWN"}, {"LOCALE_MISMATCH"})
            ):
                raise ValueError("unevaluated pricing permits only a locale hold")
            self._require_locale_hold(details=False)
            return

        if selection != "ELIGIBLE":
            if candidate or details:
                raise ValueError("terminal pricing selection cannot continue to details")
            allowed_selection = _PRICING_SELECTION_REASONS[selection]
            if not semantic <= allowed_selection or (
                not semantic and not (selection == "HOLD" and "COVERAGE_LIMITED" in reasons)
            ):
                raise ValueError("pricing decision and semantic reasons disagree")
            if selection == "MISMATCH":
                if not semantic & _PRICING_MISMATCH_REASONS:
                    raise ValueError("pricing mismatch needs an incompatibility")
                if count and semantic & _PRICING_IDENTITY_REASONS:
                    raise ValueError("exact products cannot establish a terminal identity mismatch")
                if not count and semantic & {"PACKAGING_MISMATCH", "REQUIRED_SKU_MISMATCH"}:
                    raise ValueError("variation mismatch requires an exact product")
            if (
                selection == "HOLD"
                and not count
                and (
                    not semantic & {"MANUFACTURER_MISSING", "MPN_MISSING"}
                    or not semantic <= _PRICING_IDENTITY_REASONS
                )
            ):
                raise ValueError(
                    "unselected hold without exact products requires missing identity evidence"
                )
            expected: DigikeyOutcome = selection
            if selection in {"NO_MATCH", "MISMATCH"} and (
                self.coverage != "COMPLETE" or not self._filters_known_and_matching()
            ):
                expected = "HOLD"
            if self.outcome != expected:
                raise ValueError("outcome contradicts terminal pricing decision")
            return

        if not candidate or not details:
            raise ValueError("eligible semantic conclusion requires validated candidate details")
        if selected:
            if not semantic <= _SELECTED_LIMITATION_REASONS:
                raise ValueError("selected variant cannot carry a preceding rejection reason")
            expected = selected_variant_outcome(self.coverage, self.applied_filters)
            if self.outcome != expected:
                raise ValueError("selected outcome disagrees with coverage and filter limitations")
            return

        # Valid details payload, but selection has not completed. Distinguish
        # cross-endpoint conflicts from the single semantic hold decision.
        locale_hold = bool(semantic & _DETAILS_LOCALE_REASONS)
        if locale_hold:
            self._require_locale_hold(details=True)
        elif (
            self.region,
            self.language,
            self.currency,
        ) != _SUPPORTED_LOCALE:
            raise ValueError("details semantic evaluation requires supported details locale")
        has_lifecycle = any(getattr(self, name) is not None for name in _DETAILS_LIFECYCLE_FIELDS)
        if has_lifecycle and semantic != {"LIFECYCLE_CONFLICT"}:
            raise ValueError(
                "details rejected before lifecycle evaluation cannot carry lifecycle facts"
            )
        if self.outcome == "CONFLICT":
            if not semantic or not semantic <= _DETAILS_CONFLICT_REASONS:
                raise ValueError("details conflict requires applicable identity reasons")
            if len(semantic & _DETAILS_SKU_CARDINALITY_REASONS) > 1:
                raise ValueError("details SKU cardinality conflict reasons are mutually exclusive")
            if self.catalog_identity == "MISMATCH" and "CATALOG_IDENTITY_MISMATCH" not in semantic:
                raise ValueError("catalog mismatch must remain explicit in details conflict")
        elif self.outcome == "HOLD":
            if len(semantic) != 1 or not semantic <= _DETAILS_PARTIAL_REASONS:
                raise ValueError("partial details hold requires its semantic stopping reason")
            if "LIFECYCLE_CONFLICT" in semantic and (
                self.catalog_identity != "CONFIRMED" or not self._lifecycle_contradiction()
            ):
                raise ValueError("lifecycle conflict requires contradictory lifecycle facts")
        else:
            raise ValueError("unselected details cannot establish a selected or negative outcome")

    def _require_locale_hold(self, *, details: bool) -> None:
        """Locale mismatch is distinct from the absence of locale evidence."""
        missing = any(value is None for value in (self.region, self.language, self.currency))
        locale = (self.region, self.language, self.currency)
        limitation = "DETAILS_LOCALE_UNUSABLE" if details else "PRICING_LOCALE_UNUSABLE"
        mismatch = "DETAILS_LOCALE_MISMATCH" if details else "LOCALE_MISMATCH"
        if limitation not in self.coverage_limitations:
            raise ValueError("locale refusal must retain its unusable-locale limitation")
        if mismatch in self.reasons and (missing or locale == _SUPPORTED_LOCALE):
            raise ValueError("locale mismatch requires a known incompatible locale")
        # Completely absent details locale can preserve the supported earlier
        # pricing locale. A complete incompatible locale must be a mismatch.
        if (
            details
            and "DETAILS_LOCALE_UNKNOWN" in self.reasons
            and not missing
            and locale != _SUPPORTED_LOCALE
        ):
            raise ValueError("known incompatible details locale cannot be unknown")
        # Only pricing has no earlier product response to fall back on.
        if not details and (
            self.coverage != "UNKNOWN" or ("LOCALE_UNKNOWN" in self.reasons and not missing)
        ):
            raise ValueError("pricing locale refusal must retain unknown coverage/locale")

    def _require_pricing_context_consistency(self, *, selected: bool) -> None:
        """After selection, pricing context is determined by observed filters/coverage."""
        reasons = set(self.reasons)
        expected = {
            "APPLIED_FILTER_CONFLICT": self._filters_conflict(),
            "APPLIED_FILTER_UNKNOWN": (
                self.applied_filters.is_in_stock is None
                or self.applied_filters.exclude_marketplace is None
            ),
            "TARIFF_FILTER_UNKNOWN": (
                self.applied_filters.exclude_tariff is None
                or (selected and self.tariff_active is None)
            ),
            "COVERAGE_UNKNOWN": self.coverage == "UNKNOWN",
        }
        for reason, applies in expected.items():
            if (reason in reasons) != applies:
                raise ValueError("pricing context reason disagrees with observed evidence")
        # Selection can independently signal incomplete variation evidence
        # when the returned count is complete but variation data are absent.
        if (self.coverage == "LIMITED") != ("COVERAGE_LIMITED" in reasons) and not (
            self.pricing_selection == "HOLD"
            and "COVERAGE_LIMITED" in reasons
            and not (reasons - _PRICING_CONTEXT_REASONS)
        ):
            raise ValueError("coverage reason disagrees with pricing coverage")

    def _require_failure_evidence(self, quota_ops: set[DigikeyEndpoint]) -> None:
        status = self.http_status
        if {"LIVE_ACCESS_NOT_ENABLED", "UNSAFE_WIRE_LOGGING"}.intersection(
            self.reasons
        ) and status is not None:
            raise ValueError("local access refusal cannot carry response status")
        if self.outcome == "QUOTA_EXHAUSTED" and status is not None:
            raise ValueError("local quota refusal cannot carry a response status")
        if status is not None and not quota_ops:
            raise ValueError("received HTTP status requires response evidence")
        # The rate-limited response ends the operation: its observed header
        # is the only allowed source of the normalized retry interval.
        if self.outcome == "RATE_LIMITED" and (
            not self.quota_evidence
            or self.retry_after_seconds != self.quota_evidence[-1].retry_after
        ):
            raise ValueError("retry interval must match the rate-limited response evidence")
        all_failure_reasons = set().union(*_FAILURE_REASON_REQUIRED.values())
        if (all_failure_reasons & set(self.reasons)) - _FAILURE_REASON_REQUIRED[self.outcome]:
            raise ValueError("failure reasons contradict the outcome")

    def _filters_conflict(self) -> bool:
        pairs = (
            (self.requested_filters.is_in_stock, self.applied_filters.is_in_stock),
            (self.requested_filters.exclude_marketplace, self.applied_filters.exclude_marketplace),
            (self.requested_filters.exclude_tariff, self.applied_filters.exclude_tariff),
        )
        return any(
            requested is not None and applied is not None and requested != applied
            for requested, applied in pairs
        )

    def _filters_known_and_matching(self) -> bool:
        pairs = (
            (self.requested_filters.is_in_stock, self.applied_filters.is_in_stock),
            (self.requested_filters.exclude_marketplace, self.applied_filters.exclude_marketplace),
            (self.requested_filters.exclude_tariff, self.applied_filters.exclude_tariff),
        )
        return all(
            requested is not None and applied is not None and requested == applied
            for requested, applied in pairs
        )

    def _lifecycle_contradiction(self) -> bool:
        status = (
            self.lifecycle_status.strip().lower()
            if isinstance(self.lifecycle_status, str)
            else None
        )
        if (
            self.product_discontinued is not None
            and self.pricing_is_discontinued is not None
            and self.product_discontinued != self.pricing_is_discontinued
        ):
            return True
        if (
            self.product_end_of_life is not None
            and self.pricing_is_end_of_life is not None
            and self.product_end_of_life != self.pricing_is_end_of_life
        ):
            return True
        if status == "active":
            return any(
                flag is True
                for flag in (
                    self.product_discontinued,
                    self.product_end_of_life,
                    self.pricing_is_discontinued,
                    self.pricing_is_obsolete,
                    self.pricing_is_end_of_life,
                )
            )
        if status == "discontinued" and (
            self.product_discontinued is False or self.pricing_is_discontinued is False
        ):
            return True
        if status in {"end of life", "end-of-life", "eol"} and (
            self.product_end_of_life is False or self.pricing_is_end_of_life is False
        ):
            return True
        return False

    def _require_matched_evidence(self) -> None:
        if self.uncovered_qty <= 0:
            raise ValueError("MATCHED requires a positive uncovered quantity")
        if self.coverage != "COMPLETE":
            raise ValueError("MATCHED requires complete search coverage")
        if {
            "PRICING_TRUNCATED",
            "PRICING_COUNT_UNKNOWN",
            "PRICING_LOCALE_UNUSABLE",
            "DETAILS_LOCALE_UNUSABLE",
        }.intersection(self.coverage_limitations):
            raise ValueError("MATCHED cannot carry coverage-limiting evidence")
        if self._filters_conflict() or "APPLIED_FILTER_CONFLICT" in self.reasons:
            raise ValueError("MATCHED cannot carry conflicting applied filters")
        if self.catalog_identity != "CONFIRMED" or self.catalog_item_id is None:
            raise ValueError("MATCHED requires confirmed catalog identity")
        if self.product_url is None:
            raise ValueError("MATCHED requires a product URL")
        identity = parse_digikey_product_url(self.product_url)
        if identity.kind != "VALID" or identity.item_id != self.catalog_item_id:
            raise ValueError("MATCHED requires a valid catalog product URL")
        if (
            "PRODUCT_PRICING" not in self.endpoint_provenance
            or "PRODUCT_DETAILS" not in self.endpoint_provenance
        ):
            raise ValueError("MATCHED requires both product endpoint evidence")
        if _MATCH_INCOMPATIBLE_REASONS.intersection(self.reasons):
            raise ValueError("MATCHED cannot carry identity or filter conflict reasons")
        if self._lifecycle_contradiction():
            raise ValueError("MATCHED cannot carry contradictory lifecycle facts")
        if self.http_status is not None:
            raise ValueError("MATCHED cannot carry an HTTP status")
        if self.retry_after_seconds is not None:
            raise ValueError("MATCHED cannot carry retry interval")

    def _require_negative_evidence(self) -> None:
        failure_reasons = set().union(*_FAILURE_REASON_REQUIRED.values())
        if failure_reasons.intersection(self.reasons):
            raise ValueError("negative outcomes cannot carry failure reasons")
        reasons = set(self.reasons)
        if self.outcome == "NO_MATCH" and reasons != {"EMPTY_SEARCH"}:
            raise ValueError("NO_MATCH requires empty-search evidence")
        if self.outcome == "MISMATCH":
            incompatible = {
                "MANUFACTURER_MISMATCH",
                "MPN_MISMATCH",
                "PACKAGING_MISMATCH",
                "REQUIRED_SKU_MISMATCH",
            }
            if not reasons & incompatible or reasons - (
                incompatible | {"MANUFACTURER_MISSING", "MPN_MISSING"}
            ):
                raise ValueError("MISMATCH requires observed incompatibility")
        if self.coverage != "COMPLETE":
            raise ValueError("definitive negative outcomes require complete coverage")
        if not any(q.operation == "PRODUCT_PRICING" for q in self.quota_evidence):
            raise ValueError("definitive negative outcomes require pricing response evidence")
        if "PRODUCT_DETAILS" in self.endpoint_provenance:
            raise ValueError("negative outcomes cannot carry details provenance")
        if not self._filters_known_and_matching() or self._filters_conflict():
            raise ValueError("definitive negative outcomes require known matching filters")
        if {
            "APPLIED_FILTER_CONFLICT",
            "APPLIED_FILTER_UNKNOWN",
            "TARIFF_FILTER_UNKNOWN",
            "LOCALE_MISMATCH",
            "LOCALE_UNKNOWN",
            "COVERAGE_LIMITED",
            "COVERAGE_UNKNOWN",
        }.intersection(set(self.reasons)):
            raise ValueError("definitive negative outcomes require known matching filters")
        if (self.region, self.language, self.currency) != _SUPPORTED_LOCALE:
            raise ValueError("definitive negative outcomes require supported locale")
