"""Switches of a MARO espresso machine."""

from __future__ import annotations

from typing import Any

from maro_api import Action

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import OFF_STATUSES
from .coordinator import MaroConfigEntry, MaroStatusCoordinator
from .entity import MaroStatusEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""
    async_add_entities([MaroPowerSwitch(entry.runtime_data.status)])


class MaroPowerSwitch(MaroStatusEntity, SwitchEntity):
    """Wake the machine (preheat) or send it to sleep."""

    _attr_translation_key = "power"

    def __init__(self, coordinator: MaroStatusCoordinator) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, "power")

    @property
    def is_on(self) -> bool:
        """Return whether the machine is awake."""
        return self.coordinator.data.status not in OFF_STATUSES

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Wake the machine; it heats up for the selected profile."""
        await self._async_post_action(Action.PREHEAT)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send the machine to sleep."""
        await self._async_post_action(Action.SLEEP)
