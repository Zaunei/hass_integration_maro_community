"""Tests of the rules for a machine that stops answering.

Each case is a script of what happens and when, in seconds, followed by the
reachability and the time of the next question it must lead to.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.maro_community.reachability import (
    GRACE_PERIOD,
    POLL_INTERVAL,
    Reachability,
    ReachabilityPolicy,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
GRACE = int(GRACE_PERIOD.total_seconds())
POLL = int(POLL_INTERVAL.total_seconds())

ONLINE = Reachability.ONLINE
OFFLINE = Reachability.OFFLINE
FAULTY = Reachability.FAULTY
REFUSED = Reachability.REFUSED
LOCKED_OUT = Reachability.LOCKED_OUT

type Script = list[tuple[int, str]]

UP: Script = [(0, "answered"), (0, "stream_connected")]
LOST: Script = [*UP, (0, "stream_lost")]
IS_OFFLINE: Script = [*LOST, (GRACE, "not_answered")]
IS_FAULTY: Script = [*LOST, (GRACE, "answered_badly")]


def run(script: Script) -> tuple[Reachability, int | None]:
    """Return the reachability and when to ask next, after the script."""
    policy = ReachabilityPolicy()
    for seconds, event in script:
        method = getattr(policy, event)
        if event in ("stream_refused", "locked_out"):
            method()
        else:
            method(START + timedelta(seconds=seconds))
    ask_at = policy.ask_at
    return (
        policy.reachability,
        None if ask_at is None else int((ask_at - START).total_seconds()),
    )


@pytest.mark.parametrize(
    ("script", "reachability", "ask_at"),
    [
        pytest.param([], ONLINE, None, id="nothing known"),
        pytest.param(UP, ONLINE, None, id="no polling with a stream"),
        # At startup there is no state worth keeping for a grace period.
        pytest.param([(0, "not_answered")], OFFLINE, POLL, id="off at startup"),
        pytest.param([(0, "answered_badly")], FAULTY, POLL, id="faulty at startup"),
        # A lost stream.
        pytest.param(LOST, ONLINE, GRACE, id="stream lost"),
        pytest.param(
            [*LOST, (60, "stream_lost")], ONLINE, GRACE, id="lost again, same wait"
        ),
        pytest.param(
            [*LOST, (60, "stream_connected"), (60, "answered")],
            ONLINE,
            None,
            id="stream back in time",
        ),
        pytest.param(IS_OFFLINE, OFFLINE, GRACE + POLL, id="no answer after grace"),
        pytest.param(IS_FAULTY, FAULTY, GRACE + POLL, id="bad answer after grace"),
        pytest.param(
            [*LOST, (GRACE, "answered")],
            ONLINE,
            GRACE + POLL,
            id="answers without a stream, keep asking",
        ),
        pytest.param(
            [*LOST, (110, "answered")], ONLINE, GRACE, id="answered during grace"
        ),
        pytest.param(
            [*LOST, (110, "answered"), (GRACE, "not_answered")],
            ONLINE,
            GRACE + POLL,
            id="an answer during grace restarts the doubt",
        ),
        pytest.param(
            [*LOST, (GRACE, "answered"), (130, "not_answered"), (250, "not_answered")],
            OFFLINE,
            250 + POLL,
            id="switched off while the stream is still lost",
        ),
        # Failed refreshes while the stream looks fine.
        pytest.param([*UP, (5, "answered_badly")], ONLINE, 5 + GRACE, id="one failure"),
        pytest.param(
            [*UP, *[(second, "answered_badly") for second in range(5, 15)]],
            ONLINE,
            5 + GRACE,
            id="many quick failures count as one",
        ),
        pytest.param(
            [*UP, (5, "not_answered"), (60, "answered")],
            ONLINE,
            None,
            id="a good answer ends the doubt",
        ),
        pytest.param(
            [*UP, (5, "not_answered"), (5 + GRACE, "answered_badly")],
            FAULTY,
            5 + GRACE + POLL,
            id="the answer after grace decides",
        ),
        pytest.param(
            [*UP, (5, "not_answered"), (60, "stream_lost")],
            ONLINE,
            5 + GRACE,
            id="losing the stream does not extend the grace period",
        ),
        # Between offline and faulty.
        pytest.param(
            [*IS_OFFLINE, (130, "answered_badly")],
            OFFLINE,
            130 + POLL,
            id="offline, one bad answer",
        ),
        pytest.param(
            [*IS_OFFLINE, (130, "answered_badly"), (250, "answered_badly")],
            FAULTY,
            250 + POLL,
            id="offline to faulty",
        ),
        pytest.param(
            [*IS_FAULTY, (130, "not_answered"), (250, "not_answered")],
            OFFLINE,
            250 + POLL,
            id="faulty to offline",
        ),
        pytest.param(
            [
                *IS_FAULTY,
                (130, "not_answered"),
                (140, "answered_badly"),
                (250, "not_answered"),
            ],
            FAULTY,
            250 + POLL,
            id="only an unbroken change counts",
        ),
        pytest.param(
            [*IS_OFFLINE, (125, "stream_connected"), (125, "answered")],
            ONLINE,
            None,
            id="back with the stream",
        ),
        # Refused and locked out override everything else.
        pytest.param([*UP, (5, "stream_refused")], REFUSED, None, id="refused"),
        pytest.param(
            [
                *IS_OFFLINE,
                (130, "stream_refused"),
                (140, "answered"),
                (150, "not_answered"),
                (160, "stream_lost"),
            ],
            REFUSED,
            None,
            id="nothing but the stream ends a refusal",
        ),
        pytest.param(
            [*UP, (5, "stream_refused"), (6, "stream_connected"), (6, "answered")],
            ONLINE,
            None,
            id="stream accepted again",
        ),
        pytest.param([*LOST, (5, "locked_out")], LOCKED_OUT, None, id="locked out"),
        pytest.param(
            [
                *UP,
                (5, "stream_refused"),
                (6, "locked_out"),
                (7, "stream_refused"),
                (8, "stream_connected"),
                (9, "answered"),
            ],
            LOCKED_OUT,
            None,
            id="nothing ends being locked out",
        ),
    ],
)
def test_policy(script: Script, reachability: Reachability, ask_at: int | None) -> None:
    """Conclude the reachability and when to ask the machine."""
    assert run(script) == (reachability, ask_at)
