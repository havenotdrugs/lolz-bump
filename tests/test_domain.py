from lolz_bump.domain import Priority, select_threads_for_window


def test_selects_all_active_threads_in_priority_order() -> None:
    selected = select_threads_for_window(
        important_threads=[1],
        regular_threads=[10, 11],
        active_thread_ids={1, 10, 11},
    )

    assert [item.thread_id for item in selected] == [1, 10, 11]
    assert [item.priority for item in selected] == [
        Priority.IMPORTANT,
        Priority.REGULAR,
        Priority.REGULAR,
    ]


def test_selects_all_active_threads() -> None:
    selected = select_threads_for_window(
        important_threads=[1, 2, 3],
        regular_threads=[10, 11, 12, 13],
        active_thread_ids={1, 2, 3, 10, 11, 12, 13},
    )

    assert [item.thread_id for item in selected] == [1, 2, 3, 10, 11, 12, 13]
    assert [item.priority for item in selected] == [
        Priority.IMPORTANT,
        Priority.IMPORTANT,
        Priority.IMPORTANT,
        Priority.REGULAR,
        Priority.REGULAR,
        Priority.REGULAR,
        Priority.REGULAR,
    ]


def test_select_threads_skips_inactive_threads() -> None:
    selected = select_threads_for_window(
        important_threads=[1],
        regular_threads=[10, 11, 12, 13],
        active_thread_ids={1, 11, 13},
    )

    assert [item.thread_id for item in selected] == [1, 11, 13]


def test_selection_caps_window_at_thread_limit_with_lru_regulars() -> None:
    selected = select_threads_for_window(
        important_threads=[1, 2],
        regular_threads=[10, 11, 12, 13],
        active_thread_ids={1, 2, 10, 11, 12, 13},
        thread_limit=4,
        last_bump_times={
            10: "2026-12-02T06:00:00+03:00",
            12: "2026-12-01T06:00:00+03:00",
            13: "2026-11-01T06:00:00+03:00",
        },
    )

    assert [item.thread_id for item in selected] == [1, 2, 11, 13]


def test_selection_caps_importants_when_over_limit() -> None:
    selected = select_threads_for_window(
        important_threads=[1, 2, 3],
        regular_threads=[10],
        active_thread_ids={1, 2, 3, 10},
        thread_limit=3,
        last_bump_times={},
    )

    assert [item.thread_id for item in selected] == [1, 2, 3]


def test_selection_without_limit_keeps_legacy_order() -> None:
    selected = select_threads_for_window(
        important_threads=[1],
        regular_threads=[10, 11],
        active_thread_ids={1, 10, 11},
        thread_limit=None,
        last_bump_times={11: "2026-11-01T06:00:00+03:00", 10: "2026-12-01T06:00:00+03:00"},
    )

    assert [item.thread_id for item in selected] == [1, 10, 11]


def test_selection_puts_one_time_bumps_in_front_of_regulars() -> None:
    selected = select_threads_for_window(
        important_threads=[1, 2],
        regular_threads=[10, 11],
        active_thread_ids={1, 2, 10, 11},
        thread_limit=4,
        last_bump_times={},
        one_time_thread_ids=[99],
    )

    assert [(item.thread_id, item.priority) for item in selected] == [
        (1, Priority.IMPORTANT),
        (2, Priority.IMPORTANT),
        (99, Priority.ONCE),
        (10, Priority.REGULAR),
    ]


def test_selection_without_limit_keeps_one_time_in_front_of_regulars() -> None:
    selected = select_threads_for_window(
        important_threads=[1],
        regular_threads=[10],
        active_thread_ids={1, 10},
        thread_limit=None,
        one_time_thread_ids=[99],
    )

    assert [(item.thread_id, item.priority) for item in selected] == [
        (1, Priority.IMPORTANT),
        (99, Priority.ONCE),
        (10, Priority.REGULAR),
    ]
