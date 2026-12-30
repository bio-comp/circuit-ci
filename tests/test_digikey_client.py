"""Deterministic controls for the bounded DigiKey Product Information V4 client.

Every request runs through ``httpx2.MockTransport``; no network, credentials or
production endpoint is touched. Synthetic values are invented fixtures.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs

import httpx2
import pytest
from pydantic import SecretStr

from circuit_ci.providers.digikey.client import (
    DIGIKEY_ORIGIN,
    MAX_RESPONSE_BODY_BYTES,
    DigikeyClient,
    DigikeyClientError,
    DigikeyForbidden,
    DigikeyInvalidIdentifier,
    DigikeyInvalidResponse,
    DigikeyLiveAccessNotEnabled,
    DigikeyNotFound,
    DigikeyQuotaExhausted,
    DigikeyRateLimited,
    DigikeyRedirectRejected,
    DigikeyRequestBudgetExceeded,
    DigikeyResponse,
    DigikeyResponseTooLarge,
    DigikeyTimeout,
    DigikeyUnauthorized,
    DigikeyUnavailable,
    DigikeyUnexpectedStatus,
    DigikeyUnsafeWireLogging,
    RequestBudget,
)
from circuit_ci.providers.digikey.models import (
    KEYCHAIN_SERVICES,
    DigikeyCredentialError,
    DigikeyDiagnosticV1,
    DigikeyPricingResponseV1,
    DigikeySettings,
    load_keychain_settings,
)

CLIENT_ID = "fixture-client-id"
CLIENT_SECRET = "fixture-client-secret"
ACCOUNT_ID = "fixture-account-id"
ACCESS_TOKEN = "fixture-access-token"


def settings() -> DigikeySettings:
    return DigikeySettings(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, account_id=ACCOUNT_ID)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def token_body(
    *,
    access_token: str = ACCESS_TOKEN,
    token_type: str = "Bearer",
    expires_in: object = 300,
) -> dict[str, object]:
    return {"access_token": access_token, "token_type": token_type, "expires_in": expires_in}


def token_response(**kwargs: object) -> httpx2.Response:
    return httpx2.Response(200, json=token_body(**kwargs))


def empty_pricing_json() -> dict[str, object]:
    return {
        "ProductPricings": [],
        "ProductsCount": 0,
        "SettingsUsed": {"SearchLocale": {"Site": "US", "Language": "en", "Currency": "USD"}},
    }


def empty_pricing_response(headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(200, json=empty_pricing_json(), headers=headers)


@dataclass
class RecordedRequest:
    method: str
    path: str
    params: dict[str, str]
    headers: dict[str, str]
    content: bytes
    url: httpx2.URL


@dataclass
class Harness:
    """Route synthetic mock responses while recording every request."""

    token: Callable[[], httpx2.Response] = token_response
    pricing: Callable[[], httpx2.Response] = empty_pricing_response
    details: Callable[[], httpx2.Response] | None = None
    requests: list[RecordedRequest] = field(default_factory=list)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(
            RecordedRequest(
                method=request.method,
                path=request.url.path,
                params=dict(request.url.params),
                headers={key.lower(): value for key, value in request.headers.items()},
                content=request.read(),
                url=request.url,
            )
        )
        if request.url.path == "/v1/oauth2/token":
            return self.token()
        if request.url.path.endswith("/pricing"):
            return self.pricing()
        if request.url.path.endswith("/productdetails") and self.details is not None:
            return self.details()
        raise AssertionError(f"unexpected request path {request.url.path}")

    def count(self, suffix: str) -> int:
        return sum(1 for recorded in self.requests if recorded.path.endswith(suffix))


def make_client(
    harness: Harness,
    *,
    clock: FakeClock | None = None,
    diagnostics: Callable[[DigikeyDiagnosticV1], None] | None = None,
) -> DigikeyClient:
    return DigikeyClient(
        settings(),
        transport=httpx2.MockTransport(harness),
        clock=clock if clock is not None else FakeClock(),
        diagnostics=diagnostics,
    )


def fetch_pricing(client: DigikeyClient, product_number: str = "FIXTURE-MPN-1"):
    return client.fetch_pricing(product_number, client.new_budget())


# --------------------------------------------------------------------------- settings


def clear_digikey_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "CCI_DIGIKEY_CLIENT_ID",
        "CCI_DIGIKEY_CLIENT_SECRET",
        "CCI_DIGIKEY_ACCOUNT_ID",
    ):
        monkeypatch.delenv(name, raising=False)


def test_settings_load_from_the_explicit_environment_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_digikey_environment(monkeypatch)
    monkeypatch.setenv("CCI_DIGIKEY_CLIENT_ID", "env-client")
    monkeypatch.setenv("CCI_DIGIKEY_CLIENT_SECRET", "env-secret")
    monkeypatch.setenv("CCI_DIGIKEY_ACCOUNT_ID", "env-account")
    monkeypatch.setenv("DIGIKEY_CLIENT_ID", "unprefixed-is-ignored")
    loaded = DigikeySettings()
    assert loaded.client_id.get_secret_value() == "env-client"
    assert loaded.client_secret.get_secret_value() == "env-secret"
    assert loaded.account_id.get_secret_value() == "env-account"
    for value in ("env-client", "env-secret", "env-account"):
        assert value not in repr(loaded)


def test_all_credential_fields_are_concealed_in_representations() -> None:
    rendered = repr(settings())
    for value in (CLIENT_ID, CLIENT_SECRET, ACCOUNT_ID):
        assert value not in rendered


def test_settings_reject_missing_or_blank_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_digikey_environment(monkeypatch)
    with pytest.raises(DigikeyCredentialError):
        DigikeySettings()
    with pytest.raises(DigikeyCredentialError):
        DigikeySettings(client_id=" ", client_secret="s", account_id="a")
    with pytest.raises(DigikeyCredentialError):
        DigikeySettings(client_id="c", client_secret="", account_id="a")
    with pytest.raises(DigikeyCredentialError):
        DigikeySettings(client_id="c", client_secret="s", account_id="   ")


@pytest.mark.parametrize(
    "values",
    [
        {"client_id": "SENSITIVE-MARKER ", "client_secret": "s", "account_id": "a"},
        {"client_id": "c", "client_secret": "SENSITIVE-MARKER\n", "account_id": "a"},
        {"client_id": "c", "client_secret": "s", "account_id": "SENSITIVE-MARKERé"},
        {"client_id": "c", "client_secret": "s", "account_id": "a\tb"},
    ],
)
def test_invalid_credential_configuration_is_sanitized(values: dict[str, str]) -> None:
    with pytest.raises(DigikeyCredentialError) as caught:
        DigikeySettings(**values)
    assert "SENSITIVE-MARKER" not in str(caught.value)


@dataclass
class FakeRunner:
    results: dict[str, subprocess.CompletedProcess[str] | Exception]
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = field(default_factory=list)

    def __call__(
        self, command: tuple[str, ...], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((command, kwargs))
        result = self.results.get(command[-2], subprocess.CompletedProcess(command, 1, "", ""))
        if isinstance(result, Exception):
            raise result
        return result


def completed(value: str = "value\n", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(("security",), returncode, value, "")


def keychain_results() -> dict[str, subprocess.CompletedProcess[str] | Exception]:
    return {
        "circuit-ci.digikey.production.client-id": completed("keychain-client\n"),
        "circuit-ci.digikey.production.client-secret": completed("keychain-secret\n"),
        "circuit-ci.digikey.production.account-id": completed("keychain-account\n"),
    }


def test_keychain_loader_requires_explicit_opt_in() -> None:
    runner = FakeRunner(keychain_results())

    def forbidden(command: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("the Keychain must not be consulted without opt-in")

    with pytest.raises(DigikeyCredentialError):
        load_keychain_settings(runner=forbidden)
    assert runner.calls == []


def test_keychain_loader_uses_security_with_exact_service_names() -> None:
    runner = FakeRunner(keychain_results())
    loaded = load_keychain_settings(allow_keychain_access=True, runner=runner)
    assert loaded.client_id.get_secret_value() == "keychain-client"
    assert loaded.client_secret.get_secret_value() == "keychain-secret"
    assert loaded.account_id.get_secret_value() == "keychain-account"
    assert [call[0] for call in runner.calls] == [
        ("/usr/bin/security", "find-generic-password", "-s", service, "-w")
        for _field, service in KEYCHAIN_SERVICES
    ]
    for _command, kwargs in runner.calls:
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["check"] is False
        assert isinstance(kwargs["timeout"], (int, float))


@pytest.mark.parametrize(
    "failure",
    [
        completed("", returncode=44),
        completed("\n"),
        subprocess.TimeoutExpired(("security",), 5),
        OSError("security missing"),
    ],
)
def test_keychain_loader_rejects_failed_empty_or_timed_out_reads(
    failure: subprocess.CompletedProcess[str] | Exception,
) -> None:
    results = keychain_results()
    results["circuit-ci.digikey.production.client-secret"] = failure
    with pytest.raises(DigikeyCredentialError) as caught:
        load_keychain_settings(allow_keychain_access=True, runner=FakeRunner(results))
    message = str(caught.value)
    assert "keychain-secret" not in message
    assert "circuit-ci.digikey.production.client-secret" in message


def test_keychain_loader_sanitizes_invalid_retrieved_values() -> None:
    results = keychain_results()
    results["circuit-ci.digikey.production.account-id"] = completed("SENSITIVE-MARKERé\n")
    with pytest.raises(DigikeyCredentialError) as caught:
        load_keychain_settings(allow_keychain_access=True, runner=FakeRunner(results))
    assert "SENSITIVE-MARKER" not in str(caught.value)


# --------------------------------------------------------------------------- construction


def test_default_construction_does_not_enable_live_network_access() -> None:
    client = DigikeyClient(settings())
    assert client.execution_mode == "OFFLINE"
    with pytest.raises(DigikeyLiveAccessNotEnabled):
        fetch_pricing(client)
    client.close()


def test_mock_transport_is_explicit_and_not_interchangeable_with_live() -> None:
    harness = Harness()
    client = make_client(harness)
    assert client.execution_mode == "MOCK"
    with pytest.raises(ValueError):
        DigikeyClient(settings(), transport=httpx2.MockTransport(harness), live=True)
    client.close()


# --------------------------------------------------------------------------- OAuth


def test_oauth_request_is_form_encoded_and_product_headers_are_fixed() -> None:
    harness = Harness()
    client = make_client(harness)
    fetch_pricing(client, "FIXTURE-MPN-1")
    token_request, pricing_request = harness.requests
    assert token_request.method == "POST"
    assert token_request.path == "/v1/oauth2/token"
    assert token_request.headers["content-type"].startswith("application/x-www-form-urlencoded")
    form = parse_qs(token_request.content.decode("utf-8"))
    assert form == {
        "grant_type": ["client_credentials"],
        "client_id": [CLIENT_ID],
        "client_secret": [CLIENT_SECRET],
    }
    assert pricing_request.method == "GET"
    assert pricing_request.path == "/products/v4/search/FIXTURE-MPN-1/pricing"
    assert pricing_request.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert pricing_request.headers["x-digikey-client-id"] == CLIENT_ID
    assert pricing_request.headers["x-digikey-account-id"] == ACCOUNT_ID
    assert pricing_request.headers["x-digikey-locale-site"] == "US"
    assert pricing_request.headers["x-digikey-locale-language"] == "en"
    assert pricing_request.headers["x-digikey-locale-currency"] == "USD"
    assert str(pricing_request.url).startswith(DIGIKEY_ORIGIN)


@pytest.mark.parametrize(
    "body",
    [
        {"token_type": "Bearer", "expires_in": 300},
        {"access_token": "", "token_type": "Bearer", "expires_in": 300},
        {"access_token": "t", "token_type": "Basic", "expires_in": 300},
        {"access_token": "t", "token_type": "Bearer", "expires_in": 0},
        {"access_token": "t", "token_type": "Bearer", "expires_in": -5},
        {"access_token": "t", "token_type": "Bearer", "expires_in": True},
        {"access_token": "t", "token_type": "Bearer", "expires_in": "300"},
        {"access_token": "bad token", "token_type": "Bearer", "expires_in": 300},
        {"access_token": "bad\ntoken", "token_type": "Bearer", "expires_in": 300},
        {"access_token": "tökén", "token_type": "Bearer", "expires_in": 300},
    ],
)
def test_token_response_is_strictly_validated(body: dict[str, object]) -> None:
    harness = Harness(token=lambda: httpx2.Response(200, json=body))
    client = make_client(harness)
    with pytest.raises(DigikeyInvalidResponse):
        fetch_pricing(client)
    assert harness.count("/pricing") == 0


def test_token_type_is_case_insensitive_bearer() -> None:
    harness = Harness(token=lambda: token_response(token_type="bearer"))
    client = make_client(harness)
    fetch_pricing(client)
    assert harness.count("/pricing") == 1


def test_token_lifetime_uses_the_returned_expiry_with_a_safety_margin() -> None:
    clock = FakeClock()
    tokens = iter([token_response(access_token="first"), token_response(access_token="second")])
    harness = Harness(token=lambda: next(tokens))
    client = make_client(harness, clock=clock)
    fetch_pricing(client)
    assert harness.count("/v1/oauth2/token") == 1
    clock.advance(239)  # expires_in 300 - 60 margin: still valid before 240
    fetch_pricing(client)
    assert harness.count("/v1/oauth2/token") == 1
    clock.advance(1)  # at the margin the cached token is no longer usable
    fetch_pricing(client)
    assert harness.count("/v1/oauth2/token") == 2
    assert harness.requests[-1].headers["authorization"] == "Bearer second"


def test_token_without_a_safe_remaining_lifetime_is_rejected() -> None:
    harness = Harness(token=lambda: token_response(expires_in=60))
    client = make_client(harness)
    with pytest.raises(DigikeyInvalidResponse):
        fetch_pricing(client)


def test_first_401_refreshes_once_and_retries() -> None:
    responses = iter(
        [
            httpx2.Response(401),
            empty_pricing_response(),
        ]
    )
    tokens = iter([token_response(access_token="first"), token_response(access_token="second")])
    harness = Harness(token=lambda: next(tokens), pricing=lambda: next(responses))
    client = make_client(harness)
    fetch_pricing(client)
    assert harness.count("/pricing") == 2
    assert harness.count("/v1/oauth2/token") == 2
    assert harness.requests[-1].headers["authorization"] == "Bearer second"


def test_repeated_401_terminates_without_further_retries() -> None:
    harness = Harness(pricing=lambda: httpx2.Response(401))
    client = make_client(harness)
    with pytest.raises(DigikeyUnauthorized):
        fetch_pricing(client)
    assert harness.count("/pricing") == 2
    assert harness.count("/v1/oauth2/token") == 2


# --------------------------------------------------------------------------- outcomes


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx2.Response(403), DigikeyForbidden),
        (httpx2.Response(404), DigikeyNotFound),
        (httpx2.Response(500), DigikeyUnexpectedStatus),
        (
            httpx2.Response(302, headers={"Location": "https://elsewhere.invalid/"}),
            DigikeyRedirectRejected,
        ),
        (httpx2.Response(200, text="{not json"), DigikeyInvalidResponse),
    ],
)
def test_distinct_failures_are_classified(
    response: httpx2.Response, expected: type[Exception]
) -> None:
    harness = Harness(pricing=lambda: response)
    client = make_client(harness)
    with pytest.raises(expected):
        fetch_pricing(client)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx2.ReadTimeout("read timed out"), DigikeyTimeout),
        (httpx2.ConnectError("connection failed"), DigikeyUnavailable),
        (httpx2.RemoteProtocolError("protocol failed"), DigikeyUnavailable),
    ],
)
def test_timeout_and_transport_failures_are_distinct(
    failure: Exception, expected: type[Exception]
) -> None:
    def raise_failure() -> httpx2.Response:
        raise failure

    harness = Harness(pricing=raise_failure)
    client = make_client(harness)
    with pytest.raises(expected):
        fetch_pricing(client)


def test_429_preserves_a_valid_numeric_retry_after() -> None:
    harness = Harness(pricing=lambda: httpx2.Response(429, headers={"Retry-After": "12"}))
    client = make_client(harness)
    with pytest.raises(DigikeyRateLimited) as caught:
        fetch_pricing(client)
    assert caught.value.retry_after_seconds == 12


@pytest.mark.parametrize("value", [None, "", "soon", "-3", "1.5", "9" * 5000])
def test_429_invalid_or_absent_retry_after_is_unknown(value: str | None) -> None:
    headers = {} if value is None else {"Retry-After": value}
    harness = Harness(pricing=lambda: httpx2.Response(429, headers=headers))
    client = make_client(harness)
    with pytest.raises(DigikeyRateLimited) as caught:
        fetch_pricing(client)
    assert caught.value.retry_after_seconds is None


def test_oversized_response_is_rejected() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(200, content=b"x" * (MAX_RESPONSE_BODY_BYTES + 1))
    )
    client = make_client(harness)
    with pytest.raises(DigikeyResponseTooLarge):
        fetch_pricing(client)


def test_error_response_body_is_not_decoded() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(
            429, content=b"x" * (MAX_RESPONSE_BODY_BYTES + 1), headers={"Retry-After": "3"}
        )
    )
    client = make_client(harness)
    with pytest.raises(DigikeyRateLimited) as caught:
        fetch_pricing(client)
    assert caught.value.retry_after_seconds == 3


def test_malformed_content_length_is_ignored() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(
            200, json=empty_pricing_json(), headers={"Content-Length": "not-a-number"}
        )
    )
    client = make_client(harness)
    fetch_pricing(client)
    assert harness.count("/pricing") == 1


@pytest.mark.parametrize(
    "text",
    [
        '{"ProductPricings": [], "ProductPricings": []}',
        '{"ProductPricings": NaN}',
        '{"ProductPricings": Infinity}',
        '{"ProductPricings": ',
    ],
)
def test_ambiguous_or_nonstandard_json_is_rejected(text: str) -> None:
    harness = Harness(pricing=lambda: httpx2.Response(200, text=text))
    client = make_client(harness)
    with pytest.raises(DigikeyInvalidResponse):
        fetch_pricing(client)


@pytest.mark.parametrize(
    "identifier",
    ["", " PADDED ", "A/B", "A?B", "A#B", "A\\B", "A%B", ".", "..", "x" * 201, "bad\nname"],
)
def test_malformed_product_identifiers_are_rejected_before_any_request(
    identifier: str,
) -> None:
    harness = Harness()
    client = make_client(harness)
    with pytest.raises(DigikeyInvalidIdentifier):
        fetch_pricing(client, identifier)
    with pytest.raises(DigikeyInvalidIdentifier):
        client.fetch_product_details(identifier, client.new_budget())
    assert harness.requests == []


def test_valid_identifier_targets_the_fixed_origin_exactly() -> None:
    harness = Harness()
    client = make_client(harness)
    fetch_pricing(client, "A@evil.example")
    request = harness.requests[-1]
    assert request.method == "GET"
    assert request.url.scheme == "https"
    assert request.url.host == "api.digikey.com"
    assert request.url.path == "/products/v4/search/A@evil.example/pricing"
    assert "A%40evil.example" in str(request.url)


# --------------------------------------------------------------------------- quota


def test_exhausted_quota_header_stops_further_product_requests() -> None:
    harness = Harness(
        pricing=lambda: empty_pricing_response({"X-RateLimit-Remaining": "0"}),
        details=empty_pricing_response,
    )
    client = make_client(harness)
    budget = client.new_budget()
    client.fetch_pricing("FIXTURE-MPN-1", budget)
    with pytest.raises(DigikeyQuotaExhausted):
        client.fetch_product_details("FIXTURE-MPN-1", budget)
    assert harness.count("/productdetails") == 0


def test_quota_exhaustion_persists_across_new_request_budgets() -> None:
    harness = Harness(
        pricing=lambda: empty_pricing_response({"X-RateLimit-Remaining": "0"}),
    )
    client = make_client(harness)
    fetch_pricing(client)
    with pytest.raises(DigikeyQuotaExhausted):
        fetch_pricing(client)
    assert harness.count("/pricing") == 1


def test_zero_quota_on_401_does_not_refresh_the_token() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(401, headers={"X-RateLimit-Remaining": "0"}),
    )
    client = make_client(harness)
    with pytest.raises(DigikeyQuotaExhausted):
        fetch_pricing(client)
    assert harness.count("/v1/oauth2/token") == 1
    assert harness.count("/pricing") == 1


def test_429_latches_quota_across_request_budgets() -> None:
    harness = Harness(pricing=lambda: httpx2.Response(429))
    client = make_client(harness)
    with pytest.raises(DigikeyRateLimited):
        fetch_pricing(client)
    with pytest.raises(DigikeyQuotaExhausted):
        fetch_pricing(client)
    assert harness.count("/pricing") == 1


def test_positive_remaining_quota_is_preserved_without_latching() -> None:
    harness = Harness(
        pricing=lambda: empty_pricing_response({"X-RateLimit-Remaining": "17"}),
    )
    client = make_client(harness)
    budget = client.new_budget()
    client.fetch_pricing("FIXTURE-MPN-1", budget)
    assert budget.quota_observations[-1].rate_remaining == 17
    fetch_pricing(client)
    assert harness.count("/pricing") == 2


@pytest.mark.parametrize("value", ["not-a-number", "-1", "1.5", "9" * 5000])
def test_malformed_quota_values_are_unknown_without_latching(value: str) -> None:
    harness = Harness(
        pricing=lambda: empty_pricing_response({"X-RateLimit-Remaining": value}),
    )
    client = make_client(harness)
    budget = client.new_budget()
    client.fetch_pricing("FIXTURE-MPN-1", budget)
    assert budget.quota_observations[-1].rate_remaining is None
    fetch_pricing(client)
    assert harness.count("/pricing") == 2


def test_conflicting_duplicate_numeric_headers_are_unknown() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(
            200,
            json=empty_pricing_json(),
            headers=[("X-RateLimit-Remaining", "5"), ("X-RateLimit-Remaining", "7")],
        )
    )
    client = make_client(harness)
    budget = client.new_budget()
    client.fetch_pricing("FIXTURE-MPN-1", budget)
    assert budget.quota_observations[-1].rate_remaining is None


def test_repeated_identical_numeric_headers_are_preserved() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(
            200,
            json=empty_pricing_json(),
            headers=[("X-RateLimit-Remaining", "5"), ("X-RateLimit-Remaining", "5")],
        )
    )
    client = make_client(harness)
    budget = client.new_budget()
    client.fetch_pricing("FIXTURE-MPN-1", budget)
    assert budget.quota_observations[-1].rate_remaining == 5


def test_conflicting_retry_after_headers_are_unknown() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(429, headers=[("Retry-After", "3"), ("Retry-After", "5")])
    )
    client = make_client(harness)
    with pytest.raises(DigikeyRateLimited) as caught:
        fetch_pricing(client)
    assert caught.value.retry_after_seconds is None


def test_request_budget_enforces_the_fixed_requirement_limits() -> None:
    budget = RequestBudget()
    for _ in range(2):
        budget.consume_product()
    with pytest.raises(DigikeyRequestBudgetExceeded):
        budget.consume_product()
    budget.consume_retry()
    with pytest.raises(DigikeyRequestBudgetExceeded):
        budget.consume_retry()
    for _ in range(2):
        budget.consume_oauth()
    with pytest.raises(DigikeyRequestBudgetExceeded):
        budget.consume_oauth()
    with pytest.raises(TypeError):
        RequestBudget(max_product_requests=100)  # type: ignore[call-arg]


# --------------------------------------------------------------------------- logging safety


def test_unsafe_httpx_info_logging_blocks_requests(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness()
    client = make_client(harness)
    with caplog.at_level(logging.INFO, logger="httpx2"):
        with pytest.raises(DigikeyUnsafeWireLogging):
            fetch_pricing(client)
    assert harness.requests == []


@pytest.mark.parametrize(
    "logger_name",
    [
        "httpcore2",
        "httpcore2.connection",
        "httpcore2.http11",
        "httpcore2.http2",
        "httpcore2.proxy",
        "httpcore2.socks",
    ],
)
def test_unsafe_httpcore_debug_logging_blocks_requests(
    logger_name: str, caplog: pytest.LogCaptureFixture
) -> None:
    harness = Harness()
    client = make_client(harness)
    with caplog.at_level(logging.DEBUG, logger=logger_name):
        with pytest.raises(DigikeyUnsafeWireLogging):
            fetch_pricing(client)
    assert harness.requests == []


def test_safe_default_logging_allows_requests() -> None:
    harness = Harness()
    client = make_client(harness)
    fetch_pricing(client)
    assert harness.count("/pricing") == 1


# --------------------------------------------------------------------------- diagnostics


def test_diagnostics_are_structured_and_never_contain_secrets() -> None:
    collected: list[DigikeyDiagnosticV1] = []
    harness = Harness()
    client = make_client(harness, diagnostics=collected.append)
    fetch_pricing(client)
    assert collected
    rendered = " ".join(diagnostic.model_dump_json() for diagnostic in collected)
    for secret in (CLIENT_ID, CLIENT_SECRET, ACCOUNT_ID, ACCESS_TOKEN, "FIXTURE-MPN-1"):
        assert secret not in rendered
    assert {diagnostic.operation for diagnostic in collected} == {
        "OAUTH2_TOKEN",
        "PRODUCT_PRICING",
    }


def test_retried_401_is_visible_in_diagnostics() -> None:
    collected: list[DigikeyDiagnosticV1] = []
    responses = iter([httpx2.Response(401), empty_pricing_response()])
    tokens = iter([token_response(access_token="first"), token_response(access_token="second")])
    harness = Harness(token=lambda: next(tokens), pricing=lambda: next(responses))
    client = make_client(harness, diagnostics=collected.append)
    fetch_pricing(client)
    pricing_events = [event for event in collected if event.operation == "PRODUCT_PRICING"]
    assert [(event.http_status, event.outcome) for event in pricing_events] == [
        (401, "REJECTED"),
        (200, "SUCCESS"),
    ]


def test_malformed_200_never_emits_a_success_diagnostic() -> None:
    collected: list[DigikeyDiagnosticV1] = []
    harness = Harness(pricing=lambda: httpx2.Response(200, text="{not json"))
    client = make_client(harness, diagnostics=collected.append)
    with pytest.raises(DigikeyInvalidResponse):
        fetch_pricing(client)
    pricing_events = [event for event in collected if event.operation == "PRODUCT_PRICING"]
    assert len(pricing_events) == 1
    assert pricing_events[0].outcome == "REJECTED"
    assert pricing_events[0].reason_code == "INVALID_RESPONSE"


def test_diagnostics_include_numeric_quota_fields() -> None:
    collected: list[DigikeyDiagnosticV1] = []
    harness = Harness(
        pricing=lambda: empty_pricing_response(
            {"X-RateLimit-Limit": "1000", "X-RateLimit-Remaining": "999"}
        )
    )
    client = make_client(harness, diagnostics=collected.append)
    fetch_pricing(client)
    pricing_event = [event for event in collected if event.operation == "PRODUCT_PRICING"][-1]
    assert pricing_event.quota is not None
    assert pricing_event.quota.rate_limit == 1000
    assert pricing_event.quota.rate_remaining == 999
    assert pricing_event.quota.burst_limit is None
    assert pricing_event.quota.burst_remaining is None


def test_response_envelope_repr_hides_the_payload() -> None:
    payload = DigikeyPricingResponseV1.model_validate(
        {"ProductPricings": [{"Description": {"ProductDescription": "PAYLOAD-MARKER"}}]}
    )
    envelope = DigikeyResponse(status_code=200, payload=payload)
    assert "PAYLOAD-MARKER" not in repr(envelope)


def test_public_errors_and_representations_do_not_leak_credentials_or_bodies() -> None:
    marker = "SENSITIVE-RESPONSE-MARKER"
    harness = Harness(pricing=lambda: httpx2.Response(200, text=marker))
    client = make_client(harness)
    with pytest.raises(DigikeyInvalidResponse) as caught:
        fetch_pricing(client)
    for rendered in (str(caught.value), repr(caught.value), repr(settings()), repr(client)):
        assert marker not in rendered
        assert CLIENT_SECRET not in rendered
        assert ACCOUNT_ID not in rendered
        assert ACCESS_TOKEN not in rendered


def test_client_closes_resources_and_rejects_use_after_close() -> None:
    harness = Harness()
    client = make_client(harness)
    with client as entered:
        assert entered is client
        fetch_pricing(client)
    with pytest.raises(DigikeyUnavailable):
        fetch_pricing(client)


def test_details_operation_uses_the_quoted_current_sku_path() -> None:
    harness = Harness(details=lambda: httpx2.Response(200, json={"Product": {}}))
    client = make_client(harness)
    client.fetch_product_details("111-ND", client.new_budget())
    details_request = harness.requests[-1]
    assert details_request.path == "/products/v4/search/111-ND/productdetails"
    assert details_request.params == {}


def test_product_pricing_query_parameters_are_fixed() -> None:
    harness = Harness()
    client = make_client(harness)
    fetch_pricing(client)
    assert harness.requests[-1].params == {
        "limit": "10",
        "offset": "0",
        "inStock": "false",
        "excludeMarketplace": "false",
        "excludeTariff": "false",
    }


def test_validation_error_rendering_hides_credential_inputs() -> None:
    with pytest.raises(DigikeyCredentialError) as caught:
        DigikeySettings.model_validate(
            {"client_id": "c", "client_secret": "SENSITIVE-MARKER", "account_id": 5}
        )
    assert "SENSITIVE-MARKER" not in str(caught.value)


# --------------------------------------------------------------------------- R2 regression contracts


def test_r2a_budget_rejects_invalid_initial_counters() -> None:
    for value in (-1, True, 1.5, "1"):
        with pytest.raises((TypeError, ValueError)):
            RequestBudget(product_requests=value)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        RequestBudget(product_requests=3)


def test_r2a_budget_counters_and_limits_are_read_only() -> None:
    budget = RequestBudget()
    with pytest.raises(AttributeError):
        budget.product_requests = 0  # type: ignore[misc]
    with pytest.raises(AttributeError):
        budget.MAX_PRODUCT_REQUESTS = 99  # type: ignore[misc]
    budget.consume_product()
    budget.consume_product()
    with pytest.raises(DigikeyRequestBudgetExceeded):
        budget.consume_product()


def test_r2b_quota_latches_before_redirect_rejection() -> None:
    harness = Harness(
        pricing=lambda: httpx2.Response(
            302,
            headers={"Location": "https://example.invalid/", "X-RateLimit-Remaining": "0"},
        )
    )
    client = make_client(harness)
    budget = client.new_budget()
    with pytest.raises(DigikeyRedirectRejected):
        client.fetch_pricing("FIXTURE-MPN-1", budget)
    before = len(harness.requests)
    with pytest.raises(DigikeyQuotaExhausted):
        client.fetch_pricing("FIXTURE-MPN-1", client.new_budget())
    assert len(harness.requests) == before
    assert any(observation.rate_remaining == 0 for observation in budget.quota_observations)


def test_r2b_invalid_json_retains_status_and_quota() -> None:
    events: list[DigikeyDiagnosticV1] = []
    harness = Harness(
        pricing=lambda: httpx2.Response(200, text="{", headers={"X-RateLimit-Remaining": "3"})
    )
    client = make_client(harness, diagnostics=events.append)
    with pytest.raises(DigikeyInvalidResponse):
        fetch_pricing(client)
    assert events[-1].http_status == 200
    assert events[-1].quota is not None
    assert events[-1].quota.rate_remaining == 3


def test_r2d_delayed_token_rejects_when_no_safe_lifetime_remains() -> None:
    clock = FakeClock()

    def token() -> httpx2.Response:
        clock.advance(241)
        return token_response(expires_in=300)

    harness = Harness(token=token)
    client = make_client(harness, clock=clock)
    with pytest.raises(DigikeyInvalidResponse):
        fetch_pricing(client)
    assert harness.count("/pricing") == 0
    assert harness.count("/v1/oauth2/token") == 1


# --------------------------------------------------------------------------- R3 regression contracts


def test_r3a_live_must_be_explicit_bool() -> None:
    with pytest.raises(TypeError):
        DigikeyClient(settings(), live="false")  # type: ignore[arg-type]


def test_r3a_keychain_access_must_be_explicit_bool() -> None:
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    def runner(command: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs))
        return completed("unexpected\n")

    with pytest.raises(TypeError):
        load_keychain_settings(allow_keychain_access="false", runner=runner)  # type: ignore[arg-type]
    assert calls == []


def test_r3b_unpaired_surrogate_credential_rejected_safely() -> None:
    marker = "SYNTHETIC-REVIEW-MARKER"
    with pytest.raises(DigikeyCredentialError) as caught:
        DigikeySettings(
            client_id="synthetic-id",
            client_secret=marker + "\ud800",
            account_id="synthetic-account",
        )
    assert marker not in str(caught.value)


class _CloseFailure(httpx2.SyncByteStream):
    def __iter__(self):
        yield b""

    def close(self) -> None:
        raise httpx2.ReadError("synthetic close failure")


def test_r3g_429_latches_even_if_close_fails() -> None:
    harness = Harness(pricing=lambda: httpx2.Response(429, stream=_CloseFailure()))
    client = make_client(harness)
    with pytest.raises(DigikeyRateLimited):
        fetch_pricing(client)
    before = len(harness.requests)
    with pytest.raises(DigikeyQuotaExhausted):
        fetch_pricing(client)
    assert len(harness.requests) == before


def test_r3k_budget_new_counters_zero_only() -> None:
    for counter in ("product_requests", "product_retries", "oauth_requests"):
        with pytest.raises((TypeError, ValueError)):
            RequestBudget(**{counter: 1})


def test_r4_keychain_decode_failure_is_sanitized() -> None:
    marker = b"SYNTHETIC-PRIVATE-TEST-MARKER-\xff"

    def runner(command: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise UnicodeDecodeError(
            "utf-8", marker, len(marker) - 1, len(marker), "invalid start byte"
        )

    with pytest.raises(DigikeyCredentialError) as caught:
        load_keychain_settings(allow_keychain_access=True, runner=runner)
    assert "SYNTHETIC-PRIVATE-TEST-MARKER" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("client_id", "PRIVATE-CONTROL\r\n"),
        ("account_id", "PRIVATE-CONTROL\t"),
        ("client_secret", "PRIVATE-SURROGATE\ud800"),
    ],
)
def test_r5_credential_snapshot_revalidates_unchecked_copies(field: str, invalid: str) -> None:
    original = settings()
    harness = Harness()
    with pytest.raises(ValueError):
        setattr(original, field, SecretStr(invalid))
    # model_copy(update=...) is explicitly unvalidated by Pydantic.
    unchecked = original.model_copy(update={field: SecretStr(invalid)})
    with pytest.raises(DigikeyCredentialError) as caught:
        DigikeyClient(unchecked, transport=httpx2.MockTransport(harness))
    assert "PRIVATE-" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert harness.requests == []
    with DigikeyClient(original, transport=httpx2.MockTransport(harness)) as client:
        with pytest.raises(ValueError):
            setattr(original, field, SecretStr(invalid))
        fetch_pricing(client)
    assert harness.count("/token") == harness.count("/pricing") == 1


def test_r5_client_uses_detached_credential_snapshot_without_loading_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = settings()
    harness = Harness()

    def forbidden_settings_init(*args: object, **kwargs: object) -> None:
        raise AssertionError("client must not consult settings sources again")

    monkeypatch.setattr(DigikeySettings, "__init__", forbidden_settings_init)
    with DigikeyClient(cfg, transport=httpx2.MockTransport(harness)) as client:
        fetch_pricing(client)
    assert harness.requests[-1].headers["x-digikey-client-id"] == CLIENT_ID


class ShutdownFailureTransport(httpx2.MockTransport):
    def __init__(self, handler: Callable[[httpx2.Request], httpx2.Response]) -> None:
        super().__init__(handler)
        self.closes = 0

    def close(self) -> None:
        self.closes += 1
        raise httpx2.CloseError("PRIVATE-SHUTDOWN-MARKER")


def test_r5_shutdown_failure_is_sanitized_and_client_closed() -> None:
    harness = Harness()
    transport = ShutdownFailureTransport(harness)
    client = DigikeyClient(settings(), transport=transport)
    fetch_pricing(client)
    with pytest.raises(DigikeyClientError) as caught:
        client.close()
    assert "PRIVATE-SHUTDOWN-MARKER" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert client._token is None
    client.close()
    assert transport.closes == 1
    with pytest.raises(DigikeyUnavailable):
        fetch_pricing(client)
    assert harness.count("/pricing") == 1


def test_r5_shutdown_failure_does_not_replace_primary_exception() -> None:
    harness = Harness()
    transport = ShutdownFailureTransport(harness)
    primary = RuntimeError("synthetic primary failure")
    with pytest.raises(RuntimeError) as caught:
        with DigikeyClient(settings(), transport=transport) as client:
            fetch_pricing(client)
            raise primary
    assert caught.value is primary
    assert "DigiKey client shutdown also failed" in primary.__notes__
    assert "PRIVATE-SHUTDOWN-MARKER" not in repr(primary.__notes__)
    assert transport.closes == 1 and client._token is None
