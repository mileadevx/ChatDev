"""Track fire-and-forget asyncio tasks and surface their failures.

References are kept until the task finishes so the event loop does not
garbage-collect a running task, and done-callbacks retrieve exceptions so a
crash in a background run is logged instead of silently dropped.
"""

import asyncio
import logging
from typing import Set

logger = logging.getLogger(__name__)

_tasks: Set[asyncio.Task] = set()


def _on_done(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.error("Background task failed: %s", exc, exc_info=exc)


def track(task: asyncio.Task) -> None:
    """Keep a reference to ``task`` and log any exception it raises."""

    _tasks.add(task)
    task.add_done_callback(_on_done)
