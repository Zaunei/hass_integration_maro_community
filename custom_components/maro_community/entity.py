"""Base entity for the MARO Community integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from maro_api import (
    Action,
    CupTraySetting,
    MaroAuthError,
    MaroBusyError,
    MaroCertificateError,
    MaroError,
    MaroUnreachableError,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_MODEL, DEFAULT_MODEL, DOMAIN, MANUFACTURER, MODELS
from .coordinator import (
    MaroConfigEntry,
    MaroCoordinator,
    MaroState,
    MaroStatusCoordinator,
)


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


class MaroStatusEntity(MaroEntity[MaroStatusCoordinator]):
    """An entity that follows the status and may change it."""

    async def _async_post_action(
        self, action: Action, data: CupTraySetting | None = None
    ) -> None:
        """Run an action and take over the state the machine answers with."""
        if self.coordinator.offline:
            # Do not try to reach a machine that is known offline.
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="machine_offline"
            )
        status = await self._async_call(
            self.coordinator.client.post_action(action, data)
        )
        self.coordinator.async_set_updated_data(MaroState.from_status(status))


@callback
def async_add_with_heaters(entry: MaroConfigEntry, add: Callable[[], None]) -> None:
    """Add entities as soon as the machine reports its heaters.

    Firmware older than 2.2.2 does not, and a machine that is switched off may
    do so later.
    """
    coordinator = entry.runtime_data.status
    added = False

    @callback
    def check() -> None:
        nonlocal added
        if entry.state not in (
            ConfigEntryState.SETUP_IN_PROGRESS,
            ConfigEntryState.LOADED,
        ):
            # Unloading removes the platforms before it removes this listener.
            return
        if not added and coordinator.data.machine is not None:
            added = True
            add()

    check()
    if not added:
        entry.async_on_unload(coordinator.async_add_listener(check))
