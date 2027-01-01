"""Bounded SQLite connections shared by interactive and analytical queries."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, LifoQueue
from typing import Literal

from api.config import Settings
from api.errors import ApiError
from api.release import readonly_connection

QueryWorkload = Literal["interactive", "analytical"]

_BUSY_HEADERS = {"Cache-Control": "no-store", "Retry-After": "1"}


@dataclass
class QueryBudget:
    deadline: float
    cancelled: threading.Event = field(default_factory=threading.Event)
    workload: QueryWorkload = "interactive"
    queue_wait_seconds: float = 0.0
    slot_seconds: float = 0.0

    @classmethod
    def for_timeout(cls, seconds: float, *, workload: QueryWorkload = "interactive") -> QueryBudget:
        return cls(deadline=time.monotonic() + seconds, workload=workload)

    def cancel(self) -> None:
        self.cancelled.set()

    def interruption_reason(self) -> str | None:
        if self.cancelled.is_set():
            return "cancelled"
        if time.monotonic() >= self.deadline:
            return "timeout"
        return None


_ACTIVE_QUERY_BUDGET: ContextVar[QueryBudget | None] = ContextVar(
    "kakarayan_query_budget", default=None
)


@contextmanager
def use_query_budget(budget: QueryBudget) -> Iterator[None]:
    token = _ACTIVE_QUERY_BUDGET.set(budget)
    try:
        yield
    finally:
        _ACTIVE_QUERY_BUDGET.reset(token)


def active_query_budget() -> QueryBudget | None:
    return _ACTIVE_QUERY_BUDGET.get()


def _interrupted(reason: str | None) -> ApiError:
    if reason == "cancelled":
        return ApiError(
            408,
            "query_cancelled",
            "The query was cancelled.",
            headers={"Cache-Control": "no-store"},
        )
    if reason == "timeout":
        return ApiError(
            504,
            "query_timed_out",
            "The query took too long. Narrow the scope and try again.",
            headers=_BUSY_HEADERS,
        )
    return ApiError(
        422,
        "query_too_expensive",
        "The query exceeded the service work limit. Narrow the scope.",
    )


class QuerySlots:
    """Limits on work in the whole process, shared by every release it serves."""

    def __init__(self, settings: Settings) -> None:
        if settings.analytical_query_concurrency > settings.query_concurrency:
            raise ValueError("Analytical query concurrency cannot exceed total concurrency")
        self.total = threading.BoundedSemaphore(settings.query_concurrency)
        self.analytical = threading.BoundedSemaphore(settings.analytical_query_concurrency)


class ConnectionPool:
    """A fixed set of read-only connections to one release."""

    def __init__(self, path: Path, settings: Settings, slots: QuerySlots) -> None:
        concurrency = settings.query_concurrency
        self._settings = settings
        self._shared = slots
        self._connections: LifoQueue[sqlite3.Connection] = LifoQueue(concurrency)
        try:
            for _ in range(concurrency):
                self._connections.put(
                    readonly_connection(
                        path,
                        cache_mib=settings.sqlite_cache_mib,
                        mmap_mib=settings.sqlite_mmap_mib,
                    )
                )
        except sqlite3.Error:
            self.close()
            raise

    def close(self) -> None:
        while True:
            try:
                connection = self._connections.get_nowait()
            except Empty:
                return
            connection.close()

    @contextmanager
    def _slots(self, budget: QueryBudget) -> Iterator[None]:
        """Hold a total slot, and an analytical one when needed, within one bounded wait."""
        started = time.monotonic()
        slots = [(self._shared.total, "The query service is busy. Try again shortly.")]
        if budget.workload == "analytical":
            slots.insert(
                0,
                (
                    self._shared.analytical,
                    "The analytical query service is busy. Try again shortly.",
                ),
            )
        held: list[threading.BoundedSemaphore] = []
        try:
            try:
                for slot, message in slots:
                    remaining = self._settings.query_queue_wait_seconds - (
                        time.monotonic() - started
                    )
                    if not slot.acquire(timeout=max(0.0, remaining)):
                        raise ApiError(503, "server_busy", message, headers=_BUSY_HEADERS)
                    held.append(slot)
            finally:
                budget.queue_wait_seconds += time.monotonic() - started
            yield
        finally:
            for slot in reversed(held):
                slot.release()

    @contextmanager
    def connect(self, budget: QueryBudget | None = None) -> Iterator[sqlite3.Connection]:
        active = budget or active_query_budget()
        active = active or QueryBudget.for_timeout(self._settings.query_timeout_seconds)
        interruption_reason: str | None = None
        callbacks = 0

        def progress() -> int:
            nonlocal callbacks, interruption_reason
            callbacks += 1
            interruption_reason = active.interruption_reason()
            if interruption_reason is None and callbacks > self._settings.query_step_limit:
                interruption_reason = "work_limit"
            return interruption_reason is not None

        with self._slots(active):
            started = time.monotonic()
            connection = self._connections.get_nowait()
            try:
                connection.set_progress_handler(progress, 1000)
                yield connection
            except sqlite3.OperationalError as error:
                if "interrupted" in str(error).lower():
                    raise _interrupted(interruption_reason) from None
                raise
            finally:
                active.slot_seconds += time.monotonic() - started
                connection.set_progress_handler(None, 0)
                self._connections.put(connection)
