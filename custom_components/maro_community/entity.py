"""Base entity for the MARO Community integration."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from maro_api import (
    MaroAuthError,
    MaroBusyError,
    MaroCertificateError,
    MaroError,
    MaroUnreachableError,
)

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_MODEL, DEFAULT_MODEL, DOMAIN, MANUFACTURER, MODELS
from .coordinator import MaroCoordinator


class MaroEntity[C: MaroCoordinator[Any]](CoordinatorEntity[C]):
    """An entity of a MARO espresso machine."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: C, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        model = entry.data.get(CONF_MODEL, DEFAULT_MODEL)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            manufacturer=MANUFACTURER,
            model=MODELS.get(model, model),
            model_id=model,
            name=entry.title,
        )

    async def _async_call[T](self, call: Awaitable[T]) -> T:
        """Run an API call and translate its errors for the user."""
        try:
            return await call
        except MaroBusyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="machine_busy"
            ) from err
        except (MaroAuthError, MaroCertificateError) as err:
            self.coordinator.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="reauth_required"
            ) from err
        except MaroUnreachableError as err:
            # May be a weak Wi-Fi rather than a switched off machine, so the
            # status is left alone and the user is only asked to try again.
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="machine_unreachable"
            ) from err
        except MaroError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
                translation_placeholders={"error": str(err)},
            ) from err
