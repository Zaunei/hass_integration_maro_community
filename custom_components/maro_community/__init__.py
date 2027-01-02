"""The MARO Community integration."""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from maro_api import MaroClient, certificate_info

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig  # type: ignore[attr-defined]
from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.const import CONF_HOST, CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import CARD_URL, CONF_CERTIFICATE, DOMAIN
from .coordinator import (
    MaroConfigEntry,
    MaroEventStream,
    MaroProfilesCoordinator,
    MaroRuntimeData,
    MaroStatusCoordinator,
)
from .reachability import Reachability
from .recognition import async_get_reported_id, known_id

PLATFORMS: list[Platform] = [
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CARD_PATH = Path(__file__).parent / "www" / "maro-community-card.js"

CERTIFICATE_WARNING = timedelta(days=30)
CERTIFICATE_CHECK_INTERVAL = timedelta(days=1)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and load it in the frontend."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_PATH), cache_headers=False)]
    )
    # Browsers and the frontend's service worker keep the card in their caches,
    # so a changed card needs a new URL to show up after an update.
    content = await hass.async_add_executor_job(CARD_PATH.read_bytes)
    add_extra_js_url(hass, f"{CARD_URL}?v={sha256(content).hexdigest()[:8]}")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MaroConfigEntry) -> bool:
    """Set up a MARO espresso machine from a config entry."""
    _async_watch_certificate(hass, entry)
    _async_remove_reload_button(hass, entry)
    client = MaroClient(
        entry.data[CONF_HOST],
        entry.data[CONF_TOKEN],
        session=async_get_clientsession(hass),
        ca_cert=entry.data[CONF_CERTIFICATE],
    )
    status = MaroStatusCoordinator(hass, entry, client)
    profiles = MaroProfilesCoordinator(hass, entry, client, status)
    await status.async_config_entry_first_refresh()
    await profiles.async_config_entry_first_refresh()
    if known_id(entry) is None and status.reachability is Reachability.ONLINE:
        await _async_fill_in_machine_id(hass, entry, client)
    entry.runtime_data = MaroRuntimeData(client, status, profiles)
    MaroEventStream(hass, entry, client, status, profiles).async_start()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MaroConfigEntry) -> bool:
    """Unload a config entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        ir.async_delete_issue(hass, DOMAIN, _certificate_issue_id(entry))
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: MaroConfigEntry) -> None:
    """Leave no repair issue behind; an entry that failed to start is not unloaded."""
    ir.async_delete_issue(hass, DOMAIN, _certificate_issue_id(entry))


async def _async_fill_in_machine_id(
    hass: HomeAssistant, entry: MaroConfigEntry, client: MaroClient
) -> None:
    """Give an entry whose Machine ID is unknown the one its machine reports."""
    if (machine_id := await async_get_reported_id(client)) is None:
        return
    other = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, machine_id)
    if other is not None:
        if other.source != SOURCE_IGNORE:
            return
        # The user ignored the discovery of a machine that was already set up.
        await hass.config_entries.async_remove(other.entry_id)
    hass.config_entries.async_update_entry(entry, unique_id=machine_id)


def _async_remove_reload_button(hass: HomeAssistant, entry: MaroConfigEntry) -> None:
    """Remove the reload profiles button of older versions."""
    registry = er.async_get(hass)
    if entity_id := registry.async_get_entity_id(
        "button", DOMAIN, f"{entry.entry_id}_reload_profiles"
    ):
        registry.async_remove(entity_id)


def _certificate_issue_id(entry: MaroConfigEntry) -> str:
    return f"certificate_expiring_{entry.entry_id}"


def _async_watch_certificate(hass: HomeAssistant, entry: MaroConfigEntry) -> None:
    """Check the certificate now, and regularly until the entry unloads."""

    @callback
    def check(_: datetime | None = None) -> None:
        _async_check_certificate(hass, entry)

    check()
    entry.async_on_unload(
        async_track_time_interval(
            hass, check, CERTIFICATE_CHECK_INTERVAL, cancel_on_shutdown=True
        )
    )


def _async_check_certificate(hass: HomeAssistant, entry: MaroConfigEntry) -> None:
    """Warn the user before the trusted certificate expires, and after."""
    issue_id = _certificate_issue_id(entry)
    not_after = certificate_info(entry.data[CONF_CERTIFICATE]).not_after
    remaining = not_after - dt_util.utcnow()
    if remaining > CERTIFICATE_WARNING:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    expired = remaining <= timedelta()
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR if expired else ir.IssueSeverity.WARNING,
        translation_key="certificate_expired" if expired else "certificate_expiring",
        translation_placeholders={
            "name": entry.title,
            "date": not_after.date().isoformat(),
        },
    )
