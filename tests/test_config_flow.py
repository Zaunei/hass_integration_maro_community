"""Tests of the config flow."""

from __future__ import annotations

from collections.abc import Generator
from ipaddress import ip_address
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from maro_api import (
    SERVICE_TYPE,
    Info,
    MaroAuthError,
    MaroClient,
    MaroConnectionError,
    MaroError,
    MaroUnreachableError,
    certificate_info,
)
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community import config_flow
from custom_components.maro_community.config_flow import _normalize_host
from custom_components.maro_community.const import (
    CONF_CERTIFICATE,
    CONF_MODEL,
    DOMAIN,
    MODEL_1,
)
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .certs import ServerCertificate, create_server_certificate
from .fake_maro import TOKEN, FakeMaro


async def test_user_flow(hass: HomeAssistant, maro: FakeMaro, maro_port: int) -> None:
    """Set up a machine: address, confirm certificate and token."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 127.0.0.1 "}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["errors"] == {}
    placeholders = result["description_placeholders"]
    assert (
        placeholders["fingerprint"]
        == certificate_info(maro.certificate.cert_pem).fingerprint
    )
    assert placeholders["subject"] == "CN=MARO Model 1 REST API"
    assert placeholders["issuer"] == "CN=MARO Root CA"
    # Nothing, in particular no token, was sent before the confirmation.
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "MARO Model 1"
    assert result["data"] == {
        CONF_HOST: "127.0.0.1",
        CONF_TOKEN: TOKEN,
        CONF_CERTIFICATE: maro.certificate.cert_pem,
        CONF_MODEL: MODEL_1,
    }
    # The ID the machine reports ties the entry to it.
    assert result["result"].unique_id == "maro-1234"
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


async def test_user_flow_known_certificate(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Skip confirmation for a certificate signed by the trusted root."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch("custom_components.maro_community.tls.ROOT_CA", maro.certificate.ca_pem):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert result["errors"] == {}
    assert result["description_placeholders"] == {CONF_HOST: "127.0.0.1"}
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: "wrong"}
    )
    assert result["step_id"] == "token"
    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CERTIFICATE] == maro.certificate.cert_pem


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Show an error when the machine is not reachable."""
    await maro.stop()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    "server_certificate", [create_server_certificate(dns_names=("localhost",))]
)
async def test_user_flow_invalid_certificate(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Refuse a certificate that is not issued for maro-api."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_certificate"}


def _add_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    machine_id: str | None,
    address: str,
) -> MockConfigEntry:
    """Add an entry with this ID and address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{machine_id} at {address}",
        data={**config_entry.data, CONF_HOST: address},
        unique_id=machine_id,
    )
    entry.add_to_hass(hass)
    return entry


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Abort when the address is already configured."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_machine_already_configured(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    certificate: ServerCertificate,
) -> None:
    """Refuse a second setup of a machine known under another address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MARO Model 1",
        data={
            CONF_HOST: "192.0.2.50",
            CONF_TOKEN: TOKEN,
            CONF_CERTIFICATE: certificate.cert_pem,
            CONF_MODEL: MODEL_1,
        },
        unique_id="maro-1234",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("maro_port")
async def test_user_flow_entry_added_meanwhile(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Notice an entry that is added while the machine is asked for its ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    get_info = MaroClient.get_info

    async def add_entry(client: MaroClient) -> Info:
        _add_entry(hass, config_entry, "maro-1234", "192.0.2.50")
        return await get_info(client)

    with patch.object(MaroClient, "get_info", add_entry):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TOKEN: TOKEN}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_machine_id_unavailable(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Set up a machine that cannot be asked for its ID, without one."""
    maro.machine_id = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None
    assert "Cannot ask 127.0.0.1 for its ID" in caplog.text


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize(
    ("machine_id", "added"),
    [("maro-1234", True), (None, False)],
    ids=["new machine", "machine cannot be asked"],
)
async def test_user_flow_address_of_other(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    machine_id: str | None,
    added: bool,
) -> None:
    """Add a machine at the address of another one, if its ID proves it is new."""
    maro.machine_id = machine_id
    _add_entry(hass, config_entry, "maro-9999", "127.0.0.1")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    if added:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["result"].unique_id == machine_id
    else:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"


async def test_user_flow_ignored(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Add a machine by hand although its discovery was ignored."""
    MockConfigEntry(
        domain=DOMAIN, unique_id="maro-1234", source=SOURCE_IGNORE
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert hass.config_entries.async_entries(DOMAIN) == [result["result"]]


async def test_user_flow_certificate_replaced(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    other_certificate: ServerCertificate,
) -> None:
    """Fetch the certificate again when it changed after it was shown."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"

    await maro.replace_certificate(other_certificate)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "certificate_mismatch"}
    schema = result["data_schema"].schema
    assert [key.description["suggested_value"] for key in schema] == ["127.0.0.1"]
    # The token was not sent to the certificate nobody confirmed.
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"
    assert (
        result["description_placeholders"]["fingerprint"]
        == certificate_info(other_certificate.cert_pem).fingerprint
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CERTIFICATE] == other_certificate.cert_pem


async def test_reauth_certificate_replaced(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
    other_certificate: ServerCertificate,
) -> None:
    """Go back to the start of the reauth when the certificate changed meanwhile."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "certificate"

    await maro.replace_certificate(other_certificate)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "certificate_mismatch"}


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        (" 192.168.1.50 ", "192.168.1.50"),
        ("FE80:0::0001", "fe80::1"),
        ("[fe80::1]", "fe80::1"),
        ("Maro.Local", "maro.local"),
    ],
)
def test_normalize_host(host: str, expected: str) -> None:
    """Store addresses in one form, so duplicates are found."""
    assert _normalize_host(host) == expected


async def test_reauth_new_certificate(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    other_certificate: ServerCertificate,
) -> None:
    """A changed certificate triggers a reauth to trust the new one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TOKEN: TOKEN,
            CONF_CERTIFICATE: other_certificate.cert_pem,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert maro.requests == []

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["errors"] == {"base": "certificate_changed"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data[CONF_CERTIFICATE] == maro.certificate.cert_pem
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_new_token(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """A rejected token triggers a reauth asking for a new one."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_TOKEN: "old"}
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    result = config_entry.async_get_active_flows(hass, {"reauth"})
    flow_id = next(iter(result))["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "certificate"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_TOKEN] == TOKEN


async def test_reauth_cannot_connect(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Offer a retry when the machine is unreachable during reauth."""
    config_entry.add_to_hass(hass)
    await maro.stop()
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {}
    assert result["description_placeholders"][CONF_HOST] == "127.0.0.1"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    await maro.start()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "certificate"


async def test_reconfigure_keeps_token(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Reconfigure the address and keep the token."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_HOST: "localhost"}
    )
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_HOST] == "127.0.0.1"
    assert config_entry.data[CONF_TOKEN] == TOKEN
    await hass.async_block_till_done()


async def test_reconfigure_loaded_entry(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reload a running entry after reconfiguring it."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data is not runtime
    assert "update listener" not in caplog.text


async def test_reauth_empty_token(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """An empty token on reauth does not fall back to the rejected one."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "certificate"

    maro.requests.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: ""}
    )
    assert result["step_id"] == "certificate"
    assert result["errors"] == {"base": "invalid_auth"}
    assert maro.requests == []


async def _update_entry(
    hass: HomeAssistant, entry: MockConfigEntry, source: str
) -> ConfigFlowResult:
    """Reauthenticate or reconfigure the entry with a valid token."""
    if source == SOURCE_REAUTH:
        result = await entry.start_reauth_flow(hass)
        user_input = {}
    else:
        result = await entry.start_reconfigure_flow(hass)
        user_input = {CONF_HOST: "127.0.0.1"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["step_id"] == "certificate"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    return result


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
async def test_update_refuses_different_machine(
    hass: HomeAssistant, config_entry: MockConfigEntry, source: str
) -> None:
    """Leave the entry unchanged when another machine answers."""
    config_entry.add_to_hass(hass)
    data = {**config_entry.data, CONF_TOKEN: "old"}
    hass.config_entries.async_update_entry(
        config_entry, data=data, unique_id="maro-9999"
    )
    result = await _update_entry(hass, config_entry, source)
    assert result["reason"] == "unique_id_mismatch"
    assert config_entry.data == data
    assert config_entry.unique_id == "maro-9999"


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
@pytest.mark.parametrize(
    "ids",
    [("maro-1234", "maro-1234"), (None, "maro-1234"), ("maro-1234", None)],
    ids=["same", "entry without ID", "machine cannot be asked"],
)
async def test_update_accepts_machine(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    source: str,
    ids: tuple[str | None, str | None],
) -> None:
    """Update the entry unless the machine is known to be a different one."""
    unique_id, maro.machine_id = ids
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, CONF_TOKEN: "old"},
        unique_id=unique_id,
    )
    result = await _update_entry(hass, config_entry, source)
    assert result["reason"] == f"{source}_successful"
    assert config_entry.data[CONF_TOKEN] == TOKEN


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("own_id", ["maro-1234", None])
@pytest.mark.parametrize(
    "outcome",
    [
        ("maro-1234", "reconfigure_successful", "127.0.0.1"),
        (None, "already_configured", "192.0.2.50"),
    ],
    ids=["ID reported", "machine cannot be asked"],
)
async def test_reconfigure_to_address_of_other(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    own_id: str | None,
    outcome: tuple[str | None, str, str],
) -> None:
    """Use an address of another machine only if the ID proves it has passed on."""
    maro.machine_id, reason, address = outcome
    entry = _add_entry(hass, config_entry, own_id, "192.0.2.50")
    _add_entry(hass, config_entry, "maro-9999", "127.0.0.1")
    result = await _update_entry(hass, entry, SOURCE_RECONFIGURE)
    assert result["reason"] == reason
    assert entry.data[CONF_HOST] == address


async def test_reconfigure_to_address_of_entry_without_id(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Refuse the address right away if nothing else tells the other machine."""
    config_entry.add_to_hass(hass)
    entry = _add_entry(hass, config_entry, "maro-1234", "192.0.2.50")
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("maro_port")
async def test_reconfigure_to_machine_of_other(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Do not turn an entry without an ID into a duplicate."""
    entry = _add_entry(hass, config_entry, None, "192.0.2.50")
    _add_entry(hass, config_entry, "maro-1234", "192.0.2.51")
    result = await _update_entry(hass, entry, SOURCE_RECONFIGURE)
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.0.2.50"


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
async def test_update_entry_with_renamed_id(
    hass: HomeAssistant, config_entry: MockConfigEntry, source: str
) -> None:
    """Accept the machine of an entry that got the name of a renamed announcement."""
    entry = _add_entry(hass, config_entry, "maro-1234 #2", "127.0.0.1")
    result = await _update_entry(hass, entry, source)
    assert result["reason"] == f"{source}_successful"
    assert entry.unique_id == "maro-1234"


async def test_reconfigure_unchanged_address_in_capitals(
    hass: HomeAssistant, config_entry: MockConfigEntry, certificate: ServerCertificate
) -> None:
    """An entry may keep its address although a duplicate has it as well."""
    entry = _add_entry(hass, config_entry, "maro-1234", "MARO-1234.local")
    _add_entry(hass, config_entry, None, "maro-1234.local")
    result = await entry.start_reconfigure_flow(hass)
    with patch(
        "custom_components.maro_community.config_flow.async_fetch_certificate",
        return_value=certificate.cert_pem,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "MARO-1234.local"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
async def test_update_duplicate(
    hass: HomeAssistant, config_entry: MockConfigEntry, source: str
) -> None:
    """A duplicate that already exists can still get a new token."""
    entry = _add_entry(hass, config_entry, None, "127.0.0.1")
    _add_entry(hass, config_entry, "maro-1234", "127.0.0.1")
    result = await _update_entry(hass, entry, source)
    assert result["reason"] == f"{source}_successful"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.168.1.50", "192.168.1.50"),
        (" 192.168.1.50 ", "192.168.1.50"),
        ("::1", "::1"),
        ("[::1]", "::1"),
        ("[2001:DB8::1]", "2001:db8::1"),
        ("maro", "maro"),
        ("maro.local", "maro.local"),
        (" MARO.Local ", "maro.local"),
        ("maro.local.", "maro.local"),
        ("my-maro.example.com", "my-maro.example.com"),
        ("a" * 63 + ".local", "a" * 63 + ".local"),
    ],
)
def test_normalize_host_accepts(value: str, expected: str) -> None:
    """IP addresses and host names are accepted and normalized."""
    assert _normalize_host(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "http://maro.local",
        "https://192.168.1.50",
        "maro.local:443",
        "192.168.1.50:443",
        "maro.local/path",
        "user@maro.local",
        "maro local",
        "maro_local",
        "-maro.local",
        "maro-.local",
        "maro..local",
        ".maro.local",
        "a" * 64 + ".local",
        ".".join(["a" * 60] * 5),
        "[maro.local]",
    ],
)
def test_normalize_host_rejects(value: str) -> None:
    """URLs, ports, paths and malformed names are rejected."""
    with pytest.raises(ValueError):
        _normalize_host(value)


async def test_user_flow_invalid_host(hass: HomeAssistant) -> None:
    """A URL instead of an address shows an error on the host field."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "https://192.168.1.50"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "invalid_host"}


@pytest.fixture
def unreachable_hostname() -> Generator[None]:
    """Make the announced host name fail while addresses keep working."""
    real = config_flow.async_fetch_certificate

    async def fetch(host: str, *args: Any, **kwargs: Any) -> str:
        if host.endswith(".local"):
            raise MaroConnectionError("unresolvable")
        return await real(host, *args, **kwargs)

    with patch.object(config_flow, "async_fetch_certificate", fetch):
        yield


def _zeroconf_info(
    host: str = "127.0.0.1",
    hostname: str = "maro-1234.local.",
    name: str = "maro-1234._maro._tcp.local.",
    properties: dict[str, str] | None = None,
) -> ZeroconfServiceInfo:
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        port=443,
        hostname=hostname,
        type="_maro._tcp.local.",
        name=name,
        properties={"model": "mm1"} if properties is None else properties,
    )


@pytest.mark.parametrize("announced", ["maro-1234", "maro-1234 #2"])
async def test_zeroconf_flow(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    unreachable_hostname: None,
    announced: str,
) -> None:
    """Set up a discovered machine; its entry gets the ID the machine reports."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(name=f"{announced}._maro._tcp.local."),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["description_placeholders"][CONF_HOST] == "127.0.0.1"
    # Nothing, in particular no token, was sent before the confirmation.
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == "127.0.0.1"
    assert result["result"].unique_id == "maro-1234"


async def test_zeroconf_renamed_already_configured(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    unreachable_hostname: None,
    config_entry: MockConfigEntry,
) -> None:
    """Refuse a second setup of a machine whose announcement was renamed."""
    config_entry.add_to_hass(hass)
    data = {**config_entry.data, CONF_HOST: "192.0.2.50"}
    hass.config_entries.async_update_entry(
        config_entry, data=data, unique_id="maro-1234"
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(name="maro-1234 #2._maro._tcp.local."),
    )
    assert result["step_id"] == "certificate"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [config_entry]
    assert config_entry.data == data


async def test_zeroconf_machine_id_unavailable(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    unreachable_hostname: None,
) -> None:
    """Use the announced ID of a machine that cannot be asked for it."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
    )
    maro.machine_id = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "maro-1234"


@pytest.mark.usefixtures("maro_port", "unreachable_hostname")
async def test_zeroconf_address_entered_instead(
    hass: HomeAssistant, maro: FakeMaro, other_certificate: ServerCertificate
) -> None:
    """Do not give the announced ID to a machine whose address the user entered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
    )
    await maro.replace_certificate(other_certificate)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["step_id"] == "user"

    maro.machine_id = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None


@pytest.mark.usefixtures("maro_port", "unreachable_hostname")
async def test_zeroconf_renamed_machine_id_unavailable(
    hass: HomeAssistant, maro: FakeMaro
) -> None:
    """Do not keep the name of a renamed announcement as the ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(name="maro-1234 #2._maro._tcp.local."),
    )
    maro.machine_id = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None


async def test_zeroconf_prefers_hostname(
    hass: HomeAssistant, certificate: ServerCertificate
) -> None:
    """Use the announced host name; the address is only a fallback."""
    with (
        patch(
            "custom_components.maro_community.config_flow.async_fetch_certificate",
            return_value=certificate.cert_pem,
        ) as fetch,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
        )
    fetch.assert_awaited_once_with("maro-1234.local")
    assert result["step_id"] == "certificate"
    assert result["description_placeholders"][CONF_HOST] == "maro-1234.local"


async def test_zeroconf_falls_back_to_address(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    unreachable_hostname: None,
) -> None:
    """Use the address when the host name cannot be reached."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
    )
    assert result["step_id"] == "certificate"
    assert result["description_placeholders"][CONF_HOST] == "127.0.0.1"


async def test_zeroconf_unknown_service(hass: HomeAssistant) -> None:
    """Ignore an announcement that is not a MARO machine."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_zeroconf_info(properties={}),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_maro_device"


async def test_zeroconf_cannot_connect(hass: HomeAssistant) -> None:
    """Abort when the announced machine does not answer."""
    with patch(
        "custom_components.maro_community.config_flow.async_fetch_certificate",
        side_effect=MaroConnectionError("down"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data=_zeroconf_info("192.0.2.1"),
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_zeroconf_shared_certificate(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Offer a second machine that presents the certificate of the first."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="maro-1234")
    data = dict(config_entry.data)
    with patch(
        "custom_components.maro_community.config_flow.async_fetch_certificate",
        return_value=data[CONF_CERTIFICATE],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data=_zeroconf_info(
                host="192.0.2.7",
                hostname="maro-9999.local.",
                name="maro-9999._maro._tcp.local.",
            ),
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["description_placeholders"][CONF_HOST] == "maro-9999.local"
    assert config_entry.data == data


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize(
    ("error", "state"),
    [
        (MaroUnreachableError("down"), ConfigEntryState.LOADED),
        # Another machine got the old address.
        (MaroAuthError("rejected", 401), ConfigEntryState.SETUP_ERROR),
    ],
    ids=["offline", "rejected"],
)
async def test_zeroconf_updates_host(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    other_certificate: ServerCertificate,
    error: MaroError,
    state: ConfigEntryState,
) -> None:
    """Follow a discovered machine to its new address, and use it right away."""
    data = dict(config_entry.data)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**data, CONF_HOST: "192.0.2.50"}, unique_id="maro-1234"
    )
    with patch.object(MaroClient, "get_status", side_effect=error):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is state

    # The host name fails; the address presents a certificate that is not trusted.
    with patch(
        "custom_components.maro_community.config_flow.async_fetch_certificate",
        side_effect=[MaroConnectionError("down"), other_certificate.cert_pem],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # Only the address changed.
    assert config_entry.data == data
    assert hass.states.get("sensor.maro_model_1_status").state == "sleeping"
    # Nobody has to re-authenticate anymore.
    assert hass.config_entries.flow.async_progress() == []


@pytest.mark.usefixtures("maro_port", "unreachable_hostname")
async def test_zeroconf_updates_host_to_address_of_other(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Follow a machine to an address that is still stored for another one."""
    entry = _add_entry(hass, config_entry, "maro-1234", "192.0.2.50")
    other = _add_entry(hass, config_entry, "maro-9999", "127.0.0.1")
    data = dict(other.data)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "127.0.0.1"
    assert entry.state is ConfigEntryState.LOADED
    assert other.data == data


@pytest.mark.usefixtures("maro_port", "unreachable_hostname")
async def test_zeroconf_new_machine_at_address_of_other(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Offer a new machine at an address that is still stored for another one."""
    _add_entry(hass, config_entry, "maro-9999", "127.0.0.1")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "maro-1234"


async def test_zeroconf_unchanged_address(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Neither contact nor reload a machine that is where it was."""
    entry = _add_entry(hass, config_entry, "maro-1234", "127.0.0.1")
    data = dict(entry.data)
    with patch(
        "custom_components.maro_community.config_flow.async_fetch_certificate"
    ) as fetch:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data=_zeroconf_info(),
        )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    fetch.assert_not_called()
    assert entry.data == data
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_zeroconf_ignored(hass: HomeAssistant) -> None:
    """Leave an ignored machine alone."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="maro-1234", source=SOURCE_IGNORE)
    entry.add_to_hass(hass)
    with patch(
        "custom_components.maro_community.config_flow.async_fetch_certificate"
    ) as fetch:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    fetch.assert_not_called()
    assert entry.data == {}


def test_zeroconf_manifest_matches_library() -> None:
    """Announce the service type the library browses for."""
    manifest = json.loads(
        (
            Path(__file__).parents[1] / "custom_components/maro_community/manifest.json"
        ).read_text()
    )
    assert manifest["zeroconf"] == [SERVICE_TYPE]


async def test_user_flow_while_discovered(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    unreachable_hostname: None,
) -> None:
    """Set up a machine by hand although its discovery is still waiting."""
    discovery = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_zeroconf_info()
    )
    assert discovery["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "maro-1234"
    # The discovery of the same machine is gone.
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
