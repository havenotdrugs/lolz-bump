from __future__ import annotations

import asyncio
import functools
import os
from pathlib import Path

import aiohttp

from .bot import TelegramControl
from .db import Database
from .lolz_api import BumpResult, bump_thread, get_me, get_thread, post_message
from .scheduler import SchedulerController
from .secrets import SecretStore
from .settings import GroupLimits, group_limits_from_titles


def parse_admin_ids(value: str | None) -> set[int]:
    if not value:
        raise RuntimeError("TELEGRAM_ADMIN_IDS is required")
    try:
        admin_ids = {int(item.strip()) for item in value.split(",") if item.strip()}
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_ADMIN_IDS must contain numeric IDs") from exc
    if not admin_ids or any(item <= 0 for item in admin_ids):
        raise RuntimeError("TELEGRAM_ADMIN_IDS must contain positive IDs")
    return admin_ids


async def perform_bump(db: Database, secrets: SecretStore, session: aiohttp.ClientSession, thread_id: int) -> BumpResult:
    encrypted_token = await asyncio.to_thread(db.get_encrypted_lolz_token)
    if encrypted_token is None:
        return BumpResult(False, thread_id, None, 0, None, "LOLZ token is not configured")
    token = secrets.decrypt(encrypted_token)
    result = await bump_thread(session=session, token=token, thread_id=thread_id)
    message = await asyncio.to_thread(db.get_pending_message, thread_id)
    if message is None:
        return result
    post_result = await post_message(session=session, token=token, thread_id=thread_id, message=message)
    if post_result.success:
        await asyncio.to_thread(db.delete_pending_message, thread_id)
    if not result.success:
        return result
    return post_result


async def check_thread(db: Database, secrets: SecretStore, session: aiohttp.ClientSession, thread_id: int) -> BumpResult:
    encrypted_token = await asyncio.to_thread(db.get_encrypted_lolz_token)
    if encrypted_token is None:
        return BumpResult(False, thread_id, None, 0, None, "LOLZ token is not configured")
    return await get_thread(session=session, token=secrets.decrypt(encrypted_token), thread_id=thread_id)


async def fetch_group_info(db: Database, secrets: SecretStore, session: aiohttp.ClientSession) -> GroupLimits | None:
    encrypted_token = await asyncio.to_thread(db.get_encrypted_lolz_token)
    if encrypted_token is None:
        return None
    payload = await get_me(session=session, token=secrets.decrypt(encrypted_token))
    if payload is None:
        return None
    user = payload.get("user") or {}
    groups = user.get("user_groups") or []
    titles = [group.get("user_group_title_en") or "" for group in groups]
    limits = group_limits_from_titles(titles)
    return GroupLimits(
        interval_minutes=limits.interval_minutes,
        thread_limit=limits.thread_limit,
        group_titles=limits.group_titles,
        user_id=user.get("user_id"),
    )


async def run_application() -> None:
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not telegram_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")
    db = Database(os.getenv("STATE_DB_PATH", "state.db"))
    key_path = Path("/secrets/app.key") if Path("/secrets").exists() else Path(".secrets/app.key")
    secrets = SecretStore(key_path)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        controller: SchedulerController | None = None

        async def reload_scheduler() -> None:
            if controller is not None:
                await controller.reload()

        bot = TelegramControl(
            token=telegram_token,
            admin_ids=parse_admin_ids(os.getenv("TELEGRAM_ADMIN_IDS")),
            db=db,
            secrets=secrets,
            reload_scheduler=reload_scheduler,
            check_thread=functools.partial(check_thread, db, secrets, session),
            group_info=functools.partial(fetch_group_info, db, secrets, session),
        )
        controller = SchedulerController(
            db=db,
            bump_func=functools.partial(perform_bump, db, secrets, session),
            on_window_finished=bot.notify_window_finished,
        )
        await controller.start()
        try:
            await bot.run()
        finally:
            controller.shutdown()
            await bot.close()


def main() -> None:
    asyncio.run(run_application())
