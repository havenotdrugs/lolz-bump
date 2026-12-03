from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Priority(str, Enum):
    IMPORTANT = "important"
    REGULAR = "regular"


@dataclass(frozen=True)
class PlannedBump:
    thread_id: int
    priority: Priority


def select_threads_for_window(
    important_threads: list[int],
    regular_threads: list[int],
    active_thread_ids: set[int],
    thread_limit: int | None = None,
    last_bump_times: dict[int, str] | None = None,
) -> list[PlannedBump]:
    last_bump = last_bump_times or {}
    selected: list[PlannedBump] = [
        PlannedBump(thread_id=thread_id, priority=Priority.IMPORTANT)
        for thread_id in important_threads
        if thread_id in active_thread_ids
    ]
    regulars = [thread_id for thread_id in regular_threads if thread_id in active_thread_ids]
    if thread_limit is not None:
        selected = selected[:thread_limit]
        regulars = sorted(regulars, key=lambda thread_id: last_bump.get(thread_id, ""))
        regulars = regulars[: max(0, thread_limit - len(selected))]
    selected.extend(
        PlannedBump(thread_id=thread_id, priority=Priority.REGULAR)
        for thread_id in regulars
    )
    return selected
