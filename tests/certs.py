"""Certificates mimicking the machine's: a leaf for maro-api of an unsent root."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import ipaddress

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


@dataclass(frozen=True)
class ServerCertificate:
    """A server certificate and its key, PEM encoded."""

    cert_pem: str
    ca_pem: str
    key_pem: str


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def create_server_certificate(
    dns_names: tuple[str, ...] = ("maro-api", "localhost"),
    valid_days: int = 36500,
    not_before_days: int = -1,
) -> ServerCertificate:
    """Create a leaf certificate signed by a fresh "MARO Root CA"."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("MARO Root CA"))
        .issuer_name(_name("MARO Root CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=36500))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("MARO Model 1 REST API"))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=not_before_days))
        .not_valid_after(now + timedelta(days=valid_days))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(name) for name in dns_names]
                + [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return ServerCertificate(
        cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
        ca_pem=ca_cert.public_bytes(serialization.Encoding.PEM).decode(),
        key_pem=key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


# The certificate of a real machine, as reported by openssl.
REAL_MACHINE_CERT = """-----BEGIN CERTIFICATE-----
MIICFTCCAZugAwIBAgIUbf8cR8YNnmvXJguSvVk1IGrU1EswCgYIKoZIzj0EAwMw
FzEVMBMGA1UEAwwMTUFSTyBSb290IENBMCAXDTI2MTIwNDE4NTQyOVoYDzIxMjYx
MTEwMTg1NDI5WjAgMR4wHAYDVQQDDBVNQVJPIE1vZGVsIDEgUkVTVCBBUEkwdjAQ
BgcqhkjOPQIBBgUrgQQAIgNiAAR2ZyUdwcci6LqE1WFhTuBanPl2T0lYq+dXd3jG
QjMlzgnf0/X2obOIWZ4IRw0+zZUkvtgTwLJ3sR0oKGkuzNC/8Bs3mm8HvKcc+vbj
NeFFdG51Y1NSi10LQ/TMeI28Vh2jgZwwgZkwJAYDVR0RBB0wG4IIbWFyby1hcGmC
CWxvY2FsaG9zdIcEfwAAATAMBgNVHRMBAf8EAjAAMA4GA1UdDwEB/wQEAwIHgDAT
BgNVHSUEDDAKBggrBgEFBQcDATAdBgNVHQ4EFgQUuKSnQRDun3Y0iUfFTRH0D1MG
sK4wHwYDVR0jBBgwFoAU4jvVXYGWUjgoJnpbTUfXQ8DXogswCgYIKoZIzj0EAwMD
aAAwZQIxAJHYfeptAjgrj11dq+1oktoSCe1q1oquv+Vp7si6rgYoIHKmRX+1mIH8
ByKZDAq8PQIwRlfz++b1otaZwx4iQYZF/ACdXJTnNP4ZxkzZ1291r0V9iYuokrTq
u86JQpz6kl1u
-----END CERTIFICATE-----
"""
REAL_MACHINE_FINGERPRINT = (
    "65:7B:DD:8D:FC:77:53:1A:E9:A4:9C:7D:C5:AC:60:1F:"
    "F2:02:36:31:64:85:E9:83:3E:72:46:15:87:A6:42:2E"
)
