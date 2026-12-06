"""The MARO Community integration."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_HOST, CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import MaroClient
from .const import CARD_URL, CONF_CERTIFICATE, DOMAIN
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

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the dashboard card and load it in the frontend."""
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                CARD_URL,
                str(Path(__file__).parent / "www" / "maro-community-card.js"),
                cache_headers=False,
            )
        ]
    )
    add_extra_js_url(hass, CARD_URL)
    return True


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
