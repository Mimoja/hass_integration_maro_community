"""Tests of the entities."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from maro_api import Action, MaroClient, MaroNotFoundError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community.const import CARD_URL, DOMAIN, MODEL_1
from custom_components.maro_community.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.maro_community.select import _unique
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.select import (
    ATTR_OPTION,
    DOMAIN as SELECT_DOMAIN,
    SERVICE_SELECT_OPTION,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .fake_maro import TOKEN, FakeMaro, until

CARD_JS = (
    Path(__file__).parents[1]
    / "custom_components/maro_community/www/maro-community-card.js"
)
STATUS = "sensor.maro_model_1_status"
POWER = "switch.maro_model_1_heating"
ROASTER = "select.maro_model_1_roaster"
COFFEE = "select.maro_model_1_coffee"
PROFILE = "select.maro_model_1_brew_profile"
RELOAD = "button.maro_model_1_reload_profiles"


async def test_states(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Expose the machine's state."""
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(POWER).state == STATE_OFF

    roaster = hass.states.get(ROASTER)
    assert roaster.state == "Kaffeerösterei"
    assert roaster.attributes["options"] == ["Kaffeerösterei"]
    coffee = hass.states.get(COFFEE)
    assert coffee.state == "Fazenda Santa Ines"
    assert coffee.attributes["options"] == ["Fazenda Santa Ines", "Ethiopia Guji"]
    profile = hass.states.get(PROFILE)
    assert profile.state == "Classic"
    assert profile.attributes["options"] == ["Classic"]
    assert profile.attributes["profile_id"] == "1/2/3"
    assert profile.attributes["mode"] == "expert"

    reload = er.async_get(hass).async_get(RELOAD)
    assert reload.entity_category is EntityCategory.CONFIG


async def select(hass: HomeAssistant, entity_id: str, option: str) -> None:
    """Select an option of a select entity."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: option},
        blocking=True,
    )


def profile_requests(maro: FakeMaro) -> int:
    """Count the requests of the profile list."""
    return maro.requests.count(("GET", "/api/v1/profiles", f"Bearer {TOKEN}"))


async def test_power(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Wake the machine and send it to sleep."""
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
    )
    assert maro.status == "preheating"
    assert hass.states.get(POWER).state == STATE_ON
    assert hass.states.get(STATUS).state == "preheating"

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: POWER}, blocking=True
    )
    assert maro.status == "sleeping"
    assert hass.states.get(POWER).state == STATE_OFF


async def test_busy(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Tell the user when the machine is busy."""
    maro.status = "steaming"
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "machine_busy"


async def test_action_not_found(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """A 404 of an action is not about a profile."""
    with (
        patch.object(
            setup_entry.runtime_data.client,
            "post_action",
            side_effect=MaroNotFoundError("POST /api/v1/action: 404 Not Found", 404),
        ) as post_action,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "communication_error"
    post_action.assert_called_once_with(Action.PREHEAT)


async def test_select_profile(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Select a brew profile by browsing to it."""
    await select(hass, COFFEE, "Ethiopia Guji")
    # Browsing does not change the machine.
    assert maro.active == "1/2/3"
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN
    assert hass.states.get(PROFILE).attributes["options"] == ["Turbo"]
    assert hass.states.get(PROFILE).attributes["profile_id"] == "1/2/3"

    await select(hass, PROFILE, "Turbo")
    assert maro.active == "1/4/5"
    state = hass.states.get(PROFILE)
    assert state.state == "Turbo"
    assert state.attributes["mode"] == "extreme"
    assert hass.states.get(COFFEE).state == "Ethiopia Guji"
    # The answer carries the profiles, no reload needed.
    assert profile_requests(maro) == 1


async def test_browse_profiles(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Offer only the coffees of the roaster and the profiles of the coffee."""
    maro.profiles += [
        {**maro.profiles[0], "id": "1/2/6", "name": "Slow"},
        {
            "id": "3/1/1",
            "name": "Fruity",
            "coffee": "Kenya AA",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        },
        {
            "id": "3/7/1",
            "name": "Sweet",
            "coffee": "Brazil",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        },
    ]
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ROASTER).attributes["options"] == [
        "Kaffeerösterei",
        "ACME Roaster",
    ]
    assert hass.states.get(PROFILE).attributes["options"] == ["Classic", "Slow"]

    # A roaster shows its first coffee, and no profile of it is active.
    await select(hass, ROASTER, "ACME Roaster")
    assert maro.active == "1/2/3"
    assert hass.states.get(ROASTER).state == "ACME Roaster"
    assert hass.states.get(COFFEE).state == "Kenya AA"
    assert hass.states.get(COFFEE).attributes["options"] == ["Kenya AA", "Brazil"]
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN
    assert hass.states.get(PROFILE).attributes["options"] == ["Fruity"]

    await select(hass, COFFEE, "Brazil")
    assert hass.states.get(PROFILE).attributes["options"] == ["Sweet"]
    await select(hass, PROFILE, "Sweet")
    assert maro.active == "3/7/1"
    assert hass.states.get(PROFILE).state == "Sweet"

    # Browsing away stays until the machine's profile changes.
    await select(hass, ROASTER, "Kaffeerösterei")
    await config_entry.runtime_data.profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei"
    assert hass.states.get(PROFILE).state == STATE_UNKNOWN

    maro.active = "1/2/6"
    await config_entry.runtime_data.profiles.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei"
    assert hass.states.get(COFFEE).state == "Fazenda Santa Ines"
    assert hass.states.get(PROFILE).state == "Slow"


async def test_no_profiles(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Follow the machine when its profiles are all deleted."""
    await until(hass, lambda: setup_entry.runtime_data.listener.connected)
    maro.profiles = []
    maro.active = None
    maro.push_profiles()
    await until(hass, lambda: hass.states.get(ROASTER).state == STATE_UNKNOWN)
    assert hass.states.get(ROASTER).attributes["options"] == []
    assert hass.states.get(COFFEE).state == STATE_UNKNOWN
    profile = hass.states.get(PROFILE)
    assert profile.state == STATE_UNKNOWN
    assert profile.attributes["options"] == []
    assert profile.attributes["profile_id"] is None


async def test_select_unknown_profile(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Reload the profiles when the machine no longer knows the selected one."""
    await select(hass, COFFEE, "Ethiopia Guji")
    del maro.profiles[1]
    with pytest.raises(ServiceValidationError) as err:
        await select(hass, PROFILE, "Turbo")
    assert err.value.translation_key == "profile_not_found"
    await hass.async_block_till_done()
    # The coffee is gone, so the browser is back to a coffee that exists.
    assert hass.states.get(COFFEE).attributes["options"] == ["Fazenda Santa Ines"]
    assert hass.states.get(COFFEE).state == "Fazenda Santa Ines"
    assert hass.states.get(PROFILE).attributes["options"] == ["Classic"]


async def test_reload_profiles(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Reload the profiles on demand, with the button or update_entity."""
    maro.profiles.append(
        {
            "id": "3/1/1",
            "name": "Slow",
            "coffee": "Kenya AA",
            "roaster": "ACME Roaster",
            "mode": "explorer",
        }
    )
    maro.active = "3/1/1"
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: RELOAD}, blocking=True
    )
    assert profile_requests(maro) == 2
    assert hass.states.get(ROASTER).state == "ACME Roaster"
    assert hass.states.get(ROASTER).attributes["options"] == [
        "Kaffeerösterei",
        "ACME Roaster",
    ]
    assert hass.states.get(COFFEE).state == "Kenya AA"
    assert hass.states.get(PROFILE).state == "Slow"

    maro.active = "1/2/3"
    await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant", "update_entity", {ATTR_ENTITY_ID: PROFILE}, blocking=True
    )
    assert profile_requests(maro) == 3
    assert hass.states.get(PROFILE).state == "Classic"


async def test_reload_profiles_unreachable(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Tell the user when reloading fails."""
    await maro.stop()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: RELOAD}, blocking=True
        )
    assert err.value.translation_key == "communication_error"


async def test_token_revoked(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Start a reauth when an action is rejected for the token."""
    maro.requests.clear()
    setup_entry.runtime_data.client._token = "revoked"
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: POWER}, blocking=True
        )
    assert err.value.translation_key == "reauth_required"
    await hass.async_block_till_done()
    assert list(setup_entry.async_get_active_flows(hass, {"reauth"}))


async def test_duplicate_labels(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Keep options unique when roasters, coffees or profiles look alike."""
    maro.profiles.append({**maro.profiles[0], "id": "2/3/4"})
    maro.profiles.append({**maro.profiles[0], "id": "2/3/9"})
    maro.active = "2/3/9"
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "Kaffeerösterei [2]"
    assert hass.states.get(ROASTER).attributes["options"] == [
        "Kaffeerösterei [1]",
        "Kaffeerösterei [2]",
    ]
    assert hass.states.get(COFFEE).state == "Fazenda Santa Ines"
    assert hass.states.get(COFFEE).attributes["options"] == ["Fazenda Santa Ines"]
    # Same name and mode: only the ID tells them apart.
    assert hass.states.get(PROFILE).state == "Classic [2/3/9]"
    assert hass.states.get(PROFILE).attributes["options"] == [
        "Classic [2/3/4]",
        "Classic [2/3/9]",
    ]


async def test_real_profiles(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Browse an excerpt of the profiles of a real machine."""
    maro.profiles = [
        {"id": i, "name": n, "coffee": c, "roaster": r, "mode": m}
        for i, n, c, r, m in [
            ("2/0/0", "Light Roast Espresso", "Mazateca", "Mondbohne", "expert"),
            ("2/1/0", "Light Roast Espresso", "Bookkisa", "Mondbohne", "expert"),
            ("2/1/1", "Light Roast Espresso", "Bookkisa", "Mondbohne", "explorer"),
            ("2/2/0", "Espresso", "8/Planeten", "Mondbohne", "expert"),
            ("2/2/1", "Handhebel", "8/Planeten", "Mondbohne", "extreme"),
            (
                "20/0/0",
                "Light Roast Espresso",
                "CHELCHELE",
                "ZWERG & GÜNTHER",
                "expert",
            ),
            ("28/1/5", "KURZ UND KNACKIG NZ", "MIX MIX", "MARO", "expert"),
            ("28/1/6", "KARACHO NZ", "MIX MIX", "MARO", "expert"),
        ]
    ]
    maro.active = "28/1/6"
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ROASTER).state == "MARO"
    assert hass.states.get(ROASTER).attributes["options"] == [
        "Mondbohne",
        "ZWERG & GÜNTHER",
        "MARO",
    ]
    assert hass.states.get(COFFEE).state == "MIX MIX"
    assert hass.states.get(PROFILE).state == "KARACHO NZ"
    assert hass.states.get(PROFILE).attributes["options"] == [
        "KURZ UND KNACKIG NZ",
        "KARACHO NZ",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: ROASTER, ATTR_OPTION: "Mondbohne"},
        blocking=True,
    )
    assert hass.states.get(COFFEE).attributes["options"] == [
        "Mazateca",
        "Bookkisa",
        "8/Planeten",
    ]
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: COFFEE, ATTR_OPTION: "Bookkisa"},
        blocking=True,
    )
    # Same name: the mode tells them apart.
    assert hass.states.get(PROFILE).attributes["options"] == [
        "Light Roast Espresso [Expert]",
        "Light Roast Espresso [Explorer]",
    ]
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: PROFILE, ATTR_OPTION: "Light Roast Espresso [Explorer]"},
        blocking=True,
    )
    assert maro.active == "2/1/1"
    assert hass.states.get(PROFILE).state == "Light Roast Espresso [Explorer]"


async def test_diagnostics_and_unload(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Redact secrets in diagnostics and unload cleanly."""
    await until(hass, lambda: setup_entry.runtime_data.listener.connected)
    diagnostics = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert diagnostics["entry"] == {
        "host": "**REDACTED**",
        "token": "**REDACTED**",
        "model": "model_1",
    }
    assert diagnostics["certificate"]["subject"] == "CN=MARO Model 1 REST API"
    assert diagnostics["connected"] is True
    assert diagnostics["status"] == "sleeping"
    assert diagnostics["profiles"]["active"] == "1/2/3"

    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert setup_entry.state is ConfigEntryState.NOT_LOADED


async def test_multiple_machines(
    hass: HomeAssistant,
    maro: FakeMaro,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Set up two machines side by side, each with its own device and entities."""
    other = FakeMaro(maro.certificate, maro.ssl_context, status="idle")
    await other.start()
    ports = {"192.0.2.1": maro.port, "192.0.2.2": other.port}

    def client(host: str, token: str, **kwargs: Any) -> MaroClient:
        return MaroClient("127.0.0.1", token, **kwargs, port=ports[host])

    first = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        data={**config_entry.data, CONF_HOST: "192.0.2.1"},
    )
    second = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        data={**config_entry.data, CONF_HOST: "192.0.2.2"},
    )
    with patch("custom_components.maro_community.MaroClient", client):
        for entry in (first, second):
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.LOADED

    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(f"{STATUS}_2").state == "idle"
    devices = [
        dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        for entry in (first, second)
    ]
    assert [len(entry_devices) for entry_devices in devices] == [1, 1]
    assert devices[0][0].id != devices[1][0].id
    assert devices[0][0].manufacturer == "MARO"
    assert devices[0][0].model == "Model 1"
    assert devices[0][0].model_id == MODEL_1

    for entry in (first, second):
        assert await hass.config_entries.async_unload(entry.entry_id)
    await other.stop()


def test_unique_labels_never_collide() -> None:
    """A name equal to another's tagged label keeps every entry."""
    labels = _unique([("a", "Foo [bar]", "x"), ("b", "Foo", "y"), ("c", "Foo", "bar")])
    assert sorted(labels.values()) == ["a", "b", "c"]


async def test_card(
    hass: HomeAssistant, mock_frontend: MagicMock, setup_entry: MockConfigEntry
) -> None:
    """Serve the card, which finds the entities by their translation keys."""
    mock_frontend.assert_called_once_with(hass, CARD_URL)
    registry = er.async_get(hass)
    for entity_id, translation_key in (
        (STATUS, "status"),
        (POWER, "power"),
        (ROASTER, "roaster"),
        (COFFEE, "coffee"),
        (PROFILE, "profile"),
        (RELOAD, "reload_profiles"),
    ):
        assert registry.async_get(entity_id).translation_key == translation_key
        assert f'"{translation_key}"' in CARD_JS.read_text()
