"""Browse the brew profiles of a machine.

The machine knows one flat list of brew profiles, each of a coffee of a roaster.
That list gets long, so it is browsed in three steps: roaster, coffee, profile.
Each step only offers what fits the steps before.

Browsing does not change the machine. It starts over at the active profile whenever
that changes; one that is not listed yet is followed once it is. A roaster or coffee
that vanished gives way to the first one left.

This is plain logic: it is told the profiles and what the user picked. Callers only
see labels, which are unique even if roasters, coffees or profiles share a name.
"""

from __future__ import annotations

from collections import Counter

from maro_api import Profile, Profiles

type _CoffeeKey = tuple[str, str]


class ProfileBrowser:
    """The roaster, the coffee and the profiles the user is browsing."""

    def __init__(self, profiles: Profiles) -> None:
        """Start at the active profile."""
        self._followed: str | None = None
        self._roaster: str | None = None
        self._coffee: _CoffeeKey | None = None
        self.update(profiles)

    def update(self, profiles: Profiles) -> None:
        """Take the profiles of the machine."""
        self._profiles = profiles.profiles
        self._active = next(
            (p for p in profiles.profiles if p.id == profiles.active), None
        )
        followed = None if self._active is None else self._active.id
        if followed != self._followed:
            self._followed = followed
            if self._active is not None:
                self._roaster, self._coffee = _keys(self._active)
        self._replace_vanished()

    @property
    def active(self) -> Profile | None:
        """Return the active profile, if it is listed, wherever the user browses."""
        return self._active

    @property
    def roasters(self) -> list[str]:
        """Return the labels of all roasters."""
        return list(self._roaster_choices())

    @property
    def roaster(self) -> str | None:
        """Return the label of the browsed roaster."""
        return _label(self._roaster_choices(), self._roaster)

    def pick_roaster(self, label: str) -> None:
        """Browse the coffees of a roaster, starting at its first one."""
        self._roaster = self._roaster_choices()[label]
        self._coffee = None
        self._replace_vanished()

    @property
    def coffees(self) -> list[str]:
        """Return the labels of the coffees of the browsed roaster."""
        return list(self._coffee_choices())

    @property
    def coffee(self) -> str | None:
        """Return the label of the browsed coffee."""
        return _label(self._coffee_choices(), self._coffee)

    def pick_coffee(self, label: str) -> None:
        """Browse the profiles of a coffee."""
        self._coffee = self._coffee_choices()[label]

    @property
    def profiles(self) -> list[str]:
        """Return the labels of the profiles of the browsed coffee."""
        return list(self._profile_choices())

    @property
    def profile(self) -> str | None:
        """Return the label of the active profile; None if it is of another coffee."""
        return _label(self._profile_choices(), self._followed)

    def profile_id(self, label: str) -> str:
        """Return the ID with which the machine makes a profile the active one."""
        return self._profile_choices()[label]

    def _replace_vanished(self) -> None:
        roasters = list(self._roaster_choices().values())
        if self._roaster not in roasters:
            self._roaster = roasters[0] if roasters else None
        coffees = list(self._coffee_choices().values())
        if self._coffee not in coffees:
            self._coffee = coffees[0] if coffees else None

    def _roaster_choices(self) -> dict[str, str]:
        entries: dict[str, tuple[str, str, str]] = {}
        for profile in self._profiles:
            roaster, _ = _keys(profile)
            entries.setdefault(roaster, (roaster, profile.roaster, roaster))
        return _unique(list(entries.values()))

    def _coffee_choices(self) -> dict[str, _CoffeeKey]:
        entries: dict[_CoffeeKey, tuple[_CoffeeKey, str, str]] = {}
        for profile in self._profiles:
            roaster, coffee = _keys(profile)
            if roaster == self._roaster:
                entries.setdefault(coffee, (coffee, profile.coffee, coffee[1]))
        return _unique(list(entries.values()))

    def _profile_choices(self) -> dict[str, str]:
        profiles = [p for p in self._profiles if _keys(p)[1] == self._coffee]
        # Profiles of the same name usually differ in their mode, which reads
        # better than the ID.
        modes = Counter((profile.name, profile.mode) for profile in profiles)
        return _unique(
            [
                (
                    profile.id,
                    profile.name,
                    profile.mode.capitalize()
                    if modes[profile.name, profile.mode] == 1
                    else profile.id,
                )
                for profile in profiles
            ]
        )


def _keys(profile: Profile) -> tuple[str, _CoffeeKey]:
    """Return the keys of the roaster and the coffee of a profile.

    The ID is ``roaster/coffee/profile``, which tells apart roasters and coffees
    that share a name.
    """
    parts = profile.id.split("/")
    if len(parts) == 3:
        return parts[0], (parts[0], parts[1])
    return profile.roaster, (profile.roaster, profile.coffee)


def _label[K](choices: dict[str, K], key: K | None) -> str | None:
    return next((label for label, k in choices.items() if k == key), None)


def _unique[K](entries: list[tuple[K, str, str]]) -> dict[str, K]:
    """Map a unique, readable label to each key.

    ``entries`` are the key, the name and what tells it from others of that name.
    All entries sharing a name get their tag, so none of them is ambiguous.
    """
    names = Counter(name for _, name, _ in entries)
    labels: dict[str, K] = {}
    for key, name, tag in entries:
        label = f"{name} [{tag}]" if names[name] > 1 else name
        # A name can equal another's tagged label: never drop an entry.
        base, n = label, 2
        while label in labels:
            label = f"{base} ({n})"
            n += 1
        labels[label] = key
    return labels
