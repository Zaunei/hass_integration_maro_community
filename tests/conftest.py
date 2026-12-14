"""Fixtures for the MARO Community tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from functools import partial
from unittest.mock import MagicMock, patch

from maro_api import MaroClient, async_fetch_certificate
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community.const import (
    CONF_CERTIFICATE,
    CONF_MODEL,
    DOMAIN,
    MODEL_1,
)
from custom_components.maro_community.coordinator import MaroEventStream
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant

from .certs import ServerCertificate, create_server_certificate
from .fake_maro import TOKEN, FakeMaro, server_ssl_context


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading the integration."""


@pytest.fixture(autouse=True)
def mock_frontend(hass: HomeAssistant) -> Generator[MagicMock]:
    """Skip the frontend, which needs its own package, and record the card."""
    hass.config.components.add("frontend")
    with patch("custom_components.maro_community.add_extra_js_url") as add_extra_js_url:
        yield add_extra_js_url


@pytest.fixture(scope="session")
def certificate() -> ServerCertificate:
    """Return the fake machine's certificate."""
    return create_server_certificate()


@pytest.fixture(scope="session")
def other_certificate() -> ServerCertificate:
    """Return the certificate of another machine."""
    return create_server_certificate()


@pytest.fixture
def server_certificate(certificate: ServerCertificate) -> ServerCertificate:
    """Return the certificate the fake machine presents."""
    return certificate


@pytest.fixture
async def maro(
    server_certificate: ServerCertificate, socket_enabled: None
) -> AsyncGenerator[FakeMaro]:
    """Run a fake machine; sockets are allowed for 127.0.0.1 only."""
    fake = FakeMaro(server_certificate, server_ssl_context(server_certificate))
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
def maro_port(maro: FakeMaro) -> Generator[int]:
    """Make the integration talk to the fake machine's port instead of 443."""
    with (
        patch(
            "custom_components.maro_community.MaroClient",
            partial(MaroClient, port=maro.port),
        ),
        patch(
            "custom_components.maro_community.config_flow.MaroClient",
            partial(MaroClient, port=maro.port),
        ),
        patch(
            "custom_components.maro_community.config_flow.async_fetch_certificate",
            partial(async_fetch_certificate, port=maro.port),
        ),
    ):
        yield maro.port


@pytest.fixture
def follow_events() -> bool:
    """Return whether the config entry follows the event stream.

    Most tests poll, which they drive step by step; test_events.py follows the
    event stream.
    """
    return False


@pytest.fixture(autouse=True)
def mock_event_stream(follow_events: bool) -> Generator[None]:
    """Fall back to polling right away, unless the test follows events."""
    if follow_events:
        yield
        return

    def start(stream: MaroEventStream) -> None:
        stream._status.async_enable_polling()
        stream._profiles.async_enable_polling()

    with patch.object(MaroEventStream, "async_start", start):
        yield


@pytest.fixture
def config_entry(certificate: ServerCertificate) -> MockConfigEntry:
    """Return a config entry trusting the fake machine."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="MARO Model 1",
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TOKEN: TOKEN,
            CONF_CERTIFICATE: certificate.cert_pem,
            CONF_MODEL: MODEL_1,
        },
    )
