"""Tests of the entities."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock, patch

from aiohttp import ClientSession
from freezegun.api import FrozenDateTimeFactory
from maro_api import (
    MaroAuthError,
    MaroClient,
    MaroConnectionError,
    MaroError,
    MaroNotFoundError,
    MaroResponseError,
    MaroUnreachableError,
)
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community.const import (
    CARD_URL,
    DOMAIN,
    MODEL_1,
    TOLERATED_FAILED_REFRESHES,
)
from custom_components.maro_community.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.maro_community.reachability import GRACE_PERIOD, Source
from custom_components.maro_community.select import _unique
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.select import (
    ATTR_OPTION,
    DOMAIN as SELECT_DOMAIN,
    SERVICE_SELECT_OPTION,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .fake_maro import TOKEN, FakeMaro

CARD_JS = (
    Path(__file__).parents[1]
    / "custom_components/maro_community/www/maro-community-card.js"
)
STATUS = "sensor.maro_model_1_status"
POWER = "switch.maro_model_1_heating"
ROASTER = "select.maro_model_1_roaster"
COFFEE = "select.maro_model_1_coffee"
PROFILE = "select.maro_model_1_brew_profile"
CUP_TRAY = "number.maro_model_1_cup_tray"
PREHEAT = "sensor.maro_model_1_preheating_progress"


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up the integration with the fake machine."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    return config_entry


async def test_states(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Expose the machine's state."""
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(POWER).state == STATE_OFF

    roaster = hass.states.get(ROASTER)
    assert roaster.state == "Kaffeerösterei"
    assert roaster.attributes["options"] == ["Kaffeerösterei"]
    coffee = hass.states.get(COFFEE)
    assert coffee.state == "Fazenda Santa Ines"
    assert coffee.attributes["options"] == ["Fazenda Santa Ines", "Ethiopia Guji"]
    profile = hass.states.get(PROFILE)
    assert profile.state == "Classic"
    assert profile.attributes["options"] == ["Classic"]
    assert profile.attributes["profile_id"] == "1/2/3"
    assert profile.attributes["mode"] == "expert"


async def select(hass: HomeAssistant, entity_id: str, option: str) -> None:
    """Select an option of a select entity."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: option},
        blocking=True,
    )


async def refresh(hass: HomeAssistant, setup_entry: MockConfigEntry) -> None:
    """Request a status refresh."""
    await setup_entry.runtime_data.status.async_refresh()
    await hass.async_block_till_done()


def profile_requests(maro: FakeMaro) -> int:
    """Count the requests of the profile list."""
    return maro.requests.count(("GET", "/api/v1/profiles", f"Bearer {TOKEN}"))


async def test_manual_status_refresh(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """A manual refresh only requests the status."""
    runtime = setup_entry.runtime_data
    assert runtime.status.update_interval is None
    assert runtime.profiles.update_interval is None

    maro.status = "brewing"
    maro.active = None
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "brewing"
    assert hass.states.get(POWER).state == STATE_ON
    assert profile_requests(maro) == 1
    assert hass.states.get(PROFILE).state == "Classic"

    maro.status = "something_new"
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "unknown"


async def test_offline(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Consider a machine offline that does not answer for a while."""
    maro.status = "preheated"
    await refresh(hass, setup_entry)
    await maro.stop()

    # However often it is asked, only the time counts.
    for _ in range(5):
        freezer.tick(GRACE_PERIOD / 6)
        await refresh(hass, setup_entry)
        assert hass.states.get(STATUS).state == "preheated"
        assert hass.states.get(POWER).state == STATE_ON

    freezer.tick(GRACE_PERIOD)
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "offline"
    assert hass.states.get(POWER).state == STATE_OFF

    # Offline is a valid state, refreshing on does not make it unavailable.
    freezer.tick(timedelta(minutes=10))
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "offline"

    maro.status = "starting"
    await maro.start()
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "starting"

    # The next outage starts counting anew.
    await maro.stop()
    freezer.tick(GRACE_PERIOD / 2)
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "starting"


async def go_offline(
    hass: HomeAssistant,
    maro: FakeMaro,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Switch the machine off for longer than the grace period."""
    await maro.stop()
    await refresh(hass, entry)
    freezer.tick(GRACE_PERIOD)
    await refresh(hass, entry)
    assert hass.states.get(STATUS).state == "offline"


async def test_profiles_paused_while_offline(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Resume profiles with a single refresh when the machine is back."""
    await go_offline(hass, maro, setup_entry, freezer)

    await maro.start()
    await setup_entry.runtime_data.profiles.async_refresh()
    assert profile_requests(maro) == 1

    await refresh(hass, setup_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert profile_requests(maro) == 2


async def test_profiles_stay_unavailable_while_paused(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Pausing does not bring back profiles whose last refresh failed."""
    profiles = setup_entry.runtime_data.profiles
    with patch.object(
        setup_entry.runtime_data.client,
        "get_profiles",
        side_effect=MaroConnectionError("Invalid profiles response"),
    ):
        for _ in range(TOLERATED_FAILED_REFRESHES + 1):
            await profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE
    # The status does not depend on them.
    assert hass.states.get(STATUS).state == "sleeping"

    await go_offline(hass, maro, setup_entry, freezer)
    await profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE

    await maro.start()
    await refresh(hass, setup_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(PROFILE).state == "Classic"


async def test_offline_at_startup(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Set up a machine that is switched off, as offline."""
    await maro.stop()
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(STATUS).state == "offline"
    assert hass.states.get(POWER).state == STATE_OFF
    # Its profiles are not known yet.
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE

    await maro.start()
    await refresh(hass, setup_entry=config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(PROFILE).state == "Classic"


async def test_offline_at_startup_fetches_profiles(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Fetch the profiles once the machine answers, ."""
    await maro.stop()
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert profile_requests(maro) == 0

    await maro.start()
    await refresh(hass, setup_entry=config_entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert profile_requests(maro) == 1
    assert hass.states.get(PROFILE).state != STATE_UNAVAILABLE


async def test_power(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Wake the machine and send it to sleep."""
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
    )
    assert maro.status == "preheating"
    assert hass.states.get(POWER).state == STATE_ON
    assert hass.states.get(STATUS).state == "preheating"

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: POWER}, blocking=True
    )
    assert maro.status == "sleeping"
    assert hass.states.get(POWER).state == STATE_OFF


async def test_busy(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Tell the user when the machine is busy."""
    maro.status = "steaming"
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "machine_busy"


async def test_action_not_found(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """A 404 of an action is not about a profile."""
    with (
        patch.object(
            setup_entry.runtime_data.client,
            "post_action",
            side_effect=MaroNotFoundError("POST /api/v1/action: 404 Not Found", 404),
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "communication_error"


async def test_action_unreachable(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Ask the user to try again when the machine does not answer an action.

    The machine is not considered offline yet, it may just have weak Wi-Fi.
    """
    await maro.stop()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "machine_unreachable"


async def test_action_offline(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Do not try to act on a machine that is offline."""
    await go_offline(hass, maro, setup_entry, freezer)
    assert hass.states.get(POWER).state == STATE_OFF

    with (
        patch.object(setup_entry.runtime_data.client, "post_action") as call,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "machine_offline"
    call.assert_not_called()


async def set_cup_tray(hass: HomeAssistant, temperature: float) -> None:
    """Set the temperature of the cup tray."""
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: CUP_TRAY, ATTR_VALUE: temperature},
        blocking=True,
    )


async def test_preheat_progress(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Show the progress only while the machine heats up."""
    assert hass.states.get(PREHEAT).state == STATE_UNKNOWN
    maro.status = "preheating"
    maro.preheat_percent = 40
    await refresh(hass, setup_entry)
    assert hass.states.get(PREHEAT).state == "40"
    assert hass.states.get(PREHEAT).attributes["unit_of_measurement"] == "%"

    maro.status = "preheated"
    await refresh(hass, setup_entry)
    assert hass.states.get(PREHEAT).state == STATE_UNKNOWN


async def test_cup_tray(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Set the temperature of the cup tray and switch it off."""
    maro.status = "idle"
    await refresh(hass, setup_entry)
    state = hass.states.get(CUP_TRAY)
    assert float(state.state) == 45
    assert (state.attributes["min"], state.attributes["max"]) == (30, 55)

    await set_cup_tray(hass, 50)
    assert maro.cup_tray == 50
    assert float(hass.states.get(CUP_TRAY).state) == 50

    # The lowest temperature is off, which the machine reports as 0.
    await set_cup_tray(hass, 30)
    assert maro.cup_tray == 0
    assert float(hass.states.get(CUP_TRAY).state) == 30

    with pytest.raises(ServiceValidationError):
        await set_cup_tray(hass, 56)
    assert maro.cup_tray == 0


async def test_cup_tray_asleep(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """The temperature can be set ahead, but is only known once awake."""
    assert hass.states.get(CUP_TRAY).state == STATE_UNKNOWN
    await set_cup_tray(hass, 50)
    assert hass.states.get(CUP_TRAY).state == STATE_UNKNOWN

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
    )
    assert float(hass.states.get(CUP_TRAY).state) == 50


async def test_cup_tray_busy(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Tell the user when the machine is busy."""
    maro.status = "steaming"
    with pytest.raises(HomeAssistantError) as err:
        await set_cup_tray(hass, 50)
    assert err.value.translation_key == "machine_busy"


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (MaroResponseError("404", 404), "machine_unavailable"),
        (MaroAuthError("401", 401), "reauth_required"),
    ],
)
async def test_action_while_unavailable(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    error: MaroError,
    key: str,
) -> None:
    """Do not tell the user to switch on a machine that is not offline.

    Home Assistant skips actions of unavailable entities, so this is only seen
    if the machine becomes unavailable after that check.
    """
    setup_entry.runtime_data.status.async_failed(Source.STREAM, error)
    entity = hass.data["entity_components"][SWITCH_DOMAIN].get_entity(POWER)
    maro.requests.clear()
    with pytest.raises(ServiceValidationError) as err:
        await entity.async_turn_on()
    assert err.value.translation_key == key
    assert maro.requests == []


async def test_profiles_locked_out(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """A token rejected for the profiles is rejected for everything."""
    with patch.object(
        setup_entry.runtime_data.client,
        "get_profiles",
        side_effect=MaroAuthError("401", 401),
    ):
        await setup_entry.runtime_data.profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == STATE_UNAVAILABLE
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE
    assert len(hass.config_entries.flow.async_progress()) == 1


async def test_heaters_offline(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The heaters of a machine that is offline are unknown and not settable."""
    maro.status = "idle"
    await refresh(hass, setup_entry)
    await maro.stop()
    await refresh(hass, setup_entry)
    # Not considered offline yet.
    assert float(hass.states.get(CUP_TRAY).state) == 45
    freezer.tick(GRACE_PERIOD)
    await refresh(hass, setup_entry)
    assert hass.states.get(STATUS).state == "offline"
    assert hass.states.get(CUP_TRAY).state == STATE_UNKNOWN
    assert hass.states.get(PREHEAT).state == STATE_UNKNOWN

    with (
        patch.object(setup_entry.runtime_data.client, "post_action") as call,
        pytest.raises(ServiceValidationError) as err,
    ):
        await set_cup_tray(hass, 50)
    assert err.value.translation_key == "machine_offline"
    call.assert_not_called()


async def test_heaters_need_firmware(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Add the heaters' entities once an updated machine reports them."""
    maro.reports_machine = False
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(CUP_TRAY) is None
    assert hass.states.get(PREHEAT) is None
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["machine"] is None

    maro.reports_machine = True
    for status in ("idle", "preheating"):
        maro.status = status
        await refresh(hass, config_entry)
        assert float(hass.states.get(CUP_TRAY).state) == 45
    assert hass.states.get(PREHEAT).state == "0"
    assert (
        len(
            er.async_entries_for_config_entry(er.async_get(hass), config_entry.entry_id)
        )
        == 7
    )

    # Going back to the old firmware keeps them, without a value.
    maro.reports_machine = False
    await refresh(hass, config_entry)
    assert hass.states.get(CUP_TRAY).state == STATE_UNKNOWN
    assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_heaters_after_offline_startup(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Add the heaters' entities once a machine that was off answers."""
    await maro.stop()
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CUP_TRAY) is None

    maro.status = "idle"
    await maro.start()
    await refresh(hass, config_entry)
    assert float(hass.states.get(CUP_TRAY).state) == 45


async def test_heaters_reported_while_unloading(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Do not add entities to platforms that are being unloaded."""
    maro.reports_machine = False
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    maro.reports_machine = True
    unload_platforms = hass.config_entries.async_unload_platforms

    async def report_heaters(
        entry: MockConfigEntry, platforms: Iterable[Platform]
    ) -> bool:
        """Answer after the platforms are gone, but before the entry is."""
        unloaded = await unload_platforms(entry, platforms)
        await entry.runtime_data.status.async_refresh()
        assert entry.runtime_data.status.data.machine is not None
        return unloaded

    with patch.object(hass.config_entries, "async_unload_platforms", report_heaters):
        assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CUP_TRAY) is None
    assert hass.states.get(PREHEAT) is None

    # They are added by the next setup.
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(CUP_TRAY) is not None
    assert hass.states.get(PREHEAT) is not None


async def test_select_profile(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Select a brew profile by browsing to it."""
    await select(hass, COFFEE, "Ethiopia Guji")
    # Browsing does not change the machine.
    assert maro.active == "1/2/3"
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN
    assert hass.states.get(PROFILE).attributes["options"] == ["Turbo"]
    assert hass.states.get(PROFILE).attributes["profile_id"] == "1/2/3"

    await select(hass, PROFILE, "Turbo")
    assert maro.active == "1/4/5"
    state = hass.states.get(PROFILE)
    assert state.state == "Turbo"
    assert state.attributes["mode"] == "extreme"
    assert hass.states.get(COFFEE).state == "Ethiopia Guji"
    # The answer carries the profiles, no reload needed.
    assert profile_requests(maro) == 1


async def test_select_profile_offline(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Do not try to change the profile of a machine that is offline."""
    await go_offline(hass, maro, setup_entry, freezer)

    # The last known profile stays, and browsing still works.
    assert hass.states.get(PROFILE).state == "Classic"
    await select(hass, COFFEE, "Ethiopia Guji")
    with (
        patch.object(setup_entry.runtime_data.client, "select_profile") as call,
        pytest.raises(ServiceValidationError) as err,
    ):
        await select(hass, PROFILE, "Turbo")
    assert err.value.translation_key == "machine_offline"
    call.assert_not_called()


async def test_browse_profiles(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Offer only the coffees of the roaster and the profiles of the coffee."""
    maro.profiles += [
        {**maro.profiles[0], "id": "1/2/6", "name": "Slow"},
        {
            "id": "3/1/1",
            "name": "Fruity",
            "coffee": "Kenya AA",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        },
        {
            "id": "3/7/1",
            "name": "Sweet",
            "coffee": "Brazil",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        },
    ]
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ROASTER).attributes["options"] == [
        "Kaffeerösterei",
        "ACME Roaster",
    ]
    assert hass.states.get(PROFILE).attributes["options"] == ["Classic", "Slow"]

    # A roaster shows its first coffee, and no profile of it is active.
    await select(hass, ROASTER, "ACME Roaster")
    assert maro.active == "1/2/3"
    assert hass.states.get(ROASTER).state == "ACME Roaster"
    assert hass.states.get(COFFEE).state == "Kenya AA"
    assert hass.states.get(COFFEE).attributes["options"] == ["Kenya AA", "Brazil"]
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN
    assert hass.states.get(PROFILE).attributes["options"] == ["Fruity"]

    await select(hass, COFFEE, "Brazil")
    assert hass.states.get(PROFILE).attributes["options"] == ["Sweet"]
    await select(hass, PROFILE, "Sweet")
    assert maro.active == "3/7/1"
    assert hass.states.get(PROFILE).state == "Sweet"

    # Browsing away stays until the machine's profile changes.
    await select(hass, ROASTER, "Kaffeerösterei")
    await config_entry.runtime_data.profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei"
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN

    maro.active = "1/2/6"
    await config_entry.runtime_data.profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei"
    assert hass.states.get(COFFEE).state == "Fazenda Santa Ines"
    assert hass.states.get(PROFILE).state == "Slow"


async def test_active_profile_listed_late(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Follow the active profile once it is listed, if it was not at first."""
    profiles = setup_entry.runtime_data.profiles
    maro.active = "3/7/1"
    await profiles.async_refresh()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei"
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN

    maro.profiles.append(
        {
            "id": "3/7/1",
            "name": "Sweet",
            "coffee": "Brazil",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        }
    )
    await profiles.async_refresh()
    assert hass.states.get(ROASTER).state == "ACME Roaster"
    assert hass.states.get(COFFEE).state == "Brazil"
    assert hass.states.get(PROFILE).state == "Sweet"


async def test_select_unknown_profile(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Reload the profiles when the machine no longer knows the selected one."""
    await select(hass, COFFEE, "Ethiopia Guji")
    del maro.profiles[1]
    with pytest.raises(ServiceValidationError) as err:
        await select(hass, PROFILE, "Turbo")
    assert err.value.translation_key == "profile_not_found"
    await hass.async_block_till_done()
    # The coffee is gone, so the browser is back to a coffee that exists.
    assert hass.states.get(COFFEE).attributes["options"] == ["Fazenda Santa Ines"]
    assert hass.states.get(COFFEE).state == "Fazenda Santa Ines"
    assert hass.states.get(PROFILE).attributes["options"] == ["Classic"]


async def test_update_profiles(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Reload the profiles on demand, with update_entity."""
    maro.profiles.append(
        {
            "id": "3/1/1",
            "name": "Slow",
            "coffee": "Kenya AA",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        }
    )
    maro.active = "3/1/1"
    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant", "update_entity", {ATTR_ENTITY_ID: PROFILE}, blocking=True
    )
    assert profile_requests(maro) == 2
    assert hass.states.get(ROASTER).state == "ACME Roaster"
    assert hass.states.get(ROASTER).attributes["options"] == [
        "Kaffeerösterei",
        "ACME Roaster",
    ]
    assert hass.states.get(COFFEE).state == "Kenya AA"
    assert hass.states.get(PROFILE).state == "Slow"


async def test_token_revoked(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Start a reauth when an action is rejected for the token."""
    maro.requests.clear()
    maro.revoke_token()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "reauth_required"
    await hass.async_block_till_done()
    assert setup_entry.async_get_active_flows(hass, {"reauth"})


async def test_duplicate_labels(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Keep options unique when roasters, coffees or profiles look alike."""
    maro.profiles.append({**maro.profiles[0], "id": "2/3/4"})
    maro.profiles.append({**maro.profiles[0], "id": "2/3/9"})
    maro.active = "2/3/9"
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei [2]"
    assert hass.states.get(ROASTER).attributes["options"] == [
        "Kaffeerösterei [1]",
        "Kaffeerösterei [2]",
    ]
    assert hass.states.get(COFFEE).state == "Fazenda Santa Ines"
    assert hass.states.get(COFFEE).attributes["options"] == ["Fazenda Santa Ines"]
    # Same name and mode: only the ID tells them apart.
    assert hass.states.get(PROFILE).state == "Classic [2/3/9]"
    assert hass.states.get(PROFILE).attributes["options"] == [
        "Classic [2/3/4]",
        "Classic [2/3/9]",
    ]


async def test_real_profiles(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Browse an excerpt of the profiles of a real machine."""
    maro.profiles = [
        {"id": i, "name": n, "coffee": c, "roaster": r, "mode": m}
        for i, n, c, r, m in [
            ("2/0/0", "Light Roast Espresso", "Mazateca", "Mondbohne", "expert"),
            ("2/1/0", "Light Roast Espresso", "Bookkisa", "Mondbohne", "expert"),
            ("2/1/1", "Light Roast Espresso", "Bookkisa", "Mondbohne", "explorer"),
            ("2/2/0", "Espresso", "8/Planeten", "Mondbohne", "expert"),
            ("2/2/1", "Handhebel", "8/Planeten", "Mondbohne", "extreme"),
            (
                "20/0/0",
                "Light Roast Espresso",
                "CHELCHELE",
                "ZWERG & GÜNTHER",
                "expert",
            ),
            ("28/1/5", "KURZ UND KNACKIG NZ", "MIX MIX", "MARO", "expert"),
            ("28/1/6", "KARACHO NZ", "MIX MIX", "MARO", "expert"),
        ]
    ]
    maro.active = "28/1/6"
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "MARO"
    assert hass.states.get(ROASTER).attributes["options"] == [
        "Mondbohne",
        "ZWERG & GÜNTHER",
        "MARO",
    ]
    assert hass.states.get(COFFEE).state == "MIX MIX"
    assert hass.states.get(PROFILE).state == "KARACHO NZ"
    assert hass.states.get(PROFILE).attributes["options"] == [
        "KURZ UND KNACKIG NZ",
        "KARACHO NZ",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: ROASTER, ATTR_OPTION: "Mondbohne"},
        blocking=True,
    )
    assert hass.states.get(COFFEE).attributes["options"] == [
        "Mazateca",
        "Bookkisa",
        "8/Planeten",
    ]
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: COFFEE, ATTR_OPTION: "Bookkisa"},
        blocking=True,
    )
    # Same name: the mode tells them apart.
    assert hass.states.get(PROFILE).attributes["options"] == [
        "Light Roast Espresso [Expert]",
        "Light Roast Espresso [Explorer]",
    ]
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: PROFILE, ATTR_OPTION: "Light Roast Espresso [Explorer]"},
        blocking=True,
    )
    assert maro.active == "2/1/1"
    assert hass.states.get(PROFILE).state == "Light Roast Espresso [Explorer]"


async def test_diagnostics_and_unload(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Redact secrets in diagnostics and unload cleanly."""
    diagnostics = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert diagnostics["entry"] == {
        "host": "**REDACTED**",
        "token": "**REDACTED**",
        "model": "model_1",
    }
    assert diagnostics["certificate"]["subject"] == "CN=MARO Model 1 REST API"
    assert diagnostics["status"] == "sleeping"
    assert diagnostics["machine"] == {
        "heater": {"cup_tray_target": None, "preheat_percent": None},
        "active_profile": "1/2/3",
    }
    assert diagnostics["profiles"]["active"] == "1/2/3"

    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert setup_entry.state is ConfigEntryState.NOT_LOADED


async def test_multiple_machines(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Set up two machines side by side, each with its own device and entities."""
    other = FakeMaro(
        maro.certificate, maro.ssl_context, status="idle", machine_id="maro-5678"
    )
    await other.start()
    ports = {"192.0.2.1": maro.port, "192.0.2.2": other.port}

    def client(
        host: str, token: str, *, session: ClientSession, ca_cert: str
    ) -> MaroClient:
        return MaroClient(
            "127.0.0.1",
            token,
            session=session,
            ca_cert=ca_cert,
            port=ports[host],
        )

    first = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        data={**config_entry.data, CONF_HOST: "192.0.2.1"},
    )
    second = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        data={**config_entry.data, CONF_HOST: "192.0.2.2"},
    )
    with patch("custom_components.maro_community.MaroClient", client):
        for entry in (first, second):
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED

    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(f"{STATUS}_2").state == "idle"
    devices = [
        dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        for entry in (first, second)
    ]
    assert [len(entry_devices) for entry_devices in devices] == [1, 1]
    assert devices[0][0].id != devices[1][0].id
    assert devices[0][0].manufacturer == "MARO"
    assert devices[0][0].model == "Model 1"
    assert devices[0][0].model_id == MODEL_1

    for entry in (first, second):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await other.stop()


async def test_machine_id_filled_in(
    hass: HomeAssistant, setup_entry: MockConfigEntry
) -> None:
    """An entry of an older version gets the ID of its machine."""
    assert setup_entry.unique_id == "maro-1234"


async def test_machine_id_of_renamed_announcement_replaced(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """The name of a renamed announcement, kept by older versions, is no ID."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="maro-1234 #2")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.unique_id == "maro-1234"


async def test_machine_id_taken(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """A duplicate entry keeps working, without an ID."""
    MockConfigEntry(domain=DOMAIN, unique_id="maro-1234").add_to_hass(hass)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.unique_id is None


async def test_machine_id_ignored(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """The entry of a machine replaces its ignored discovery."""
    MockConfigEntry(
        domain=DOMAIN, unique_id="maro-1234", source=SOURCE_IGNORE
    ).add_to_hass(hass)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.unique_id == "maro-1234"
    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]


async def test_machine_id_unavailable(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """A machine that cannot be asked for its ID is set up, and asked next time."""
    maro.machine_id = None
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.unique_id is None

    maro.machine_id = "maro-1234"
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    assert config_entry.unique_id == "maro-1234"


async def test_machine_id_not_asked_while_offline(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Do not delay the start by asking a machine that is switched off."""
    config_entry.add_to_hass(hass)
    with patch.object(
        MaroClient, "get_status", side_effect=MaroUnreachableError("down")
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.unique_id is None
    assert maro.requests == []


async def test_setup_without_profiles(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Failing profiles do not keep the working status from being set up."""
    config_entry.add_to_hass(hass)
    with patch.object(
        MaroClient,
        "get_profiles",
        side_effect=MaroNotFoundError("GET /api/v1/profiles: 404 Not Found", 404),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(POWER).state == STATE_OFF
    assert hass.states.get(PROFILE).state == STATE_UNAVAILABLE

    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant", "update_entity", {ATTR_ENTITY_ID: PROFILE}, blocking=True
    )
    assert hass.states.get(PROFILE).state == "Classic"


def test_unique_labels_never_collide() -> None:
    """A name equal to another's tagged label keeps every entry."""
    labels = _unique([("a", "Foo [bar]", "x"), ("b", "Foo", "y"), ("c", "Foo", "bar")])
    assert sorted(labels.values()) == ["a", "b", "c"]


async def test_card(
    hass: HomeAssistant, mock_frontend: MagicMock, setup_entry: MockConfigEntry
) -> None:
    """Serve the card, which finds the entities by their translation keys."""
    # The URL changes with the card, so that no cache serves an outdated one.
    version = sha256(CARD_JS.read_bytes()).hexdigest()[:8]
    mock_frontend.assert_called_once_with(hass, f"{CARD_URL}?v={version}")
    registry = er.async_get(hass)
    for entity_id, translation_key in (
        (STATUS, "status"),
        (POWER, "power"),
        (ROASTER, "roaster"),
        (COFFEE, "coffee"),
        (PROFILE, "profile"),
        (CUP_TRAY, "cup_tray"),
        (PREHEAT, "preheat_progress"),
    ):
        assert registry.async_get(entity_id).translation_key == translation_key
        assert f'"{translation_key}"' in CARD_JS.read_text()


async def test_reload_button_removed(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """The button of older versions is removed from the registry."""
    registry = er.async_get(hass)
    config_entry.add_to_hass(hass)
    leftover = registry.async_get_or_create(
        "button",
        DOMAIN,
        f"{config_entry.entry_id}_reload_profiles",
        config_entry=config_entry,
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(leftover.entity_id) is None
