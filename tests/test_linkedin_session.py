"""Tests for the authenticated LinkedIn session shared by the clients."""

import asyncio

import httpx
import pytest

from app.clients.linkedin_session import (
    LinkedInCredentialsError,
    LinkedInSession,
    LinkedInSessionInvalidError,
    create_authenticated_http_client,
    redirected_to_authentication,
    session_invalidated,
)
from app.core.config import Settings


def make_session(li_at: str, jsessionid: str) -> LinkedInSession:
    """Builds a session over an HTTP client that is never used for requests."""

    return LinkedInSession(
        httpx.AsyncClient(),
        Settings(linkedin_li_at=li_at, linkedin_jsessionid=jsessionid),
    )


def test_csrf_token_removes_quotes_from_jsessionid() -> None:
    """Derives the CSRF token from the quoted JSESSIONID cookie value."""

    session = make_session("li-at-test", '"ajax:123"')

    assert session.csrf_token == "ajax:123"


def test_require_credentials_accepts_configured_cookies() -> None:
    """Allows requests when both LinkedIn cookies are configured."""

    make_session("li-at-test", "session-test").require_credentials("test_integration")


@pytest.mark.parametrize(("li_at", "jsessionid"), [("", "session-secret"), ("li-at-secret", "")])
def test_require_credentials_rejects_missing_cookie_without_logging_secrets(
    li_at: str,
    jsessionid: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Fails and logs the integration name when any cookie is missing."""

    session = make_session(li_at, jsessionid)

    with caplog.at_level("ERROR"), pytest.raises(LinkedInCredentialsError):
        session.require_credentials("test_integration")

    record = next(item for item in caplog.records if getattr(item, "event", None))
    assert record.__dict__["integration"] == "test_integration"
    assert record.__dict__["reason"] == "credentials_missing"
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    ("final_url", "redirect_url", "expected"),
    [
        ("https://www.linkedin.com/jobs/", None, False),
        ("https://www.linkedin.com/authwall?trk=x", None, True),
        ("https://www.linkedin.com/jobs/", "https://www.linkedin.com/checkpoint/lg", True),
        ("https://www.linkedin.com/login", None, True),
    ],
)
def test_redirected_to_authentication_checks_final_url_and_history(
    final_url: str,
    redirect_url: str | None,
    expected: bool,
) -> None:
    """Detects login, authwall, and checkpoint pages in the response or its redirects."""

    history = (
        [httpx.Response(302, request=httpx.Request("GET", redirect_url))]
        if redirect_url is not None
        else []
    )
    response = httpx.Response(
        200,
        request=httpx.Request("GET", final_url),
        history=history,
    )

    assert redirected_to_authentication(response) is expected


INVALIDATED_SESSION_COOKIES = [
    'li_at="delete me"; Path=/; Domain=.www.linkedin.com; Max-Age=0',
    'li_a="delete me"; Path=/; Domain=.www.linkedin.com; Max-Age=0',
]


@pytest.mark.parametrize(
    ("set_cookies", "expected"),
    [
        (INVALIDATED_SESSION_COOKIES, True),
        (["li_at=delete me; Path=/; Max-Age=0"], True),
        (['li_a="delete me"; Path=/'], False),
        (["li_at=refreshed-session; Path=/"], False),
        ([], False),
    ],
)
def test_session_invalidated_detects_cleared_session_cookie(
    set_cookies: list[str],
    expected: bool,
) -> None:
    """Recognizes only LinkedIn clearing the li_at session cookie."""

    response = httpx.Response(
        302,
        headers=[("set-cookie", value) for value in set_cookies],
        request=httpx.Request("GET", "https://www.linkedin.com/voyager/api/me"),
    )

    assert session_invalidated(response) is expected


def test_authenticated_client_stops_redirect_loop_when_session_is_rejected() -> None:
    """Raises an invalid-session error on the first redirect instead of looping."""

    requests: list[httpx.Request] = []

    def clear_session(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers=[("location", str(request.url))]
            + [("set-cookie", value) for value in INVALIDATED_SESSION_COOKIES],
            request=request,
        )

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-test", linkedin_jsessionid="session-test")
        transport = httpx.MockTransport(clear_session)
        async with create_authenticated_http_client(settings, transport) as http_client:
            with pytest.raises(LinkedInSessionInvalidError):
                await http_client.get("https://www.linkedin.com/voyager/api/me")

    asyncio.run(call_client())

    assert len(requests) == 1


def test_authenticated_client_returns_responses_with_valid_session() -> None:
    """Leaves responses untouched when LinkedIn keeps the session cookie."""

    def return_ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok", request=request)

    async def call_client() -> None:
        settings = Settings(linkedin_li_at="li-at-test", linkedin_jsessionid="session-test")
        transport = httpx.MockTransport(return_ok)
        async with create_authenticated_http_client(settings, transport) as http_client:
            response = await http_client.get("https://www.linkedin.com/jobs/")
            assert response.text == "ok"

    asyncio.run(call_client())
