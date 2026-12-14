"""Config flow for the MARO Community integration.

The machine's certificate is fetched first. Unless signed by MARO, it is
shown to the user. Only after the user confirmed it, the API token is sent, over
a connection that trusts nothing but that certificate.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from ipaddress import ip_address
import re
from typing import Any

from maro_api import (
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroConnectionError,
    MaroError,
    async_fetch_certificate,
    certificate_info,
    parse_service,
)
import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_CERTIFICATE,
    CONF_MODEL,
    CONF_PROFILES_INTERVAL,
    CONF_STATUS_INTERVAL,
    CONF_UPDATE_METHOD,
    DEFAULT_MODEL,
    DEFAULT_PROFILES_INTERVAL,
    DEFAULT_STATUS_INTERVAL,
    DEFAULT_UPDATE_METHOD,
    DOMAIN,
    LOGGER,
    MANUFACTURER,
    MODELS,
    UPDATE_EVENTS,
    UPDATE_METHODS,
    UPDATE_POLLING,
)
from .tls import is_known_certificate, validate_certificate

_HOSTNAME_RE = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*")
HOST_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})
TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
INTERVAL_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=0, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="s"
    )
)
UPDATE_METHOD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_UPDATE_METHOD): SelectSelector(
            SelectSelectorConfig(
                options=UPDATE_METHODS,
                translation_key=CONF_UPDATE_METHOD,
                mode=SelectSelectorMode.LIST,
            )
        )
    }
)
POLLING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_STATUS_INTERVAL): INTERVAL_SELECTOR,
        vol.Required(CONF_PROFILES_INTERVAL): INTERVAL_SELECTOR,
    }
)


class MaroConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a MARO espresso machine."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MaroOptionsFlow:
        """Return the options flow."""
        return MaroOptionsFlow()

    def __init__(self) -> None:
        """Initialize the flow."""
        self._host: str | None = None
        self._certificate: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the machine's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = _normalize_host(user_input[CONF_HOST])
            except ValueError:
                errors = {CONF_HOST: "invalid_host"}
            else:
                self._async_abort_entries_match({CONF_HOST: host})
                if not (errors := await self._async_fetch_certificate(host)):
                    return await self._async_step_trust()

        return self._async_show_host_form("user", user_input, errors)

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Offer a machine announced in the network."""
        machine = parse_service(
            discovery_info.name,
            discovery_info.properties,
            discovery_info.host,
            discovery_info.port or 0,
        )
        if machine is None:
            return self.async_abort(reason="not_maro_device")

        hostname = discovery_info.hostname.rstrip(".")
        candidates = [hostname, machine.host] if hostname else [machine.host]

        await self.async_set_unique_id(machine.id)
        if (
            entry := self.hass.config_entries.async_entry_for_domain_unique_id(
                self.handler, machine.id
            )
        ) and entry.data.get(CONF_HOST) in candidates:
            return self.async_abort(reason="already_configured")
        for candidate in candidates:
            self._async_abort_entries_match({CONF_HOST: candidate})
        errors: dict[str, str] = {}
        for candidate in candidates:
            if not (errors := await self._async_fetch_certificate(candidate)):
                break
        if errors:
            return self.async_abort(reason="cannot_connect")
        self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})

        self.context["title_placeholders"] = {"name": machine.id}
        return await self._async_step_trust()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the machine's address or trust a new certificate."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = _normalize_host(user_input[CONF_HOST])
            except ValueError:
                errors = {CONF_HOST: "invalid_host"}
            else:
                if host != entry.data[CONF_HOST]:
                    self._async_abort_entries_match({CONF_HOST: host})
                if not (errors := await self._async_fetch_certificate(host)):
                    return await self._async_step_trust()

        return self._async_show_host_form(
            "reconfigure", user_input or entry.data, errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start when the token or the certificate is no longer accepted."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain the reauth, then fetch the machine's current certificate."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = self._get_reauth_entry().data[CONF_HOST]
            if not (errors := await self._async_fetch_certificate(host)):
                return await self._async_step_trust()

        return self._async_show_reauth_form(errors)

    def _async_show_host_form(
        self, step_id: str, values: Mapping[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(HOST_SCHEMA, values),  # type: ignore[arg-type]
            errors=errors,
        )

    def _async_show_reauth_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={
                CONF_HOST: self._get_reauth_entry().data[CONF_HOST]
            },
            errors=errors,
        )

    def _async_show_start_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Go back to the first step, which fetches the certificate again."""
        if self.source == SOURCE_REAUTH:
            return self._async_show_reauth_form(errors)
        step_id = "reconfigure" if self.source == SOURCE_RECONFIGURE else "user"
        return self._async_show_host_form(step_id, {CONF_HOST: self._host}, errors)

    async def _async_step_trust(self) -> ConfigFlowResult:
        """Skip confirmation for certificates signed by MARO."""
        assert self._certificate is not None
        if is_known_certificate(self._certificate):
            return await self.async_step_token()
        return await self.async_step_certificate()

    async def async_step_token(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API token for a machine with a MARO certificate."""
        return await self._async_step_credentials("token", user_input)

    async def async_step_certificate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the certificate to trust and ask for the API token."""
        return await self._async_step_credentials("certificate", user_input)

    async def _async_step_credentials(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        assert self._host is not None
        assert self._certificate is not None
        errors: dict[str, str] = {}

        previous = self._previous_entry_data()
        # Reconfiguring may keep the token.
        token_required = previous is None or self.source == SOURCE_REAUTH

        if user_input is not None:
            token = user_input.get(CONF_TOKEN) or ""
            if not token and not token_required:
                token = (previous or {}).get(CONF_TOKEN, "")
            if not token:
                errors = {"base": "invalid_auth"}
            else:
                errors = await self._async_validate(
                    self._host, token, self._certificate
                )
            if errors.get("base") == "certificate_mismatch":
                # Trusting the certificate shown would never work.
                return self._async_show_start_form(errors)
            if not errors:
                data = {
                    CONF_HOST: self._host,
                    CONF_TOKEN: token,
                    CONF_CERTIFICATE: self._certificate,
                }
                if self.source == SOURCE_REAUTH:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(), data_updates=data
                    )
                if self.source == SOURCE_RECONFIGURE:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(), data_updates=data
                    )
                return self.async_create_entry(
                    title=f"{MANUFACTURER} {MODELS[DEFAULT_MODEL]}",
                    data={**data, CONF_MODEL: DEFAULT_MODEL},
                )
        elif (
            step_id == "certificate"
            and previous is not None
            and not _same_certificate(previous[CONF_CERTIFICATE], self._certificate)
        ):
            errors["base"] = "certificate_changed"

        placeholders = {CONF_HOST: self._host}
        if step_id == "certificate":
            info = certificate_info(self._certificate)
            placeholders |= {
                "subject": info.subject,
                "issuer": info.issuer,
                "not_before": info.not_before.date().isoformat(),
                "not_after": info.not_after.date().isoformat(),
                "fingerprint": info.fingerprint,
            }
        token_key = vol.Required if token_required else vol.Optional
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({token_key(CONF_TOKEN): TOKEN_SELECTOR}),  # type: ignore[arg-type]
            description_placeholders=placeholders,
            errors=errors,
        )

    def _previous_entry_data(self) -> Mapping[str, Any] | None:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry().data
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry().data
        return None

    async def _async_fetch_certificate(self, host: str) -> dict[str, str]:
        """Fetch and check the certificate the machine presents."""
        try:
            pem = await async_fetch_certificate(host)
            validate_certificate(certificate_info(pem))
        except MaroConnectionError as err:
            LOGGER.debug("Cannot fetch the certificate of %s: %s", host, err)
            return {"base": "cannot_connect"}
        except MaroCertificateError as err:
            LOGGER.warning("The certificate of %s is not usable: %s", host, err)
            return {"base": "invalid_certificate"}

        self._host = host
        self._certificate = pem
        return {}

    async def _async_validate(
        self, host: str, token: str, certificate: str
    ) -> dict[str, str]:
        """Check the token over a connection trusting only the certificate."""
        client = MaroClient(
            host,
            token,
            session=async_get_clientsession(self.hass),
            ca_cert=certificate,
        )
        try:
            await client.get_status()
        except MaroAuthError:
            return {CONF_TOKEN: "invalid_auth"}
        except MaroCertificateError as err:
            LOGGER.warning("The certificate of %s changed meanwhile: %s", host, err)
            return {"base": "certificate_mismatch"}
        except MaroError as err:
            LOGGER.debug("Cannot connect to %s: %s", host, err)
            return {"base": "cannot_connect"}
        return {}


class MaroOptionsFlow(OptionsFlowWithReload):
    """Choose events or polling; the entry reloads with the options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how the machine's changes reach Home Assistant."""
        if user_input is not None:
            if user_input[CONF_UPDATE_METHOD] == UPDATE_POLLING:
                return await self.async_step_polling()
            # Keep the intervals for switching back to polling.
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_UPDATE_METHOD: UPDATE_EVENTS}
            )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                UPDATE_METHOD_SCHEMA,  # type: ignore[arg-type]
                {
                    CONF_UPDATE_METHOD: self.config_entry.options.get(
                        CONF_UPDATE_METHOD, DEFAULT_UPDATE_METHOD
                    )
                },
            ),
        )

    async def async_step_polling(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the polling intervals in seconds; 0 disables polling."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_UPDATE_METHOD: UPDATE_POLLING,
                    **{key: int(value) for key, value in user_input.items()},
                }
            )

        return self.async_show_form(
            step_id="polling",
            data_schema=self.add_suggested_values_to_schema(
                POLLING_SCHEMA,  # type: ignore[arg-type]
                {
                    CONF_STATUS_INTERVAL: DEFAULT_STATUS_INTERVAL,
                    CONF_PROFILES_INTERVAL: DEFAULT_PROFILES_INTERVAL,
                    **{
                        key: value
                        for key, value in self.config_entry.options.items()
                        if key != CONF_UPDATE_METHOD
                    },
                },
            ),
        )


def _normalize_host(host: str) -> str:
    """Return the canonical form of an IP address or host name.

    Raises ValueError for anything else, e.g. a URL, a port or a path.
    """
    host = host.strip()
    with suppress(ValueError):
        return str(ip_address(host.removeprefix("[").removesuffix("]")))
    host = host.lower().removesuffix(".")
    if len(host) > 253 or not _HOSTNAME_RE.fullmatch(host):
        raise ValueError(f"Invalid host: {host}")
    return host


def _same_certificate(first: str, second: str) -> bool:
    return certificate_info(first).fingerprint == certificate_info(second).fingerprint
