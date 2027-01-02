"""Recognise which config entry a machine belongs to.

There is one question for each moment at which this matters, as each knows
something else about the machine. Callers pass all entries of the integration and
carry out the answer; which entries count, and when, is decided here.

The Machine ID alone decides. An address may pass to another machine, so it only
counts while the ID of the machine or of the entry is unknown. Duplicates of older
versions keep working where they are, but no new ones may be created.

The rules are plain logic; only async_get_reported_id sends a request.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum, auto
import re

from maro_api import MaroClient, MaroError

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry
from homeassistant.const import CONF_HOST

from .const import LOGGER

# Avahi renames an announcement whose name is taken, e.g. to "maro-1234 #2".
_RENAMED_RE = re.compile(r" #\d+$")


class Discovery(Enum):
    """What to do about a discovered machine that has not moved."""

    NEW = auto()
    NOTHING_TO_DO = auto()


@dataclass(frozen=True, slots=True)
class Moved:
    """The discovered machine has an entry, but at another address."""

    entry: ConfigEntry


class Refusal(Enum):
    """Why a machine that accepted the token cannot be used."""

    ALREADY_CONFIGURED = auto()
    DIFFERENT_MACHINE = auto()


@dataclass(frozen=True, slots=True)
class Accepted:
    """The machine can be used; its ID is None if it is unknown."""

    machine_id: str | None


@dataclass(frozen=True, slots=True)
class FreeID:
    """No other machine's entry has the ID, at most an ignored discovery."""

    ignored: ConfigEntry | None


def recognise_discovered(
    entries: Iterable[ConfigEntry], announced_name: str, *addresses: str
) -> Discovery | Moved:
    """Tell what to do about a machine announced in the network."""
    entries = list(entries)
    if any(
        entry.source == SOURCE_IGNORE and entry.unique_id == announced_name
        for entry in entries
    ):
        return Discovery.NOTHING_TO_DO
    entry = _find_entry(_others(entries), _parse_id(announced_name), *addresses)
    if entry is None:
        return Discovery.NEW
    if _is_at(entry, *addresses):
        return Discovery.NOTHING_TO_DO
    return Moved(entry)


def is_address_taken(
    entries: Iterable[ConfigEntry], address: str, updating: ConfigEntry | None = None
) -> bool:
    """Return whether the address is refused before the machine is contacted.

    Only an entry whose Machine ID is unknown can be told by then. One with an ID
    may be of another machine that had the address before, which only turns out
    once the machine is asked for its ID.
    """
    if updating is not None and _is_at(updating, address):
        return False
    return _find_entry_without_id(_others(entries, updating), address) is not None


def recognise_answering(
    entries: Iterable[ConfigEntry],
    address: str,
    *,
    reported_id: str | None,
    announced_name: str | None = None,
    updating: ConfigEntry | None = None,
) -> Accepted | Refusal:
    """Tell whether the machine that accepted the token can be used.

    That is for a new entry, or for the one that is updated. The announced name
    only counts if the machine could not be asked for its ID.
    """
    machine_id = reported_id or (announced_name and _parse_id(announced_name)) or None

    if updating is not None:
        expected_id = known_id(updating)
        if None not in (expected_id, machine_id) and expected_id != machine_id:
            return Refusal.DIFFERENT_MACHINE
        if _is_at(updating, address):
            # It may be a duplicate, which keeps working where it is.
            return Accepted(machine_id)

    if _find_entry(_others(entries, updating), machine_id, address) is not None:
        return Refusal.ALREADY_CONFIGURED
    return Accepted(machine_id)


def find_free_id(entries: Iterable[ConfigEntry], reported_id: str) -> FreeID | None:
    """Tell whether an entry without an ID may take the one its machine reports.

    None if another entry has it, which makes the one without an ID a duplicate.
    """
    other = next((entry for entry in entries if entry.unique_id == reported_id), None)
    if other is not None and other.source != SOURCE_IGNORE:
        return None
    return FreeID(ignored=other)


def known_id(entry: ConfigEntry) -> str | None:
    """Return the Machine ID of the entry, if it is known.

    Older versions also kept the name of a renamed announcement as the ID.
    """
    return None if entry.unique_id is None else _parse_id(entry.unique_id)


async def async_get_reported_id(client: MaroClient) -> str | None:
    """Ask the machine for its ID; None if it cannot be asked."""
    try:
        return (await client.get_info()).id
    except MaroError as err:
        LOGGER.warning("Cannot ask %s for its ID: %s", client.host, err)
        return None


def _others(
    entries: Iterable[ConfigEntry], updating: ConfigEntry | None = None
) -> list[ConfigEntry]:
    """Return the entries of machines, without the one that is updated."""
    return [
        entry
        for entry in entries
        if entry.source != SOURCE_IGNORE and entry is not updating
    ]


def _find_entry(
    entries: list[ConfigEntry], machine_id: str | None, *addresses: str
) -> ConfigEntry | None:
    if machine_id is None:
        return _find_entry_at(entries, *addresses)
    for entry in entries:
        if known_id(entry) == machine_id:
            return entry
    return _find_entry_without_id(entries, *addresses)


def _find_entry_without_id(
    entries: list[ConfigEntry], *addresses: str
) -> ConfigEntry | None:
    return _find_entry_at(
        (entry for entry in entries if known_id(entry) is None), *addresses
    )


def _find_entry_at(
    entries: Iterable[ConfigEntry], *addresses: str
) -> ConfigEntry | None:
    return next((entry for entry in entries if _is_at(entry, *addresses)), None)


def _is_at(entry: ConfigEntry, *addresses: str) -> bool:
    """Return whether one of the addresses is stored; host names ignore the case."""
    stored = entry.data[CONF_HOST].lower()
    return any(address.lower() == stored for address in addresses)


def _parse_id(name: str) -> str | None:
    """Return the ID a name tells; None if the announcement was renamed."""
    return None if _RENAMED_RE.search(name) else name
