"""The MARO Community integration."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import MaroClient
from .const import CONF_CERTIFICATE
from .coordinator import (
    MaroConfigEntry,
    MaroProfilesCoordinator,
    MaroRuntimeData,
    MaroStatusCoordinator,
)
from .tls import create_ssl_context

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: MaroConfigEntry) -> bool:
    """Set up a MARO espresso machine from a config entry."""
    ssl_context = await hass.async_add_executor_job(
        create_ssl_context, entry.data[CONF_CERTIFICATE]
    )
    client = MaroClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_TOKEN],
        ssl_context,
    )
    profiles = MaroProfilesCoordinator(hass, entry, client)
    status = MaroStatusCoordinator(hass, entry, client, profiles)
    await status.async_config_entry_first_refresh()
    await profiles.async_config_entry_first_refresh()
    entry.runtime_data = MaroRuntimeData(client, status, profiles)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MaroConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
