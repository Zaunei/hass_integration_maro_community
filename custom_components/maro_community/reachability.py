"""What to conclude when the machine stops answering, and when to ask it again.

This is plain logic: it is told what happened and when, and keeps no timers and
sends no requests. The status coordinator does both.

What a failure means depends on what failed and on the error:

| Source   | Token or certificate rejected | No answer | Other error      |
|----------|-------------------------------|-----------|------------------|
| Status   | locked out                    | offline   | faulty           |
| Profiles | locked out                    | no effect | no effect        |
| Action   | locked out                    | no effect | no effect        |
| Stream   | locked out                    | lost      | refused, or lost |

The stream is refused by an HTTP status below 500, except for the temporary ones
in _TEMPORARY_STATUSES. Everything else means that it is lost.

A lost event stream or a failed status request starts the grace period, in which the
machine stays online. The first failure after it decides: a machine that does not
answer at all is offline, one that answers badly is faulty. A good answer ends
the doubt at any time. Changing between offline and faulty takes a grace period
of its own, as a machine that boots may answer badly for a moment.

The machine is only asked while there is a reason to: at the end of the grace
period, and every POLL_INTERVAL while the stream is lost or the machine is
offline or faulty.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, auto
from typing import Final

from maro_api import (
    MaroAuthError,
    MaroCertificateError,
    MaroError,
    MaroResponseError,
    MaroUnreachableError,
)

GRACE_PERIOD: Final = timedelta(minutes=2)
POLL_INTERVAL: Final = timedelta(seconds=10)

# The machine rejects the token, or is not the trusted one. Only the user can
# solve this, so it counts whichever request it hits.
REJECTIONS: Final = (MaroAuthError, MaroCertificateError)

# HTTP statuses that turn the event stream away only for now.
_TEMPORARY_STATUSES: Final = frozenset({408, 429})


class Reachability(Enum):
    """What Home Assistant concludes about its connection to the machine."""

    # It answers properly, or the grace period is not over yet.
    ONLINE = auto()
    # It does not answer at all, e.g. switched off. Not an error.
    OFFLINE = auto()
    # It answers, but not usably.
    FAULTY = auto()
    # It refuses the event stream, until it accepts it again.
    REFUSED = auto()
    # It rejects the token or presents another certificate, until the user
    # authenticates again, which sets up the config entry anew.
    LOCKED_OUT = auto()


class Source(Enum):
    """What failed."""

    STATUS = auto()
    PROFILES = auto()
    ACTION = auto()
    STREAM = auto()


class _Meaning(Enum):
    """What a failure means, see the table above."""

    LOCKED_OUT = auto()
    NOT_ANSWERED = auto()
    ANSWERED_BADLY = auto()
    STREAM_REFUSED = auto()
    STREAM_LOST = auto()
    NOTHING = auto()


def _meaning(source: Source, error: MaroError | None) -> _Meaning:
    if isinstance(error, REJECTIONS):
        return _Meaning.LOCKED_OUT
    match source:
        case Source.STATUS:
            if isinstance(error, MaroUnreachableError):
                return _Meaning.NOT_ANSWERED
            return _Meaning.ANSWERED_BADLY
        case Source.STREAM:
            if (
                isinstance(error, MaroResponseError)
                and error.status < 500
                and error.status not in _TEMPORARY_STATUSES
            ):
                return _Meaning.STREAM_REFUSED
            return _Meaning.STREAM_LOST
        case Source.PROFILES | Source.ACTION:
            return _Meaning.NOTHING


@dataclass(frozen=True, slots=True)
class _Conclusion:
    """A reachability and the error that explains it."""

    reachability: Reachability
    error: MaroError | None = None


class ReachabilityPolicy:
    """Conclude the reachability from what happened."""

    def __init__(self) -> None:
        """Start without knowing anything about the machine."""
        # Online, offline or faulty; being refused or locked out overrides it.
        # Each has its own error, as the condition may show again.
        self._condition = _Conclusion(Reachability.ONLINE)
        self._override: _Conclusion | None = None
        self._judged = False
        self._doubt_since: datetime | None = None
        self._stream_lost_at: datetime | None = None
        self._ask_at: datetime | None = None

    @property
    def reachability(self) -> Reachability:
        """Return the current conclusion."""
        return (self._override or self._condition).reachability

    @property
    def error(self) -> MaroError | None:
        """Return the error that explains why the machine is not online.

        Offline and faulty are explained by the last failure that supports them,
        being refused or locked out by the first.
        """
        return (self._override or self._condition).error

    @property
    def ask_at(self) -> datetime | None:
        """Return when to ask the machine for its status, if at all."""
        return self._ask_at

    def answered(self, now: datetime) -> None:
        """Take a good answer or a pushed event."""
        if self._override is not None:
            return
        self._condition = _Conclusion(Reachability.ONLINE)
        self._judged = True
        self._doubt_since = None
        self._plan(now)

    def stream_connected(self, now: datetime) -> None:
        """Take that the event stream works, which also ends a refusal."""
        if self.reachability is Reachability.LOCKED_OUT:
            return
        self._override = None
        self._stream_lost_at = None
        self._plan(now)

    def failed(self, source: Source, error: MaroError | None, now: datetime) -> None:
        """Take a failure; a stream may also end without an error."""
        match _meaning(source, error):
            case _Meaning.LOCKED_OUT:
                if self.reachability is not Reachability.LOCKED_OUT:
                    self._override_by(_Conclusion(Reachability.LOCKED_OUT, error))
            case _Meaning.STREAM_REFUSED:
                if self._override is None:
                    self._override_by(_Conclusion(Reachability.REFUSED, error))
            case _Meaning.STREAM_LOST:
                self._stream_lost(now)
            case _Meaning.NOT_ANSWERED:
                self._status_failed(Reachability.OFFLINE, error, now)
            case _Meaning.ANSWERED_BADLY:
                self._status_failed(Reachability.FAULTY, error, now)

    def _stream_lost(self, now: datetime) -> None:
        if self._override is not None or self._stream_lost_at is not None:
            return
        self._stream_lost_at = now
        if (
            self._condition.reachability is Reachability.ONLINE
            and self._doubt_since is None
        ):
            self._doubt_since = now
        self._plan(now)

    def _status_failed(
        self, failure: Reachability, error: MaroError | None, now: datetime
    ) -> None:
        if self._override is not None:
            return
        conclusion = _Conclusion(failure, error)
        if failure is self._condition.reachability:
            self._condition = conclusion
            self._doubt_since = None
        elif not self._judged:
            # Nothing is known that would be worth keeping for a while.
            self._condition = conclusion
        elif self._doubt_since is None:
            self._doubt_since = now
        elif now - self._doubt_since >= GRACE_PERIOD:
            self._condition = conclusion
            self._doubt_since = None
        self._judged = True
        self._plan(now)

    def _override_by(self, override: _Conclusion) -> None:
        self._override = override
        self._doubt_since = None
        self._stream_lost_at = None
        self._ask_at = None

    def _plan(self, now: datetime) -> None:
        """Decide when to ask the machine next."""
        if self._condition.reachability is not Reachability.ONLINE:
            self._ask_at = now + POLL_INTERVAL
            return
        times = []
        if self._doubt_since is not None:
            times.append(self._doubt_since + GRACE_PERIOD)
        if self._stream_lost_at is not None:
            # Give the stream a grace period to reconnect before asking.
            times.append(max(now + POLL_INTERVAL, self._stream_lost_at + GRACE_PERIOD))
        self._ask_at = min(times, default=None)
