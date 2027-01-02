"""Recognise which config entry a machine belongs to.

The Machine ID alone decides. An address may pass to another machine, so it only
counts while the ID of the machine or of the entry is unknown.
"""

from __future__ import annotations

from collections.abc import Iterable
import re

from maro_api import MaroClient, MaroError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST

from .const import LOGGER

# Avahi renames an announcement whose name is taken, e.g. to "maro-1234 #2".
_RENAMED_RE = re.compile(r" #\d+$")


def find_entry(
    entries: Iterable[ConfigEntry], machine_id: str | None, *addresses: str
) -> ConfigEntry | None:
    """Return the machine's entry, if any; machine_id is None if it is unknown."""
    entries = list(entries)
    if machine_id is None:
        return _find_address(entries, addresses)
    for entry in entries:
        if entry.unique_id == machine_id:
            return entry
    return find_entry_without_id(entries, *addresses)


def find_entry_without_id(
    entries: Iterable[ConfigEntry], *addresses: str
) -> ConfigEntry | None:
    """Return the entry that only its address can tell.

    Other entries at the address may be of another machine, which only turns out
    once the machine is asked for its ID.
    """
    return _find_address(
        (entry for entry in entries if entry.unique_id is None), addresses
    )


def _find_address(
    entries: Iterable[ConfigEntry], addresses: tuple[str, ...]
) -> ConfigEntry | None:
    return next(
        (entry for entry in entries if entry.data[CONF_HOST] in addresses), None
    )


def parse_announced_id(name: str) -> str | None:
    """Return the ID a machine announces; None if the announcement was renamed."""
    return None if _RENAMED_RE.search(name) else name


async def async_get_reported_id(client: MaroClient) -> str | None:
    """Ask the machine for its ID; None if it cannot be asked."""
    try:
        return (await client.get_info()).id
    except MaroError as err:
        LOGGER.warning("Cannot ask %s for its ID: %s", client.host, err)
        return None
