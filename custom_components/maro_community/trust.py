"""Contact a machine and trust its certificate.

No machine is trusted at first. It is contacted for the certificate it presents,
without sending it anything. Callers have the user confirm that certificate if
needed, and only then try the API token, over a connection that trusts nothing
but the presented certificate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, auto

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from maro_api import (
    ROOT_CA,
    CertificateInfo,
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroConnectionError,
    MaroError,
    async_fetch_certificate,
    certificate_info,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CERT_HOSTNAME, LOGGER


class Problem(Enum):
    """Why a machine cannot be trusted or used."""

    CANNOT_CONNECT = auto()
    INVALID_CERTIFICATE = auto()
    CERTIFICATE_CHANGED = auto()
    TOKEN_REJECTED = auto()


class TrustError(Exception):
    """A machine cannot be trusted or used."""

    def __init__(self, problem: Problem) -> None:
        """Initialize the error."""
        super().__init__(problem.name)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class ContactedMachine:
    """A machine that presented a usable certificate at an address."""

    address: str
    certificate: str
    info: CertificateInfo
    # Whether the user has to confirm the certificate before a token is tried.
    needs_confirmation: bool

    def presents(self, trusted_certificate: str) -> bool:
        """Return whether the presented certificate is the trusted one."""
        return (
            self.info.fingerprint == certificate_info(trusted_certificate).fingerprint
        )

    async def async_try_token(self, hass: HomeAssistant, token: str) -> str | None:
        """Return the ID the machine reports; None if it cannot be asked.

        Raises TrustError unless the machine accepts the token and still presents
        the same certificate.
        """
        client = create_client(hass, self.address, token, self.certificate)
        try:
            await client.get_status()
        except MaroAuthError as err:
            raise TrustError(Problem.TOKEN_REJECTED) from err
        except MaroCertificateError as err:
            LOGGER.warning(
                "The certificate of %s changed meanwhile: %s", self.address, err
            )
            raise TrustError(Problem.CERTIFICATE_CHANGED) from err
        except MaroError as err:
            LOGGER.debug("Cannot connect to %s: %s", self.address, err)
            raise TrustError(Problem.CANNOT_CONNECT) from err
        return await async_get_reported_id(client)


def create_client(
    hass: HomeAssistant, address: str, token: str, trusted_certificate: str
) -> MaroClient:
    """Create a client that accepts nothing but the trusted certificate."""
    return MaroClient(
        address,
        token,
        session=async_get_clientsession(hass),
        ca_cert=trusted_certificate,
    )


async def async_contact(address: str, *alternatives: str) -> ContactedMachine:
    """Contact the machine at the first address that works.

    Raises the TrustError of the last address if none does.
    """
    try:
        return await _async_contact(address)
    except TrustError:
        if not alternatives:
            raise
    return await async_contact(*alternatives)


async def _async_contact(address: str) -> ContactedMachine:
    try:
        certificate = await async_fetch_certificate(address)
        info = certificate_info(certificate)
        _check_usable(info)
    except MaroConnectionError as err:
        LOGGER.debug("Cannot fetch the certificate of %s: %s", address, err)
        raise TrustError(Problem.CANNOT_CONNECT) from err
    except MaroCertificateError as err:
        LOGGER.warning("The certificate of %s is not usable: %s", address, err)
        raise TrustError(Problem.INVALID_CERTIFICATE) from err
    return ContactedMachine(
        address,
        certificate,
        info,
        needs_confirmation=not _is_signed_by_maro(certificate),
    )


async def async_get_reported_id(client: MaroClient) -> str | None:
    """Ask the machine for its ID; None if it cannot be asked."""
    try:
        return (await client.get_info()).id
    except MaroError as err:
        LOGGER.warning("Cannot ask %s for its ID: %s", client.host, err)
        return None


def _check_usable(info: CertificateInfo) -> None:
    if CERT_HOSTNAME not in info.dns_names:
        raise MaroCertificateError(
            f"The certificate is not issued for {CERT_HOSTNAME}: {info.dns_names}"
        )
    now = datetime.now(UTC)
    if not info.not_before <= now <= info.not_after:
        raise MaroCertificateError(
            f"The certificate is only valid from {info.not_before} to {info.not_after}"
        )


def _is_signed_by_maro(certificate: str) -> bool:
    """Return whether the MARO root directly signed the certificate."""
    leaf = x509.load_pem_x509_certificate(certificate.encode())
    root = x509.load_pem_x509_certificate(ROOT_CA.encode())
    try:
        leaf.verify_directly_issued_by(root)
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True
