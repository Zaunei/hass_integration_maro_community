"""Tests of the rules for which entry a machine belongs to."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community.const import DOMAIN
from custom_components.maro_community.recognition import (
    find_entry,
    find_entry_without_id,
    parse_announced_id,
)
from homeassistant.const import CONF_HOST


def _entry(title: str, machine_id: str | None, address: str) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, title=title, unique_id=machine_id, data={CONF_HOST: address}
    )


ENTRIES = [
    _entry("without ID", None, "192.0.2.3"),
    _entry("first", "maro-1", "192.0.2.1"),
    _entry("second", "maro-2", "192.0.2.2"),
    _entry("renamed", "maro-3 #2", "MARO-3.local"),
]


@pytest.mark.parametrize(
    ("machine_id", "addresses", "expected"),
    [
        pytest.param("maro-1", ["192.0.2.1"], "first", id="unchanged"),
        pytest.param("maro-1", ["192.0.2.9"], "first", id="moved"),
        pytest.param("maro-1", [], "first", id="address not known"),
        pytest.param("maro-1", ["192.0.2.2"], "first", id="at another's address"),
        pytest.param("maro-1", ["192.0.2.3"], "first", id="ID before address"),
        pytest.param("maro-9", ["192.0.2.9"], None, id="new"),
        pytest.param("maro-9", ["192.0.2.1"], None, id="new at another's address"),
        pytest.param("maro-9", ["192.0.2.3"], "without ID", id="entry without ID"),
        pytest.param(None, ["192.0.2.1"], "first", id="machine ID unknown"),
        pytest.param(None, ["192.0.2.3"], "without ID", id="both IDs unknown"),
        pytest.param(None, ["192.0.2.9"], None, id="nothing matches"),
        pytest.param("maro-3", ["maro-3.local"], "renamed", id="entry with wrong ID"),
        pytest.param("maro-3", ["192.0.2.9"], None, id="wrong ID tells nothing"),
        pytest.param(None, ["maro.local", "192.0.2.1"], "first", id="any address"),
    ],
)
def test_find_entry(
    machine_id: str | None, addresses: list[str], expected: str | None
) -> None:
    """Known IDs alone decide; otherwise the address does."""
    entry = find_entry(ENTRIES, machine_id, *addresses)
    assert (entry and entry.title) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [("192.0.2.3", "without ID"), ("maro-3.LOCAL", "renamed"), ("192.0.2.1", None)],
)
def test_find_entry_without_id(address: str, expected: str | None) -> None:
    """Before a machine is asked, only an entry without an ID can be told."""
    entry = find_entry_without_id(ENTRIES, address)
    assert (entry and entry.title) == expected


@pytest.mark.parametrize(
    ("announced", "expected"),
    [
        ("maro-1234", "maro-1234"),
        ("maro-1234 #2", None),
        ("maro-1234 #13", None),
        ("maro #2 kitchen", "maro #2 kitchen"),
    ],
)
def test_parse_announced_id(announced: str, expected: str | None) -> None:
    """A renamed announcement does not tell the ID."""
    assert parse_announced_id(announced) == expected
