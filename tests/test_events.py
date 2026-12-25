"""Tests of following the machine's event stream."""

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
    MaroResponseError,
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

from custom_components.maro_community.const import (
    DOMAIN,
    OFFLINE_AFTER,
    STATUS_INTERVAL,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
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


async def until(hass: HomeAssistant, entity_id: str, state: str) -> None:
    """Wait for an entity to reach a state pushed by the fake machine."""
    async with asyncio.timeout(5):
        while hass.states.get(entity_id).state != state:
            await asyncio.sleep(0.01)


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
        freezer.tick(timedelta(seconds=STATUS_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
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
        for delay in (OFFLINE_AFTER, timedelta(seconds=STATUS_INTERVAL)):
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
async def test_stream_refused_while_offline(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    events: ScriptedEvents,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A refusal stops asking an offline machine whether it is back."""
    await setup(hass, config_entry)
    await events.send(hass, Connected(), status("idle"))
    await events.send(hass, Disconnected(MaroUnreachableError("timeout")))
    freezer.tick(OFFLINE_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "offline"

    await events.send(hass, MaroNotFoundError("404", 404))
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    with patch.object(MaroClient, "get_status") as call:
        freezer.tick(timedelta(seconds=STATUS_INTERVAL))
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
        freezer.tick(OFFLINE_AFTER)
        async_fire_time_changed(hass)
        await config_entry.runtime_data.status._probe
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
    freezer.tick(OFFLINE_AFTER)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
