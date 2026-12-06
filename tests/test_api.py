"""Tests of the API client and the certificate pinning."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import ssl

import aiohttp
import pytest

from custom_components.maro_community.api import MaroClient
from custom_components.maro_community.exceptions import (
    MaroAuthError,
    MaroBusyError,
    MaroCertificateError,
    MaroConnectionError,
    MaroNotFoundError,
)
from custom_components.maro_community.tls import (
    async_fetch_certificate,
    certificate_info,
    create_ssl_context,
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


def client(
    session: aiohttp.ClientSession,
    maro: FakeMaro,
    pinned: str | None = None,
    token: str = TOKEN,
) -> MaroClient:
    """Return a client for the fake machine."""
    context = create_ssl_context(pinned or maro.certificate.cert_pem)
    return MaroClient(session, "127.0.0.1", token, context, port=maro.port)


async def test_status_and_actions(
    session: aiohttp.ClientSession, maro: FakeMaro
) -> None:
    """Read the status, wake the machine and send it to sleep."""
    api = client(session, maro)
    assert await api.get_status() == "sleeping"
    assert await api.preheat() == "preheating"
    assert await api.sleep() == "sleeping"
    assert maro.requests[0] == ("GET", "/api/status", f"Bearer {TOKEN}")


async def test_profiles(session: aiohttp.ClientSession, maro: FakeMaro) -> None:
    """List and select profiles."""
    api = client(session, maro)
    profiles = await api.get_profiles()
    assert profiles.active == "1/2/3"
    assert [p.name for p in profiles.profiles] == ["Classic", "Turbo"]
    assert profiles.get("1/4/5").mode == "extreme"

    profiles = await api.select_profile("1/4/5")
    assert profiles.active == "1/4/5"

    with pytest.raises(MaroNotFoundError):
        await api.select_profile("9/9/9")


async def test_follows_redirects(
    session: aiohttp.ClientSession, maro: FakeMaro
) -> None:
    """Follow redirects to other endpoints, keeping the token and the body."""
    maro.redirects = {
        "/api/status": "/api/v2/status",
        "/api/action": "/api/v2/action",
    }
    api = client(session, maro)
    assert await api.get_status() == "sleeping"
    assert await api.preheat() == "preheating"
    assert maro.requests == [
        ("GET", "/api/status", f"Bearer {TOKEN}"),
        ("GET", "/api/v2/status", f"Bearer {TOKEN}"),
        ("POST", "/api/action", f"Bearer {TOKEN}"),
        ("POST", "/api/v2/action", f"Bearer {TOKEN}"),
    ]


async def test_errors(session: aiohttp.ClientSession, maro: FakeMaro) -> None:
    """Map error status codes to exceptions."""
    with pytest.raises(MaroAuthError):
        await client(session, maro, token="wrong").get_status()

    maro.status = "brewing"
    with pytest.raises(MaroBusyError):
        await client(session, maro).sleep()


async def test_other_certificate_rejected(
    session: aiohttp.ClientSession,
    maro: FakeMaro,
    other_certificate: ServerCertificate,
) -> None:
    """A machine presenting a different certificate never sees the token."""
    with pytest.raises(MaroCertificateError):
        await client(session, maro, pinned=other_certificate.cert_pem).get_status()
    assert maro.requests == []


@pytest.mark.parametrize(
    "server_certificate",
    [create_server_certificate(dns_names=("localhost",))],
)
async def test_wrong_hostname_rejected(
    session: aiohttp.ClientSession, maro: FakeMaro
) -> None:
    """Even the pinned certificate is rejected if not issued for maro-api."""
    with pytest.raises(MaroCertificateError):
        await client(session, maro).get_status()
    assert maro.requests == []


async def test_connection_refused(
    session: aiohttp.ClientSession, maro: FakeMaro
) -> None:
    """Raise a connection error when nothing listens."""
    api = client(session, maro)
    await maro.stop()
    with pytest.raises(MaroConnectionError):
        await api.get_status()
    with pytest.raises(MaroConnectionError):
        await async_fetch_certificate("127.0.0.1", port=maro.port)


async def test_fetch_certificate(maro: FakeMaro) -> None:
    """Fetch the presented certificate without sending anything."""
    pem = await async_fetch_certificate("127.0.0.1", port=maro.port)
    assert ssl.PEM_cert_to_DER_cert(pem) == ssl.PEM_cert_to_DER_cert(
        maro.certificate.cert_pem
    )
    assert maro.requests == []


def test_real_machine_certificate() -> None:
    """The certificate of a real machine is accepted."""
    info = certificate_info(REAL_MACHINE_CERT)
    assert info.fingerprint == REAL_MACHINE_FINGERPRINT
    assert info.subject == "CN=MARO Model 1 REST API"
    assert info.issuer == "CN=MARO Root CA"
    assert info.dns_names == ["maro-api", "localhost"]
    validate_certificate(info)
    assert is_known_certificate(REAL_MACHINE_CERT)
    create_ssl_context(REAL_MACHINE_CERT)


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
