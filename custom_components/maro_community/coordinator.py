"""Data update coordinators for the MARO Community integration.

The machine's event stream (server-sent events) pushes every change of the
status and the profiles. A lost stream is reconnected; the status keeps its
value for OFFLINE_AFTER, then the machine is asked once: it becomes "offline" if
it does not answer at all, or unavailable if it answers badly. The stream only
reports the first error of an outage, so it cannot tell which one it is.
While the status is offline or unavailable, the machine is also asked at the
status interval, as the stream reconnects slowly and may stay silent.

If the machine refuses the stream, the entities are unavailable and a repair
issue is shown until the stream is accepted again, which is retried every
STREAM_RETRY_SECONDS. A refusal that is only temporary, e.g. too many requests,
is handled like a lost stream.

Refreshes on demand, e.g. with update_entity, ask the machine directly. A few
failed ones keep the last data, so a single lost request does not make the
entities unavailable.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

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
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    LOGGER,
    OFFLINE_AFTER,
    STATUS_INTERVAL,
    STATUS_OFFLINE,
    STATUSES,
    STREAM_RETRY_SECONDS,
    STREAM_TRANSIENT_STATUSES,
    TOLERATED_FAILED_REFRESHES,
)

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
        self._failed_fetches = 0
        # The machine refuses the event stream, so the data cannot be trusted
        # to follow the machine until it accepts the stream again.
        self.stream_refused = False

    @callback
    def async_set_updated_data(self, data: T) -> None:
        """Take data the machine pushed or an action returned."""
        if self.stream_refused:
            LOGGER.debug(
                "Ignoring %s of %s while the event stream is refused",
                self.name,
                self.config_entry.title,
            )
            return
        self._fetch_succeeded()
        super().async_set_updated_data(data)

    @callback
    def async_stream_refused(self) -> None:
        """Stay unavailable until the machine accepts the event stream again."""
        self.stream_refused = True
        self.async_set_update_error(_stream_refused_error())

    def _check_stream(self) -> None:
        if self.stream_refused:
            raise _stream_refused_error()

    async def _async_fetch(self, fetch: Callable[[], Awaitable[T]]) -> T:
        self._check_stream()
        try:
            data = await fetch()
        except MaroAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except MaroCertificateError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="certificate_mismatch",
                translation_placeholders={"error": str(err)},
            ) from err
        except MaroError as err:
            # A refusal during the request must also block fresh or cached data.
            self._check_stream()
            return self._fetch_failed(err)
        self._check_stream()
        self._fetch_succeeded()
        return data

    def _fetch_succeeded(self) -> None:
        self._failed_fetches = 0

    def _fetch_failed(self, err: MaroError) -> T:
        """Keep the last data for a few failed refreshes, then fail."""
        self._failed_fetches += 1
        if self.data is not None and self._failed_fetches <= TOLERATED_FAILED_REFRESHES:
            LOGGER.debug(
                "Refreshing %s of %s failed (%s/%s tolerated): %s",
                self.name,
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


def _stream_refused_error() -> UpdateFailed:
    return UpdateFailed(translation_domain=DOMAIN, translation_key="stream_refused")


class MaroStatusCoordinator(MaroCoordinator[MaroState]):
    """Track what the machine is doing."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        client: MaroClient,
        profiles: MaroProfilesCoordinator,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "status")
        self._profiles = profiles
        self._unreachable_since: datetime | None = None
        self._unknown_logged: set[str] = set()
        self._unsub_stream_lost: CALLBACK_TYPE | None = None
        self._probe: asyncio.Task[None] | None = None
        self._unsub_recovery: CALLBACK_TYPE | None = None

    async def _async_update_data(self) -> MaroState:
        state = await self._async_fetch(self._async_get_state)
        self._check_known(state.status)
        return state

    async def _async_get_state(self) -> MaroState:
        return MaroState.from_status(await self.client.get_status())

    @callback
    def async_set_updated_data(self, data: MaroState) -> None:
        """Take the status the machine pushed or an action returned."""
        self._check_known(data.status)
        super().async_set_updated_data(data)

    def _check_known(self, status: str) -> None:
        if status in STATUSES or status == STATUS_OFFLINE:
            return
        if status not in self._unknown_logged:
            self._unknown_logged.add(status)
            LOGGER.warning("Unknown machine status %r, please report it", status)

    @property
    def offline(self) -> bool:
        """Whether the machine is known to be offline or unavailable.

        It either does not answer at all (offline), or its answers cannot be
        trusted (unavailable). Entities report this state instead of trying
        actions on the machine or asking the user to just try again.
        """
        return self.data == OFFLINE or not self.last_update_success

    def _fetch_succeeded(self) -> None:
        super()._fetch_succeeded()
        self._stop_recovery()
        self._machine_answered()
        self._profiles.async_resume()

    def _machine_answered(self) -> None:
        if self._unreachable_since is not None:
            self._unreachable_since = None
            if self.data == OFFLINE:
                LOGGER.info("%s is online again", self.config_entry.title)

    def _fetch_failed(self, err: MaroError) -> MaroState:
        """Consider a machine that does not answer for a while switched off."""
        self._profiles.async_pause()
        if not isinstance(err, MaroUnreachableError):
            # It answered, but not as expected.
            self._machine_answered()
            return super()._fetch_failed(err)
        self._failed_fetches = 0
        now = dt_util.utcnow()
        if self._unreachable_since is None:
            self._unreachable_since = now
        if self.data == OFFLINE:
            return OFFLINE
        if self.data is None:
            # Switched off already when the integration starts.
            self._start_recovery()
            LOGGER.info(
                "%s does not answer, considering it offline: %s",
                self.config_entry.title,
                err,
            )
            return OFFLINE
        if now - self._unreachable_since >= OFFLINE_AFTER:
            LOGGER.info(
                "%s has not answered since %s, considering it offline: %s",
                self.config_entry.title,
                self._unreachable_since.isoformat(),
                err,
            )
            return OFFLINE
        LOGGER.debug("%s does not answer: %s", self.config_entry.title, err)
        return self.data

    @callback
    def async_stream_connected(self) -> None:
        """The event stream is back; its first event is the current status."""
        self.async_cancel_stream_lost()
        self.stream_refused = False
        self._profiles.stream_refused = False

    @callback
    def async_stream_refused(self) -> None:
        """Stop waiting for the machine, the stream is retried instead."""
        self.async_cancel_stream_lost()
        self._stop_recovery()
        self._profiles.async_pause()
        super().async_stream_refused()
        self._profiles.async_stream_refused()

    @callback
    def async_stream_disconnected(self, err: MaroError | None) -> None:
        """Keep the status for a while, the stream reconnects meanwhile."""
        if self.stream_refused:
            return
        LOGGER.debug("Lost the events of %s: %s", self.config_entry.title, err)
        if self._unsub_stream_lost is not None or self.data == OFFLINE:
            return
        if err is None or isinstance(err, MaroUnreachableError):
            self._unreachable_since = dt_util.utcnow()

        @callback
        def stream_lost(_: datetime) -> None:
            self._unsub_stream_lost = None
            self._stream_lost(err)

        self._unsub_stream_lost = async_call_later(
            self.hass, OFFLINE_AFTER, stream_lost
        )

    @callback
    def async_cancel_stream_lost(self) -> None:
        """Stop waiting for a lost event stream."""
        if self._unsub_stream_lost is not None:
            self._unsub_stream_lost()
            self._unsub_stream_lost = None
        if self._probe is not None:
            self._probe.cancel()
            self._probe = None

    def _stream_lost(self, err: MaroError | None) -> None:
        if err is None or isinstance(err, MaroUnreachableError):
            self._set_offline(err)
            return
        # The stream only reports the first error of an outage, which may be a
        # broken connection rather than a switched off machine. Ask the machine.
        self._probe = self.config_entry.async_create_background_task(
            self.hass, self._async_probe(), f"{self.name} probe"
        )

    def _set_offline(self, err: MaroError | None) -> None:
        LOGGER.info(
            "%s has not answered since %s, considering it offline: %s",
            self.config_entry.title,
            self._unreachable_since.isoformat() if self._unreachable_since else "",
            err,
        )
        # Not an answer of the machine, so not counted as one.
        DataUpdateCoordinator.async_set_updated_data(self, OFFLINE)
        self._profiles.async_pause()
        self._start_recovery()

    async def _async_probe(self) -> None:
        """Tell a machine that does not answer from one that answers badly."""
        try:
            status = await self.client.get_status()
        except MaroUnreachableError as probe_err:
            self._set_offline(probe_err)
        except MaroError as probe_err:
            self._profiles.async_pause()
            self._start_recovery()
            self.async_set_update_error(
                UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="cannot_connect",
                    translation_placeholders={"error": str(probe_err)},
                )
            )
        else:
            self.async_set_updated_data(MaroState.from_status(status))

    def _start_recovery(self) -> None:
        """Ask a machine that is offline or unavailable if it is back.

        The stream reconnects with a growing delay, and a machine that was
        switched on may not push its status right away.
        """
        if self._unsub_recovery is not None:
            return
        self._unsub_recovery = async_track_time_interval(
            self.hass,
            self._async_recover,
            timedelta(seconds=STATUS_INTERVAL),
            cancel_on_shutdown=True,
        )

    def _stop_recovery(self) -> None:
        if self._unsub_recovery is not None:
            self._unsub_recovery()
            self._unsub_recovery = None

    async def _async_recover(self, _: datetime) -> None:
        try:
            status = await self.client.get_status()
        except MaroError as err:
            LOGGER.debug("%s still does not answer: %s", self.config_entry.title, err)
            return
        if self._unsub_recovery is not None:
            self.async_set_updated_data(MaroState.from_status(status))

    async def async_shutdown(self) -> None:
        """Stop waiting for the machine."""
        self._stop_recovery()
        self.async_cancel_stream_lost()
        await super().async_shutdown()


class MaroProfilesCoordinator(MaroCoordinator[Profiles]):
    """Track the brew profiles."""

    def __init__(
        self, hass: HomeAssistant, config_entry: MaroConfigEntry, client: MaroClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "profiles")
        self._paused = False
        # Whether the profiles were ever fetched, rather than the placeholder.
        self.fetched = False

    async def _async_update_data(self) -> Profiles:
        self._check_stream()
        if self._paused:
            # The machine does not answer the status, do not ask it for more.
            if self.data is None:
                # It was switched off when the integration started.
                return Profiles(active=None, profiles=[])
            if not self.last_update_success:
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="profiles_paused"
                )
            return self.data
        return await self._async_fetch(self.client.get_profiles)

    def _fetch_failed(self, err: MaroError) -> Profiles:
        if self.data is None:
            # Do not fail the setup: the status works without the profiles,
            # which the event stream pushes once it is connected.
            LOGGER.warning(
                "Cannot fetch the profiles of %s: %s", self.config_entry.title, err
            )
            return Profiles(active=None, profiles=[])
        return super()._fetch_failed(err)

    def _fetch_succeeded(self) -> None:
        super()._fetch_succeeded()
        if not self.fetched:
            self.fetched = True
            # The entities become available even if no profile exists, which
            # equals the placeholder and would not notify them.
            self.async_update_listeners()

    @callback
    def async_pause(self) -> None:
        """Skip profile requests while the machine is unreachable."""
        if self._paused:
            return
        self._paused = True
        LOGGER.debug("Pausing %s of %s", self.name, self.config_entry.title)

    @callback
    def async_resume(self) -> None:
        """Refresh once to catch up on missed changes."""
        if not self._paused:
            return
        self._paused = False
        LOGGER.debug("Resuming %s of %s", self.name, self.config_entry.title)
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), f"{self.name} resume"
        )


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
        self._config_entry.async_on_unload(self._status.async_cancel_stream_lost)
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
                        self._profiles.async_set_updated_data(event.data)
                    elif isinstance(event, Connected):
                        self._connected()
                    else:
                        self._status.async_stream_disconnected(event.error)
                return
            except (MaroAuthError, MaroCertificateError) as err:
                LOGGER.warning(
                    "%s refused the event stream: %s", self._config_entry.title, err
                )
                self._config_entry.async_start_reauth(self._hass)
                return
            except MaroError as err:
                # listen() retries connection and server errors itself.
                self._refused(err)
                await asyncio.sleep(STREAM_RETRY_SECONDS)

    def _connected(self) -> None:
        if self._status.stream_refused:
            LOGGER.info("%s accepts the event stream again", self._config_entry.title)
            self._delete_refused_issue()
        self._status.async_stream_connected()

    def _refused(self, err: MaroError) -> None:
        if self._status.stream_refused:
            LOGGER.debug(
                "%s still refuses the event stream: %s", self._config_entry.title, err
            )
            return
        if (
            isinstance(err, MaroResponseError)
            and err.status in STREAM_TRANSIENT_STATUSES
        ):
            # Like a lost stream: the status is kept for a while.
            self._status.async_stream_disconnected(err)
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
        self._status.async_stream_refused()

    @property
    def _refused_issue_id(self) -> str:
        return f"stream_refused_{self._config_entry.entry_id}"

    @callback
    def _delete_refused_issue(self) -> None:
        ir.async_delete_issue(self._hass, DOMAIN, self._refused_issue_id)
