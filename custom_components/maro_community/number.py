"""Numbers of a MARO espresso machine."""

from __future__ import annotations

from maro_api import Action, CupTraySetting

from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CUP_TRAY_MAX, CUP_TRAY_OFF
from .coordinator import MaroConfigEntry, MaroStatusCoordinator
from .entity import MaroStatusEntity, async_add_with_heaters

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the numbers."""
    async_add_with_heaters(
        entry,
        lambda: async_add_entities([MaroCupTrayNumber(entry.runtime_data.status)]),
    )


class MaroCupTrayNumber(MaroStatusEntity, NumberEntity):
    """The temperature the cup tray is heated to; the lowest switches it off.

    The machine does not tell the temperature while it cannot heat the tray,
    e.g. asleep. It can be set nevertheless and applies once the machine is awake.
    """

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_min_value = CUP_TRAY_OFF
    _attr_native_max_value = CUP_TRAY_MAX
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_translation_key = "cup_tray"

    def __init__(self, coordinator: MaroStatusCoordinator) -> None:
        """Initialize the number."""
        super().__init__(coordinator, "cup_tray")

    @property
    def native_value(self) -> float | None:
        """Return the target temperature."""
        machine = self.coordinator.data.machine
        if machine is None or machine.heater.cup_tray_target is None:
            return None
        # The machine reports 0 when the tray is switched off.
        return max(machine.heater.cup_tray_target, CUP_TRAY_OFF)

    async def async_set_native_value(self, value: float) -> None:
        """Set the target temperature."""
        await self._async_post_action(Action.SET_CUP_TRAY, CupTraySetting(value))
