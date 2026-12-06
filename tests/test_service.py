import threading
from pathlib import Path

import pytest

from lolz_bump.db import BumpAttemptCreate, Database
from lolz_bump.lolz_api import BumpResult
from lolz_bump.service import execute_window
from lolz_bump.settings import SchedulingSettings


class ThreadRecordingDatabase(Database):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.call_threads: list[int] = []

    def get_settings(self) -> SchedulingSettings:
        self.call_threads.append(threading.get_ident())
        return super().get_settings()

    def insert_attempt(self, attempt: BumpAttemptCreate) -> None:
        self.call_threads.append(threading.get_ident())
        return super().insert_attempt(attempt)


@pytest.mark.asyncio
async def test_execute_window_processes_all_threads_in_priority_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    config = SchedulingSettings(
        schedule_times=["06:00", "18:00"],
        important_threads=[1, 2, 3],
        regular_threads=[10, 11, 12],
    )

    called: list[int] = []

    async def fake_bump(thread_id: int) -> BumpResult:
        called.append(thread_id)
        return BumpResult(
            success=True,
            thread_id=thread_id,
            status_code=200,
            attempts=1,
            payload={"ok": True},
            error_message=None,
        )

    summary1 = await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-03-02T06:00:00+03:00",
        schedule_time="06:00",
    )
    summary2 = await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-03-02T18:00:00+03:00",
        schedule_time="18:00",
    )

    assert summary1.total_planned == 6
    assert summary2.total_planned == 6
    assert list(summary1.selected_thread_ids) == [1, 2, 3, 10, 11, 12]
    assert list(summary2.selected_thread_ids) == [1, 2, 3, 10, 11, 12]
    assert called == [1, 2, 3, 10, 11, 12, 1, 2, 3, 10, 11, 12]


def test_build_cron_specs() -> None:
    from lolz_bump.service import parse_schedule_specs

    specs = parse_schedule_specs(["06:00", "18:15"])
    assert specs == [(6, 0), (18, 15)]


@pytest.mark.asyncio
async def test_execute_window_respects_thread_schedule_overrides(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    config = SchedulingSettings(
        schedule_times=["06:00"],
        important_threads=[1, 2],
        regular_threads=[10, 11, 12],
        thread_schedule_overrides={
            2: ["18:00"],
            10: ["18:00"],
            11: ["06:00"],
            12: ["06:00", "18:00"],
        },
    )

    called: list[int] = []

    async def fake_bump(thread_id: int) -> BumpResult:
        called.append(thread_id)
        return BumpResult(
            success=True,
            thread_id=thread_id,
            status_code=200,
            attempts=1,
            payload={"ok": True},
            error_message=None,
        )

    summary = await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-03-02T06:00:00+03:00",
        schedule_time="06:00",
    )

    assert called == [1, 11, 12]
    assert list(summary.selected_thread_ids) == [1, 11, 12]
    assert list(summary.skipped_thread_ids) == [2, 10]


@pytest.mark.asyncio
async def test_execute_window_writes_history_off_event_loop(tmp_path: Path) -> None:
    loop_thread = threading.get_ident()
    db = ThreadRecordingDatabase(tmp_path / "state.db")
    config = SchedulingSettings(schedule_times=["06:00"], regular_threads=[10])

    async def fake_bump(thread_id: int) -> BumpResult:
        return BumpResult(True, thread_id, 200, 1, {"ok": True}, None)

    await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-03-02T06:00:00+03:00",
        schedule_time="06:00",
    )

    assert db.call_threads
    assert all(thread != loop_thread for thread in db.call_threads)


@pytest.mark.asyncio
async def test_execute_window_caps_regulars_by_least_recently_bumped(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    config = SchedulingSettings(
        schedule_times=["06:00"],
        important_threads=[1],
        regular_threads=[10, 11, 12],
        thread_limit=3,
    )
    db.insert_attempt(BumpAttemptCreate("2026-12-01T06:00:00+03:00", 10, "regular", True, 200, None))
    db.insert_attempt(BumpAttemptCreate("2026-12-02T06:00:00+03:00", 12, "regular", True, 200, None))

    async def fake_bump(thread_id: int) -> BumpResult:
        return BumpResult(True, thread_id, 200, 1, {"ok": True}, None)

    summary = await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-12-03T06:00:00+03:00",
        schedule_time="06:00",
    )

    assert list(summary.selected_thread_ids) == [1, 11, 10]


@pytest.mark.asyncio
async def test_execute_window_runs_one_time_bumps_first_and_clears_them(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    config = SchedulingSettings(schedule_times=["06:00"], important_threads=[1], regular_threads=[10])
    db.add_one_time_bump(99)

    called: list[int] = []

    async def fake_bump(thread_id: int) -> BumpResult:
        called.append(thread_id)
        return BumpResult(True, thread_id, 200, 1, {"ok": True}, None)

    summary = await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-12-03T06:00:00+03:00",
        schedule_time="06:00",
    )

    assert called == [1, 99, 10]
    assert list(summary.selected_thread_ids) == [1, 99, 10]
    assert db.one_time_thread_ids() == []


@pytest.mark.asyncio
async def test_execute_window_keeps_one_time_bump_when_it_fails(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    config = SchedulingSettings(schedule_times=["06:00"], regular_threads=[10])
    db.add_one_time_bump(99)

    async def fake_bump(thread_id: int) -> BumpResult:
        return BumpResult(False, thread_id, 403, 5, None, "request failed with status 403")

    await execute_window(
        config=config,
        db=db,
        bump_func=fake_bump,
        window_started_at="2026-12-03T06:00:00+03:00",
        schedule_time="06:00",
    )

    assert db.one_time_thread_ids() == [99]
