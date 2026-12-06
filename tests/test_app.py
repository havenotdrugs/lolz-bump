import threading

import pytest

from lolz_bump import app
from lolz_bump.app import parse_admin_ids
from lolz_bump.cli import main
from lolz_bump.lolz_api import BumpResult


class RecordingDatabase:
    def __init__(self) -> None:
        self.call_threads: list[int] = []

    def get_encrypted_lolz_token(self) -> str | None:
        self.call_threads.append(threading.get_ident())
        return "encrypted-token"

    def get_pending_message(self, thread_id: int) -> None:
        self.call_threads.append(threading.get_ident())
        return None


class FakeSecrets:
    def decrypt(self, value: str) -> str:
        return "plain-token"


class TokenDatabase:
    def __init__(self, pending: dict[int, str] | None = None) -> None:
        self.pending = pending or {}
        self.deleted: list[int] = []

    def get_encrypted_lolz_token(self) -> str:
        return "encrypted-token"

    def get_pending_message(self, thread_id: int) -> str | None:
        return self.pending.get(thread_id)

    def delete_pending_message(self, thread_id: int) -> None:
        self.deleted.append(thread_id)
        self.pending.pop(thread_id, None)


class FakeMeSession:
    status = 200

    def __init__(self, body: dict) -> None:
        self.body = body
        self.url: str | None = None

    def get(self, url: str, **kwargs: object) -> "FakeMeSession":
        self.url = url
        return self

    async def __aenter__(self) -> "FakeMeSession":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return False

    async def json(self) -> dict:
        return self.body


@pytest.mark.asyncio
async def test_bump_callbacks_read_token_off_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread = threading.get_ident()
    db = RecordingDatabase()

    async def fake_bump(*, session: object, token: str, thread_id: int) -> BumpResult:
        return BumpResult(True, thread_id, 200, 1, {"ok": True}, None)

    async def fake_get_thread(*, session: object, token: str, thread_id: int) -> BumpResult:
        return BumpResult(True, thread_id, 200, 1, {"ok": True}, None)

    monkeypatch.setattr(app, "bump_thread", fake_bump)
    monkeypatch.setattr(app, "get_thread", fake_get_thread)

    bump_result = await app.perform_bump(db, FakeSecrets(), object(), 42)
    check_result = await app.check_thread(db, FakeSecrets(), object(), 42)

    assert bump_result.success is True
    assert check_result.success is True
    assert db.call_threads
    assert all(thread != loop_thread for thread in db.call_threads)


@pytest.mark.asyncio
async def test_fetch_group_info_maps_user_groups() -> None:
    session = FakeMeSession(
        {
            "user": {
                "user_id": 12593,
                "user_groups": [{"user_group_title_en": "Local"}, {"user_group_title_en": "Uniq"}],
            }
        }
    )

    limits = await app.fetch_group_info(TokenDatabase(), FakeSecrets(), session)

    assert limits.interval_minutes == 720
    assert limits.thread_limit == 5
    assert limits.group_titles == ("Local", "Uniq")
    assert limits.user_id == 12593
    assert session.url.endswith("/users/me")


@pytest.mark.asyncio
async def test_perform_bump_bumps_then_sends_pending_message(monkeypatch: pytest.MonkeyPatch) -> None:
    db = TokenDatabase(pending={42: "Привет, покупай"})
    calls: list[tuple] = []

    async def fake_post(*, session: object, token: str, thread_id: int, message: str) -> BumpResult:
        calls.append(("post", thread_id, message))
        return BumpResult(True, thread_id, 200, 1, {}, None)

    async def fake_bump(*, session: object, token: str, thread_id: int) -> BumpResult:
        calls.append(("bump", thread_id))
        return BumpResult(True, thread_id, 200, 1, {}, None)

    monkeypatch.setattr(app, "post_message", fake_post)
    monkeypatch.setattr(app, "bump_thread", fake_bump)

    result = await app.perform_bump(db, FakeSecrets(), object(), 42)

    assert result.success is True
    assert calls == [("bump", 42), ("post", 42, "Привет, покупай")]
    assert db.deleted == [42]
    assert db.get_pending_message(42) is None


@pytest.mark.asyncio
async def test_perform_bump_keeps_message_and_reports_failure_when_posting_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    db = TokenDatabase(pending={42: "Привет, покупай"})

    async def fake_post(*, session: object, token: str, thread_id: int, message: str) -> BumpResult:
        return BumpResult(False, thread_id, 500, 5, None, "request failed with status 500")

    async def fake_bump(*, session: object, token: str, thread_id: int) -> BumpResult:
        return BumpResult(True, thread_id, 200, 1, {}, None)

    monkeypatch.setattr(app, "post_message", fake_post)
    monkeypatch.setattr(app, "bump_thread", fake_bump)

    result = await app.perform_bump(db, FakeSecrets(), object(), 42)

    assert result.success is False
    assert result.status_code == 500
    assert db.deleted == []
    assert db.get_pending_message(42) == "Привет, покупай"


@pytest.mark.asyncio
async def test_perform_bump_posts_after_failed_bump_and_reports_bump_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    db = TokenDatabase(pending={42: "Привет, покупай"})

    async def fake_post(*, session: object, token: str, thread_id: int, message: str) -> BumpResult:
        return BumpResult(True, thread_id, 200, 1, {}, None)

    async def fake_bump(*, session: object, token: str, thread_id: int) -> BumpResult:
        return BumpResult(False, thread_id, 403, 5, None, "request failed with status 403")

    monkeypatch.setattr(app, "post_message", fake_post)
    monkeypatch.setattr(app, "bump_thread", fake_bump)

    result = await app.perform_bump(db, FakeSecrets(), object(), 42)

    assert result.success is False
    assert result.status_code == 403
    assert db.deleted == [42]
    assert db.get_pending_message(42) is None


@pytest.mark.asyncio
async def test_perform_bump_bumps_thread_without_pending_message(monkeypatch: pytest.MonkeyPatch) -> None:
    db = TokenDatabase()
    calls: list[tuple] = []

    async def fake_bump(*, session: object, token: str, thread_id: int) -> BumpResult:
        calls.append(("bump", thread_id))
        return BumpResult(True, thread_id, 200, 1, {}, None)

    monkeypatch.setattr(app, "bump_thread", fake_bump)

    result = await app.perform_bump(db, FakeSecrets(), object(), 42)

    assert result.success is True
    assert calls == [("bump", 42)]


def test_parse_admin_ids_accepts_comma_separated_positive_ids() -> None:
    assert parse_admin_ids("1, 2,1") == {1, 2}


@pytest.mark.parametrize("value", [None, "", "0", "abc", "1,-2"])
def test_parse_admin_ids_rejects_invalid_values(value: str | None) -> None:
    with pytest.raises(RuntimeError):
        parse_admin_ids(value)


def test_cli_exits_without_traceback_for_missing_runtime_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lolz_bump.app.main", lambda: (_ for _ in ()).throw(RuntimeError("missing token")))

    with pytest.raises(SystemExit, match="1"):
        main()
