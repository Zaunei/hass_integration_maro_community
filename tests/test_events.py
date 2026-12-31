"""Tests of following the machine's event stream."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Any
from unittest.mock import Mock, patch

from freezegun.api import FrozenDateTimeFactory
from maro_api import (
    Connected,
    Disconnected,
    MachineStatus,
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroConnectionError,
    MaroError,
    MaroNotFoundError,
    MaroResponseError,
    MaroUnreachableError,
    Profiles,
    ProfilesEvent,
    Status,
    StatusEvent,
)
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.maro_community.const import DOMAIN
from custom_components.maro_community.coordinator import MaroState
from custom_components.maro_community.reachability import (
    GRACE_PERIOD,
    POLL_INTERVAL,
    Source,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .fake_maro import FakeMaro

STATUS = "sensor.maro_model_1_status"
PROFILE = "select.maro_model_1_brew_profile"
CUP_TRAY = "number.maro_model_1_cup_tray"
PREHEAT = "sensor.maro_model_1_preheating_progress"

pytestmark = pytest.mark.parametrize("follow_events", [True])


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the config entry."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def wait_for(condition: Callable[[], bool]) -> None:
    """Wait for a condition the fake machine brings about."""
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def until(hass: HomeAssistant, entity_id: str, state: str) -> None:
    """Wait for an entity to reach a state pushed by the fake machine."""
    await wait_for(lambda: hass.states.get(entity_id).state == state)


async def test_follow_events(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Show the changes the machine pushes."""
    await setup(hass, config_entry)
    runtime = config_entry.runtime_data
    assert runtime.status.update_interval is None
    assert runtime.profiles.update_interval is None

    maro.set_status("brewing")
    await until(hass, STATUS, "brewing")
    maro.set_profiles("1/4/5")
    await until(hass, PROFILE, "Turbo")
    # The status stays the same, only the heaters change.
    maro.set_status("preheating")
    await until(hass, PREHEAT, "0")
    maro.set_preheat_percent(60)
    await until(hass, PREHEAT, "60")
    maro.set_cup_tray(50)
    await until(hass, CUP_TRAY, "50.0")
    assert ("GET", "/api/v1/events") in [r[:2] for r in maro.requests]

    assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_invalid_profile_keeps_stream(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Profiles that cannot be read do not cut off the status."""
    await setup(hass, config_entry)
    maro.set_profiles("1/4/5", [{"id": "1/4/5"}])
    maro.set_status("brewing")
    await until(hass, STATUS, "brewing")
    assert hass.states.get(PROFILE).state == "Classic"
    assert "Skipping an invalid profiles event" in caplog.text
    # Still the same stream.
    assert [r[:2] for r in maro.requests].count(("GET", "/api/v1/events")) == 1

    assert await hass.config_entries.async_unload(config_entry.entry_id)


class ScriptedEvents:
    """Replace the event stream by events the test sends."""

    def __init__(self) -> None:
        """Initialize the script."""
        self.queue: asyncio.Queue[Any] = asyncio.Queue()

    async def listen(self) -> AsyncIterator[Any]:
        """Yield the sent events, raise the sent errors."""
        while True:
            item = await self.queue.get()
            if isinstance(item, Exception):
                raise item
            yield item

    async def send(self, hass: HomeAssistant, *items: Any) -> None:
        """Send events and let the integration handle them."""
        for item in items:
            self.queue.put_nowait(item)
        async with asyncio.timeout(2):
            while not self.queue.empty():
                await asyncio.sleep(0)
        await hass.async_block_till_done()


@pytest.fixture
def events() -> Any:
    """Script the event stream."""
    script = ScriptedEvents()
    with patch.object(MaroClient, "listen", lambda client: script.listen()):
        yield script


def status(value: str) -> StatusEvent:
    """Return a status event."""
    return StatusEvent(Status(MachineStatus(value), None))


IDLE = Status(MachineStatus.IDLE, None)
NO_ANSWER = MaroUnreachableError("timeout")
BAD_ANSWER = MaroConnectionError("invalid")


def answers(answer: Any) -> Any:
    """Let the machine answer the status requests with this, or fail so."""
    return patch.object(
        MaroClient,
        "get_status",
        **{"side_effect" if isinstance(answer, Exception) else "return_value": answer},
    )


async def after(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delay: timedelta
) -> None:
    """Let time pass."""
    freezer.tick(delay)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def reauth_sources(hass: HomeAssistant) -> list[str]:
    """Return the sources of the open flows."""
    return [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ]


async def test_switched_off(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that does not answer for a while is offline."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    assert hass.states.get(STATUS).state == "idle"

    await events.send(hass, Disconnected(MaroUnreachableError("timeout")))
    with answers(NO_ANSWER):
        await after(hass, freezer, GRACE_PERIOD / 2)
        assert hass.states.get(STATUS).state == "idle"
        await after(hass, freezer, GRACE_PERIOD / 2)
        assert hass.states.get(STATUS).state == "offline"

    # Losing it again changes nothing.
    await events.send(hass, Disconnected(None))
    await events.send(hass, Connected(), status("starting"))
    assert hass.states.get(STATUS).state == "starting"


async def test_reconnects_in_time(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A stream that is back in time keeps the status."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(None))
    # A second loss while waiting does not restart the wait.
    await events.send(hass, Disconnected(None))
    await events.send(hass, Connected(), status("idle"))

    freezer.tick(GRACE_PERIOD * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "idle"


async def test_faulty(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that answers, but not usably, makes the entities unavailable."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(BAD_ANSWER))
    with answers(BAD_ANSWER):
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE

    await events.send(hass, Connected(), status("idle"))
    assert hass.states.get(STATUS).state == "idle"
    await until(hass, PROFILE, "Classic")


async def test_faulty_explained_by_bad_answer(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A faulty machine that then does not answer is still explained as faulty."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(BAD_ANSWER))
    with answers(BAD_ANSWER):
        await after(hass, freezer, GRACE_PERIOD)
    with answers(NO_ANSWER) as call:
        await after(hass, freezer, POLL_INTERVAL)
    call.assert_called_once()
    reason = config_entry.runtime_data.status.last_exception
    assert reason.translation_key == "cannot_connect"
    assert reason.translation_placeholders == {"error": "invalid"}


async def test_offline_by_refresh_then_stream_lost(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ask an offline machine if it is back, however it became offline."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    coordinator = config_entry.runtime_data.status
    with answers(NO_ANSWER):
        await coordinator.async_refresh()
        await after(hass, freezer, GRACE_PERIOD)
    await events.send(hass, Disconnected(NO_ANSWER))
    assert hass.states.get(STATUS).state == "offline"

    with answers(IDLE):
        await after(hass, freezer, POLL_INTERVAL)
    assert hass.states.get(STATUS).state == "idle"


async def test_faulty_by_refresh_recovers(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ask a faulty machine if it is back, even if the stream looks fine."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    with answers(BAD_ANSWER):
        for _ in range(4):
            await config_entry.runtime_data.status.async_refresh()
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE

    with answers(IDLE) as call:
        await after(hass, freezer, POLL_INTERVAL)
        assert hass.states.get(STATUS).state == "idle"
        # The stream is connected, so there is no more to ask.
        await after(hass, freezer, POLL_INTERVAL)
        call.assert_called_once()


async def test_switched_off_while_stream_is_lost(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Notice a machine that is switched off before the stream is back."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(BAD_ANSWER))
    with answers(IDLE):
        await after(hass, freezer, GRACE_PERIOD)
        # Still followed, by asking.
    with answers(Status(MachineStatus.BREWING, None)):
        await after(hass, freezer, POLL_INTERVAL)
    assert hass.states.get(STATUS).state == "brewing"

    with answers(NO_ANSWER):
        await after(hass, freezer, POLL_INTERVAL)
        assert hass.states.get(STATUS).state == "brewing"
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == "offline"


async def test_answer_during_grace_period(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that just answered is not offline."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(NO_ANSWER))
    with answers(IDLE):
        await after(hass, freezer, GRACE_PERIOD - timedelta(seconds=5))
        await config_entry.runtime_data.status.async_refresh()
        await after(hass, freezer, timedelta(seconds=6))
    assert hass.states.get(STATUS).state == "idle"


async def test_pushed_profiles_end_the_doubt(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that pushes its profiles need not be asked if it is there."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    with answers(NO_ANSWER) as call:
        await config_entry.runtime_data.status.async_refresh()
        await events.send(hass, ProfilesEvent(Profiles(active=None, profiles=[])))
        await after(hass, freezer, GRACE_PERIOD)
        call.assert_called_once()
    assert hass.states.get(STATUS).state == "idle"


async def test_push_during_request(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
) -> None:
    """A late answer does not replace what the machine pushed meanwhile."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))

    async def fetch() -> Status:
        await events.send(hass, status("brewing"))
        return IDLE

    with patch.object(MaroClient, "get_status", side_effect=fetch):
        await config_entry.runtime_data.status.async_refresh()
    assert hass.states.get(STATUS).state == "brewing"


async def test_profiles_refreshed_after_offline(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Profiles that changed while the machine was offline are fetched again."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("sleeping"))
    await events.send(hass, Disconnected(NO_ANSWER))
    with answers(NO_ANSWER):
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == "offline"

    # The machine answers again: the recovery poll brings back the status,
    # which fetches the profiles once more.
    with (
        patch.object(
            MaroClient, "get_status", return_value=Status(MachineStatus.IDLE, None)
        ),
        patch.object(
            MaroClient,
            "get_profiles",
            return_value=Profiles(active=None, profiles=[]),
        ) as profiles,
    ):
        freezer.tick(POLL_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # The profiles are fetched in a background task, like the endless stream.
        for _ in range(50):
            await asyncio.sleep(0)
    assert hass.states.get(STATUS).state == "idle"
    profiles.assert_called_once()


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("lost", [False, True])
async def test_locked_out(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
    lost: bool,
) -> None:
    """A rejected token asks the user to reconnect, and is not tried again."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    if lost:
        await events.send(hass, Disconnected(None))
    await events.send(hass, MaroAuthError("401", 401))
    assert reauth_sources(hass) == [SOURCE_REAUTH]
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE

    with answers(IDLE) as call:
        for delay in (GRACE_PERIOD, POLL_INTERVAL):
            await after(hass, freezer, delay)
        await config_entry.runtime_data.status.async_refresh()
    call.assert_not_called()
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize(
    "error", [MaroAuthError("401", 401), MaroCertificateError("another")]
)
async def test_locked_out_while_asking(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
    error: MaroError,
) -> None:
    """Being rejected starts the reauth, whichever request it hits."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(BAD_ANSWER))
    with answers(error):
        await after(hass, freezer, GRACE_PERIOD)
    assert reauth_sources(hass) == [SOURCE_REAUTH]
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    reason = config_entry.runtime_data.status.last_exception.translation_key
    certificate = isinstance(error, MaroCertificateError)
    assert reason == ("certificate_mismatch" if certificate else "invalid_auth")


@pytest.mark.usefixtures("maro_port")
async def test_locked_out_keeps_first_reason(
    hass: HomeAssistant, config_entry: MockConfigEntry, events: ScriptedEvents
) -> None:
    """A token rejected after the certificate does not hide the certificate."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))

    async def fetch() -> Status:
        await events.send(hass, MaroCertificateError("another"))
        raise MaroAuthError("401", 401)

    with patch.object(MaroClient, "get_status", side_effect=fetch):
        await config_entry.runtime_data.status.async_refresh()
    reason = config_entry.runtime_data.status.last_exception
    assert reason.translation_key == "certificate_mismatch"
    assert reauth_sources(hass) == [SOURCE_REAUTH]


@pytest.fixture
def retry_now() -> Any:
    """Retry a refused stream right away."""
    with patch("custom_components.maro_community.coordinator.STREAM_RETRY_SECONDS", 0):
        yield


def refused_issue(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    """Return the repair issue of a refused stream, if any."""
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"stream_refused_{entry.entry_id}"
    )


async def test_machine_rejects_token_for_stream(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """A 401 for the stream asks the user to reconnect."""
    maro.turn_stream_away(401)
    await setup(hass, config_entry)
    await until(hass, STATUS, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE
    assert reauth_sources(hass) == [SOURCE_REAUTH]
    assert refused_issue(hass, config_entry) is None


async def test_machine_refuses_stream(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """A 404 for the stream raises a repair issue, not a reauth."""
    maro.turn_stream_away(404)
    await setup(hass, config_entry)
    await until(hass, STATUS, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE
    assert refused_issue(hass, config_entry) is not None
    assert reauth_sources(hass) == []

    assert await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_machine_turns_stream_away_for_now(
    hass: HomeAssistant, maro: FakeMaro, config_entry: MockConfigEntry
) -> None:
    """A 429 for the stream keeps the status."""
    maro.turn_stream_away(429)
    await setup(hass, config_entry)
    # Trying again means that the first answer was handled.
    await wait_for(
        lambda: [r[:2] for r in maro.requests].count(("GET", "/api/v1/events")) >= 2
    )
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(PROFILE).state == "Classic"
    assert refused_issue(hass, config_entry) is None
    assert reauth_sources(hass) == []

    assert await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_machine_refuses_stream_then_rejects_token(
    hass: HomeAssistant, maro: FakeMaro, config_entry: MockConfigEntry
) -> None:
    """Only the problem the user has to solve is shown."""
    maro.turn_stream_away(404)
    await setup(hass, config_entry)
    await until(hass, STATUS, STATE_UNAVAILABLE)
    assert refused_issue(hass, config_entry) is not None

    maro.revoke_token()
    await wait_for(lambda: bool(reauth_sources(hass)))
    assert reauth_sources(hass) == [SOURCE_REAUTH]
    assert refused_issue(hass, config_entry) is None
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("maro_port", "retry_now")
@pytest.mark.parametrize("request_name", ["get_status", "get_profiles"])
async def test_token_rejected_after_stream_refusal(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    request_name: str,
) -> None:
    """A late rejection clears the repair issue, whichever request it hits."""
    await setup(hass, config_entry)
    runtime = config_entry.runtime_data
    await events.send(hass, Connected(), status("idle"))

    async def fetch() -> None:
        await events.send(hass, MaroNotFoundError("404", 404))
        assert refused_issue(hass, config_entry) is not None
        raise MaroAuthError("401", 401)

    coordinator = runtime.status if request_name == "get_status" else runtime.profiles
    with patch.object(MaroClient, request_name, side_effect=fetch):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert refused_issue(hass, config_entry) is None
    assert reauth_sources(hass) == [SOURCE_REAUTH]


@pytest.mark.usefixtures("maro_port")
async def test_failed_action_while_asking(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An unanswered action neither changes the status nor asks once more."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(NO_ANSWER))
    coordinator = config_entry.runtime_data.status
    informed = Mock()

    async def fetch() -> Status:
        config_entry.async_on_unload(coordinator.async_add_listener(informed))
        coordinator.async_failed(Source.ACTION, NO_ANSWER)
        informed.assert_not_called()
        async_fire_time_changed(hass)
        await asyncio.sleep(0)
        return IDLE

    with patch.object(MaroClient, "get_status", side_effect=fetch) as call:
        await after(hass, freezer, GRACE_PERIOD)
    call.assert_called_once()
    assert hass.states.get(STATUS).state == "idle"


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_stream_refused(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stay unavailable and retry while the machine refuses the stream."""
    await setup(hass, config_entry)
    runtime = config_entry.runtime_data
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(None))
    await events.send(hass, MaroNotFoundError("404", 404))
    assert runtime.status.update_interval is None
    assert runtime.profiles.update_interval is None
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE
    assert refused_issue(hass, config_entry) is not None

    # Refused again: no second warning.
    await events.send(hass, MaroNotFoundError("404", 404))
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert caplog.text.count("refused the event stream") == 1

    # Refreshing does not ask the machine, nor bring the entities back.
    maro.requests.clear()
    await async_setup_component(hass, "homeassistant", {})
    for entity_id in (STATUS, PROFILE):
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": entity_id}, blocking=True
        )
    assert maro.requests == []
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE
    for coordinator in (runtime.status, runtime.profiles):
        assert coordinator.last_exception.translation_key == "stream_refused"

    await events.send(hass, Connected(), status("brewing"))
    assert hass.states.get(STATUS).state == "brewing"
    await until(hass, PROFILE, "Classic")
    assert refused_issue(hass, config_entry) is None
    assert "accepts the event stream again" in caplog.text


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_stream_refusal_ends_while_offline(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The end of a refusal is logged even if the machine is offline again."""
    caplog.set_level("INFO")
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"), Disconnected(NO_ANSWER))
    with answers(NO_ANSWER):
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == "offline"
    await events.send(hass, MaroNotFoundError("404", 404))
    assert refused_issue(hass, config_entry) is not None

    caplog.clear()
    await events.send(hass, Connected())
    assert refused_issue(hass, config_entry) is None
    accepted = caplog.text.find("accepts the event stream again")
    assert 0 <= accepted < caplog.text.find("does not answer")


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_disconnect_after_stream_refusal(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed retry must not mark the machine offline or restart probes."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, MaroNotFoundError("404", 404))
    await events.send(hass, Disconnected(MaroUnreachableError("timeout")))

    with patch.object(MaroClient, "get_status") as call:
        for delay in (GRACE_PERIOD, POLL_INTERVAL):
            freezer.tick(delay)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    call.assert_not_called()
    assert refused_issue(hass, config_entry) is not None


@pytest.mark.usefixtures("maro_port", "retry_now")
@pytest.mark.parametrize("refresh_fails", [False, True])
async def test_stream_refused_during_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    refresh_fails: bool,
) -> None:
    """Neither a late response nor cached data can undo a stream refusal."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))

    async def fetch() -> Status:
        await events.send(hass, MaroNotFoundError("404", 404))
        if refresh_fails:
            raise MaroConnectionError("invalid response")
        return Status(MachineStatus.BREWING, None)

    with patch.object(MaroClient, "get_status", side_effect=fetch):
        await config_entry.runtime_data.status.async_refresh()
    assert refused_issue(hass, config_entry) is not None
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert not config_entry.runtime_data.status.last_update_success


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_late_answers_after_stream_refusal(
    hass: HomeAssistant, config_entry: MockConfigEntry, events: ScriptedEvents
) -> None:
    """The answer of an action does not undo a refusal either."""
    await setup(hass, config_entry)
    runtime = config_entry.runtime_data
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, MaroNotFoundError("404", 404))
    runtime.status.async_set_updated_data(MaroState.from_status(IDLE))
    runtime.profiles.async_set_updated_data(Profiles(active=None, profiles=[]))
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_stream_refused_while_offline(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refusal stops asking an offline machine whether it is back."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(NO_ANSWER))
    with answers(NO_ANSWER):
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == "offline"

    await events.send(hass, MaroNotFoundError("404", 404))
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    with patch.object(MaroClient, "get_status") as call:
        freezer.tick(POLL_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    call.assert_not_called()
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_stream_refused_temporarily(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Too many requests is a lost stream, not a refusal."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, MaroResponseError("429", 429))
    assert hass.states.get(STATUS).state == "idle"
    assert refused_issue(hass, config_entry) is None

    # Like a lost stream, the machine is asked after a while.
    with patch.object(
        MaroClient, "get_status", return_value=Status(MachineStatus.PREHEATING, None)
    ):
        await after(hass, freezer, GRACE_PERIOD)
    assert hass.states.get(STATUS).state == "preheating"


@pytest.mark.usefixtures("maro_port", "retry_now")
async def test_unload_removes_refused_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
) -> None:
    """The repair issue does not outlive the config entry."""
    await setup(hass, config_entry)
    await events.send(hass, MaroNotFoundError("404", 404))
    assert refused_issue(hass, config_entry) is not None
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert refused_issue(hass, config_entry) is None


async def test_unload_stops_waiting(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unloading cancels the wait for a lost stream."""
    await setup(hass, config_entry)
    await events.send(hass, Disconnected(None))
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    freezer.tick(GRACE_PERIOD)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
