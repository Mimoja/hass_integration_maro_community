"""Data update coordinators for the MARO Community integration.

The machine pushes its status and brew profiles over an event stream: right
after connecting, whenever they change, and the status as keep-alive. The
coordinators do not poll. They fetch once at setup and on demand, and
MaroEventListener feeds them the events.

When the stream breaks, the entities keep their state for UNAVAILABLE_AFTER,
so a short reconnect goes unnoticed. Then they become unavailable until the
machine answers again.
"""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus

from maro_api import (
    Connected,
    Disconnected,
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroError,
    MaroResponseError,
    Profiles,
    ProfilesEvent,
    Status,
    StatusEvent,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    LOGGER,
    RECONNECT_DELAY,
    RECONNECT_MAX_DELAY,
    STATUSES,
    UNAVAILABLE_AFTER,
)

type MaroConfigEntry = ConfigEntry[MaroRuntimeData]


async def status_of(call: Awaitable[Status]) -> str:
    """Return what the machine is doing, from an answer of the API."""
    return str((await call).status)


@dataclass(frozen=True, slots=True)
class MaroRuntimeData:
    """The client, coordinators and event listener of a machine."""

    client: MaroClient
    status: MaroStatusCoordinator
    profiles: MaroProfilesCoordinator
    listener: MaroEventListener


class MaroCoordinator[T](DataUpdateCoordinator[T]):
    """What one endpoint of the machine reports."""

    config_entry: MaroConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        client: MaroClient,
        name: str,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} {name}",
            update_interval=None,
            always_update=False,
        )
        self.client = client

    async def _async_fetch(self, call: Awaitable[T]) -> T:
        try:
            return await call
        except MaroAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except MaroCertificateError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="certificate_mismatch",
                translation_placeholders={"error": str(err)},
            ) from err
        except MaroError as err:
            if (
                isinstance(err, MaroResponseError)
                and err.status == HTTPStatus.NOT_FOUND
            ):
                # The machine predates the REST API v1.
                raise ConfigEntryError(
                    translation_domain=DOMAIN, translation_key="unsupported_firmware"
                ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

    @callback
    def async_set_update_error(self, err: Exception) -> None:
        """Make the entities unavailable; the listener logs that for the machine."""
        self.last_exception = err
        if self.last_update_success:
            self.last_update_success = False
            self.async_update_listeners()


class MaroStatusCoordinator(MaroCoordinator[str]):
    """What the machine is doing."""

    def __init__(
        self, hass: HomeAssistant, config_entry: MaroConfigEntry, client: MaroClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "status")
        self._unknown_logged: set[str] = set()

    async def _async_update_data(self) -> str:
        status = await self._async_fetch(status_of(self.client.get_status()))
        self._check_known(status)
        return status

    @callback
    def async_set_updated_data(self, data: str) -> None:
        """Take the status an event or an action reported."""
        self._check_known(data)
        super().async_set_updated_data(data)

    def _check_known(self, status: str) -> None:
        if status in STATUSES:
            return
        if status not in self._unknown_logged:
            self._unknown_logged.add(status)
            LOGGER.warning("Unknown machine status %r, please report it", status)


class MaroProfilesCoordinator(MaroCoordinator[Profiles]):
    """The brew profiles and the active one."""

    def __init__(
        self, hass: HomeAssistant, config_entry: MaroConfigEntry, client: MaroClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "profiles")

    async def _async_update_data(self) -> Profiles:
        return await self._async_fetch(self.client.get_profiles())


class MaroEventListener:
    """Feed the machine's events to the coordinators."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        status: MaroStatusCoordinator,
        profiles: MaroProfilesCoordinator,
    ) -> None:
        """Initialize the listener."""
        self._hass = hass
        self._entry = config_entry
        self._status = status
        self._profiles = profiles
        # Whether the event stream is open.
        self.connected = False
        self._available = True
        self._lost: MaroError | None = None
        self._cancel_grace: CALLBACK_TYPE | None = None

    async def async_run(self) -> None:
        """Listen until the entry unloads or the machine refuses the stream."""
        try:
            await self._async_listen()
        finally:
            self.connected = False
            self._async_cancel_grace()

    async def _async_listen(self) -> None:
        try:
            async for item in self._status.client.listen(
                min_delay=RECONNECT_DELAY, max_delay=RECONNECT_MAX_DELAY
            ):
                if isinstance(item, StatusEvent):
                    self._status.async_set_updated_data(str(item.data.status))
                elif isinstance(item, ProfilesEvent):
                    self._profiles.async_set_updated_data(item.data)
                elif isinstance(item, Connected):
                    self._async_connected()
                elif isinstance(item, Disconnected):
                    self._async_disconnected(item.error)
        except (MaroAuthError, MaroCertificateError) as err:
            self._async_set_unavailable(err)
            self._entry.async_start_reauth(self._hass)
        except MaroError as err:
            LOGGER.error(
                "%s refused the event stream, reload the integration to retry: %s",
                self._entry.title,
                err,
            )
            self._async_set_unavailable(err)

    @callback
    def _async_connected(self) -> None:
        self.connected = True
        self._async_cancel_grace()
        if not self._available:
            # Its events, sent right after connecting, bring the entities back.
            self._available = True
            LOGGER.info("%s answers again", self._entry.title)

    @callback
    def _async_disconnected(self, error: MaroError | None) -> None:
        self.connected = False
        self._lost = error
        LOGGER.debug("Lost the event stream of %s: %s", self._entry.title, error)
        if self._available and self._cancel_grace is None:
            self._cancel_grace = async_call_later(
                self._hass, UNAVAILABLE_AFTER, self._async_grace_over
            )

    @callback
    def _async_grace_over(self, _now: datetime) -> None:
        self._cancel_grace = None
        self._async_set_unavailable(self._lost)

    @callback
    def _async_cancel_grace(self) -> None:
        if self._cancel_grace is not None:
            self._cancel_grace()
            self._cancel_grace = None

    @callback
    def _async_set_unavailable(self, error: MaroError | None) -> None:
        self._async_cancel_grace()
        if not self._available:
            return
        self._available = False
        reason = str(error) if error else "the connection was closed"
        LOGGER.info("%s is unavailable: %s", self._entry.title, reason)
        update_error = UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": reason},
        )
        self._status.async_set_update_error(update_error)
        self._profiles.async_set_update_error(update_error)
