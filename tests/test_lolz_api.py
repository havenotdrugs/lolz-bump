from collections.abc import Awaitable, Callable

import aiohttp
import pytest

from lolz_bump.lolz_api import (
    BumpResult,
    _parse_wait_seconds,
    bump_thread,
    get_me,
    get_thread,
    post_message,
)


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str] | None = None, body: dict | None = None):
        self.status = status
        self.headers = headers or {}
        self._body = {"ok": True} if body is None else body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[tuple[tuple, dict]] = []

    def post(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self._responses.pop(0)


def make_sleep_recorder() -> tuple[list[float], Callable[[float], Awaitable[None]]]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return sleeps, fake_sleep


def cooldown_body(wait_text: str) -> dict:
    return {
        "errors": [
            "Согласно вашим правам вы можете поднимать тему раз в 12 часов."
            f"<br>\nВы должны подождать {wait_text}, чтобы поднять эту тему"
        ]
    }


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Вы должны подождать 10 часов 9 минут 28 секунд, чтобы поднять эту тему", 36568.0),
        ("Вы должны подождать 1 день 2 часа 3 минуты 4 секунды, чтобы поднять эту тему", 93784.0),
        ("Вы должны подождать 2 минуты, чтобы поднять эту тему", 120.0),
        ("Вы должны подождать 45 секунд, чтобы поднять эту тему", 45.0),
        ("Доступ запрещён", None),
    ],
)
def test_parse_wait_seconds(message: str, expected: float | None) -> None:
    assert _parse_wait_seconds(message) == expected


@pytest.mark.asyncio
async def test_bump_thread_retries_429_immediately_then_success() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "3"}, body={"errors": ["Too many requests"]}),
            FakeResponse(200, body={"status": "ok"}),
        ]
    )

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        sleep_func=fake_sleep,
    )

    assert isinstance(result, BumpResult)
    assert result.success is True
    assert result.status_code == 200
    assert result.attempts == 2
    assert sleeps == []
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_bump_thread_retries_5xx_immediately_until_exhausted_and_keeps_status() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(500, body={"errors": ["first failure"]}),
            FakeResponse(503, body={"errors": ["second failure"]}),
            FakeResponse(502, body={"errors": ["backend failed"]}),
        ]
    )

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        max_attempts=3,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 502
    assert result.attempts == 3
    assert result.error_message == "backend failed"
    assert sleeps == []
    assert len(session.calls) == 3


@pytest.mark.asyncio
async def test_bump_thread_stops_on_400() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession([FakeResponse(400, body={"errors": ["bad request"]})])

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 400
    assert result.attempts == 1
    assert result.error_message == "bad request"
    assert sleeps == []


@pytest.mark.asyncio
async def test_bump_thread_waits_parsed_time_on_403_then_success() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(403, body=cooldown_body("6 секунд")),
            FakeResponse(200, body={"status": "ok"}),
        ]
    )

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        sleep_func=fake_sleep,
    )

    assert result.success is True
    assert result.status_code == 200
    assert result.attempts == 2
    assert sleeps == [6.0]


@pytest.mark.asyncio
async def test_bump_thread_does_not_retry_403_without_wait() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(403, body={"errors": ["You do not have permission"]}),
            FakeResponse(200, body={"status": "ok"}),
        ]
    )

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 403
    assert result.attempts == 1
    assert result.error_message == "You do not have permission"
    assert sleeps == []
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_bump_thread_does_not_wait_when_403_wait_exceeds_limit() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(403, body=cooldown_body("10 часов 9 минут 28 секунд")),
            FakeResponse(200, body={"status": "ok"}),
        ]
    )

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 403
    assert result.attempts == 1
    assert "Вы должны подождать 10 часов 9 минут 28 секунд" in (result.error_message or "")
    assert sleeps == []
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_bump_thread_does_not_sleep_after_last_403_attempt() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(403, body=cooldown_body("6 секунд")),
            FakeResponse(403, body=cooldown_body("7 секунд")),
        ]
    )

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        max_attempts=2,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 403
    assert result.attempts == 2
    assert "Вы должны подождать 7 секунд" in (result.error_message or "")
    assert sleeps == [6.0]


@pytest.mark.asyncio
async def test_bump_thread_does_not_retry_network_error() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession([aiohttp.ClientError("connection reset")])

    result = await bump_thread(
        session=session,
        token="token",
        thread_id=42,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code is None
    assert result.attempts == 1
    assert result.error_message == "request failed: connection reset"
    assert sleeps == []
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_get_thread_checks_access_without_bumping() -> None:
    session = FakeSession([FakeResponse(200, body={"thread_id": 42})])

    result = await get_thread(session=session, token="token", thread_id=42)

    assert result.success is True
    assert result.status_code == 200
    assert session.calls[0][0][0].endswith("/threads/42")


@pytest.mark.asyncio
async def test_get_me_returns_user_payload() -> None:
    session = FakeSession([FakeResponse(200, body={"user": {"user_id": 1}})])

    payload = await get_me(session=session, token="token")

    assert payload == {"user": {"user_id": 1}}
    assert session.calls[0][0][0].endswith("/users/me")


@pytest.mark.asyncio
async def test_get_me_returns_none_on_http_error() -> None:
    session = FakeSession([FakeResponse(403)])

    assert await get_me(session=session, token="token") is None


@pytest.mark.asyncio
async def test_post_message_creates_post_in_thread() -> None:
    session = FakeSession([FakeResponse(200, body={"post": {"post_id": 9}})])

    result = await post_message(session=session, token="token", thread_id=42, message="Привет")

    assert result.success is True
    assert result.status_code == 200
    assert session.calls[0][0][0].endswith("/posts")
    assert session.calls[0][1]["json"] == {"post_body": "Привет", "thread_id": 42}


@pytest.mark.asyncio
async def test_post_message_retries_429_immediately_then_success() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "3"}),
            FakeResponse(200, body={}),
        ]
    )

    result = await post_message(
        session=session,
        token="token",
        thread_id=42,
        message="Привет",
        sleep_func=fake_sleep,
    )

    assert result.success is True
    assert result.status_code == 200
    assert result.attempts == 2
    assert sleeps == []


@pytest.mark.asyncio
async def test_post_message_retries_5xx_immediately_and_keeps_status() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(500, body={"errors": ["first failure"]}),
            FakeResponse(503, body={"errors": ["post failed"]}),
        ]
    )

    result = await post_message(
        session=session,
        token="token",
        thread_id=42,
        message="Привет",
        max_attempts=2,
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 503
    assert result.attempts == 2
    assert result.error_message == "post failed"
    assert sleeps == []


@pytest.mark.asyncio
async def test_post_message_waits_parsed_time_on_403_then_success() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(403, body={"errors": ["Вы должны подождать 3 секунды, чтобы ответить в эту тему"]}),
            FakeResponse(200, body={"post": {"post_id": 9}}),
        ]
    )

    result = await post_message(
        session=session,
        token="token",
        thread_id=42,
        message="Привет",
        sleep_func=fake_sleep,
    )

    assert result.success is True
    assert result.status_code == 200
    assert result.attempts == 2
    assert sleeps == [3.0]


@pytest.mark.asyncio
async def test_post_message_does_not_retry_403_without_wait() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession(
        [
            FakeResponse(403, body={"errors": ["You do not have permission"]}),
            FakeResponse(200, body={}),
        ]
    )

    result = await post_message(
        session=session,
        token="token",
        thread_id=42,
        message="Привет",
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 403
    assert result.attempts == 1
    assert result.error_message == "You do not have permission"
    assert sleeps == []
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_post_message_fails_immediately_on_400() -> None:
    sleeps, fake_sleep = make_sleep_recorder()
    session = FakeSession([FakeResponse(400, body={"errors": ["bad post"]})])

    result = await post_message(
        session=session,
        token="token",
        thread_id=42,
        message="Привет",
        sleep_func=fake_sleep,
    )

    assert result.success is False
    assert result.status_code == 400
    assert result.attempts == 1
    assert result.error_message == "bad post"
    assert sleeps == []
