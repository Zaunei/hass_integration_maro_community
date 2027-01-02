"""Tests of the repair issue for an expiring certificate."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from maro_api import MaroCertificateError, MaroClient, MaroUnreachableError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.maro_community.const import CONF_CERTIFICATE, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .certs import ServerCertificate, create_server_certificate
from .fake_maro import FakeMaro


@pytest.fixture
def certificate() -> ServerCertificate:
    """Return a certificate that expires soon."""
    return create_server_certificate(valid_days=10)


@pytest.mark.usefixtures("maro_port")
async def test_expiring_certificate(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """An issue is raised while the certificate expires soon, and removed on unload."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue_id = f"certificate_expiring_{config_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING

    await hass.config_entries.async_unload(config_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("socket_enabled")
async def test_expired_certificate(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """An expired certificate is an error."""
    expired = create_server_certificate(valid_days=-1, not_before_days=-3)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_CERTIFICATE: expired.cert_pem}
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"certificate_expiring_{config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_key == "certificate_expired"


async def test_issue_removed_with_failed_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Removing an entry that failed to start, which is not unloaded, ends the issue."""
    config_entry.add_to_hass(hass)
    with patch.object(
        MaroClient, "get_status", side_effect=MaroCertificateError("expired")
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    issue_id = f"certificate_expiring_{config_entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_remove(config_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_certificate_expires_while_running(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The issue also comes up if Home Assistant is not restarted for long."""
    certificate = create_server_certificate(valid_days=40)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, CONF_CERTIFICATE: certificate.cert_pem},
    )
    with patch.object(
        MaroClient, "get_status", side_effect=MaroUnreachableError("down")
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        issue_id = f"certificate_expiring_{config_entry.entry_id}"
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

        for days, key in (
            (11, "certificate_expiring"),
            (30, "certificate_expired"),
        ):
            freezer.tick(timedelta(days=days))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
            issue = issue_registry.async_get_issue(DOMAIN, issue_id)
            assert issue is not None
            assert issue.translation_key == key

        # Nothing checks the certificate of an unloaded entry anymore.
        await hass.config_entries.async_unload(config_entry.entry_id)
        freezer.tick(timedelta(days=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.usefixtures("socket_enabled")
async def test_valid_certificate_has_no_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """No issue is raised for a certificate that is valid for long."""
    valid = create_server_certificate()
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_CERTIFICATE: valid.cert_pem}
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert list(issue_registry.issues) == []
