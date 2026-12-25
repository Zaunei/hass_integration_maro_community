"""Diagnostics for the MARO Community integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from maro_api import certificate_info

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant

from .const import CONF_CERTIFICATE
from .coordinator import MaroConfigEntry

TO_REDACT = {CONF_HOST, CONF_TOKEN}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MaroConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime = entry.runtime_data
    info = certificate_info(entry.data[CONF_CERTIFICATE])
    state = runtime.status.data
    return {
        "entry": async_redact_data(
            {k: v for k, v in entry.data.items() if k != CONF_CERTIFICATE}, TO_REDACT
        ),
        "options": dict(entry.options),
        "certificate": {
            "subject": info.subject,
            "issuer": info.issuer,
            "not_before": info.not_before.isoformat(),
            "not_after": info.not_after.isoformat(),
            "fingerprint": info.fingerprint,
            "dns_names": info.dns_names,
        },
        "status": state.status,
        "machine": asdict(state.machine) if state.machine else None,
        "profiles": asdict(runtime.profiles.data) if runtime.profiles.data else None,
    }
