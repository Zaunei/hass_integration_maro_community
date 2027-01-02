"""Select entities of a MARO espresso machine.

They browse the brew profiles in three steps: roaster, coffee, profile. Only
selecting a profile talks to the machine; the roaster and the coffee just narrow
the lists.
"""

from __future__ import annotations

from typing import Any

from maro_api import MaroNotFoundError, Profiles

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import MaroConfigEntry, MaroProfilesCoordinator
from .entity import MaroEntity
from .profile_browser import ProfileBrowser

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the select entities."""
    coordinator = entry.runtime_data.profiles
    browser = ProfileBrowser(coordinator.data)

    @callback
    def update_browser() -> None:
        browser.update(coordinator.data)

    # Listeners are called in the order they were added: the browser has to know new
    # profiles before the entities read it.
    entry.async_on_unload(coordinator.async_add_listener(update_browser))
    async_add_entities(
        [
            MaroRoasterSelect(coordinator, browser),
            MaroCoffeeSelect(coordinator, browser),
            MaroProfileSelect(coordinator, browser),
        ]
    )


class MaroBrowseSelect(MaroEntity[MaroProfilesCoordinator], SelectEntity):
    """A select of the profile browser."""

    def __init__(
        self, coordinator: MaroProfilesCoordinator, browser: ProfileBrowser, key: str
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._browser = browser

    @property
    def available(self) -> bool:
        """Wait for the profiles of a machine that was off at startup."""
        return super().available and self.coordinator.fetched


class MaroRoasterSelect(MaroBrowseSelect):
    """The roaster whose coffees to browse."""

    def __init__(
        self, coordinator: MaroProfilesCoordinator, browser: ProfileBrowser
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, browser, "roaster")

    @property
    def options(self) -> list[str]:
        """Return the roasters."""
        return self._browser.roasters

    @property
    def current_option(self) -> str | None:
        """Return the browsed roaster."""
        return self._browser.roaster

    async def async_select_option(self, option: str) -> None:
        """Browse the coffees of the roaster."""
        self._browser.pick_roaster(option)
        self.coordinator.async_update_listeners()


class MaroCoffeeSelect(MaroBrowseSelect):
    """The coffee of the roaster whose profiles to browse."""

    def __init__(
        self, coordinator: MaroProfilesCoordinator, browser: ProfileBrowser
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, browser, "coffee")

    @property
    def options(self) -> list[str]:
        """Return the coffees of the browsed roaster."""
        return self._browser.coffees

    @property
    def current_option(self) -> str | None:
        """Return the browsed coffee."""
        return self._browser.coffee

    async def async_select_option(self, option: str) -> None:
        """Browse the profiles of the coffee."""
        self._browser.pick_coffee(option)
        self.coordinator.async_update_listeners()


class MaroProfileSelect(MaroBrowseSelect):
    """The brew profile of the browsed coffee the next shot brews with."""

    def __init__(
        self, coordinator: MaroProfilesCoordinator, browser: ProfileBrowser
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, browser, "profile")

    @property
    def options(self) -> list[str]:
        """Return the profiles of the browsed coffee."""
        return self._browser.profiles

    @property
    def current_option(self) -> str | None:
        """Return the active profile, unless another coffee is browsed."""
        return self._browser.profile

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the details of the active profile."""
        profile = self._browser.active
        if profile is None:
            return {"profile_id": None}
        return {
            "profile_id": profile.id,
            "profile_name": profile.name,
            "coffee": profile.coffee,
            "roaster": profile.roaster,
            "mode": profile.mode,
        }

    async def async_select_option(self, option: str) -> None:
        """Make the profile the active one."""
        self._check_online()
        profile_id = self._browser.profile_id(option)
        profiles = await self._async_call(self._async_select(profile_id))
        self.coordinator.async_set_updated_data(profiles)

    async def _async_select(self, profile_id: str) -> Profiles:
        try:
            return await self.coordinator.client.select_profile(profile_id)
        except MaroNotFoundError as err:
            # The machine no longer knows the profile: the list is outdated.
            await self.coordinator.async_request_refresh()
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="profile_not_found"
            ) from err
