"""Request-scoped cooperative controls for one Agent run."""

from __future__ import annotations

import time
from dataclasses import dataclass
from threading import Event, Lock
from typing import Callable, Optional


MonotonicClock = Callable[[], float]

RUN_CANCELLED_ERROR_CODE = "RUN_CANCELLED"
RUN_DEADLINE_EXCEEDED_ERROR_CODE = "RUN_DEADLINE_EXCEEDED"


@dataclass(frozen=True, slots=True)
class RunControlPolicy:
    """Immutable limits applied to one run.

    A missing deadline explicitly disables cooperative deadline enforcement.
    Production callers may supply mode-specific configured values.
    """

    total_deadline_seconds: Optional[float] = None

    def __post_init__(self) -> None:
        if (
            self.total_deadline_seconds is not None
            and self.total_deadline_seconds <= 0
        ):
            raise ValueError("total_deadline_seconds must be greater than zero")


@dataclass(frozen=True, slots=True)
class RunControlSnapshot:
    """Thread-safe observable projection of the current control state."""

    started_monotonic: float
    deadline_monotonic: Optional[float]
    stop_requested: bool
    error_code: Optional[str]
    reason: Optional[str]


class RunControlInterrupted(RuntimeError):
    """Base exception raised at a cooperative run checkpoint."""

    def __init__(
        self,
        *,
        error_code: str,
        reason: str,
        node: Optional[str],
    ) -> None:
        self.error_code = error_code
        self.reason = reason
        self.node = node
        location = f" at {node}" if node else ""
        super().__init__(f"{error_code}{location}: {reason}")


class RunCancelledError(RunControlInterrupted):
    """Raised when a run receives a cooperative cancellation request."""


class RunDeadlineExceededError(RunControlInterrupted):
    """Raised when a run reaches its configured total deadline."""


class RunControl:
    """Thread-safe cooperative control channel owned by exactly one run."""

    __slots__ = (
        "policy",
        "_clock",
        "_started_monotonic",
        "_deadline_monotonic",
        "_stop_event",
        "_stop_lock",
        "_error_code",
        "_reason",
    )

    def __init__(
        self,
        policy: Optional[RunControlPolicy] = None,
        *,
        monotonic_clock: MonotonicClock = time.monotonic,
    ) -> None:
        self.policy = policy or RunControlPolicy()
        self._clock = monotonic_clock
        self._started_monotonic = monotonic_clock()
        deadline_seconds = self.policy.total_deadline_seconds
        self._deadline_monotonic = (
            self._started_monotonic + deadline_seconds
            if deadline_seconds is not None
            else None
        )
        self._stop_event = Event()
        self._stop_lock = Lock()
        self._error_code: Optional[str] = None
        self._reason: Optional[str] = None

    def request_cancel(self, reason: str) -> bool:
        """Request cancellation; the first stop reason wins."""
        if not reason:
            raise ValueError("cancellation reason must not be empty")
        return self._request_stop(RUN_CANCELLED_ERROR_CODE, reason)

    def checkpoint(self, node: Optional[str] = None) -> None:
        """Raise a stable interruption when cancellation/deadline has fired."""
        deadline = self._deadline_monotonic
        if (
            not self._stop_event.is_set()
            and deadline is not None
            and self._clock() >= deadline
        ):
            self._request_stop(
                RUN_DEADLINE_EXCEEDED_ERROR_CODE,
                "total_deadline_exceeded",
            )

        if not self._stop_event.is_set():
            return

        snapshot = self.snapshot()
        exception_type = (
            RunDeadlineExceededError
            if snapshot.error_code == RUN_DEADLINE_EXCEEDED_ERROR_CODE
            else RunCancelledError
        )
        raise exception_type(
            error_code=snapshot.error_code or RUN_CANCELLED_ERROR_CODE,
            reason=snapshot.reason or "run_cancelled",
            node=node,
        )

    def snapshot(self) -> RunControlSnapshot:
        """Return one internally consistent projection for State/Trace/tests."""
        with self._stop_lock:
            return RunControlSnapshot(
                started_monotonic=self._started_monotonic,
                deadline_monotonic=self._deadline_monotonic,
                stop_requested=self._stop_event.is_set(),
                error_code=self._error_code,
                reason=self._reason,
            )

    def remaining_seconds(self) -> Optional[float]:
        """Return the cooperative deadline budget without mutating stop state."""

        deadline = self._deadline_monotonic
        if deadline is None:
            return None
        return max(0.0, deadline - self._clock())

    def _request_stop(self, error_code: str, reason: str) -> bool:
        with self._stop_lock:
            if self._stop_event.is_set():
                return False
            self._error_code = error_code
            self._reason = reason
            self._stop_event.set()
            return True
