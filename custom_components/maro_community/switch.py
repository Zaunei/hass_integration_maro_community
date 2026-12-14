"""Switches of a MARO espresso machine."""

from __future__ import annotations

from typing import Any

from maro_api import Action

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, OFF_STATUSES
from .coordinator import MaroConfigEntry, MaroStatusCoordinator
from .entity import MaroEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""
    async_add_entities([MaroPowerSwitch(entry.runtime_data.status)])


class MaroPowerSwitch(MaroEntity[MaroStatusCoordinator], SwitchEntity):
    """Wake the machine (preheat) or send it to sleep."""

    _attr_translation_key = "power"

    def __init__(self, coordinator: MaroStatusCoordinator) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, "power")

    @property
    def is_on(self) -> bool:
        """Return whether the machine is awake."""
        return self.coordinator.data not in OFF_STATUSES

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Wake the machine; it heats up for the selected profile."""
        await self._async_post_action(Action.PREHEAT)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send the machine to sleep."""
        await self._async_post_action(Action.SLEEP)

    async def _async_post_action(self, action: Action) -> None:
        """Wake the machine or send it to sleep."""
        if self.coordinator.offline:
            # Do not try to reach a machine that is known offline.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="machine_offline"
            )
        status = await self._async_call(self.coordinator.client.post_action(action))
        self.coordinator.async_set_updated_data(status.status)
