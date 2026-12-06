"""Tests of the certificate checks of the config flow."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from maro_api import (
    FINGERPRINT,
    CertificateInfo,
    MaroCertificateError,
    certificate_info,
)
import pytest

from custom_components.maro_community.config_flow import validate_certificate

from .certs import (
    REAL_MACHINE_CERT,
    REAL_MACHINE_FINGERPRINT,
    ServerCertificate,
    create_server_certificate,
)


def test_real_machine_certificate() -> None:
    """The certificate of a real machine is usable and the built-in one."""
    info = certificate_info(REAL_MACHINE_CERT)
    assert info.fingerprint == REAL_MACHINE_FINGERPRINT == FINGERPRINT
    assert info.subject == "CN=MARO Model 1 REST API"
    assert info.issuer == "CN=MARO Root CA"
    assert info.dns_names == ["maro-api", "localhost"]
    validate_certificate(info)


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
    """Reject certificates that cannot be verified anyway."""
    with pytest.raises(MaroCertificateError):
        validate_certificate(certificate_info(certificate.cert_pem))


def test_certificate_without_names() -> None:
    """A certificate without a host name is not usable."""
    now = datetime.now(UTC)
    info = CertificateInfo(
        "s", "i", now - timedelta(days=1), now + timedelta(days=1), "f", []
    )
    with pytest.raises(MaroCertificateError):
        validate_certificate(info)
