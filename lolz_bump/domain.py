from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Priority(str, Enum):
    ONCE = "once"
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
    one_time_thread_ids: list[int] | tuple[int, ...] = (),
) -> list[PlannedBump]:
    last_bump = last_bump_times or {}
    importants = [
        PlannedBump(thread_id=thread_id, priority=Priority.IMPORTANT)
        for thread_id in important_threads
        if thread_id in active_thread_ids
    ]
    once = list(one_time_thread_ids)
    once_set = set(once)
    regulars = [thread_id for thread_id in regular_threads if thread_id in active_thread_ids and thread_id not in once_set]
    if thread_limit is not None:
        importants = importants[:thread_limit]
        regulars = (
            once + sorted(regulars, key=lambda thread_id: last_bump.get(thread_id, ""))
        )[: max(0, thread_limit - len(importants))]
    else:
        regulars = once + regulars
    selected = importants
    selected.extend(
        PlannedBump(thread_id=thread_id, priority=Priority.ONCE if thread_id in once_set else Priority.REGULAR)
        for thread_id in regulars
    )
    return selected
