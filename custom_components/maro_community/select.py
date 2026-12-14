"""Select entities of a MARO espresso machine.

The machine knows one flat list of brew profiles, each of a coffee of a roaster.
That list gets long, so it is browsed in three steps: roaster, coffee, profile.
Each select only offers what fits the selections before. Only selecting a
profile talks to the machine; the roaster and the coffee just narrow the lists.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from maro_api import MaroNotFoundError, Profile, ProfileId, Profiles

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, STATUS_OFFLINE
from .coordinator import (
    MaroConfigEntry,
    MaroProfilesCoordinator,
    MaroStatusCoordinator,
)
from .entity import MaroEntity

PARALLEL_UPDATES = 1

type CoffeeKey = tuple[str, str]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the select entities."""
    coordinator = entry.runtime_data.profiles
    browser = ProfileBrowser(coordinator)
    async_add_entities(
        [
            MaroRoasterSelect(coordinator, browser),
            MaroCoffeeSelect(coordinator, browser),
            MaroProfileSelect(coordinator, browser, entry.runtime_data.status),
        ]
    )


def _find(profiles: Profiles, profile_id: ProfileId | None) -> Profile | None:
    """Return the profile with the given ID."""
    return next((p for p in profiles.profiles if p.id == profile_id), None)


def _keys(profile: Profile) -> tuple[str, CoffeeKey]:
    """Return the keys of the roaster and the coffee of a profile.

    The ID is ``roaster/coffee/profile``, which tells apart roasters and coffees
    that share a name.
    """
    parts = profile.id.split("/")
    if len(parts) == 3:
        return parts[0], (parts[0], parts[1])
    return profile.roaster, (profile.roaster, profile.coffee)


def _unique[K](entries: list[tuple[K, str, str]]) -> dict[str, K]:
    """Map a unique, readable label to each key.

    ``entries`` are the key, the name and what tells it from others of that name.
    All entries sharing a name get their tag, so none of them is ambiguous.
    """
    names = Counter(name for _, name, _ in entries)
    labels: dict[str, K] = {}
    for key, name, tag in entries:
        label = f"{name} [{tag}]" if names[name] > 1 else name
        # A name can equal another's tagged label: never drop an entry.
        base, n = label, 2
        while label in labels:
            label = f"{base} ({n})"
            n += 1
        labels[label] = key
    return labels


class ProfileBrowser:
    """The roaster and the coffee the selects browse the profiles with."""

    def __init__(self, coordinator: MaroProfilesCoordinator) -> None:
        """Initialize the browser."""
        self._coordinator = coordinator
        self._followed: str | None = None
        self._roaster: str | None = None
        self._coffee: CoffeeKey | None = None

    @property
    def profiles(self) -> Profiles:
        """Return the profiles of the machine."""
        return self._coordinator.data

    @property
    def roaster(self) -> str | None:
        """Return the key of the selected roaster."""
        self._sync()
        return self._roaster

    @property
    def coffee(self) -> CoffeeKey | None:
        """Return the key of the selected coffee."""
        self._sync()
        return self._coffee

    @property
    def roasters(self) -> dict[str, str]:
        """Map a label to the key of each roaster."""
        self._sync()
        return self._roaster_choices()

    @property
    def coffees(self) -> dict[str, CoffeeKey]:
        """Map a label to the key of each coffee of the selected roaster."""
        self._sync()
        return self._coffee_choices()

    @property
    def brews(self) -> dict[str, str]:
        """Map a label to the ID of each profile of the selected coffee."""
        self._sync()
        return self._profile_choices()

    def select_roaster(self, roaster: str) -> None:
        """Browse the coffees of a roaster."""
        self._roaster = roaster
        self._coffee = None

    def select_coffee(self, coffee: CoffeeKey) -> None:
        """Browse the profiles of a coffee."""
        self._coffee = coffee

    def _sync(self) -> None:
        """Follow the active profile and drop selections that vanished."""
        profiles = self.profiles
        if profiles.active != self._followed:
            self._followed = profiles.active
            active = _find(profiles, profiles.active)
            if active is not None:
                self._roaster, self._coffee = _keys(active)
        roasters = list(self._roaster_choices().values())
        if self._roaster not in roasters:
            self._roaster = roasters[0] if roasters else None
        coffees = list(self._coffee_choices().values())
        if self._coffee not in coffees:
            self._coffee = coffees[0] if coffees else None

    def _roaster_choices(self) -> dict[str, str]:
        entries: dict[str, tuple[str, str, str]] = {}
        for profile in self.profiles.profiles:
            roaster, _ = _keys(profile)
            entries.setdefault(roaster, (roaster, profile.roaster, roaster))
        return _unique(list(entries.values()))

    def _coffee_choices(self) -> dict[str, CoffeeKey]:
        entries: dict[CoffeeKey, tuple[CoffeeKey, str, str]] = {}
        for profile in self.profiles.profiles:
            roaster, coffee = _keys(profile)
            if roaster == self._roaster:
                entries.setdefault(coffee, (coffee, profile.coffee, coffee[1]))
        return _unique(list(entries.values()))

    def _profile_choices(self) -> dict[str, str]:
        profiles = [
            profile
            for profile in self.profiles.profiles
            if _keys(profile)[1] == self._coffee
        ]
        # Profiles of the same name usually differ in their mode, which reads
        # better than the ID.
        modes = Counter((profile.name, profile.mode) for profile in profiles)
        return _unique(
            [
                (
                    profile.id,
                    profile.name,
                    profile.mode.capitalize()
                    if modes[profile.name, profile.mode] == 1
                    else profile.id,
                )
                for profile in profiles
            ]
        )


class MaroBrowseSelect[K](MaroEntity[MaroProfilesCoordinator], SelectEntity):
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

    @property
    def _choices(self) -> dict[str, K]:
        raise NotImplementedError

    @property
    def _selected(self) -> K | None:
        raise NotImplementedError

    @property
    def options(self) -> list[str]:
        """Return the choices."""
        return list(self._choices)

    @property
    def current_option(self) -> str | None:
        """Return the selected choice."""
        selected = self._selected
        return next(
            (label for label, key in self._choices.items() if key == selected), None
        )


class MaroRoasterSelect(MaroBrowseSelect[str]):
    """The roaster whose coffees to browse."""

    def __init__(
        self, coordinator: MaroProfilesCoordinator, browser: ProfileBrowser
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, browser, "roaster")

    @property
    def _choices(self) -> dict[str, str]:
        return self._browser.roasters

    @property
    def _selected(self) -> str | None:
        return self._browser.roaster

    async def async_select_option(self, option: str) -> None:
        """Browse the coffees of the roaster."""
        self._browser.select_roaster(self._choices[option])
        self.coordinator.async_update_listeners()


class MaroCoffeeSelect(MaroBrowseSelect[CoffeeKey]):
    """The coffee of the roaster whose profiles to browse."""

    def __init__(
        self, coordinator: MaroProfilesCoordinator, browser: ProfileBrowser
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, browser, "coffee")

    @property
    def _choices(self) -> dict[str, CoffeeKey]:
        return self._browser.coffees

    @property
    def _selected(self) -> CoffeeKey | None:
        return self._browser.coffee

    async def async_select_option(self, option: str) -> None:
        """Browse the profiles of the coffee."""
        self._browser.select_coffee(self._choices[option])
        self.coordinator.async_update_listeners()


class MaroProfileSelect(MaroBrowseSelect[str]):
    """The brew profile of the selected coffee the next shot brews with."""

    def __init__(
        self,
        coordinator: MaroProfilesCoordinator,
        browser: ProfileBrowser,
        status: MaroStatusCoordinator,
    ) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, browser, "profile")
        self._status = status

    @property
    def _choices(self) -> dict[str, str]:
        return self._browser.brews

    @property
    def _selected(self) -> str | None:
        return self.coordinator.data.active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the details of the active profile."""
        profiles = self.coordinator.data
        profile = _find(profiles, profiles.active)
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
        if self._status.data == STATUS_OFFLINE or not self._status.last_update_success:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="machine_offline"
            )
        profiles = await self._async_call(self._async_select(self._choices[option]))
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
