"""Tests of the rules for a machine that stops answering.

Each case is a script of what happens and when, in seconds, followed by the
reachability and the time of the next question it must lead to.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from maro_api import (
    MaroAuthError,
    MaroBusyError,
    MaroCertificateError,
    MaroConnectionError,
    MaroError,
    MaroNotFoundError,
    MaroResponseError,
    MaroUnreachableError,
)
import pytest

from custom_components.maro_community.reachability import (
    GRACE_PERIOD,
    POLL_INTERVAL,
    Reachability,
    ReachabilityPolicy,
    Source,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
GRACE = int(GRACE_PERIOD.total_seconds())
POLL = int(POLL_INTERVAL.total_seconds())

ONLINE = Reachability.ONLINE
OFFLINE = Reachability.OFFLINE
FAULTY = Reachability.FAULTY
REFUSED = Reachability.REFUSED
LOCKED_OUT = Reachability.LOCKED_OUT

NO_ANSWER = MaroUnreachableError("timeout")
BAD_ANSWER = MaroConnectionError("invalid")
REJECTED = MaroAuthError("401", 401)
NOT_FOUND = MaroResponseError("404", 404)

# Either a good event, or a failure with its source and error.
type Event = str | tuple[Source, MaroError | None]
type Script = list[tuple[int, Event]]

ANSWERED = "answered"
CONNECTED = "connected"
NOT_ANSWERED = (Source.STATUS, NO_ANSWER)
ANSWERED_BADLY = (Source.STATUS, BAD_ANSWER)
STREAM_LOST = (Source.STREAM, None)
STREAM_REFUSED = (Source.STREAM, NOT_FOUND)
TOKEN_REJECTED = (Source.STREAM, REJECTED)

UP: Script = [(0, ANSWERED), (0, CONNECTED)]
LOST: Script = [*UP, (0, STREAM_LOST)]
IS_OFFLINE: Script = [*LOST, (GRACE, NOT_ANSWERED)]
IS_FAULTY: Script = [*LOST, (GRACE, ANSWERED_BADLY)]


def follow(script: Script) -> ReachabilityPolicy:
    """Return the policy after the script."""
    policy = ReachabilityPolicy()
    for seconds, event in script:
        now = START + timedelta(seconds=seconds)
        if event == ANSWERED:
            policy.answered(now)
        elif event == CONNECTED:
            policy.stream_connected(now)
        else:
            source, error = event
            policy.failed(source, error, now)
    return policy


def outcome(policy: ReachabilityPolicy) -> tuple[Reachability, int | None]:
    """Return the reachability and when to ask next."""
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
        pytest.param([(0, NOT_ANSWERED)], OFFLINE, POLL, id="off at startup"),
        pytest.param([(0, ANSWERED_BADLY)], FAULTY, POLL, id="faulty at startup"),
        # A lost stream.
        pytest.param(LOST, ONLINE, GRACE, id="stream lost"),
        pytest.param(
            [*LOST, (60, STREAM_LOST)], ONLINE, GRACE, id="lost again, same wait"
        ),
        pytest.param(
            [*LOST, (60, CONNECTED), (60, ANSWERED)],
            ONLINE,
            None,
            id="stream back in time",
        ),
        pytest.param(IS_OFFLINE, OFFLINE, GRACE + POLL, id="no answer after grace"),
        pytest.param(IS_FAULTY, FAULTY, GRACE + POLL, id="bad answer after grace"),
        pytest.param(
            [*LOST, (GRACE, ANSWERED)],
            ONLINE,
            GRACE + POLL,
            id="answers without a stream, keep asking",
        ),
        pytest.param(
            [*LOST, (110, ANSWERED)], ONLINE, GRACE, id="answered during grace"
        ),
        pytest.param(
            [*LOST, (110, ANSWERED), (GRACE, NOT_ANSWERED)],
            ONLINE,
            GRACE + POLL,
            id="an answer during grace restarts the doubt",
        ),
        pytest.param(
            [*LOST, (GRACE, ANSWERED), (130, NOT_ANSWERED), (250, NOT_ANSWERED)],
            OFFLINE,
            250 + POLL,
            id="switched off while the stream is still lost",
        ),
        # Failed refreshes while the stream looks fine.
        pytest.param([*UP, (5, ANSWERED_BADLY)], ONLINE, 5 + GRACE, id="one failure"),
        pytest.param(
            [*UP, *[(second, ANSWERED_BADLY) for second in range(5, 15)]],
            ONLINE,
            5 + GRACE,
            id="many quick failures count as one",
        ),
        pytest.param(
            [*UP, (5, NOT_ANSWERED), (60, ANSWERED)],
            ONLINE,
            None,
            id="a good answer ends the doubt",
        ),
        pytest.param(
            [*UP, (5, NOT_ANSWERED), (5 + GRACE, ANSWERED_BADLY)],
            FAULTY,
            5 + GRACE + POLL,
            id="the answer after grace decides",
        ),
        pytest.param(
            [*UP, (5, NOT_ANSWERED), (60, STREAM_LOST)],
            ONLINE,
            5 + GRACE,
            id="losing the stream does not extend the grace period",
        ),
        # Between offline and faulty.
        pytest.param(
            [*IS_OFFLINE, (130, ANSWERED_BADLY)],
            OFFLINE,
            130 + POLL,
            id="offline, one bad answer",
        ),
        pytest.param(
            [*IS_OFFLINE, (130, ANSWERED_BADLY), (250, ANSWERED_BADLY)],
            FAULTY,
            250 + POLL,
            id="offline to faulty",
        ),
        pytest.param(
            [*IS_FAULTY, (130, NOT_ANSWERED), (250, NOT_ANSWERED)],
            OFFLINE,
            250 + POLL,
            id="faulty to offline",
        ),
        pytest.param(
            [
                *IS_FAULTY,
                (130, NOT_ANSWERED),
                (140, ANSWERED_BADLY),
                (250, NOT_ANSWERED),
            ],
            FAULTY,
            250 + POLL,
            id="only an unbroken change counts",
        ),
        pytest.param(
            [*IS_OFFLINE, (125, CONNECTED), (125, ANSWERED)],
            ONLINE,
            None,
            id="back with the stream",
        ),
        # Refused and locked out override everything else.
        pytest.param([*UP, (5, STREAM_REFUSED)], REFUSED, None, id="refused"),
        pytest.param(
            [
                *IS_OFFLINE,
                (130, STREAM_REFUSED),
                (140, ANSWERED),
                (150, NOT_ANSWERED),
                (160, STREAM_LOST),
            ],
            REFUSED,
            None,
            id="nothing but the stream ends a refusal",
        ),
        pytest.param(
            [*UP, (5, STREAM_REFUSED), (6, CONNECTED), (6, ANSWERED)],
            ONLINE,
            None,
            id="stream accepted again",
        ),
        pytest.param([*LOST, (5, TOKEN_REJECTED)], LOCKED_OUT, None, id="locked out"),
        pytest.param(
            [
                *UP,
                (5, STREAM_REFUSED),
                (6, TOKEN_REJECTED),
                (7, STREAM_REFUSED),
                (8, CONNECTED),
                (9, ANSWERED),
            ],
            LOCKED_OUT,
            None,
            id="nothing ends being locked out",
        ),
    ],
)
def test_policy(script: Script, reachability: Reachability, ask_at: int | None) -> None:
    """Conclude the reachability and when to ask the machine."""
    assert outcome(follow(script)) == (reachability, ask_at)


# What failing twice, a grace period apart, leads to.
LOCKS_OUT = (LOCKED_OUT, None)
REFUSES = (REFUSED, None)
BECOMES_OFFLINE = (OFFLINE, 5 + GRACE + POLL)
BECOMES_FAULTY = (FAULTY, 5 + GRACE + POLL)
LOSES_STREAM = (ONLINE, 5 + GRACE)
NO_EFFECT = (ONLINE, None)


@pytest.mark.parametrize(
    ("error", "status", "profiles_or_action", "stream"),
    [
        pytest.param(error, *outcomes, id=f"{type(error).__name__}-{error}")
        for error, *outcomes in [
            (REJECTED, LOCKS_OUT, LOCKS_OUT, LOCKS_OUT),
            (MaroCertificateError("another"), LOCKS_OUT, LOCKS_OUT, LOCKS_OUT),
            (NO_ANSWER, BECOMES_OFFLINE, NO_EFFECT, LOSES_STREAM),
            (BAD_ANSWER, BECOMES_FAULTY, NO_EFFECT, LOSES_STREAM),
            (MaroResponseError("400", 400), BECOMES_FAULTY, NO_EFFECT, REFUSES),
            # The client only uses the class for endpoints that document it.
            (NOT_FOUND, BECOMES_FAULTY, NO_EFFECT, REFUSES),
            (MaroNotFoundError("404", 404), BECOMES_FAULTY, NO_EFFECT, REFUSES),
            (MaroBusyError("409", 409), BECOMES_FAULTY, NO_EFFECT, REFUSES),
            (MaroResponseError("408", 408), BECOMES_FAULTY, NO_EFFECT, LOSES_STREAM),
            (MaroResponseError("429", 429), BECOMES_FAULTY, NO_EFFECT, LOSES_STREAM),
            (MaroResponseError("499", 499), BECOMES_FAULTY, NO_EFFECT, REFUSES),
            (MaroResponseError("500", 500), BECOMES_FAULTY, NO_EFFECT, LOSES_STREAM),
        ]
    ],
)
def test_meaning_of_failures(
    error: MaroError,
    status: tuple[Reachability, int | None],
    profiles_or_action: tuple[Reachability, int | None],
    stream: tuple[Reachability, int | None],
) -> None:
    """Conclude from the source and the error of a failure what it means."""
    for source, expected in (
        (Source.STATUS, status),
        (Source.PROFILES, profiles_or_action),
        (Source.ACTION, profiles_or_action),
        (Source.STREAM, stream),
    ):
        failure = (source, error)
        policy = follow([*UP, (5, failure), (5 + GRACE, failure)])
        assert outcome(policy) == expected, source
        if policy.reachability is not ONLINE:
            assert policy.error is error


def test_stream_ended_without_error() -> None:
    """A stream that just ended is lost."""
    assert outcome(follow([*UP, (5, (Source.STREAM, None))])) == LOSES_STREAM


ANOTHER_CERTIFICATE = MaroCertificateError("another")


@pytest.mark.parametrize(
    ("script", "reachability", "error"),
    [
        pytest.param(
            [
                *UP,
                (5, (Source.STREAM, ANOTHER_CERTIFICATE)),
                (6, (Source.ACTION, REJECTED)),
            ],
            LOCKED_OUT,
            ANOTHER_CERTIFICATE,
            id="locked out keeps its first reason",
        ),
        pytest.param(
            [*IS_FAULTY, (130, NOT_ANSWERED)],
            FAULTY,
            BAD_ANSWER,
            id="no answer does not explain faulty",
        ),
        pytest.param(
            [*IS_FAULTY, (130, STREAM_REFUSED), (140, CONNECTED)],
            FAULTY,
            BAD_ANSWER,
            id="faulty again after a refusal",
        ),
        pytest.param([*IS_FAULTY, (130, ANSWERED)], ONLINE, None, id="online again"),
        pytest.param(
            [*UP, (5, ANSWERED_BADLY)], ONLINE, None, id="nothing during grace"
        ),
        pytest.param(
            [*UP, (5, ANSWERED_BADLY), (5 + GRACE, NOT_ANSWERED)],
            OFFLINE,
            NO_ANSWER,
            id="the failure after grace explains",
        ),
        pytest.param(
            [*IS_FAULTY, (130, NOT_ANSWERED), (140, (Source.STATUS, NOT_FOUND))],
            FAULTY,
            NOT_FOUND,
            id="faulty shows the last bad answer",
        ),
        pytest.param(
            [*IS_FAULTY, (130, NOT_ANSWERED), (250, NOT_ANSWERED)],
            OFFLINE,
            NO_ANSWER,
            id="offline after faulty",
        ),
        pytest.param(
            [
                *UP,
                (5, STREAM_REFUSED),
                (6, (Source.STREAM, MaroResponseError("400", 400))),
                (7, ANSWERED_BADLY),
            ],
            REFUSED,
            NOT_FOUND,
            id="refused keeps its first reason",
        ),
        pytest.param(
            [*UP, (5, STREAM_REFUSED), (6, TOKEN_REJECTED), (7, ANSWERED_BADLY)],
            LOCKED_OUT,
            REJECTED,
            id="locked out after a refusal",
        ),
    ],
)
def test_explanation(
    script: Script, reachability: Reachability, error: MaroError | None
) -> None:
    """Explain the conclusion with a failure that supports it."""
    policy = follow(script)
    assert policy.reachability is reachability
    assert policy.error is error
