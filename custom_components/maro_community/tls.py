"""Checks of the machine's certificate before the user trusts it.

The MARO root determines whether confirmation is needed. In either case the
client trusts the stored leaf using Python 3.13's default partial-chain mode.
"""

from __future__ import annotations

from datetime import UTC, datetime

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from maro_api import ROOT_CA, CertificateInfo, MaroCertificateError

from .const import CERT_HOSTNAME


def is_known_certificate(pem: str) -> bool:
    """Return whether the MARO root directly signed this certificate."""
    certificate = x509.load_pem_x509_certificate(pem.encode())
    root = x509.load_pem_x509_certificate(ROOT_CA.encode())
    try:
        certificate.verify_directly_issued_by(root)
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def validate_certificate(info: CertificateInfo) -> None:
    """Check a certificate is usable before asking the user to trust it."""
    if CERT_HOSTNAME not in info.dns_names:
        raise MaroCertificateError(
            f"The certificate is not issued for {CERT_HOSTNAME}: {info.dns_names}"
        )
    now = datetime.now(UTC)
    if not info.not_before <= now <= info.not_after:
        raise MaroCertificateError(
            f"The certificate is only valid from {info.not_before} to {info.not_after}"
        )
