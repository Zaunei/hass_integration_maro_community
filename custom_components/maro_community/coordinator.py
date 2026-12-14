"""Data update coordinators for the MARO Community integration.

By default, the machine's event stream (server-sent events) pushes every change
of the status and the profiles, and nothing is polled. A lost stream is
reconnected; the status keeps its value for OFFLINE_AFTER, then the machine is
asked once. While offline or unavailable, the machine is also asked at the
default status interval, as the stream reconnects slowly and may stay silent.

Alternatively, both are polled. The status changes often and is cheap, so it is polled frequently. The brew
profiles rarely change, so they are polled less often: profile changes made
from Home Assistant return the new profiles anyway, and they can be reloaded
on demand. Both intervals are options of the config entry.

A few failed polls keep the last data, so a single lost request does not make
the entities unavailable. A machine that does not answer at all is probably
switched off: the status keeps its last value for OFFLINE_AFTER, then becomes
"offline". A machine that does not answer when the integration starts is
"offline" right away.

While polling the status fails, the profiles are not polled; they are polled
again as soon as the status poll works.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime, timedelta

from maro_api import (
    Connected,
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroError,
    MaroUnreachableError,
    Profiles,
    ProfilesEvent,
    StatusEvent,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_PROFILES_INTERVAL,
    CONF_STATUS_INTERVAL,
    CONF_UPDATE_METHOD,
    DEFAULT_PROFILES_INTERVAL,
    DEFAULT_STATUS_INTERVAL,
    DEFAULT_UPDATE_METHOD,
    DOMAIN,
    LOGGER,
    OFFLINE_AFTER,
    STATUS_OFFLINE,
    STATUSES,
    TOLERATED_FAILED_POLLS,
    UPDATE_EVENTS,
)

type MaroConfigEntry = ConfigEntry[MaroRuntimeData]


def uses_events(config_entry: MaroConfigEntry) -> bool:
    """Return whether the event stream pushes the changes, instead of polling."""
    method = config_entry.options.get(CONF_UPDATE_METHOD, DEFAULT_UPDATE_METHOD)
    return bool(method == UPDATE_EVENTS)


@dataclass(frozen=True, slots=True)
class MaroRuntimeData:
    """The client and coordinators of a machine."""

    client: MaroClient
    status: MaroStatusCoordinator
    profiles: MaroProfilesCoordinator


class MaroCoordinator[T](DataUpdateCoordinator[T]):
    """Poll one endpoint of the machine."""

    config_entry: MaroConfigEntry
    interval_option: str
    default_interval: int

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
            update_interval=self.configured_interval(config_entry),
            always_update=False,
        )
        self.client = client
        self._failed_polls = 0

    def configured_interval(self, config_entry: MaroConfigEntry) -> timedelta | None:
        """Return the polling interval of the options; None disables polling."""
        if uses_events(config_entry):
            return None
        seconds = config_entry.options.get(self.interval_option, self.default_interval)
        return timedelta(seconds=seconds) if seconds > 0 else None

    @callback
    def async_set_updated_data(self, data: T) -> None:
        """Take the data an action returned: the machine answered."""
        self._poll_succeeded()
        super().async_set_updated_data(data)

    async def _async_fetch(self, call: Awaitable[T]) -> T:
        try:
            data = await call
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
            return self._poll_failed(err)
        self._poll_succeeded()
        return data

    def _poll_succeeded(self) -> None:
        self._failed_polls = 0

    def _poll_failed(self, err: MaroError) -> T:
        """Keep the last data for a few failed polls, then fail."""
        self._failed_polls += 1
        if self.data is not None and self._failed_polls <= TOLERATED_FAILED_POLLS:
            LOGGER.debug(
                "Poll %s of %s failed (%s/%s tolerated): %s",
                self.name,
                self.config_entry.title,
                self._failed_polls,
                TOLERATED_FAILED_POLLS,
                err,
            )
            return self.data
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err


class MaroStatusCoordinator(MaroCoordinator[str]):
    """Poll what the machine is doing."""

    interval_option = CONF_STATUS_INTERVAL
    default_interval = DEFAULT_STATUS_INTERVAL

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

    async def _async_update_data(self) -> str:
        status = await self._async_fetch(self._async_get_status())
        self._check_known(status)
        return status

    async def _async_get_status(self) -> str:
        return (await self.client.get_status()).status

    @callback
    def async_set_updated_data(self, data: str) -> None:
        """Take the status an action returned."""
        self._check_known(data)
        super().async_set_updated_data(data)

    def _check_known(self, status: str) -> None:
        if status in STATUSES or status == STATUS_OFFLINE:
            return
        if status not in self._unknown_logged:
            self._unknown_logged.add(status)
            LOGGER.warning("Unknown machine status %r, please report it", status)

    def _poll_succeeded(self) -> None:
        super()._poll_succeeded()
        self._stop_recovery()
        self._machine_answered()
        self._profiles.async_resume()

    def _machine_answered(self) -> None:
        if self._unreachable_since is not None:
            self._unreachable_since = None
            if self.data == STATUS_OFFLINE:
                LOGGER.info("%s is online again", self.config_entry.title)

    def _poll_failed(self, err: MaroError) -> str:
        """Consider a machine that does not answer for a while switched off."""
        self._profiles.async_pause()
        if not isinstance(err, MaroUnreachableError):
            # It answered, but not as expected.
            self._machine_answered()
            return super()._poll_failed(err)
        self._failed_polls = 0
        now = dt_util.utcnow()
        if self._unreachable_since is None:
            self._unreachable_since = now
        if self.data == STATUS_OFFLINE:
            return STATUS_OFFLINE
        if self.data is None:
            # Switched off already when the integration starts.
            self._start_recovery()
            LOGGER.info(
                "%s does not answer, considering it offline: %s",
                self.config_entry.title,
                err,
            )
            return STATUS_OFFLINE
        if now - self._unreachable_since >= OFFLINE_AFTER:
            LOGGER.info(
                "%s has not answered since %s, considering it offline: %s",
                self.config_entry.title,
                self._unreachable_since.isoformat(),
                err,
            )
            return STATUS_OFFLINE
        LOGGER.debug("%s does not answer: %s", self.config_entry.title, err)
        return self.data

    @callback
    def async_stream_connected(self) -> None:
        """The event stream is back; its first event is the current status."""
        self.async_cancel_stream_lost()

    @callback
    def async_stream_disconnected(self, err: MaroError | None) -> None:
        """Keep the status for a while, the stream reconnects meanwhile."""
        LOGGER.debug("Lost the events of %s: %s", self.config_entry.title, err)
        if self._unsub_stream_lost is not None or self.data == STATUS_OFFLINE:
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
        DataUpdateCoordinator.async_set_updated_data(self, STATUS_OFFLINE)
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
            self.async_set_updated_data(status.status)

    def _start_recovery(self) -> None:
        """Ask a machine that is offline or unavailable if it is back.

        The stream reconnects with a growing delay, and a machine that was
        switched on may not push its status right away.
        """
        if self._unsub_recovery is not None or self.update_interval is not None:
            return
        self._unsub_recovery = async_track_time_interval(
            self.hass,
            self._async_recover,
            timedelta(seconds=self.default_interval),
            cancel_on_shutdown=True,
        )

    def _stop_recovery(self) -> None:
        if self._unsub_recovery is not None:
            self._unsub_recovery()
            self._unsub_recovery = None

    async def _async_recover(self, _: datetime) -> None:
        if self.update_interval is not None:
            self._stop_recovery()
            return
        try:
            status = await self.client.get_status()
        except MaroError as err:
            LOGGER.debug("%s still does not answer: %s", self.config_entry.title, err)
            return
        if self._unsub_recovery is not None:
            self.async_set_updated_data(status.status)

    async def async_shutdown(self) -> None:
        """Stop waiting for the machine."""
        self._stop_recovery()
        self.async_cancel_stream_lost()
        await super().async_shutdown()


class MaroProfilesCoordinator(MaroCoordinator[Profiles]):
    """Poll the brew profiles, rarely or not at all."""

    interval_option = CONF_PROFILES_INTERVAL
    default_interval = DEFAULT_PROFILES_INTERVAL

    def __init__(
        self, hass: HomeAssistant, config_entry: MaroConfigEntry, client: MaroClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "profiles")
        self._paused = False
        # Whether the profiles were ever fetched, rather than the placeholder.
        self.fetched = False

    async def _async_update_data(self) -> Profiles:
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
        return await self._async_fetch(self.client.get_profiles())

    def _poll_failed(self, err: MaroError) -> Profiles:
        if self.data is None:
            # Do not fail the setup: the status works without the profiles,
            # which are polled again or reloaded with the button.
            LOGGER.warning(
                "Cannot fetch the profiles of %s: %s", self.config_entry.title, err
            )
            return Profiles(active=None, profiles=[])
        return super()._poll_failed(err)

    def _poll_succeeded(self) -> None:
        super()._poll_succeeded()
        if not self.fetched:
            self.fetched = True
            # The entities become available even if no profile exists, which
            # equals the placeholder and would not notify them.
            self.async_update_listeners()

    @callback
    def async_pause(self) -> None:
        """Skip the polls while the status poll does not work."""
        if self._paused:
            return
        self._paused = True
        LOGGER.debug("Pausing %s of %s", self.name, self.config_entry.title)

    @callback
    def async_resume(self) -> None:
        """Poll again, starting right away to catch up on missed changes."""
        if not self._paused:
            return
        self._paused = False
        LOGGER.debug("Resuming %s of %s", self.name, self.config_entry.title)
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), f"{self.name} resume"
        )


class MaroEventStream:
    """Follow the machine's event stream instead of polling."""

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
        self._config_entry.async_create_background_task(
            self._hass, self._async_listen(), f"{DOMAIN} events"
        )

    async def _async_listen(self) -> None:
        try:
            async for event in self._client.listen():
                if isinstance(event, StatusEvent):
                    self._status.async_set_updated_data(event.data.status)
                elif isinstance(event, ProfilesEvent):
                    self._profiles.async_set_updated_data(event.data)
                elif isinstance(event, Connected):
                    self._status.async_stream_connected()
                else:
                    self._status.async_stream_disconnected(event.error)
        except (MaroAuthError, MaroCertificateError) as err:
            LOGGER.warning(
                "%s refused the event stream: %s", self._config_entry.title, err
            )
            self._config_entry.async_start_reauth(self._hass)
        except MaroError as err:
            # An answer the stream cannot recover from, e.g. an older firmware
            # without events.
            LOGGER.error(
                "%s refused the event stream, switch to polling in the options: %s",
                self._config_entry.title,
                err,
            )
            self._status.async_cancel_stream_lost()
            self._status.async_set_update_error(
                UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="cannot_connect",
                    translation_placeholders={"error": str(err)},
                )
            )
