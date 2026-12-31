"""What to conclude when the machine stops answering, and when to ask it again.

This is plain logic: it is told what happened and when, and keeps no timers and
sends no requests. The status coordinator does both.

A lost event stream or a failed request starts the grace period, in which the
machine stays online. The first failure after it decides: a machine that does not
answer at all is offline, one that answers badly is faulty. A good answer ends
the doubt at any time. Changing between offline and faulty takes a grace period
of its own, as a machine that boots may answer badly for a moment.

The machine is only asked while there is a reason to: at the end of the grace
period, and every POLL_INTERVAL while the stream is lost or the machine is
offline or faulty.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum, auto
from typing import Final

GRACE_PERIOD: Final = timedelta(minutes=2)
POLL_INTERVAL: Final = timedelta(seconds=10)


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


class ReachabilityPolicy:
    """Conclude the reachability from what happened."""

    def __init__(self) -> None:
        """Start without knowing anything about the machine."""
        # Online, offline or faulty; being refused or locked out overrides it.
        self._condition = Reachability.ONLINE
        self._override: Reachability | None = None
        self._judged = False
        self._doubt_since: datetime | None = None
        self._stream_lost_at: datetime | None = None
        self._ask_at: datetime | None = None

    @property
    def reachability(self) -> Reachability:
        """Return the current conclusion."""
        return self._override or self._condition

    @property
    def ask_at(self) -> datetime | None:
        """Return when to ask the machine for its status, if at all."""
        return self._ask_at

    def answered(self, now: datetime) -> None:
        """Take a good answer or a pushed event."""
        if self._override is not None:
            return
        self._condition = Reachability.ONLINE
        self._judged = True
        self._doubt_since = None
        self._plan(now)

    def not_answered(self, now: datetime) -> None:
        """Take a request the machine did not answer at all."""
        self._failed(Reachability.OFFLINE, now)

    def answered_badly(self, now: datetime) -> None:
        """Take an answer that cannot be used."""
        self._failed(Reachability.FAULTY, now)

    def stream_connected(self, now: datetime) -> None:
        """Take that the event stream works, which also ends a refusal."""
        if self._override is Reachability.LOCKED_OUT:
            return
        self._override = None
        self._stream_lost_at = None
        self._plan(now)

    def stream_lost(self, now: datetime) -> None:
        """Take that the event stream broke and is being reconnected."""
        if self._override is not None or self._stream_lost_at is not None:
            return
        self._stream_lost_at = now
        if self._condition is Reachability.ONLINE and self._doubt_since is None:
            self._doubt_since = now
        self._plan(now)

    def stream_refused(self) -> None:
        """Take that the machine does not allow the event stream."""
        self._override_by(Reachability.REFUSED)

    def locked_out(self) -> None:
        """Take that the machine rejects the token, or is not the trusted one."""
        self._override_by(Reachability.LOCKED_OUT)

    def _failed(self, failure: Reachability, now: datetime) -> None:
        if self._override is not None:
            return
        if failure is self._condition:
            self._doubt_since = None
        elif not self._judged:
            # Nothing is known that would be worth keeping for a while.
            self._condition = failure
        elif self._doubt_since is None:
            self._doubt_since = now
        elif now - self._doubt_since >= GRACE_PERIOD:
            self._condition = failure
            self._doubt_since = None
        self._judged = True
        self._plan(now)

    def _override_by(self, override: Reachability) -> None:
        if self._override is Reachability.LOCKED_OUT:
            return
        self._override = override
        self._doubt_since = None
        self._stream_lost_at = None
        self._ask_at = None

    def _plan(self, now: datetime) -> None:
        """Decide when to ask the machine next."""
        if self._condition is not Reachability.ONLINE:
            self._ask_at = now + POLL_INTERVAL
            return
        times = []
        if self._doubt_since is not None:
            times.append(self._doubt_since + GRACE_PERIOD)
        if self._stream_lost_at is not None:
            # Give the stream a grace period to reconnect before asking.
            times.append(max(now + POLL_INTERVAL, self._stream_lost_at + GRACE_PERIOD))
        self._ask_at = min(times, default=None)
