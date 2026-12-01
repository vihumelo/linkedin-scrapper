"""Offline tests for the LinkedIn HTML client job searches."""

import asyncio

import httpx
import pytest

from app.clients.linkedin_html_client import LinkedInHtmlClient
from app.clients.linkedin_session import (
    LinkedInAuthenticationError,
    LinkedInCredentialsError,
    LinkedInResponseError,
    LinkedInSession,
    LinkedInSessionInvalidError,
    LinkedInTimeoutError,
    create_authenticated_http_client,
)
from app.core.config import Settings


@pytest.mark.parametrize("f_tpr", ["r86400", "r604800", "r2592000"])
def test_search_jobs_sends_location_and_time_filter(f_tpr: str) -> None:
    """Includes LinkedIn's geo and date filters in the upstream search URL."""

    requests: list[httpx.Request] = []

    def return_results(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text="<html>results</html>",
            headers={"content-type": "text/html"},
            request=request,
        )

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-test", linkedin_jsessionid="session-test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(return_results)) as http_client:
            linkedin_client = LinkedInHtmlClient(LinkedInSession(http_client, settings))
            await linkedin_client.search_jobs(
                keywords="software engineer",
                geo_id="90009574",
                f_tpr=f_tpr,
                start=25,
            )

    asyncio.run(call_client())

    assert len(requests) == 1
    request = requests[0]
    assert request.url.path == "/jobs/search-results/"
    params = request.url.params
    assert params["keywords"] == "software engineer"
    assert params["geoId"] == "90009574"
    assert params["f_TPR"] == f_tpr
    assert params["origin"] == "SEMANTIC_SEARCH_LANDING_PAGE"
    assert params["start"] == "25"
    assert "f_C" not in params


@pytest.mark.parametrize(
    ("keywords", "expected_keywords"),
    [(None, "jobs"), ("quality analyst", "quality analyst")],
)
def test_search_jobs_sends_company_filter(
    keywords: str | None,
    expected_keywords: str,
) -> None:
    """Uses the company ID filter and only falls back to the generic keyword when needed."""

    requests: list[httpx.Request] = []

    def return_results(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text="<html>results</html>",
            headers={"content-type": "text/html"},
            request=request,
        )

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-test", linkedin_jsessionid="session-test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(return_results)) as http_client:
            linkedin_client = LinkedInHtmlClient(LinkedInSession(http_client, settings))
            await linkedin_client.search_jobs(
                keywords=keywords,
                geo_id="90009574",
                f_tpr="r2592000",
                start=0,
                company_id="1185",
            )

    asyncio.run(call_client())

    assert len(requests) == 1
    params = requests[0].url.params
    assert params["keywords"] == expected_keywords
    assert params["f_C"] == "1185"
    assert params["geoId"] == "90009574"
    assert params["f_TPR"] == "r2592000"
    assert params["start"] == "0"


def test_search_jobs_requires_credentials_before_request() -> None:
    """Does not send a request when the authentication cookies are missing."""

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"Should not send a request to {request.url}.")

    async def call_client() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called)) as http_client:
            client = LinkedInHtmlClient(
                LinkedInSession(http_client, Settings(linkedin_li_at="", linkedin_jsessionid=""))
            )
            with pytest.raises(LinkedInCredentialsError):
                await client.search_jobs("python", "1", "r86400", 0)

    asyncio.run(call_client())


@pytest.mark.parametrize(
    ("network_error", "expected_error"),
    [
        (httpx.ReadTimeout, LinkedInTimeoutError),
        (httpx.ConnectError, LinkedInResponseError),
    ],
)
def test_search_jobs_maps_network_errors(
    network_error: type[httpx.RequestError],
    expected_error: type[Exception],
) -> None:
    """Maps timeouts and other network errors to safe integration errors."""

    def fail_request(request: httpx.Request) -> httpx.Response:
        raise network_error("network failure", request=request)

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-test", linkedin_jsessionid="session-test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_request)) as http_client:
            client = LinkedInHtmlClient(LinkedInSession(http_client, settings))
            with pytest.raises(expected_error):
                await client.search_jobs("python", "1", "r86400", 0)

    asyncio.run(call_client())


@pytest.mark.parametrize(
    ("status_code", "content_type", "body", "expected_error"),
    [
        (401, "text/html", "login", LinkedInAuthenticationError),
        (500, "text/html", "error", LinkedInResponseError),
        (200, "application/json", "{}", LinkedInResponseError),
        (200, "text/html", "  ", LinkedInResponseError),
    ],
)
def test_search_jobs_rejects_invalid_upstream_responses(
    status_code: int,
    content_type: str,
    body: str,
    expected_error: type[Exception],
) -> None:
    """Rejects authentication failures, HTTP errors, and invalid search pages."""

    def return_response(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            text=body,
            headers={"content-type": content_type},
            request=request,
        )

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-test", linkedin_jsessionid="session-test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(return_response)) as http_client:
            client = LinkedInHtmlClient(LinkedInSession(http_client, settings))
            with pytest.raises(expected_error):
                await client.search_jobs("python", "1", "r86400", 0)

    asyncio.run(call_client())


def clear_linkedin_session(request: httpx.Request) -> httpx.Response:
    """Simulates LinkedIn rejecting the session: a self-redirect that clears li_at."""

    return httpx.Response(
        302,
        headers=[
            ("location", str(request.url)),
            ("set-cookie", 'li_at="delete me"; Path=/; Max-Age=0'),
        ],
        request=request,
    )


def test_search_jobs_reports_invalid_session(caplog: pytest.LogCaptureFixture) -> None:
    """Raises and logs an invalid-session error without exposing the configured cookies."""

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-secret", linkedin_jsessionid="session-secret")
        transport = httpx.MockTransport(clear_linkedin_session)
        async with create_authenticated_http_client(settings, transport) as http_client:
            client = LinkedInHtmlClient(LinkedInSession(http_client, settings))
            with pytest.raises(LinkedInSessionInvalidError):
                await client.search_jobs("python", "1", "r86400", 0)

    with caplog.at_level("ERROR"):
        asyncio.run(call_client())

    record = next(
        item for item in caplog.records if item.__dict__.get("event") == "upstream.session.invalid"
    )
    assert record.levelname == "ERROR"
    assert record.__dict__["integration"] == "linkedin_jobs_search"
    assert "secret" not in caplog.text
