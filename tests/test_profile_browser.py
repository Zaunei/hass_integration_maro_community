"""Tests of browsing the brew profiles."""

from __future__ import annotations

from maro_api import Profile, Profiles
import pytest

from custom_components.maro_community.profile_browser import ProfileBrowser

CLASSIC = Profile("1/2/3", "Classic", "Santa Ines", "Rösterei", "expert")
SLOW = Profile("1/2/6", "Slow", "Santa Ines", "Rösterei", "expert")
TURBO = Profile("1/4/5", "Turbo", "Guji", "Rösterei", "extreme")
FRUITY = Profile("3/1/1", "Fruity", "Kenya AA", "ACME", "explorer")
SWEET = Profile("3/7/1", "Sweet", "Brazil", "ACME", "explorer")
ALL = [CLASSIC, SLOW, TURBO, FRUITY, SWEET]


def browsed(browser: ProfileBrowser) -> tuple[str | None, str | None, str | None]:
    """Return what the three selects show."""
    return browser.roaster, browser.coffee, browser.profile


def browse(active: str | None, *profiles: Profile) -> ProfileBrowser:
    """Browse the profiles of a machine."""
    return ProfileBrowser(Profiles(active, list(profiles)))


def test_starts_at_active_profile() -> None:
    """Offer what fits the active profile."""
    browser = browse("3/7/1", *ALL)
    assert browsed(browser) == ("ACME", "Brazil", "Sweet")
    assert browser.roasters == ["Rösterei", "ACME"]
    assert browser.coffees == ["Kenya AA", "Brazil"]
    assert browser.profiles == ["Sweet"]
    assert browser.active == SWEET


def test_no_active_profile() -> None:
    """Start at the first roaster and coffee, with no profile."""
    browser = browse(None, *ALL)
    assert browsed(browser) == ("Rösterei", "Santa Ines", None)
    assert browser.active is None


def test_no_profiles() -> None:
    """A machine without profiles leaves nothing to browse."""
    browser = browse(None)
    assert browsed(browser) == (None, None, None)
    assert (browser.roasters, browser.coffees, browser.profiles) == ([], [], [])


def test_pick() -> None:
    """Narrow the lists step by step; the active profile stays the same."""
    browser = browse("1/2/3", *ALL)
    browser.pick_roaster("ACME")
    assert browsed(browser) == ("ACME", "Kenya AA", None)
    assert browser.profiles == ["Fruity"]

    browser.pick_coffee("Brazil")
    assert browsed(browser) == ("ACME", "Brazil", None)
    assert browser.profile_id("Sweet") == "3/7/1"
    assert browser.active == CLASSIC


# Each case starts at Classic, browses to ACME, and then gets these profiles.
@pytest.mark.parametrize(
    ("arrivals", "expected"),
    [
        pytest.param(
            [("1/2/3", ALL)],
            ("ACME", "Kenya AA", None),
            id="same active profile keeps browsing",
        ),
        pytest.param(
            [("1/2/6", ALL)],
            ("Rösterei", "Santa Ines", "Slow"),
            id="other profile of the same coffee",
        ),
        pytest.param(
            [("3/7/1", ALL)],
            ("ACME", "Brazil", "Sweet"),
            id="other profile of the browsed roaster",
        ),
        pytest.param(
            [("1/4/5", [CLASSIC, FRUITY])],
            ("ACME", "Kenya AA", None),
            id="not listed yet",
        ),
        pytest.param(
            [("1/4/5", [CLASSIC, FRUITY]), ("1/4/5", ALL)],
            ("Rösterei", "Guji", "Turbo"),
            id="listed late",
        ),
        pytest.param(
            [(None, ALL)],
            ("ACME", "Kenya AA", None),
            id="none is active",
        ),
        pytest.param(
            [(None, ALL), ("1/2/3", ALL)],
            ("Rösterei", "Santa Ines", "Classic"),
            id="active again",
        ),
        pytest.param(
            [("1/2/3", [CLASSIC, SWEET])],
            ("ACME", "Brazil", None),
            id="coffee vanished",
        ),
        pytest.param(
            [("1/2/3", [TURBO, CLASSIC])],
            ("Rösterei", "Guji", None),
            id="roaster vanished",
        ),
    ],
)
def test_arrivals(
    arrivals: list[tuple[str | None, list[Profile]]],
    expected: tuple[str | None, str | None, str | None],
) -> None:
    """Follow the active profile only when it changes."""
    browser = browse("1/2/3", *ALL)
    browser.pick_roaster("ACME")
    for active, profiles in arrivals:
        browser.update(Profiles(active, profiles))
    assert browsed(browser) == expected


def test_duplicate_labels() -> None:
    """Keep labels unique when roasters, coffees or profiles look alike."""
    browser = browse(
        "2/3/9",
        CLASSIC,
        Profile("2/3/4", "Classic", "Santa Ines", "Rösterei", "expert"),
        Profile("2/3/9", "Classic", "Santa Ines", "Rösterei", "expert"),
    )
    assert browser.roasters == ["Rösterei [1]", "Rösterei [2]"]
    assert browser.coffees == ["Santa Ines"]
    # Same name and mode: only the ID tells them apart.
    assert browser.profiles == ["Classic [2/3/4]", "Classic [2/3/9]"]
    assert browsed(browser) == ("Rösterei [2]", "Santa Ines", "Classic [2/3/9]")


def test_labels_never_collide() -> None:
    """A name equal to another's tagged label keeps every profile."""
    browser = browse(
        None,
        Profile("1/1/1", "Foo [Expert]", "Coffee", "Roaster", "extreme"),
        Profile("1/1/2", "Foo", "Coffee", "Roaster", "explorer"),
        Profile("1/1/3", "Foo", "Coffee", "Roaster", "expert"),
    )
    assert [browser.profile_id(label) for label in browser.profiles] == [
        "1/1/1",
        "1/1/2",
        "1/1/3",
    ]


def test_real_profiles() -> None:
    """Browse an excerpt of the profiles of a real machine."""
    espresso = "Light Roast Espresso"
    browser = browse(
        "28/1/6",
        Profile("2/0/0", espresso, "Mazateca", "Mondbohne", "expert"),
        Profile("2/1/0", espresso, "Bookkisa", "Mondbohne", "expert"),
        Profile("2/1/1", espresso, "Bookkisa", "Mondbohne", "explorer"),
        Profile("2/2/0", "Espresso", "8/Planeten", "Mondbohne", "expert"),
        Profile("2/2/1", "Handhebel", "8/Planeten", "Mondbohne", "extreme"),
        Profile("20/0/0", espresso, "CHELCHELE", "ZWERG & GÜNTHER", "expert"),
        Profile("28/1/5", "KURZ UND KNACKIG NZ", "MIX MIX", "MARO", "expert"),
        Profile("28/1/6", "KARACHO NZ", "MIX MIX", "MARO", "expert"),
    )
    assert browser.roasters == ["Mondbohne", "ZWERG & GÜNTHER", "MARO"]
    assert browser.profiles == ["KURZ UND KNACKIG NZ", "KARACHO NZ"]
    assert browsed(browser) == ("MARO", "MIX MIX", "KARACHO NZ")

    browser.pick_roaster("Mondbohne")
    assert browser.coffees == ["Mazateca", "Bookkisa", "8/Planeten"]
    browser.pick_coffee("Bookkisa")
    # Same name: the mode tells them apart.
    assert browser.profiles == [f"{espresso} [Expert]", f"{espresso} [Explorer]"]
    assert browser.profile_id(f"{espresso} [Explorer]") == "2/1/1"
