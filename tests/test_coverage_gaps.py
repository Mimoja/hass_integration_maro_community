"""Tests of the error handling of the API client and the TLS helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import ssl
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from custom_components.maro_community.api import MaroClient
from custom_components.maro_community.exceptions import (
    MaroAuthError,
    MaroBusyError,
    MaroCertificateError,
    MaroConnectionError,
    MaroError,
    MaroNotFoundError,
    MaroUnreachableError,
)
from custom_components.maro_community.tls import (
    CertificateInfo,
    async_fetch_certificate,
    certificate_info,
    is_known_certificate,
    validate_certificate,
)

from .certs import create_server_certificate


class _Response:
    def __init__(self, status: int, body: Any = None, error: Exception | None = None):
        self.status = status
        self._body = body
        self._error = error

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self) -> Any:
        if self._error:
            raise self._error
        return self._body


def _client(result: Any) -> MaroClient:
    """Return a client whose session returns or raises the result."""
    session = MagicMock()

    def request(*args: Any, **kwargs: Any) -> Any:
        if isinstance(result, Exception):
            raise result
        return result

    session.request = request
    return MaroClient(session, "127.0.0.1", "token", MagicMock())


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, MaroAuthError),
        (409, MaroBusyError),
        (404, MaroNotFoundError),
        (500, MaroError),
    ],
)
async def test_status_codes(status: int, error: type[MaroError]) -> None:
    """Map HTTP status codes to errors."""
    with pytest.raises(error):
        await _client(_Response(status)).get_status()


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (aiohttp.ClientSSLError(MagicMock(), OSError("x")), MaroConnectionError),
        (ssl.SSLError("x"), MaroConnectionError),
        (aiohttp.ContentTypeError(MagicMock(), ()), MaroConnectionError),
        (ValueError("x"), MaroConnectionError),
        (TimeoutError(), MaroUnreachableError),
        (aiohttp.ClientConnectionError("x"), MaroUnreachableError),
        (aiohttp.ClientError("x"), MaroConnectionError),
    ],
)
async def test_transport_errors(raised: Exception, error: type[MaroError]) -> None:
    """Map transport errors to errors."""
    with pytest.raises(error):
        await _client(raised).get_status()


async def test_certificate_error() -> None:
    """A certificate that is not the trusted one is its own error."""
    key = MagicMock()
    key.ssl = None
    raised = aiohttp.ClientConnectorCertificateError(
        key, ssl.SSLCertVerificationError("mismatch")
    )
    with pytest.raises(MaroCertificateError):
        await _client(raised).get_status()


async def test_invalid_payloads() -> None:
    """Responses of the wrong shape are connection errors."""
    with pytest.raises(MaroConnectionError):
        await _client(_Response(200, {})).get_status()
    with pytest.raises(MaroConnectionError):
        await _client(_Response(200, {})).get_profiles()
    with pytest.raises(MaroConnectionError):
        await _client(_Response(200, None)).select_profile("a/b/c")


async def test_fetch_without_certificate() -> None:
    """A connection without a certificate is refused."""
    writer = MagicMock()
    writer.get_extra_info.return_value = None
    writer.wait_closed = AsyncMock(side_effect=OSError)
    with (
        patch("asyncio.open_connection", AsyncMock(return_value=(None, writer))),
        pytest.raises(MaroCertificateError),
    ):
        await async_fetch_certificate("127.0.0.1")
    writer.close.assert_called_once()


@pytest.mark.parametrize("raised", [TimeoutError, OSError])
async def test_fetch_cannot_connect(raised: type[Exception]) -> None:
    """Connection problems while fetching are connection errors."""
    with (
        patch("asyncio.open_connection", AsyncMock(side_effect=raised)),
        pytest.raises(MaroConnectionError),
    ):
        await async_fetch_certificate("127.0.0.1")


def test_invalid_certificate() -> None:
    """Garbage is not a certificate."""
    with pytest.raises(MaroCertificateError):
        certificate_info("garbage")
    assert not is_known_certificate("garbage")


def test_certificate_without_names() -> None:
    """A certificate without a host name is not usable."""
    info = certificate_info(create_server_certificate().cert_pem)
    assert info.dns_names
    pem = create_server_certificate(dns_names=("other",)).cert_pem
    with pytest.raises(MaroCertificateError):
        validate_certificate(certificate_info(pem))


def test_expired_certificate() -> None:
    """An expired certificate is not usable."""
    now = datetime.now(UTC)
    info = CertificateInfo(
        "s", "i", now - timedelta(days=2), now - timedelta(days=1), "f", ["maro-api"]
    )
    with pytest.raises(MaroCertificateError):
        validate_certificate(info)
