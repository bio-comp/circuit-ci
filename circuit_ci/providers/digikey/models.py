"""Strict DigiKey Product Information V4 models, settings and observations.

Provider wire models are closed over consumed fields but tolerate additive
unconsumed JSON members. Normalized request and observation models are strict
Circuit-CI state models. Settings never load a ``.env`` file implicitly, the
macOS Keychain loader is never invoked at import time, and credential values
are held in ``SecretStr`` fields with hidden validation inputs.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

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


class DigikeyWireModel(BaseModel):
    """Provider wire schema: consumed fields are validated, extras ignored."""

    model_config = ConfigDict(
        extra="ignore",
        strict=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


def _decimal_from_exact_int(value: object) -> object:
    """Keep JSON decimals exact: convert only an exact integer to Decimal.

    The client ingests JSON with ``parse_float=Decimal``. Binary floats and
    numeric strings are never silently converted here; strict validation
    rejects them instead.
    """
    if type(value) is int:
        return Decimal(value)
    return value


ExactDecimal = Annotated[Decimal, BeforeValidator(_decimal_from_exact_int)]
NonnegativeDecimal = Annotated[ExactDecimal, Field(ge=0)]


class DigikeyManufacturerV1(DigikeyWireModel):
    Id: int | None = Field(default=None, ge=0)
    Name: str | None = None


class DigikeyDescriptionV1(DigikeyWireModel):
    ProductDescription: str | None = None
    DetailedDescription: str | None = None


class DigikeyPackageTypeV1(DigikeyWireModel):
    Id: int | None = Field(default=None, ge=0)
    Name: str | None = None


class DigikeySupplierV1(DigikeyWireModel):
    Id: int | None = Field(default=None, ge=0)
    Name: str | None = None


class DigikeyPriceBreakV1(DigikeyWireModel):
    BreakQuantity: int = Field(gt=0)
    UnitPrice: NonnegativeDecimal
    TotalPrice: NonnegativeDecimal | None = None


class DigikeyPricingVariationV1(DigikeyWireModel):
    DigiKeyProductNumber: str | None = None
    PackageType: DigikeyPackageTypeV1 | None = None
    QuantityAvailableforPackageType: int | None = Field(default=None, ge=0)
    MinimumOrderQuantity: int | None = Field(default=None, ge=0)
    MaxQuantityForDistribution: int | None = Field(default=None, ge=0)
    MarketPlace: bool | None = None
    StandardPricing: list[DigikeyPriceBreakV1] | None = None
    IsTariffActive: bool | None = None


class DigikeyProductPricingV1(DigikeyWireModel):
    ManufacturerProductNumber: str | None = None
    Manufacturer: DigikeyManufacturerV1 | None = None
    Description: DigikeyDescriptionV1 | None = None
    QuantityAvailable: int | None = Field(default=None, ge=0)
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
    ProductsCount: int | None = Field(default=None, ge=0)
    SettingsUsed: DigikeySettingsUsedV1 | None = None


class DigikeyProductStatusV1(DigikeyWireModel):
    Id: int | None = Field(default=None, ge=0)
    Status: str | None = None


class DigikeyProductVariationV1(DigikeyWireModel):
    DigiKeyProductNumber: str | None = None
    PackageType: DigikeyPackageTypeV1 | None = None
    StandardPricing: list[DigikeyPriceBreakV1] | None = None
    MarketPlace: bool | None = None
    TariffActive: bool | None = None
    Supplier: DigikeySupplierV1 | None = None
    QuantityAvailableforPackageType: int | None = Field(default=None, ge=0)
    MaxQuantityForDistribution: int | None = Field(default=None, ge=0)
    MinimumOrderQuantity: int | None = Field(default=None, ge=0)
    StandardPackage: int | None = Field(default=None, ge=0)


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
    expires_in: int = Field(gt=0)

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
    for character in raw:
        code = ord(character)
        if code < 0x20 or code == 0x7F:
            raise ValueError("credential must not contain control characters")
        if header_value and code > 0x7E:
            raise ValueError("credential must be ASCII-compatible for HTTP headers")
    return value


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
        try:
            super().__init__(**values)
        except ValidationError:
            raise DigikeyCredentialError("invalid DigiKey credential configuration") from None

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
    if not allow_keychain_access:
        raise DigikeyCredentialError("explicit Keychain access opt-in is required")
    execute = runner if runner is not None else subprocess.run
    values: dict[str, str] = {}
    for field_name, service in KEYCHAIN_SERVICES:
        command = (SECURITY_BINARY, "find-generic-password", "-s", service, "-w")
        try:
            completed = execute(
                command,
                capture_output=True,
                text=True,
                timeout=KEYCHAIN_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise DigikeyCredentialError(f"Keychain lookup failed for {service}") from None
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


class DigikeyPriceTierV1(StrictStateModel):
    break_quantity: Annotated[int, Field(gt=0)]
    unit_price: Annotated[Decimal, Field(ge=0)]
    total_price: Annotated[Decimal, Field(ge=0)] | None = None


class DigikeyQuotaEvidenceV1(StrictStateModel):
    """Only documented quota fields from one observed provider response."""

    operation: DigikeyEndpoint
    rate_limit: NonnegativeInt | None = None
    rate_remaining: NonnegativeInt | None = None
    burst_limit: NonnegativeInt | None = None
    burst_remaining: NonnegativeInt | None = None
    retry_after: NonnegativeInt | None = None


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
        "CATALOG_IDENTITY_MISMATCH",
        "DETAILS_MANUFACTURER_MISMATCH",
        "DETAILS_MPN_MISMATCH",
        "DETAILS_PACKAGE_DISAGREEMENT",
        "DETAILS_SKU_AMBIGUOUS",
        "LIFECYCLE_CONFLICT",
        "MANUFACTURER_MISMATCH",
        "MPN_MISMATCH",
        "MULTIPLE_ELIGIBLE_VARIATIONS",
        "PACKAGING_MISMATCH",
        "REQUIRED_SKU_MISMATCH",
        "SKU_DISAGREEMENT",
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
    available_quantity: NonnegativeInt | None = None
    standard_package_quantity: NonnegativeInt | None = None
    minimum_order_quantity: NonnegativeInt | None = None
    max_distribution_quantity: NonnegativeInt | None = None
    standard_pricing: list[DigikeyPriceTierV1] = Field(default_factory=list)
    lifecycle_status: NonblankText | None = None
    product_discontinued: bool | None = None
    product_end_of_life: bool | None = None
    pricing_is_discontinued: bool | None = None
    pricing_is_obsolete: bool | None = None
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
    quota_evidence: list[DigikeyQuotaEvidenceV1] = Field(default_factory=list)
    transport_mode: Literal["MOCK", "LIVE", "OFFLINE"]
    http_status: int | None = None
    retry_after_seconds: NonnegativeInt | None = None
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

    @field_validator("live_procurement_qualified", mode="before")
    @classmethod
    def _require_literal_false(cls, value: object) -> Literal[False]:
        if value is not False:
            raise ValueError("live_procurement_qualified must be Boolean false")
        return False

    @model_validator(mode="after")
    def _evidence_consistent(self) -> Self:
        if self.outcome == "NOT_NEEDED":
            if self.uncovered_qty != 0:
                raise ValueError("NOT_NEEDED requires a zero uncovered quantity")
        elif self.uncovered_qty == 0:
            raise ValueError("a positive uncovered quantity is required for supplier work")
        if self.packaging is not None and self.packaging_name is None:
            raise ValueError("normalized packaging requires its provider name")
        break_quantities = [tier.break_quantity for tier in self.standard_pricing]
        if break_quantities != sorted(set(break_quantities)):
            raise ValueError("price tiers require unique ascending break quantities")
        if self.outcome == "MATCHED":
            self._require_matched_evidence()
        return self

    def _require_matched_evidence(self) -> None:
        if self.uncovered_qty <= 0:
            raise ValueError("MATCHED requires a positive uncovered quantity")
        if self.requested_packaging != "CUT_TAPE":
            raise ValueError("MATCHED requires requested cut-tape packaging")
        if self.packaging != "CUT_TAPE" or self.packaging_name not in _CUT_TAPE_NAMES:
            raise ValueError("MATCHED requires normalized cut-tape packaging")
        if self.observed_manufacturer != self.manufacturer:
            raise ValueError("MATCHED requires the exact requested manufacturer")
        if self.observed_mpn != self.mpn:
            raise ValueError("MATCHED requires the exact requested MPN")
        if (
            self.selected_current_sku is None
            or self.details_requested_sku != self.selected_current_sku
        ):
            raise ValueError("MATCHED requires one confirmed current SKU")
        if (
            self.required_current_sku is not None
            and self.required_current_sku != self.selected_current_sku
        ):
            raise ValueError("MATCHED must honor an explicitly required current SKU")
        if (self.region, self.language, self.currency) != _SUPPORTED_LOCALE:
            raise ValueError("MATCHED requires the supported US/en/USD locale")
        if self.coverage != "COMPLETE":
            raise ValueError("MATCHED requires complete search coverage")
        if self.catalog_identity != "CONFIRMED" or self.catalog_item_id is None:
            raise ValueError("MATCHED requires confirmed catalog identity")
        if (
            "PRODUCT_PRICING" not in self.endpoint_provenance
            or "PRODUCT_DETAILS" not in self.endpoint_provenance
        ):
            raise ValueError("MATCHED requires both product endpoint evidence")
        if _MATCH_INCOMPATIBLE_REASONS.intersection(self.reasons):
            raise ValueError("MATCHED cannot carry identity or filter conflict reasons")
