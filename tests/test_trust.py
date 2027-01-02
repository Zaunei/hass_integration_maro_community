"""Tests of contacting a machine and trusting its certificate."""

from __future__ import annotations

from unittest.mock import patch

from maro_api import MaroCertificateError, MaroConnectionError
import pytest

from custom_components.maro_community.trust import (
    Problem,
    TrustError,
    async_contact,
    create_client,
)
from homeassistant.core import HomeAssistant

from .certs import (
    REAL_MACHINE_CERT,
    REAL_MACHINE_FINGERPRINT,
    ServerCertificate,
    create_server_certificate,
)
from .fake_maro import TOKEN, FakeMaro

FETCH = "custom_components.maro_community.trust.async_fetch_certificate"


async def test_contact_real_machine() -> None:
    """The certificate of a real machine is trusted without confirmation."""
    with patch(FETCH, return_value=REAL_MACHINE_CERT):
        machine = await async_contact("maro.local")
    assert not machine.needs_confirmation
    assert machine.certificate == REAL_MACHINE_CERT
    assert machine.info.fingerprint == REAL_MACHINE_FINGERPRINT
    assert machine.info.subject == "CN=MARO Model 1 REST API"
    assert machine.info.issuer == "CN=MARO Root CA"
    assert machine.info.dns_names == ["maro-api", "localhost"]


@pytest.mark.usefixtures("maro_port")
async def test_contact_other_certificate(maro: FakeMaro) -> None:
    """Any other certificate has to be confirmed, even if its issuer has the name."""
    machine = await async_contact("127.0.0.1")
    assert machine.address == "127.0.0.1"
    assert machine.certificate == maro.certificate.cert_pem
    assert machine.info.issuer == "CN=MARO Root CA"
    assert machine.needs_confirmation
    assert maro.requests == []


@pytest.mark.usefixtures("maro", "maro_port")
@pytest.mark.parametrize(
    "server_certificate",
    [
        create_server_certificate(dns_names=("localhost",)),
        create_server_certificate(valid_days=-1, not_before_days=-10),
        create_server_certificate(not_before_days=1),
    ],
    ids=["wrong_name", "expired", "not_yet_valid"],
)
async def test_contact_invalid_certificate() -> None:
    """Refuse certificates that are not usable."""
    with pytest.raises(TrustError) as error:
        await async_contact("127.0.0.1")
    assert error.value.problem is Problem.INVALID_CERTIFICATE


@pytest.mark.usefixtures("maro_port")
async def test_contact_unreachable(maro: FakeMaro) -> None:
    """Tell that nothing answers at the address."""
    await maro.stop()
    with pytest.raises(TrustError) as error:
        await async_contact("127.0.0.1")
    assert error.value.problem is Problem.CANNOT_CONNECT


@pytest.mark.parametrize(
    ("first", "address"),
    [
        (create_server_certificate().cert_pem, "maro.local"),
        (MaroConnectionError("unresolvable"), "192.0.2.1"),
        (create_server_certificate(dns_names=()).cert_pem, "192.0.2.1"),
    ],
    ids=["first works", "first unreachable", "first invalid"],
)
async def test_contact_several_addresses(
    certificate: ServerCertificate, first: str | Exception, address: str
) -> None:
    """Use the first address at which a usable machine answers."""
    with patch(FETCH, side_effect=[first, certificate.cert_pem]):
        machine = await async_contact("maro.local", "192.0.2.1")
    assert machine.address == address


async def test_presents(
    certificate: ServerCertificate, other_certificate: ServerCertificate
) -> None:
    """Tell whether the presented certificate is the trusted one."""
    with patch(FETCH, return_value=certificate.cert_pem):
        machine = await async_contact("maro.local")
    assert machine.presents(certificate.cert_pem)
    assert not machine.presents(other_certificate.cert_pem)


@pytest.mark.usefixtures("maro_port")
@pytest.mark.parametrize("machine_id", ["maro-1234", None])
async def test_try_token(
    hass: HomeAssistant, maro: FakeMaro, machine_id: str | None
) -> None:
    """Return the ID the machine reports once it accepted the token, if it does."""
    maro.machine_id = machine_id
    machine = await async_contact("127.0.0.1")
    assert await machine.async_try_token(hass, TOKEN) == machine_id


@pytest.mark.usefixtures("maro_port")
async def test_try_rejected_token(hass: HomeAssistant, maro: FakeMaro) -> None:
    """Tell that the machine does not accept the token."""
    machine = await async_contact("127.0.0.1")
    with pytest.raises(TrustError) as error:
        await machine.async_try_token(hass, "wrong")
    assert error.value.problem is Problem.TOKEN_REJECTED


@pytest.mark.usefixtures("maro_port")
async def test_try_token_certificate_changed(
    hass: HomeAssistant, maro: FakeMaro, other_certificate: ServerCertificate
) -> None:
    """Never send the token to a machine that presents another certificate now."""
    machine = await async_contact("127.0.0.1")
    await maro.replace_certificate(other_certificate)
    with pytest.raises(TrustError) as error:
        await machine.async_try_token(hass, TOKEN)
    assert error.value.problem is Problem.CERTIFICATE_CHANGED
    assert maro.requests == []


@pytest.mark.usefixtures("maro_port")
async def test_try_token_unreachable(hass: HomeAssistant, maro: FakeMaro) -> None:
    """Tell that the machine stopped answering after it was contacted."""
    machine = await async_contact("127.0.0.1")
    await maro.stop()
    with pytest.raises(TrustError) as error:
        await machine.async_try_token(hass, TOKEN)
    assert error.value.problem is Problem.CANNOT_CONNECT


@pytest.mark.usefixtures("maro_port")
async def test_client_trusts_one_certificate(
    hass: HomeAssistant, maro: FakeMaro, other_certificate: ServerCertificate
) -> None:
    """A machine presenting another certificate never sees the token."""
    client = create_client(hass, "127.0.0.1", TOKEN, maro.certificate.cert_pem)
    assert (await client.get_status()).status == "sleeping"
    maro.requests.clear()

    client = create_client(hass, "127.0.0.1", TOKEN, other_certificate.cert_pem)
    with pytest.raises(MaroCertificateError):
        await client.get_status()
    assert maro.requests == []
