"""Run-time limits for the background shop/story tasks.

``0`` means no limit, matching the previous behaviour. Limits count wall clock
time from task start (pauses included), so a forgotten task cannot keep
clicking for a whole night.
"""
from __future__ import annotations

import time

MAX_MINUTES = 24 * 60


def minutes(value):
    """Validate a minutes setting; ``0`` disables the limit."""
    try:
        value = int(value or 0)
    except (TypeError, ValueError):
        raise ValueError('运行时长上限必须是整数分钟') from None
    if not 0 <= value <= MAX_MINUTES:
        raise ValueError(f'运行时长上限应为 0–{MAX_MINUTES} 分钟（0 表示不限）')
    return value


def seconds(value):
    return minutes(value) * 60


def describe(value):
    value = minutes(value)
    return '不限' if value == 0 else f'{value} 分钟'


def expired(started, limit_seconds, now=None):
    """True when a task that began at ``started`` used its whole budget."""
    if not limit_seconds:
        return False
    now = time.monotonic() if now is None else now
    return now - started >= limit_seconds
