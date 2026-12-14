"""Tests of following the machine's event stream instead of polling."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from maro_api import (
    Connected,
    Disconnected,
    MachineStatus,
    MaroAuthError,
    MaroClient,
    MaroConnectionError,
    MaroNotFoundError,
    MaroUnreachableError,
    Profiles,
    Status,
    StatusEvent,
)
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.maro_community.const import OFFLINE_AFTER, STATUS_INTERVAL
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .fake_maro import FakeMaro

STATUS = "sensor.maro_model_1_status"
POWER = "switch.maro_model_1_heating"
PROFILE = "select.maro_model_1_brew_profile"

pytestmark = pytest.mark.parametrize("follow_events", [True])


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the config entry."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def until(hass: HomeAssistant, entity_id: str, state: str) -> None:
    """Wait for an entity to reach a state pushed by the fake machine."""
    async with asyncio.timeout(5):
        while hass.states.get(entity_id).state != state:
            await asyncio.sleep(0.01)


async def test_follow_events(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Show the changes the machine pushes, without polling."""
    await setup(hass, config_entry)
    runtime = config_entry.runtime_data
    assert runtime.status.update_interval is None
    assert runtime.profiles.update_interval is None

    maro.set_status("brewing")
    await until(hass, STATUS, "brewing")
    maro.set_profiles("1/4/5")
    await until(hass, PROFILE, "Turbo")
    assert ("GET", "/api/v1/events") in [r[:2] for r in maro.requests]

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
    freezer.tick(OFFLINE_AFTER / 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "idle"

    freezer.tick(OFFLINE_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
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

    freezer.tick(OFFLINE_AFTER * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "idle"


async def test_bad_answers_unavailable(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that answers, but not usably, makes the status unavailable."""
    await setup(hass, config_entry)
    await events.send(hass, Disconnected(MaroConnectionError("invalid")))
    with patch.object(
        MaroClient, "get_status", side_effect=MaroConnectionError("invalid")
    ):
        freezer.tick(OFFLINE_AFTER)
        async_fire_time_changed(hass)
        await config_entry.runtime_data.status._probe
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE

    await events.send(hass, Connected(), status("idle"))
    assert hass.states.get(STATUS).state == "idle"


async def test_broken_stream_of_switched_off_machine(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A stream that broke before the machine went away is not unavailable."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(MaroConnectionError("broken stream")))
    with patch.object(
        MaroClient, "get_status", side_effect=MaroUnreachableError("timeout")
    ):
        freezer.tick(OFFLINE_AFTER)
        async_fire_time_changed(hass)
        await config_entry.runtime_data.status._probe
    assert hass.states.get(STATUS).state == "offline"


async def test_stream_lost_machine_answers(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that still answers keeps its status without the stream."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("brewing"))
    await events.send(hass, Disconnected(MaroConnectionError("broken stream")))
    with patch.object(
        MaroClient, "get_status", return_value=Status(MachineStatus.IDLE, None)
    ):
        freezer.tick(OFFLINE_AFTER)
        async_fire_time_changed(hass)
        await config_entry.runtime_data.status._probe
    assert hass.states.get(STATUS).state == "idle"


async def test_back_online_without_stream(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A machine that answers again is not offline, whatever the stream does."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(MaroUnreachableError("timeout")))
    freezer.tick(OFFLINE_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "offline"

    with patch.object(
        MaroClient, "get_status", side_effect=MaroUnreachableError("timeout")
    ):
        freezer.tick(timedelta(seconds=STATUS_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "offline"

    with patch.object(
        MaroClient, "get_status", return_value=Status(MachineStatus.PREHEATING, None)
    ) as call:
        freezer.tick(timedelta(seconds=STATUS_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(STATUS).state == "preheating"

        # No more asking once it answered.
        freezer.tick(timedelta(seconds=STATUS_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        call.assert_called_once()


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
    await events.send(hass, Disconnected(MaroUnreachableError("timeout")))
    freezer.tick(OFFLINE_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "offline"

    with (
        patch.object(
            MaroClient, "post_action", return_value=Status(MachineStatus.IDLE, None)
        ),
        patch.object(
            MaroClient, "get_profiles", return_value=Profiles(active=None, profiles=[])
        ) as profiles,
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": POWER}, blocking=True
        )
        for _ in range(50):
            await asyncio.sleep(0)
    assert hass.states.get(STATUS).state == "idle"
    profiles.assert_called_once()


async def test_select_profile_unavailable(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Do not try to change the profile of a machine that does not answer."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(MaroConnectionError("invalid")))
    with patch.object(
        MaroClient, "get_status", side_effect=MaroConnectionError("invalid")
    ):
        freezer.tick(OFFLINE_AFTER)
        async_fire_time_changed(hass)
        await config_entry.runtime_data.status._probe
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE

    option = hass.states.get(PROFILE).attributes["options"][0]
    with (
        patch.object(MaroClient, "select_profile") as call,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": PROFILE, "option": option},
            blocking=True,
        )
    assert err.value.translation_key == "machine_offline"
    call.assert_not_called()


async def test_auth_error_starts_reauth(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
) -> None:
    """A rejected token asks the user to reconnect."""
    await setup(hass, config_entry)
    await events.send(hass, MaroAuthError("401", 401))
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_stream_refused(
    hass: HomeAssistant,
    maro_port: int,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A machine without events is polled at fixed intervals."""
    await setup(hass, config_entry)
    runtime = config_entry.runtime_data
    assert runtime.status.update_interval is None
    await events.send(hass, Disconnected(None))
    await events.send(hass, MaroNotFoundError("404", 404))
    assert runtime.status.update_interval == timedelta(seconds=10)
    assert runtime.profiles.update_interval == timedelta(seconds=60)
    assert "falling back to polling" in caplog.text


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
    freezer.tick(OFFLINE_AFTER)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
