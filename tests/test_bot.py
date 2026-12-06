from __future__ import annotations

import threading
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import TelegramMethod
from aiogram.methods.base import TelegramType
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from lolz_bump.bot import TelegramControl, parse_thread_reference
from lolz_bump.lolz_api import BumpResult
from lolz_bump.service import WindowSummary
from lolz_bump.settings import GroupLimits, PostingTemplate, SchedulingSettings


class FakeDatabase:
    def __init__(self, settings: SchedulingSettings | None = None) -> None:
        self.settings = settings or SchedulingSettings()
        self.encrypted_token: str | None = None
        self.pending_messages: dict[int, str] = {}
        self.one_time_bumps: list[int] = []

    def get_settings(self) -> SchedulingSettings:
        return self.settings

    def save_settings(self, settings: SchedulingSettings) -> None:
        self.settings = settings

    def set_encrypted_lolz_token(self, value: str) -> None:
        self.encrypted_token = value

    def get_encrypted_lolz_token(self) -> str | None:
        return self.encrypted_token

    def set_pending_message(self, thread_id: int, message: str) -> None:
        self.pending_messages[thread_id] = message

    def get_pending_message(self, thread_id: int) -> str | None:
        return self.pending_messages.get(thread_id)

    def delete_pending_message(self, thread_id: int) -> None:
        self.pending_messages.pop(thread_id, None)

    def add_one_time_bump(self, thread_id: int) -> None:
        if thread_id not in self.one_time_bumps:
            self.one_time_bumps.append(thread_id)

    def one_time_thread_ids(self) -> list[int]:
        return list(self.one_time_bumps)

    def remove_one_time_bump(self, thread_id: int) -> None:
        if thread_id in self.one_time_bumps:
            self.one_time_bumps.remove(thread_id)


class ThreadRecordingDatabase:
    def __init__(self) -> None:
        self.settings = SchedulingSettings()
        self.dashboard: tuple[int, int] | None = None
        self.encrypted_token: str | None = None
        self.call_threads: list[int] = []

    def _record(self) -> None:
        self.call_threads.append(threading.get_ident())

    def get_settings(self) -> SchedulingSettings:
        self._record()
        return self.settings

    def save_settings(self, settings: SchedulingSettings) -> None:
        self._record()
        self.settings = settings

    def get_encrypted_lolz_token(self) -> str | None:
        self._record()
        return self.encrypted_token

    def set_encrypted_lolz_token(self, value: str) -> None:
        self._record()
        self.encrypted_token = value

    def list_attempts_page(self, page: int, page_size: int) -> tuple[list[dict[str, object]], int]:
        self._record()
        return [], 0

    def get_attempt(self, attempt_id: int) -> dict[str, object] | None:
        self._record()
        return None

    def get_dashboard_message(self, user_id: int) -> tuple[int, int] | None:
        self._record()
        return self.dashboard

    def set_dashboard_message(self, user_id: int, chat_id: int, message_id: int) -> None:
        self._record()
        self.dashboard = (chat_id, message_id)

    def list_dashboard_chats(self, user_ids: list[int]) -> list[tuple[int, int]]:
        self._record()
        return []


class FakeSecrets:
    def encrypt(self, value: str) -> str:
        return f"encrypted:{value}"


async def _reload_noop() -> None:
    pass


async def _group_info_none() -> None:
    return None


class LocalBotSession(BaseSession):
    async def close(self) -> None:
        pass

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> TelegramType:
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        if False:
            yield b""


class RecordingBotSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.methods: list[str] = []
        self.next_message_id = 100

    async def close(self) -> None:
        pass

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,
    ) -> TelegramType:
        self.methods.append(method.__api_method__)
        if method.__api_method__ == "sendMessage":
            self.next_message_id += 1
            return Message(
                message_id=self.next_message_id,
                date=datetime.now(),
                chat=Chat(id=1, type="private"),
            )
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        if False:
            yield b""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("9734917", (9734917, "lolz.live")),
        ("https://lolz.live/threads/9734917/", (9734917, "lolz.live")),
        ("https://lolz.live/threads/9734917/unread", (9734917, "lolz.live")),
        ("https://zelenka.guru/threads/9734917", (9734917, "zelenka.guru")),
        ("https://zelenka.guru/threads/9734917/unread?foo=bar", (9734917, "zelenka.guru")),
    ],
)
def test_parse_thread_reference_accepts_id_and_lolz_urls(value: str, expected: tuple[int, str]) -> None:
    assert parse_thread_reference(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "https://lolz.live/threads/0",
        "http://lolz.live/threads/9734917",
        "https://lolz.live.example/threads/9734917",
        "https://example.com/threads/9734917",
        "https://lolz.live/threads/not-an-id",
    ],
)
def test_parse_thread_reference_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError):
        parse_thread_reference(value)


async def test_adding_thread_url_preserves_domain_and_card_shows_it() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase()
    control._pending = {}
    control._reload_scheduler = _reload_noop
    control._check_thread = lambda thread_id: _successful_check(thread_id)
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object) -> None:
        shown.append(text)

    control._show = show

    await control._input(
        user_id=1,
        chat_id=1,
        pending=("thread_id", ("regular", "0")),
        value="https://zelenka.guru/threads/9734917/unread",
    )
    await control._input(user_id=1, chat_id=1, pending=control._pending[1], value="05:00\n17:00")
    await control._thread(user_id=1, chat_id=1, priority="regular", thread_id=9734917, page=0)

    assert control._db.settings.regular_threads == [9734917]
    assert control._db.settings.thread_domains == {9734917: "zelenka.guru"}
    assert shown[-1] == "Тема https://zelenka.guru/threads/9734917/\nГрафик:\n05:00\n17:00"


async def test_creating_posting_template_from_bot_input_persists_it() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase()
    control._pending = {}
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object) -> None:
        shown.append(text)

    control._show = show

    await control._input(1, 1, ("template_name", ()), "Рабочий день")
    await control._input(1, 1, control._pending[1], "17:00\n06:00")

    assert control._db.settings.posting_templates == [
        PostingTemplate(id=1, name="Рабочий день", schedule_times=["06:00", "17:00"])
    ]


async def test_posting_template_can_be_renamed_edited_and_deleted() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase(
        SchedulingSettings(
            posting_templates=[PostingTemplate(id=4, name="Старое", schedule_times=["06:00"])]
        )
    )
    control._pending = {}
    control._reload_scheduler = _reload_noop

    async def show(user_id: int, chat_id: int, text: str, keyboard: object) -> None:
        pass

    control._show = show

    await control._input(1, 1, ("template_rename", ("4",)), "Новое")
    await control._input(1, 1, ("template_schedule", ("4",)), "07:00\n19:00")

    assert control._db.settings.posting_templates == [
        PostingTemplate(id=4, name="Новое", schedule_times=["07:00", "19:00"])
    ]

    await control._delete_template(1, 1, 4)
    assert control._db.settings.posting_templates == []


async def test_applying_posting_template_copies_schedule_to_new_thread() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase(
        SchedulingSettings(
            posting_templates=[PostingTemplate(id=7, name="Утро", schedule_times=["06:00", "09:00"])]
        )
    )
    control._pending = {
        1: ("new_schedule", ("regular", "0", "9734917", "lolz.live")),
    }
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object) -> None:
        shown.append(text)

    control._show = show

    await control._apply_template(1, 1, 7)

    assert control._db.settings.regular_threads == [9734917]
    assert control._db.settings.thread_domains == {9734917: "lolz.live"}
    assert control._db.settings.thread_schedule_overrides == {9734917: ["06:00", "09:00"]}

    control._db.settings.posting_templates[0].schedule_times = ["18:00"]
    assert control._db.settings.thread_schedule_overrides[9734917] == ["06:00", "09:00"]


async def test_callback_flow_applies_template_to_existing_thread() -> None:
    control = TelegramControl(
        token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        admin_ids={1},
        db=FakeDatabase(
            SchedulingSettings(
                regular_threads=[42],
                thread_domains={42: "lolz.live"},
                posting_templates=[PostingTemplate(id=7, name="Утро", schedule_times=["06:00"])],
            )
        ),
        secrets=object(),
        reload_scheduler=_reload_noop,
        check_thread=_successful_check,
        group_info=_group_info_none,
    )
    await control._bot.session.close()
    control._bot.session = LocalBotSession()
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object) -> None:
        shown.append(text)

    control._show = show
    dispatcher = Dispatcher()
    dispatcher.include_router(control._router)
    user = User(id=1, is_bot=False, first_name="Admin")
    message = Message(
        message_id=1,
        date=datetime.now(),
        chat=Chat(id=1, type="private"),
        from_user=user,
    )

    async def feed(update_id: int, data: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                callback_query=CallbackQuery(
                    id=str(update_id),
                    from_user=user,
                    chat_instance="test",
                    message=message,
                    data=data,
                ),
            ),
        )

    try:
        await feed(1, "schedule:regular:42:0")
        await feed(2, "schedule_templates:0")
        await feed(3, "use_template:7")
    finally:
        await control.close()

    assert "Выберите способ задания графика." in shown[0]
    assert "Выберите шаблон постинга." in shown[1]
    assert control._db.settings.thread_schedule_overrides == {42: ["06:00"]}


@pytest.mark.parametrize("token_configured", [True, False])
async def test_start_sends_new_dashboard_and_following_callback_edits_it(token_configured: bool) -> None:
    class DashboardDatabase(FakeDatabase):
        def __init__(self) -> None:
            super().__init__()
            self.dashboard = (1, 99)
            self.token = "configured" if token_configured else None

        def get_encrypted_lolz_token(self) -> str | None:
            return self.token

        def get_dashboard_message(self, user_id: int) -> tuple[int, int]:
            return self.dashboard

        def set_dashboard_message(self, user_id: int, chat_id: int, message_id: int) -> None:
            self.dashboard = (chat_id, message_id)

    control = TelegramControl(
        token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        admin_ids={1},
        db=DashboardDatabase(),
        secrets=object(),
        reload_scheduler=_reload_noop,
        check_thread=_successful_check,
        group_info=_group_info_none,
    )
    await control._bot.session.close()
    session = RecordingBotSession()
    control._bot.session = session
    dispatcher = Dispatcher()
    dispatcher.include_router(control._router)
    user = User(id=1, is_bot=False, first_name="Admin")

    try:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=1,
                message=Message(
                    message_id=10,
                    date=datetime.now(),
                    chat=Chat(id=1, type="private"),
                    from_user=user,
                    text="/start",
                ),
            ),
        )
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=2,
                message=Message(
                    message_id=11,
                    date=datetime.now(),
                    chat=Chat(id=1, type="private"),
                    from_user=user,
                    text="/start",
                ),
            ),
        )
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=3,
                callback_query=CallbackQuery(
                    id="3",
                    from_user=user,
                    chat_instance="test",
                    message=Message(
                        message_id=101,
                        date=datetime.now(),
                        chat=Chat(id=1, type="private"),
                        from_user=User(id=999, is_bot=True, first_name="Bot"),
                    ),
                    data="system",
                ),
            ),
        )
    finally:
        await control.close()

    assert session.methods == ["sendMessage", "sendMessage", "answerCallbackQuery", "editMessageText"]
    assert control._db.dashboard == (1, 102)


async def test_message_handler_passes_url_to_thread_input() -> None:
    control = TelegramControl(
        token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        admin_ids={1},
        db=FakeDatabase(),
        secrets=object(),
        reload_scheduler=_reload_noop,
        check_thread=_successful_check,
        group_info=_group_info_none,
    )
    await control._bot.session.close()
    control._bot.session = LocalBotSession()
    received: list[tuple[tuple[str, tuple[str, ...]], str]] = []

    async def receive(user_id: int, chat_id: int, pending: tuple[str, tuple[str, ...]], value: str) -> None:
        received.append((pending, value))

    control._input = receive
    control._pending[1] = ("thread_id", ("regular", "0"))
    dispatcher = Dispatcher()
    dispatcher.include_router(control._router)
    update = Update(
        update_id=1,
        message=Message(
            message_id=1,
            date=datetime.now(),
            chat=Chat(id=1, type="private"),
            from_user=User(id=1, is_bot=False, first_name="Admin"),
            text="https://zelenka.guru/threads/9734917/unread",
        ),
    )

    try:
        await dispatcher.feed_update(control._bot, update)
    finally:
        await control.close()

    assert received == [(("thread_id", ("regular", "0")), "https://zelenka.guru/threads/9734917/unread")]


async def _successful_check(thread_id: int) -> BumpResult:
    return BumpResult(True, thread_id, 200, 1, {}, None)


async def _owned_thread_check(thread_id: int) -> BumpResult:
    return BumpResult(True, thread_id, 200, 1, {"thread": {"user_id": 5}}, None)


async def test_database_access_runs_off_event_loop() -> None:
    loop_thread = threading.get_ident()
    db = ThreadRecordingDatabase()
    control = TelegramControl(
        token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        admin_ids={1},
        db=db,
        secrets=FakeSecrets(),
        reload_scheduler=_reload_noop,
        check_thread=_successful_check,
        group_info=_group_info_none,
    )
    await control._bot.session.close()
    control._bot.session = RecordingBotSession()
    dispatcher = Dispatcher()
    dispatcher.include_router(control._router)
    user = User(id=1, is_bot=False, first_name="Admin")

    async def feed_callback(update_id: int, data: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                callback_query=CallbackQuery(
                    id=str(update_id),
                    from_user=user,
                    chat_instance="test",
                    message=Message(
                        message_id=101,
                        date=datetime.now(),
                        chat=Chat(id=1, type="private"),
                        from_user=User(id=999, is_bot=True, first_name="Bot"),
                    ),
                    data=data,
                ),
            ),
        )

    async def feed_message(update_id: int, text: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                message=Message(
                    message_id=update_id,
                    date=datetime.now(),
                    chat=Chat(id=1, type="private"),
                    from_user=user,
                    text=text,
                ),
            ),
        )

    try:
        await feed_message(1, "/start")
        control._pending[1] = ("token", ())
        await feed_message(2, "lolz-token")
        control._pending[1] = ("new_schedule", ("regular", "0", "42", "lolz.live"))
        await control._schedule_choice(1, 1)
        await feed_message(3, "06:00")
        await feed_callback(4, "history:0")
        await feed_callback(5, "attempt:5:0")
        await feed_callback(6, "system")
        await control.notify_window_finished(WindowSummary("06:00", 1, 1, 0, (42,), ()))
    finally:
        await control.close()

    assert db.call_threads
    assert all(thread != loop_thread for thread in db.call_threads)


async def test_token_input_fetches_group_limits_and_reports_them() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase()
    control._pending = {}
    control._secrets = FakeSecrets()
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    async def fetch_group_info() -> GroupLimits:
        return GroupLimits(interval_minutes=720, thread_limit=5, group_titles=("Uniq",), user_id=12593)

    control._fetch_group_info = fetch_group_info

    await control._input(1, 1, ("token", ()), "lolz-token")

    assert control._db.settings.bump_interval_minutes == 720
    assert control._db.settings.thread_limit == 5
    assert control._db.settings.owner_user_id == 12593
    assert "Группы: Uniq" in shown[-1]
    assert "раз в 12 ч" in shown[-1]
    assert "до 5 тем за окно" in shown[-1]


async def test_important_thread_is_rejected_when_no_slot_remains() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase(SchedulingSettings(important_threads=[1, 2, 3, 4], thread_limit=5))
    control._pending = {}
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    await control._input(1, 1, ("new_schedule", ("important", "0", "42", "lolz.live")), "06:00")

    assert control._db.settings.important_threads == [1, 2, 3, 4]
    assert "не может быть больше 4" in shown[-1]


async def test_schedule_narrower_than_group_interval_is_corrected_with_notice() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase(
        SchedulingSettings(regular_threads=[42], thread_domains={42: "lolz.live"}, bump_interval_minutes=720)
    )
    control._pending = {}
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    await control._input(1, 1, ("schedule", ("regular", "42", "0")), "06:00\n12:00")

    assert control._db.settings.thread_schedule_overrides == {42: ["06:00", "18:00"]}
    assert "скорректирован" in shown[-1]
    assert "06:00, 18:00" in shown[-1]


async def test_schedule_within_group_interval_is_saved_as_entered() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase(
        SchedulingSettings(regular_threads=[42], thread_domains={42: "lolz.live"}, bump_interval_minutes=720)
    )
    control._pending = {}
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    await control._input(1, 1, ("schedule", ("regular", "42", "0")), "06:00\n18:00")

    assert control._db.settings.thread_schedule_overrides == {42: ["06:00", "18:00"]}
    assert "скорректирован" not in shown[-1]


async def test_thread_message_flow_queues_and_cancels() -> None:
    control = TelegramControl(
        token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        admin_ids={1},
        db=FakeDatabase(SchedulingSettings(regular_threads=[42], thread_domains={42: "lolz.live"})),
        secrets=FakeSecrets(),
        reload_scheduler=_reload_noop,
        check_thread=_successful_check,
        group_info=_group_info_none,
    )
    await control._bot.session.close()
    control._bot.session = RecordingBotSession()
    dispatcher = Dispatcher()
    dispatcher.include_router(control._router)
    user = User(id=1, is_bot=False, first_name="Admin")
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    async def feed_callback(update_id: int, data: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                callback_query=CallbackQuery(
                    id=str(update_id),
                    from_user=user,
                    chat_instance="test",
                    message=Message(
                        message_id=101,
                        date=datetime.now(),
                        chat=Chat(id=1, type="private"),
                        from_user=User(id=999, is_bot=True, first_name="Bot"),
                    ),
                    data=data,
                ),
            ),
        )

    async def feed_message(update_id: int, text: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                message=Message(
                    message_id=update_id,
                    date=datetime.now(),
                    chat=Chat(id=1, type="private"),
                    from_user=user,
                    text=text,
                ),
            ),
        )

    try:
        await feed_callback(1, "msg:regular:42:0")
        assert control._pending[1] == ("thread_message", ("regular", "0", "42"))
        assert "подъёмом темы" in shown[-1]

        await feed_message(2, "Привет, покупай")
        assert control._db.get_pending_message(42) == "Привет, покупай"
        assert "Сообщение к подъёму:\nПривет, покупай" in shown[-1]

        await feed_callback(3, "msg_cancel:regular:42:0")
        assert control._db.get_pending_message(42) is None
        assert "Сообщение к подъёму" not in shown[-1]
    finally:
        await control.close()


async def test_one_time_bump_skip_button_queues_without_message() -> None:
    control = TelegramControl(
        token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        admin_ids={1},
        db=FakeDatabase(SchedulingSettings(owner_user_id=5)),
        secrets=FakeSecrets(),
        reload_scheduler=_reload_noop,
        check_thread=_owned_thread_check,
        group_info=_group_info_none,
    )
    await control._bot.session.close()
    control._bot.session = RecordingBotSession()
    dispatcher = Dispatcher()
    dispatcher.include_router(control._router)
    user = User(id=1, is_bot=False, first_name="Admin")
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    async def feed_callback(update_id: int, data: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                callback_query=CallbackQuery(
                    id=str(update_id),
                    from_user=user,
                    chat_instance="test",
                    message=Message(
                        message_id=101,
                        date=datetime.now(),
                        chat=Chat(id=1, type="private"),
                        from_user=User(id=999, is_bot=True, first_name="Bot"),
                    ),
                    data=data,
                ),
            ),
        )

    async def feed_message(update_id: int, text: str) -> None:
        await dispatcher.feed_update(
            control._bot,
            Update(
                update_id=update_id,
                message=Message(
                    message_id=update_id,
                    date=datetime.now(),
                    chat=Chat(id=1, type="private"),
                    from_user=user,
                    text=text,
                ),
            ),
        )

    try:
        await feed_callback(1, "once")
        await feed_message(2, "42")
        assert "Отправьте текст сообщения" in shown[-1]

        await feed_callback(3, "once_skip:42")
        assert control._db.one_time_thread_ids() == [42]
        assert control._db.get_pending_message(42) is None
        assert control._pending.get(1) is None
        assert "поставлена в очередь" in shown[-1]
        assert "С сообщением" not in shown[-1]

        control._pending[1] = ("one_time_message", ("42",))
        await feed_callback(4, "once_back")
        assert control._pending.get(1) is None
        assert shown[-1] == "Главное меню"
    finally:
        await control.close()


async def test_deleting_thread_removes_queued_message() -> None:
    control = object.__new__(TelegramControl)
    control._db = FakeDatabase(SchedulingSettings(regular_threads=[42], thread_domains={42: "lolz.live"}))
    control._pending = {}
    control._reload_scheduler = _reload_noop

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        pass

    control._show = show
    control._db.set_pending_message(42, "Привет, покупай")

    await control._delete_thread(1, 1, "regular", 42, 0)

    assert control._db.get_pending_message(42) is None


def _one_time_control(db: FakeDatabase, check_payload_user_id: int | None) -> tuple[TelegramControl, list[str]]:
    control = object.__new__(TelegramControl)
    control._db = db
    control._pending = {}
    control._reload_scheduler = _reload_noop
    shown: list[str] = []

    async def show(user_id: int, chat_id: int, text: str, keyboard: object, new_message: bool = False) -> None:
        shown.append(text)

    control._show = show

    async def check_thread(thread_id: int) -> BumpResult:
        thread_owner = {} if check_payload_user_id is None else {"user_id": check_payload_user_id}
        return BumpResult(True, thread_id, 200, 1, {"thread": thread_owner}, None)

    control._check_thread = check_thread
    return control, shown


async def test_one_time_bump_flow_queues_thread_with_message() -> None:
    control, shown = _one_time_control(FakeDatabase(SchedulingSettings(owner_user_id=5)), 5)

    await control._input(1, 1, ("one_time_thread", ()), "https://lolz.live/threads/42/unread")

    assert control._pending[1] == ("one_time_message", ("42",))
    assert "Отправьте текст сообщения" in shown[-1]

    await control._input(1, 1, ("one_time_message", ("42",)), "Привет, покупай")

    assert control._db.get_pending_message(42) == "Привет, покупай"
    assert control._db.one_time_thread_ids() == [42]
    assert "поставлена в очередь" in shown[-1]
    assert "С сообщением" in shown[-1]


async def test_one_time_bump_rejects_foreign_thread() -> None:
    control, shown = _one_time_control(FakeDatabase(SchedulingSettings(owner_user_id=5)), 999)

    await control._input(1, 1, ("one_time_thread", ()), "42")

    assert "не принадлежит" in shown[-1]
    assert control._pending.get(1) is None
    assert control._db.one_time_thread_ids() == []


async def test_one_time_bump_resolves_owner_from_group_info_when_missing() -> None:
    db = FakeDatabase(SchedulingSettings(owner_user_id=None))
    control, shown = _one_time_control(db, 5)

    async def fetch_group_info() -> GroupLimits:
        return GroupLimits(interval_minutes=720, thread_limit=5, group_titles=("Uniq",), user_id=5)

    control._fetch_group_info = fetch_group_info

    await control._input(1, 1, ("one_time_thread", ()), "42")
    await control._input(1, 1, ("one_time_message", ("42",)), "текст")

    assert db.settings.owner_user_id == 5
    assert db.one_time_thread_ids() == [42]
