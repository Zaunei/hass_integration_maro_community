"""Sensors of a MARO espresso machine."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATUS_OFFLINE, STATUSES
from .coordinator import MaroConfigEntry, MaroStatusCoordinator
from .entity import MaroStatusEntity, async_add_with_heaters

PARALLEL_UPDATES = 0

OPTIONS = [*STATUSES, STATUS_OFFLINE]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaroConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data.status
    async_add_entities([MaroStatusSensor(coordinator)])
    async_add_with_heaters(
        entry, lambda: async_add_entities([MaroPreheatProgressSensor(coordinator)])
    )


class MaroStatusSensor(MaroStatusEntity, SensorEntity):
    """What the machine is doing."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = OPTIONS
    _attr_translation_key = "status"

    def __init__(self, coordinator: MaroStatusCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "status")

    @property
    def native_value(self) -> str | None:
        """Return the status."""
        status = self.coordinator.data.status
        return status if status in OPTIONS else None


class MaroPreheatProgressSensor(MaroStatusEntity, SensorEntity):
    """How far the machine has heated up, unknown while it does not."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_translation_key = "preheat_progress"

    def __init__(self, coordinator: MaroStatusCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "preheat_progress")

    @property
    def native_value(self) -> int | None:
        """Return the progress."""
        machine = self.coordinator.data.machine
        return None if machine is None else machine.heater.preheat_percent
