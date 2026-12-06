"""Data update coordinators for the MARO Community integration.

The status changes often and is cheap, so it is polled frequently. The brew
profiles rarely change, so they are polled less often: profile changes made
from Home Assistant return the new profiles anyway, and they can be reloaded
on demand. Both intervals are options of the config entry.

A few failed polls keep the last data, so a single lost request does not make
the entities unavailable. A machine that does not answer at all is probably
switched off: the status keeps its last value for OFFLINE_AFTER, then becomes
"offline". A machine that does not answer when the integration starts is
"offline" right away.

While polling the status fails, the profiles are not polled; they are polled
again as soon as the status poll works.
"""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime, timedelta

from maro_api import (
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroError,
    MaroUnreachableError,
    Profiles,
    Status,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_PROFILES_INTERVAL,
    CONF_STATUS_INTERVAL,
    DEFAULT_PROFILES_INTERVAL,
    DEFAULT_STATUS_INTERVAL,
    DOMAIN,
    LOGGER,
    OFFLINE_AFTER,
    STATUS_OFFLINE,
    STATUSES,
    TOLERATED_FAILED_POLLS,
)

type MaroConfigEntry = ConfigEntry[MaroRuntimeData]


async def status_of(call: Awaitable[Status]) -> str:
    """Return what the machine is doing, from an answer of the API."""
    return str((await call).status)


@dataclass(frozen=True, slots=True)
class MaroRuntimeData:
    """The client and coordinators of a machine."""

    client: MaroClient
    status: MaroStatusCoordinator
    profiles: MaroProfilesCoordinator


class MaroCoordinator[T](DataUpdateCoordinator[T]):
    """Poll one endpoint of the machine."""

    config_entry: MaroConfigEntry
    interval_option: str
    default_interval: int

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
            update_interval=self.configured_interval(config_entry),
            always_update=False,
        )
        self.client = client
        self._failed_polls = 0

    def configured_interval(self, config_entry: MaroConfigEntry) -> timedelta | None:
        """Return the polling interval of the options; None disables polling."""
        seconds = config_entry.options.get(self.interval_option, self.default_interval)
        return timedelta(seconds=seconds) if seconds > 0 else None

    @callback
    def async_set_updated_data(self, data: T) -> None:
        """Take the data an action returned: the machine answered."""
        self._poll_succeeded()
        super().async_set_updated_data(data)

    async def _async_fetch(self, call: Awaitable[T]) -> T:
        try:
            data = await call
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
            return self._poll_failed(err)
        self._poll_succeeded()
        return data

    def _poll_succeeded(self) -> None:
        self._failed_polls = 0

    def _poll_failed(self, err: MaroError) -> T:
        """Keep the last data for a few failed polls, then fail."""
        self._failed_polls += 1
        if self.data is not None and self._failed_polls <= TOLERATED_FAILED_POLLS:
            LOGGER.debug(
                "Poll %s of %s failed (%s/%s tolerated): %s",
                self.name,
                self.config_entry.title,
                self._failed_polls,
                TOLERATED_FAILED_POLLS,
                err,
            )
            return self.data
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err


class MaroStatusCoordinator(MaroCoordinator[str]):
    """Poll what the machine is doing."""

    interval_option = CONF_STATUS_INTERVAL
    default_interval = DEFAULT_STATUS_INTERVAL

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: MaroConfigEntry,
        client: MaroClient,
        profiles: MaroProfilesCoordinator,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "status")
        self._profiles = profiles
        self._unreachable_since: datetime | None = None
        self._unknown_logged: set[str] = set()

    async def _async_update_data(self) -> str:
        status = await self._async_fetch(status_of(self.client.get_status()))
        self._check_known(status)
        return status

    @callback
    def async_set_updated_data(self, data: str) -> None:
        """Take the status an action returned."""
        self._check_known(data)
        super().async_set_updated_data(data)

    def _check_known(self, status: str) -> None:
        if status in STATUSES or status == STATUS_OFFLINE:
            return
        if status not in self._unknown_logged:
            self._unknown_logged.add(status)
            LOGGER.warning("Unknown machine status %r, please report it", status)

    def _poll_succeeded(self) -> None:
        super()._poll_succeeded()
        self._machine_answered()
        self._profiles.async_resume()

    def _machine_answered(self) -> None:
        if self._unreachable_since is not None:
            self._unreachable_since = None
            if self.data == STATUS_OFFLINE:
                LOGGER.info("%s is online again", self.config_entry.title)

    def _poll_failed(self, err: MaroError) -> str:
        """Consider a machine that does not answer for a while switched off."""
        self._profiles.async_pause()
        if not isinstance(err, MaroUnreachableError):
            # It answered, but not as expected.
            self._machine_answered()
            return super()._poll_failed(err)
        self._failed_polls = 0
        now = dt_util.utcnow()
        if self._unreachable_since is None:
            self._unreachable_since = now
        if self.data == STATUS_OFFLINE:
            return STATUS_OFFLINE
        if self.data is None:
            # Switched off already when the integration starts.
            LOGGER.info(
                "%s does not answer, considering it offline: %s",
                self.config_entry.title,
                err,
            )
            return STATUS_OFFLINE
        if now - self._unreachable_since >= OFFLINE_AFTER:
            LOGGER.info(
                "%s has not answered since %s, considering it offline: %s",
                self.config_entry.title,
                self._unreachable_since.isoformat(),
                err,
            )
            return STATUS_OFFLINE
        LOGGER.debug("%s does not answer: %s", self.config_entry.title, err)
        return self.data


class MaroProfilesCoordinator(MaroCoordinator[Profiles]):
    """Poll the brew profiles, rarely or not at all."""

    interval_option = CONF_PROFILES_INTERVAL
    default_interval = DEFAULT_PROFILES_INTERVAL

    def __init__(
        self, hass: HomeAssistant, config_entry: MaroConfigEntry, client: MaroClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client, "profiles")
        self._paused = False
        # Whether the profiles were ever fetched, rather than the placeholder.
        self.fetched = False

    async def _async_update_data(self) -> Profiles:
        if self._paused:
            # The machine does not answer the status, do not ask it for more.
            if self.data is None:
                # It was switched off when the integration started.
                return Profiles(active=None, profiles=[])
            if not self.last_update_success:
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="profiles_paused"
                )
            return self.data
        return await self._async_fetch(self.client.get_profiles())

    def _poll_failed(self, err: MaroError) -> Profiles:
        if self.data is None:
            # Do not fail the setup: the status works without the profiles,
            # which are polled again or reloaded with the button.
            LOGGER.warning(
                "Cannot fetch the profiles of %s: %s", self.config_entry.title, err
            )
            return Profiles(active=None, profiles=[])
        return super()._poll_failed(err)

    def _poll_succeeded(self) -> None:
        super()._poll_succeeded()
        if not self.fetched:
            self.fetched = True
            # The entities become available even if no profile exists, which
            # equals the placeholder and would not notify them.
            self.async_update_listeners()

    @callback
    def async_pause(self) -> None:
        """Skip the polls while the status poll does not work."""
        if self._paused:
            return
        self._paused = True
        LOGGER.debug("Pausing %s of %s", self.name, self.config_entry.title)

    @callback
    def async_resume(self) -> None:
        """Poll again, starting right away to catch up on missed changes."""
        if not self._paused:
            return
        self._paused = False
        LOGGER.debug("Resuming %s of %s", self.name, self.config_entry.title)
        if self.update_interval is not None or not self.fetched:
            self.config_entry.async_create_background_task(
                self.hass, self.async_refresh(), f"{self.name} resume"
            )
