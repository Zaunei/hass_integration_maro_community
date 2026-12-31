"""Data update coordinators for the MARO Community integration.

The machine's event stream (server-sent events) pushes every change of the
status and the profiles, so there is no polling while it is connected. What
happens when it is not, or when the machine does not answer, is decided by the
policy in reachability.py.

If the machine refuses the stream, a repair issue is shown until the stream is
accepted again, which is retried every STREAM_RETRY_SECONDS. A refusal that is
only temporary, e.g. too many requests, is handled like a lost stream.

Refreshes on demand, e.g. with update_entity, ask the machine directly.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime

from maro_api import (
    Connected,
    Machine,
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroError,
    MaroResponseError,
    MaroUnreachableError,
    Profiles,
    ProfilesEvent,
    Status,
    StatusEvent,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    LOGGER,
    STATUS_OFFLINE,
    STATUSES,
    STREAM_RETRY_SECONDS,
    STREAM_TRANSIENT_STATUSES,
    TOLERATED_FAILED_REFRESHES,
)
from .reachability import Reachability, ReachabilityPolicy

type MaroConfigEntry = ConfigEntry[MaroRuntimeData]


@dataclass(frozen=True, slots=True)
class MaroRuntimeData:
    """The client and coordinators of a machine."""

    client: MaroClient
    status: MaroStatusCoordinator
    profiles: MaroProfilesCoordinator


@dataclass(frozen=True, slots=True)
class MaroState:
    """What the machine is doing, or that it is offline."""

    status: str
    # The heaters and the active profile. None if the machine is offline or its
    # firmware is older than 2.2.2.
    machine: Machine | None = None

    @classmethod
    def from_status(cls, status: Status) -> MaroState:
        """Return the state for an answer or an event of the machine."""
        return cls(status.status, status.machine)


OFFLINE = MaroState(STATUS_OFFLINE)


class MaroCoordinator[T](DataUpdateCoordinator[T]):
    """Manage pushed data and explicit refreshes for one endpoint."""

    config_entry: MaroConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        client: MaroClient,
        name: str,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} {name}",
            update_interval=None,
            always_update=False,
        )
        self.client = client


class MaroStatusCoordinator(MaroCoordinator[MaroState]):
    """Track what the machine is doing, and whether it can be reached.

    Everything that tells about the connection is reported to this coordinator.
    It passes it on to the policy and carries out what that decides.
    """

    def __init__(
        self, hass: HomeAssistant, config_entry: MaroConfigEntry, client: MaroClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "status")
        self._policy = ReachabilityPolicy()
        self._last_reachability = self._policy.reachability
        self._reachability_listeners: list[CALLBACK_TYPE] = []
        # What the machine last failed with, to explain why it is unavailable.
        self._error: MaroError | None = None
        self._pushes = 0
        self._unsub_ask: CALLBACK_TYPE | None = None
        self._unknown_logged: set[str] = set()

    @property
    def reachability(self) -> Reachability:
        """Return what is concluded about the connection to the machine."""
        return self._policy.reachability

    @property
    def unavailable_error(self) -> HomeAssistantError | None:
        """Return why the machine's state is not known, if it is not."""
        match self.reachability:
            case Reachability.FAULTY:
                return UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="cannot_connect",
                    translation_placeholders={"error": str(self._error)},
                )
            case Reachability.REFUSED:
                return UpdateFailed(
                    translation_domain=DOMAIN, translation_key="stream_refused"
                )
            case Reachability.LOCKED_OUT:
                if isinstance(self._error, MaroCertificateError):
                    return ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="certificate_mismatch",
                        translation_placeholders={"error": str(self._error)},
                    )
                return ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="invalid_auth"
                )
        return None

    @callback
    def async_on_reachability(self, listener: CALLBACK_TYPE) -> None:
        """Call the listener whenever the reachability changed."""
        self._reachability_listeners.append(listener)

    async def _async_update_data(self) -> MaroState:
        if self.reachability in (Reachability.REFUSED, Reachability.LOCKED_OUT):
            return self._current_state()
        pushes = self._pushes
        try:
            status = await self.client.get_status()
        except (MaroAuthError, MaroCertificateError) as err:
            self._error = err
            self._policy.locked_out()
        except MaroError as err:
            # What the machine pushed meanwhile is newer than the failure.
            if pushes == self._pushes:
                LOGGER.debug("Asking %s failed: %s", self.config_entry.title, err)
                self._error = err
                if isinstance(err, MaroUnreachableError):
                    self._policy.not_answered(dt_util.utcnow())
                else:
                    self._policy.answered_badly(dt_util.utcnow())
        else:
            if pushes == self._pushes:
                self._policy.answered(dt_util.utcnow())
                if self.unavailable_error is None:
                    state = MaroState.from_status(status)
                    self._check_known(state.status)
                    self._reachability_updated()
                    return state
        self._reachability_updated()
        return self._current_state()

    def _current_state(self) -> MaroState:
        """Return the state to show without a new answer of the machine."""
        if (error := self.unavailable_error) is not None:
            raise error
        if self.reachability is Reachability.OFFLINE:
            return OFFLINE
        return self.data

    @callback
    def async_set_updated_data(self, data: MaroState) -> None:
        """Take the status the machine pushed or an action returned."""
        self._check_known(data.status)
        self._policy.answered(dt_util.utcnow())
        if self.unavailable_error is not None:
            LOGGER.debug(
                "Ignoring the status of %s: %s",
                self.config_entry.title,
                self.reachability.name,
            )
            return
        self._pushes += 1
        super().async_set_updated_data(data)
        self._reachability_updated()

    def _check_known(self, status: str) -> None:
        if status in STATUSES:
            return
        if status not in self._unknown_logged:
            self._unknown_logged.add(status)
            LOGGER.warning("Unknown machine status %r, please report it", status)

    @callback
    def async_heard(self) -> None:
        """Take a sign of life that does not tell the status."""
        if self.reachability is Reachability.ONLINE:
            self._policy.answered(dt_util.utcnow())
            self._reachability_updated()

    @callback
    def async_stream_connected(self) -> None:
        """The event stream is back; its first event is the current status."""
        self._policy.stream_connected(dt_util.utcnow())
        self._reachability_updated()

    @callback
    def async_stream_lost(self, err: MaroError | None) -> None:
        """The event stream broke, it reconnects meanwhile."""
        LOGGER.debug("Lost the events of %s: %s", self.config_entry.title, err)
        self._policy.stream_lost(dt_util.utcnow())
        self._reachability_updated()

    @callback
    def async_stream_refused(self, err: MaroError) -> None:
        """The machine does not allow the event stream."""
        self._error = err
        self._policy.stream_refused()
        self._became_unavailable()

    @callback
    def async_locked_out(self, err: MaroError) -> None:
        """The machine rejects the token, or is not the trusted one."""
        self._error = err
        self._policy.locked_out()
        self._became_unavailable()
        self.config_entry.async_start_reauth(self.hass)

    def _became_unavailable(self) -> None:
        self._reachability_updated()
        if (error := self.unavailable_error) is not None:
            self.async_set_update_error(error)

    def _reachability_updated(self) -> None:
        """Carry out what the policy decided."""
        self._stop_asking()
        if self._shutdown_requested:
            return
        if (ask_at := self._policy.ask_at) is not None:
            self._unsub_ask = async_track_point_in_utc_time(
                self.hass,
                HassJob(self._async_ask, f"{self.name} ask", cancel_on_shutdown=True),
                ask_at,
            )
        previous, self._last_reachability = self._last_reachability, self.reachability
        if self.reachability is previous:
            return
        if self.reachability is Reachability.OFFLINE:
            LOGGER.info(
                "%s does not answer, considering it offline: %s",
                self.config_entry.title,
                self._error,
            )
        elif previous is Reachability.OFFLINE:
            LOGGER.info("%s is no longer offline", self.config_entry.title)
        for listener in self._reachability_listeners:
            listener()

    async def _async_ask(self, _: datetime) -> None:
        self._unsub_ask = None
        await self.async_refresh()

    def _stop_asking(self) -> None:
        if self._unsub_ask is not None:
            self._unsub_ask()
            self._unsub_ask = None

    async def async_shutdown(self) -> None:
        """Stop asking the machine."""
        await super().async_shutdown()
        self._stop_asking()


class MaroProfilesCoordinator(MaroCoordinator[Profiles]):
    """Track the brew profiles.

    They are only requested while the machine is online. Failing requests do not
    tell whether it is: a machine without profiles still has a working status.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        client: MaroClient,
        status: MaroStatusCoordinator,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "profiles")
        self._status = status
        self._failed_fetches = 0
        # Whether the profiles were ever fetched, rather than the placeholder.
        self.fetched = False
        status.async_on_reachability(self._reachability_changed)

    @callback
    def _reachability_changed(self) -> None:
        # The entities also depend on the reachability.
        self.async_update_listeners()
        if self._status.reachability is Reachability.ONLINE:
            # Catch up on missed changes.
            self.config_entry.async_create_background_task(
                self.hass, self.async_refresh(), f"{self.name} catch up"
            )

    async def _async_update_data(self) -> Profiles:
        self._check_available()
        if self._status.reachability is Reachability.OFFLINE:
            if self.data is None:
                # It was switched off when the integration started.
                return Profiles(active=None, profiles=[])
            if not self.last_update_success:
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="profiles_paused"
                )
            return self.data
        try:
            profiles = await self.client.get_profiles()
        except (MaroAuthError, MaroCertificateError) as err:
            self._status.async_locked_out(err)
            self._check_available()
            raise
        except MaroError as err:
            self._check_available()
            return self._fetch_failed(err)
        self._check_available()
        self._fetch_succeeded()
        return profiles

    def _check_available(self) -> None:
        if (error := self._status.unavailable_error) is not None:
            raise error

    @callback
    def async_set_updated_data(self, data: Profiles) -> None:
        """Take the profiles the machine pushed or an action returned."""
        if self._status.unavailable_error is not None:
            LOGGER.debug(
                "Ignoring the profiles of %s: %s",
                self.config_entry.title,
                self._status.reachability.name,
            )
            return
        self._fetch_succeeded()
        super().async_set_updated_data(data)

    def _fetch_failed(self, err: MaroError) -> Profiles:
        """Keep the last profiles for a few failed refreshes, then fail."""
        if self.data is None:
            # Do not fail the setup: the status works without the profiles,
            # which the event stream pushes once it is connected.
            LOGGER.warning(
                "Cannot fetch the profiles of %s: %s", self.config_entry.title, err
            )
            return Profiles(active=None, profiles=[])
        self._failed_fetches += 1
        if self._failed_fetches <= TOLERATED_FAILED_REFRESHES:
            LOGGER.debug(
                "Refreshing the profiles of %s failed (%s/%s tolerated): %s",
                self.config_entry.title,
                self._failed_fetches,
                TOLERATED_FAILED_REFRESHES,
                err,
            )
            return self.data
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    def _fetch_succeeded(self) -> None:
        self._failed_fetches = 0
        if not self.fetched:
            self.fetched = True
            # The entities become available even if no profile exists, which
            # equals the placeholder and would not notify them.
            self.async_update_listeners()


class MaroEventStream:
    """Follow the machine's event stream."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        client: MaroClient,
        status: MaroStatusCoordinator,
        profiles: MaroProfilesCoordinator,
    ) -> None:
        """Initialize the event stream."""
        self._hass = hass
        self._config_entry = config_entry
        self._client = client
        self._status = status
        self._profiles = profiles

    @callback
    def async_start(self) -> None:
        """Listen until the config entry unloads."""
        self._config_entry.async_on_unload(self._delete_refused_issue)
        self._config_entry.async_create_background_task(
            self._hass, self._async_listen(), f"{DOMAIN} events"
        )

    async def _async_listen(self) -> None:
        while True:
            try:
                async for event in self._client.listen():
                    if isinstance(event, StatusEvent):
                        self._status.async_set_updated_data(
                            MaroState.from_status(event.data)
                        )
                    elif isinstance(event, ProfilesEvent):
                        self._status.async_heard()
                        self._profiles.async_set_updated_data(event.data)
                    elif isinstance(event, Connected):
                        self._connected()
                    else:
                        self._status.async_stream_lost(event.error)
                return
            except (MaroAuthError, MaroCertificateError) as err:
                LOGGER.warning(
                    "%s refused the event stream: %s", self._config_entry.title, err
                )
                self._delete_refused_issue()
                self._status.async_locked_out(err)
                return
            except MaroError as err:
                # listen() retries connection and server errors itself.
                self._refused(err)
                await asyncio.sleep(STREAM_RETRY_SECONDS)

    def _connected(self) -> None:
        if self._status.reachability is Reachability.REFUSED:
            LOGGER.info("%s accepts the event stream again", self._config_entry.title)
            self._delete_refused_issue()
        self._status.async_stream_connected()

    def _refused(self, err: MaroError) -> None:
        if self._status.reachability in (
            Reachability.REFUSED,
            Reachability.LOCKED_OUT,
        ):
            LOGGER.debug(
                "%s still refuses the event stream: %s", self._config_entry.title, err
            )
            return
        if (
            isinstance(err, MaroResponseError)
            and err.status in STREAM_TRANSIENT_STATUSES
        ):
            # Like a lost stream: the status is kept for a while.
            self._status.async_stream_lost(err)
            return
        LOGGER.warning(
            "%s refused the event stream, retrying every %s seconds: %s",
            self._config_entry.title,
            STREAM_RETRY_SECONDS,
            err,
        )
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            self._refused_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="stream_refused",
            translation_placeholders={
                "name": self._config_entry.title,
                "error": str(err),
            },
        )
        self._status.async_stream_refused(err)

    @property
    def _refused_issue_id(self) -> str:
        return f"stream_refused_{self._config_entry.entry_id}"

    @callback
    def _delete_refused_issue(self) -> None:
        ir.async_delete_issue(self._hass, DOMAIN, self._refused_issue_id)
