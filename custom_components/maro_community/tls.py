"""TLS helpers: fetch, inspect and pin the machine's certificate.

The machine presents a leaf certificate for ``maro-api`` that is signed by a
"MARO Root CA" it does not send along. Since that root is not publicly
available, the leaf certificate itself is trusted on first use and then used
as the only trust anchor. Every connection still gets a full TLS 1.3
verification: signature, validity period, key usage and the ``maro-api``
host name.

The certificate every known machine presents is built in, so the user does not
have to confirm it. Any other certificate still has to be confirmed.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from .const import CERT_HOSTNAME, DEFAULT_PORT
from .exceptions import MaroCertificateError, MaroConnectionError

FETCH_TIMEOUT = 10

# The certificate of the MARO machines, trusted without confirmation.
KNOWN_CERTIFICATES: tuple[str, ...] = (
    """-----BEGIN CERTIFICATE-----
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
""",
)


@dataclass(frozen=True, slots=True)
class CertificateInfo:
    """Human readable details of a certificate."""

    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    fingerprint: str
    dns_names: list[str]


def create_ssl_context(trusted_pem: str) -> ssl.SSLContext:
    """Create an SSL context that only trusts the given certificate.

    This does I/O-like work inside OpenSSL; run it in the executor.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cadata=trusted_pem)
    # Accept the pinned leaf as trust anchor although its issuer is unknown.
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    return context


async def async_fetch_certificate(host: str, port: int = DEFAULT_PORT) -> str:
    """Fetch the certificate the machine presents, without trusting it.

    The result must be confirmed by the user before it is used as trust anchor.
    No credentials are sent over this connection.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    try:
        async with asyncio.timeout(FETCH_TIMEOUT):
            _, writer = await asyncio.open_connection(
                host, port, ssl=context, server_hostname=CERT_HOSTNAME
            )
    except (TimeoutError, OSError) as err:
        raise MaroConnectionError(f"Cannot connect to {host}:{port}: {err}") from err

    try:
        ssl_object: ssl.SSLObject | None = writer.get_extra_info("ssl_object")
        der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    finally:
        writer.close()
        with suppress(OSError, ssl.SSLError):
            await writer.wait_closed()

    if not der:
        raise MaroCertificateError("The machine did not present a certificate")
    return ssl.DER_cert_to_PEM_cert(der)


def certificate_info(pem: str) -> CertificateInfo:
    """Return the details of a PEM encoded certificate."""
    try:
        cert = x509.load_pem_x509_certificate(pem.encode())
    except ValueError as err:
        raise MaroCertificateError("Invalid certificate") from err

    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        dns_names = san.value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        dns_names = []

    return CertificateInfo(
        subject=cert.subject.rfc4514_string(),
        issuer=cert.issuer.rfc4514_string(),
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(":").upper(),
        dns_names=dns_names,
    )


def is_known_certificate(pem: str) -> bool:
    """Return whether the certificate is the built-in one."""
    try:
        der = ssl.PEM_cert_to_DER_cert(pem)
        return any(
            ssl.PEM_cert_to_DER_cert(known) == der for known in KNOWN_CERTIFICATES
        )
    except ValueError:
        return False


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
