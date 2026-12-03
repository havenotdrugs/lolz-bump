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


class FakeSecrets:
    def decrypt(self, value: str) -> str:
        return "plain-token"


class TokenDatabase:
    def get_encrypted_lolz_token(self) -> str:
        return "encrypted-token"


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
        {"user": {"user_groups": [{"user_group_title_en": "Local"}, {"user_group_title_en": "Uniq"}]}}
    )

    limits = await app.fetch_group_info(TokenDatabase(), FakeSecrets(), session)

    assert limits.interval_minutes == 720
    assert limits.thread_limit == 5
    assert limits.group_titles == ("Local", "Uniq")
    assert session.url.endswith("/users/me")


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
