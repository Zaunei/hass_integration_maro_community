"""Tests of the certificate checks and the pinning of the trusted certificate."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import aiohttp
from maro_api import MaroCertificateError, MaroClient, certificate_info
import pytest

from custom_components.maro_community.tls import (
    is_known_certificate,
    validate_certificate,
)

from .certs import (
    REAL_MACHINE_CERT,
    REAL_MACHINE_FINGERPRINT,
    ServerCertificate,
    create_server_certificate,
)
from .fake_maro import TOKEN, FakeMaro


@pytest.fixture
async def session() -> AsyncGenerator[aiohttp.ClientSession]:
    """Return a client session."""
    async with aiohttp.ClientSession() as session:
        yield session


def test_real_machine_certificate() -> None:
    """The certificate of a real machine is accepted without confirmation."""
    info = certificate_info(REAL_MACHINE_CERT)
    assert info.fingerprint == REAL_MACHINE_FINGERPRINT
    assert info.subject == "CN=MARO Model 1 REST API"
    assert info.issuer == "CN=MARO Root CA"
    assert info.dns_names == ["maro-api", "localhost"]
    validate_certificate(info)
    assert is_known_certificate(REAL_MACHINE_CERT)


def test_other_certificate_not_known() -> None:
    """Any other certificate has to be confirmed."""
    pem = create_server_certificate().cert_pem
    validate_certificate(certificate_info(pem))
    assert not is_known_certificate(pem)


@pytest.mark.parametrize(
    "certificate",
    [
        create_server_certificate(dns_names=("localhost",)),
        create_server_certificate(valid_days=-1, not_before_days=-10),
        create_server_certificate(not_before_days=1),
    ],
    ids=["wrong_name", "expired", "not_yet_valid"],
)
def test_validate_certificate_rejects(certificate: ServerCertificate) -> None:
    """Reject certificates that are not usable."""
    with pytest.raises(MaroCertificateError):
        validate_certificate(certificate_info(certificate.cert_pem))


async def test_other_certificate_rejected(
    session: aiohttp.ClientSession,
    maro: FakeMaro,
    other_certificate: ServerCertificate,
) -> None:
    """A machine presenting another certificate never sees the token."""
    client = MaroClient(
        "127.0.0.1",
        TOKEN,
        session=session,
        ca_cert=other_certificate.cert_pem,
        port=maro.port,
    )
    with pytest.raises(MaroCertificateError):
        await client.get_status()
    assert maro.requests == []
