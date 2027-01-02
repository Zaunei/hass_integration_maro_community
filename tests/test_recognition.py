"""Tests of the rules for which entry a machine belongs to."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community.const import DOMAIN
from custom_components.maro_community.recognition import (
    Accepted,
    Discovery,
    FreeID,
    Moved,
    Refusal,
    find_free_id,
    is_address_taken,
    known_id,
    recognise_answering,
    recognise_discovered,
)
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_USER
from homeassistant.const import CONF_HOST


def _entry(
    machine_id: str | None, address: str | None, source: str = SOURCE_USER
) -> MockConfigEntry:
    data = {} if address is None else {CONF_HOST: address}
    return MockConfigEntry(
        domain=DOMAIN, unique_id=machine_id, data=data, source=source
    )


WITHOUT_ID = _entry(None, "192.0.2.3")
FIRST = _entry("maro-1", "192.0.2.1")
SECOND = _entry("maro-2", "192.0.2.2")
RENAMED = _entry("maro-3 #2", "MARO-3.local")
DUPLICATE = _entry(None, "MARO-1.local")
IGNORED = _entry("maro-4", None, SOURCE_IGNORE)
IGNORED_RENAMED = _entry("maro-5 #2", None, SOURCE_IGNORE)
ENTRIES = [WITHOUT_ID, FIRST, SECOND, RENAMED, DUPLICATE, IGNORED, IGNORED_RENAMED]

NEW = Discovery.NEW
NOTHING_TO_DO = Discovery.NOTHING_TO_DO
ALREADY_CONFIGURED = Refusal.ALREADY_CONFIGURED
DIFFERENT_MACHINE = Refusal.DIFFERENT_MACHINE


@pytest.mark.parametrize(
    ("announced", "addresses", "expected"),
    [
        pytest.param("maro-1", ["192.0.2.1"], NOTHING_TO_DO, id="unchanged"),
        pytest.param("maro-1", ["x.local", "192.0.2.1"], NOTHING_TO_DO, id="any"),
        pytest.param("maro-1", ["192.0.2.9"], Moved(FIRST), id="moved"),
        pytest.param("maro-1", ["192.0.2.2"], Moved(FIRST), id="to another's address"),
        pytest.param("maro-1", ["192.0.2.3"], Moved(FIRST), id="ID before address"),
        pytest.param("maro-9", ["192.0.2.9"], NEW, id="new"),
        pytest.param("maro-9", ["192.0.2.1"], NEW, id="new at another's address"),
        pytest.param("maro-9", ["192.0.2.3"], NOTHING_TO_DO, id="entry without ID"),
        pytest.param("maro-3", ["maro-3.local"], NOTHING_TO_DO, id="entry renamed"),
        pytest.param("maro-3", ["192.0.2.9"], NEW, id="renamed entry tells no ID"),
        pytest.param("maro-1 #2", ["192.0.2.1"], NOTHING_TO_DO, id="renamed, there"),
        pytest.param("maro-1 #13", ["192.0.2.9"], NEW, id="renamed, elsewhere"),
        pytest.param("maro-4", ["192.0.2.9"], NOTHING_TO_DO, id="ignored"),
        pytest.param("maro-4 #2", ["192.0.2.9"], NEW, id="ignored by another name"),
        pytest.param("maro-5 #2", ["192.0.2.9"], NOTHING_TO_DO, id="ignored renamed"),
    ],
)
def test_discovered(
    announced: str, addresses: list[str], expected: Discovery | Moved
) -> None:
    """Follow a known machine, offer a new one and leave all others alone."""
    assert recognise_discovered(ENTRIES, announced, *addresses) == expected


@pytest.mark.parametrize(
    ("address", "updating", "taken"),
    [
        pytest.param("192.0.2.9", None, False, id="free"),
        pytest.param("192.0.2.3", None, True, id="entry without ID"),
        pytest.param("maro-3.LOCAL", None, True, id="renamed entry"),
        pytest.param("192.0.2.1", None, False, id="may have passed on"),
        pytest.param("192.0.2.3", FIRST, True, id="updating, entry without ID"),
        pytest.param("192.0.2.2", FIRST, False, id="updating, may have passed on"),
        pytest.param("maro-1.local", DUPLICATE, False, id="updating, unchanged"),
    ],
)
def test_address_taken(
    address: str, updating: MockConfigEntry | None, taken: bool
) -> None:
    """Before a machine is asked, only an entry without an ID can be told."""
    assert is_address_taken(ENTRIES, address, updating) is taken


def test_own_address_shared_with_duplicate() -> None:
    """An entry may keep its address although a duplicate has it as well."""
    entry = _entry("maro-1", "MARO-1.local")
    entries = [entry, _entry(None, "maro-1.local")]
    assert not is_address_taken(entries, "maro-1.local", entry)
    assert recognise_answering(
        entries, "maro-1.local", reported_id="maro-1", updating=entry
    ) == Accepted("maro-1")


@pytest.mark.parametrize(
    ("reported", "announced", "address", "expected"),
    [
        pytest.param("maro-9", None, "192.0.2.9", Accepted("maro-9"), id="new"),
        pytest.param("maro-9", None, "192.0.2.1", Accepted("maro-9"), id="passed on"),
        pytest.param("maro-9", None, "192.0.2.3", ALREADY_CONFIGURED, id="without ID"),
        pytest.param("maro-1", None, "192.0.2.9", ALREADY_CONFIGURED, id="known"),
        pytest.param(None, None, "192.0.2.9", Accepted(None), id="ID unknown"),
        pytest.param(None, None, "192.0.2.1", ALREADY_CONFIGURED, id="address known"),
        pytest.param("maro-9", "maro-1", "192.0.2.9", Accepted("maro-9"), id="first"),
        pytest.param(None, "maro-9", "192.0.2.9", Accepted("maro-9"), id="announced"),
        pytest.param(None, "maro-9 #2", "192.0.2.9", Accepted(None), id="renamed"),
        pytest.param("maro-4", None, "192.0.2.9", Accepted("maro-4"), id="ignored"),
    ],
)
def test_answering_new(
    reported: str | None,
    announced: str | None,
    address: str,
    expected: Accepted | Refusal,
) -> None:
    """Add a machine unless it has an entry; the reported ID comes first."""
    assert (
        recognise_answering(
            ENTRIES, address, reported_id=reported, announced_name=announced
        )
        == expected
    )


@pytest.mark.parametrize(
    ("updating", "reported", "address", "expected"),
    [
        pytest.param(FIRST, "maro-1", "192.0.2.1", Accepted("maro-1"), id="same"),
        pytest.param(FIRST, "maro-1", "192.0.2.9", Accepted("maro-1"), id="moved"),
        pytest.param(FIRST, "maro-1", "192.0.2.2", Accepted("maro-1"), id="passed on"),
        pytest.param(FIRST, "maro-9", "192.0.2.1", DIFFERENT_MACHINE, id="different"),
        pytest.param(FIRST, "maro-2", "192.0.2.2", DIFFERENT_MACHINE, id="other's"),
        pytest.param(FIRST, None, "192.0.2.1", Accepted(None), id="ID unknown"),
        pytest.param(
            FIRST, None, "192.0.2.2", ALREADY_CONFIGURED, id="ID unknown, taken"
        ),
        pytest.param(
            WITHOUT_ID, "maro-9", "192.0.2.3", Accepted("maro-9"), id="without ID"
        ),
        pytest.param(
            WITHOUT_ID, "maro-9", "192.0.2.1", Accepted("maro-9"), id="without ID moves"
        ),
        pytest.param(
            WITHOUT_ID, "maro-1", "192.0.2.9", ALREADY_CONFIGURED, id="new duplicate"
        ),
        pytest.param(
            DUPLICATE, "maro-1", "maro-1.local", Accepted("maro-1"), id="duplicate"
        ),
        pytest.param(
            RENAMED, "maro-3", "maro-3.local", Accepted("maro-3"), id="renamed entry"
        ),
    ],
)
def test_answering_update(
    updating: MockConfigEntry,
    reported: str | None,
    address: str,
    expected: Accepted | Refusal,
) -> None:
    """Update an entry unless the machine is another one or has another entry."""
    assert (
        recognise_answering(ENTRIES, address, reported_id=reported, updating=updating)
        == expected
    )


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        pytest.param("maro-9", FreeID(None), id="free"),
        pytest.param("maro-1", None, id="taken"),
        pytest.param("maro-4", FreeID(IGNORED), id="ignored"),
        pytest.param("maro-3", FreeID(None), id="renamed entry does not have it"),
    ],
)
def test_free_id(reported: str, expected: FreeID | None) -> None:
    """An entry may take an ID that no other machine's entry has."""
    assert find_free_id(ENTRIES, reported) == expected


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (None, None),
        ("maro-1234", "maro-1234"),
        ("maro-1234 #2", None),
        ("maro #2 kitchen", "maro #2 kitchen"),
    ],
)
def test_known_id(stored: str | None, expected: str | None) -> None:
    """The name of a renamed announcement does not tell the ID."""
    assert known_id(_entry(stored, "192.0.2.1")) == expected
