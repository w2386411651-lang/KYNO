"""Bounded delivery of worker messages on the Tk owner thread."""

from __future__ import annotations

from collections.abc import Iterator
from queue import Empty, Queue
from time import monotonic
from typing import TypeVar

T = TypeVar("T")


def pending_ui_events(events: Queue[T]) -> Iterator[T]:
    """Leave time for input and painting, even while workers keep producing events."""

    deadline = monotonic() + 0.008
    for _ in range(100):
        try:
            event = events.get_nowait()
        except Empty:
            return
        yield event
        if monotonic() >= deadline:
            return
