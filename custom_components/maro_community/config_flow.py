"""Config flow for the MARO Community integration.

The machine is contacted first. Unless MARO signed the certificate it presents,
that is shown to the user together with the field for the API token, so entering
the token confirms the certificate.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from ipaddress import ip_address
import re
from typing import Any

from maro_api import parse_service
import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_CERTIFICATE,
    CONF_MODEL,
    DEFAULT_MODEL,
    DOMAIN,
    MANUFACTURER,
    MODELS,
)
from .recognition import (
    Accepted,
    Discovery,
    Moved,
    Refusal,
    is_address_taken,
    recognise_answering,
    recognise_discovered,
)
from .trust import ContactedMachine, Problem, TrustError, async_contact

_HOSTNAME_RE = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*")
HOST_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})
TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

_FORM_ERRORS = {
    Problem.CANNOT_CONNECT: {"base": "cannot_connect"},
    Problem.INVALID_CERTIFICATE: {"base": "invalid_certificate"},
    Problem.CERTIFICATE_CHANGED: {"base": "certificate_mismatch"},
    Problem.TOKEN_REJECTED: {CONF_TOKEN: "invalid_auth"},
}


class MaroConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a MARO espresso machine."""

    VERSION = 1

    # Set by _async_step_trust, before any step that needs it.
    _machine: ContactedMachine

    def __init__(self) -> None:
        """Initialize the flow."""
        self._announced_name: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the machine's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # A discovery also ends up here if the certificate changed meanwhile, but
            # the machine at the address the user enters may be another one.
            self._announced_name = None
            try:
                host = _normalize_host(user_input[CONF_HOST])
            except ValueError:
                errors = {CONF_HOST: "invalid_host"}
            else:
                if is_address_taken(self._all_entries(), host):
                    return self.async_abort(reason="already_configured")
                try:
                    return await self._async_step_trust(await async_contact(host))
                except TrustError as err:
                    errors = _form_errors(err)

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
        addresses = [hostname, machine.host] if hostname else [machine.host]

        # The name as it was announced, even if it was renamed: Home Assistant uses
        # it to tell waiting and ignored discoveries apart.
        await self.async_set_unique_id(machine.id)
        self._announced_name = machine.id
        found = recognise_discovered(self._all_entries(), machine.id, *addresses)
        if found is Discovery.NOTHING_TO_DO:
            return self.async_abort(reason="already_configured")
        try:
            contacted = await async_contact(*addresses)
        except TrustError:
            return self.async_abort(reason="cannot_connect")
        if isinstance(found, Moved):
            # Unlike _abort_if_unique_id_configured, this also reloads an entry that
            # failed to start, e.g. because another machine got its old address.
            return self.async_update_reload_and_abort(
                found.entry,
                data_updates={CONF_HOST: contacted.address},
                reason="already_configured",
            )

        self.context["title_placeholders"] = {"name": machine.id}
        return await self._async_step_trust(contacted)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the machine's address or trust the certificate it presents now."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = _normalize_host(user_input[CONF_HOST])
            except ValueError:
                errors = {CONF_HOST: "invalid_host"}
            else:
                if is_address_taken(self._all_entries(), host, updating=entry):
                    return self.async_abort(reason="already_configured")
                try:
                    return await self._async_step_trust(await async_contact(host))
                except TrustError as err:
                    errors = _form_errors(err)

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
            try:
                return await self._async_step_trust(await async_contact(host))
            except TrustError as err:
                errors = _form_errors(err)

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
        """Go back to the first step, which contacts the machine again."""
        if self.source == SOURCE_REAUTH:
            return self._async_show_reauth_form(errors)
        step_id = "reconfigure" if self.source == SOURCE_RECONFIGURE else "user"
        return self._async_show_host_form(
            step_id, {CONF_HOST: self._machine.address}, errors
        )

    async def _async_step_trust(self, machine: ContactedMachine) -> ConfigFlowResult:
        """Skip confirmation for certificates signed by MARO."""
        self._machine = machine
        if machine.needs_confirmation:
            return await self.async_step_certificate()
        return await self.async_step_token()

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
        machine = self._machine
        errors: dict[str, str] = {}

        previous = self._previous_entry()
        # Reconfiguring may keep the token.
        token_required = previous is None or self.source == SOURCE_REAUTH

        if user_input is not None:
            token = user_input.get(CONF_TOKEN) or ""
            if not token and previous is not None and not token_required:
                token = previous.data[CONF_TOKEN]
            if not token:
                errors = {"base": "invalid_auth"}
            else:
                try:
                    reported_id = await machine.async_try_token(self.hass, token)
                except TrustError as err:
                    errors = _form_errors(err)
                    if err.problem is Problem.CERTIFICATE_CHANGED:
                        # Trusting the certificate shown would never work.
                        return self._async_show_start_form(errors)
            if not errors:
                await self._async_ensure_expected_machine(machine.address, reported_id)
                data = {
                    CONF_HOST: machine.address,
                    CONF_TOKEN: token,
                    CONF_CERTIFICATE: machine.certificate,
                }
                if previous is not None:
                    return self.async_update_reload_and_abort(
                        previous, data_updates=data
                    )
                return self.async_create_entry(
                    title=f"{MANUFACTURER} {MODELS[DEFAULT_MODEL]}",
                    data={**data, CONF_MODEL: DEFAULT_MODEL},
                )
        elif (
            step_id == "certificate"
            and previous is not None
            and not machine.presents(previous.data[CONF_CERTIFICATE])
        ):
            errors["base"] = "certificate_changed"

        placeholders = {CONF_HOST: machine.address}
        if step_id == "certificate":
            info = machine.info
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

    def _previous_entry(self) -> ConfigEntry | None:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    def _all_entries(self) -> list[ConfigEntry]:
        """Return all entries; recognition decides which ones count."""
        return self._async_current_entries(include_ignore=True)

    async def _async_ensure_expected_machine(
        self, address: str, reported_id: str | None
    ) -> None:
        """Abort if this is not the expected machine, or if it has another entry."""
        previous = self._previous_entry()
        match recognise_answering(
            self._all_entries(),
            address,
            reported_id=reported_id,
            announced_name=self._announced_name,
            updating=previous,
        ):
            case Refusal.DIFFERENT_MACHINE:
                raise AbortFlow("unique_id_mismatch")
            case Refusal.ALREADY_CONFIGURED:
                raise AbortFlow("already_configured")
            case Accepted(machine_id) if previous is None:
                # The discovery of the same machine may still be waiting for the
                # user. Home Assistant ends it once the entry is created.
                await self.async_set_unique_id(machine_id, raise_on_progress=False)


def _form_errors(err: TrustError) -> dict[str, str]:
    """Return what the form shows, and at which field."""
    return dict(_FORM_ERRORS[err.problem])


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
