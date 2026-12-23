from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any, Callable

import aiohttp

API_BASE = "https://prod-api.lolz.live"
DEFAULT_API_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_FORBIDDEN_WAIT_SECONDS = 60.0

_BR_TAG_RE = re.compile(r"<br\s*/?>\s*", re.IGNORECASE)
_WAIT_AFTER_RE = re.compile(r"подождать\s+([^,\n]+)", re.IGNORECASE)
_WAIT_PART_RE = re.compile(r"(\d+)\s*([а-яёa-z]+)", re.IGNORECASE)


@dataclass(frozen=True)
class BumpResult:
    success: bool
    thread_id: int
    status_code: int | None
    attempts: int
    payload: dict[str, Any] | None
    error_message: str | None


async def _read_error_payload(response: aiohttp.ClientResponse) -> Any | None:
    try:
        return await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return None


def _error_message_from_payload(payload: Any, status: int) -> str:
    if isinstance(payload, dict):
        errors = payload.get("errors")
        if isinstance(errors, str):
            errors = [errors]
        if isinstance(errors, list):
            messages = [
                _BR_TAG_RE.sub("\n", str(item)).strip()
                for item in errors
                if str(item).strip()
            ]
            messages = [message for message in messages if message]
            if messages:
                return "\n".join(messages)

        for key in ("message", "error"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return _BR_TAG_RE.sub("\n", value).strip()

    return f"request failed with status {status}"


def _parse_wait_seconds(message: str) -> float | None:
    match = _WAIT_AFTER_RE.search(message)
    if match is None:
        return None

    total_seconds = 0
    found = False
    for amount_raw, unit_raw in _WAIT_PART_RE.findall(match.group(1)):
        unit = unit_raw.lower()
        if unit.startswith("сек"):
            multiplier = 1
        elif unit.startswith("мин"):
            multiplier = 60
        elif unit.startswith("час"):
            multiplier = 3600
        elif unit.startswith(("дн", "ден")):
            multiplier = 86400
        else:
            continue
        total_seconds += int(amount_raw) * multiplier
        found = True

    if not found:
        return None
    return float(total_seconds)


async def _post_with_retries(
    *,
    session: aiohttp.ClientSession,
    url: str,
    headers: dict[str, str],
    thread_id: int,
    json_body: dict[str, Any] | None,
    timeout_seconds: float,
    max_attempts: int,
    sleep_func: Callable[[float], Any],
    max_forbidden_wait_seconds: float,
) -> BumpResult:
    for attempt in range(1, max_attempts + 1):
        status: int | None = None
        wait_seconds_to_sleep: float | None = None
        try:
            request_kwargs: dict[str, Any] = {
                "headers": headers,
                "timeout": timeout_seconds,
            }
            if json_body is not None:
                request_kwargs["json"] = json_body

            async with session.post(url, **request_kwargs) as response:
                status = response.status

                if status == 429 or 500 <= status < 600:
                    if attempt < max_attempts:
                        continue
                    payload = await _read_error_payload(response)
                    return BumpResult(
                        success=False,
                        thread_id=thread_id,
                        status_code=status,
                        attempts=attempt,
                        payload=None,
                        error_message=_error_message_from_payload(payload, status),
                    )

                if status == 403:
                    payload = await _read_error_payload(response)
                    error_message = _error_message_from_payload(payload, status)
                    wait_seconds = _parse_wait_seconds(error_message)
                    if (
                        attempt < max_attempts
                        and wait_seconds is not None
                        and wait_seconds <= max_forbidden_wait_seconds
                    ):
                        wait_seconds_to_sleep = wait_seconds
                    else:
                        return BumpResult(
                            success=False,
                            thread_id=thread_id,
                            status_code=status,
                            attempts=attempt,
                            payload=None,
                            error_message=error_message,
                        )
                elif status >= 400:
                    payload = await _read_error_payload(response)
                    return BumpResult(
                        success=False,
                        thread_id=thread_id,
                        status_code=status,
                        attempts=attempt,
                        payload=None,
                        error_message=_error_message_from_payload(payload, status),
                    )
                else:
                    payload = await response.json()
                    return BumpResult(
                        success=True,
                        thread_id=thread_id,
                        status_code=status,
                        attempts=attempt,
                        payload=payload,
                        error_message=None,
                    )
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            error_message = f"request failed: {exc}" if str(exc) else f"request failed: {type(exc).__name__}"
            return BumpResult(
                success=False,
                thread_id=thread_id,
                status_code=status,
                attempts=attempt,
                payload=None,
                error_message=error_message,
            )

        if wait_seconds_to_sleep is not None:
            await sleep_func(wait_seconds_to_sleep)

    return BumpResult(
        success=False,
        thread_id=thread_id,
        status_code=None,
        attempts=max_attempts,
        payload=None,
        error_message="request failed after retries",
    )


async def get_me(
    session: aiohttp.ClientSession,
    token: str,
    timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    url = f"{API_BASE}/users/me"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        async with session.get(url, headers=headers, timeout=timeout_seconds) as response:
            if response.status >= 400:
                return None
            return await response.json()
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None


async def post_message(
    session: aiohttp.ClientSession,
    token: str,
    thread_id: int,
    message: str,
    timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    max_attempts: int = 5,
    sleep_func: Callable[[float], Any] = asyncio.sleep,
    max_forbidden_wait_seconds: float = DEFAULT_MAX_FORBIDDEN_WAIT_SECONDS,
) -> BumpResult:
    return await _post_with_retries(
        session=session,
        url=f"{API_BASE}/posts",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        thread_id=thread_id,
        json_body={"post_body": message, "thread_id": thread_id},
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        sleep_func=sleep_func,
        max_forbidden_wait_seconds=max_forbidden_wait_seconds,
    )


async def get_thread(
    session: aiohttp.ClientSession,
    token: str,
    thread_id: int,
    timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
) -> BumpResult:
    url = f"{API_BASE}/threads/{thread_id}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        async with session.get(url, headers=headers, timeout=timeout_seconds) as response:
            if response.status >= 400:
                return BumpResult(False, thread_id, response.status, 1, None, f"request failed with status {response.status}")
            return BumpResult(True, thread_id, response.status, 1, await response.json(), None)
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return BumpResult(False, thread_id, None, 1, None, "request failed")


async def bump_thread(
    session: aiohttp.ClientSession,
    token: str,
    thread_id: int,
    timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    max_attempts: int = 5,
    sleep_func: Callable[[float], Any] = asyncio.sleep,
    max_forbidden_wait_seconds: float = DEFAULT_MAX_FORBIDDEN_WAIT_SECONDS,
) -> BumpResult:
    return await _post_with_retries(
        session=session,
        url=f"{API_BASE}/threads/{thread_id}/bump",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        thread_id=thread_id,
        json_body=None,
        timeout_seconds=timeout_seconds,
        max_attempts=max_attempts,
        sleep_func=sleep_func,
        max_forbidden_wait_seconds=max_forbidden_wait_seconds,
    )
