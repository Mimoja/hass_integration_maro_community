"""Client for the local MARO REST API."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from http import HTTPStatus
import ssl
from typing import Any

import aiohttp
from yarl import URL

from .const import ACTION_PREHEAT, ACTION_SLEEP, CERT_HOSTNAME, DEFAULT_PORT
from .exceptions import (
    MaroAuthError,
    MaroBusyError,
    MaroCertificateError,
    MaroConnectionError,
    MaroError,
    MaroNotFoundError,
    MaroUnreachableError,
)

REQUEST_TIMEOUT = 10


@dataclass(frozen=True, slots=True)
class Profile:
    """A brew profile of the diary."""

    id: str
    name: str
    coffee: str
    roaster: str
    mode: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Profile:
        """Create a profile from an API response."""
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            coffee=str(data["coffee"]),
            roaster=str(data["roaster"]),
            mode=str(data["mode"]),
        )


@dataclass(frozen=True, slots=True)
class Profiles:
    """All brew profiles and the active one."""

    active: str | None
    profiles: list[Profile]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Profiles:
        """Create the profiles from an API response."""
        active = data["active"]
        return cls(
            active=None if active is None else str(active),
            profiles=[Profile.from_dict(profile) for profile in data["profiles"]],
        )

    def get(self, profile_id: str | None) -> Profile | None:
        """Return the profile with the given ID."""
        return next((p for p in self.profiles if p.id == profile_id), None)


class MaroClient:
    """Talk to the REST API of a MARO espresso machine."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        token: str,
        ssl_context: ssl.SSLContext,
        port: int = DEFAULT_PORT,
    ) -> None:
        """Initialize the client.

        ``ssl_context`` must verify the machine's certificate, see
        :func:`custom_components.maro_community.tls.create_ssl_context`.
        """
        self._session = session
        self._token = token
        self._ssl_context = ssl_context
        self._base_url = URL.build(scheme="https", host=host, port=port)

    async def get_status(self) -> str:
        """Return what the machine is doing."""
        return _parse_status(await self._request("GET", "/api/status"))

    async def preheat(self) -> str:
        """Wake the machine and heat it up; return the new status."""
        return await self._action(ACTION_PREHEAT)

    async def sleep(self) -> str:
        """Send the machine to sleep; return the new status."""
        return await self._action(ACTION_SLEEP)

    async def get_profiles(self) -> Profiles:
        """Return every brew profile and the active one."""
        return _parse_profiles(await self._request("GET", "/api/profiles"))

    async def select_profile(self, profile_id: str) -> Profiles:
        """Make a profile the active one; return all profiles."""
        return _parse_profiles(
            await self._request("POST", "/api/profiles", {"active": profile_id})
        )

    async def _action(self, action: str) -> str:
        return _parse_status(
            await self._request("POST", "/api/action", {"action": action})
        )

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        try:
            async with (
                asyncio.timeout(REQUEST_TIMEOUT),
                self._session.request(
                    method,
                    self._base_url.with_path(path),
                    json=payload,
                    headers={"Authorization": f"Bearer {self._token}"},
                    ssl=self._ssl_context,
                    server_hostname=CERT_HOSTNAME,
                    allow_redirects=False,
                ) as response,
            ):
                if response.status == HTTPStatus.UNAUTHORIZED:
                    raise MaroAuthError("The API token was rejected")
                if response.status == HTTPStatus.CONFLICT:
                    raise MaroBusyError("The machine is busy")
                if response.status == HTTPStatus.NOT_FOUND:
                    raise MaroNotFoundError(f"Not found: {method} {path}")
                if response.status != HTTPStatus.OK:
                    raise MaroError(
                        f"Unexpected response to {method} {path}: {response.status}"
                    )
                return await response.json()
        except aiohttp.ClientConnectorCertificateError as err:
            raise MaroCertificateError(
                f"The machine's certificate is not the trusted one: {err.certificate_error}"
            ) from err
        except (aiohttp.ClientSSLError, ssl.SSLError) as err:
            raise MaroConnectionError(f"TLS error: {err}") from err
        except (aiohttp.ContentTypeError, ValueError) as err:
            raise MaroConnectionError(f"Invalid response to {method} {path}") from err
        except TimeoutError as err:
            raise MaroUnreachableError(f"Timeout during {method} {path}") from err
        except aiohttp.ClientConnectionError as err:
            raise MaroUnreachableError(f"Error during {method} {path}: {err}") from err
        except aiohttp.ClientError as err:
            raise MaroConnectionError(f"Error during {method} {path}: {err}") from err


def _parse_status(data: Any) -> str:
    try:
        return str(data["status"])
    except (KeyError, TypeError) as err:
        raise MaroConnectionError(f"Invalid status response: {data}") from err


def _parse_profiles(data: Any) -> Profiles:
    try:
        return Profiles.from_dict(data)
    except (KeyError, TypeError) as err:
        raise MaroConnectionError(f"Invalid profiles response: {data}") from err
