"""Tests of the setup and of the updates over the machine's event stream."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.maro_community.const import UNAVAILABLE_AFTER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .fake_maro import TOKEN, FakeMaro, until

STATUS = "sensor.maro_model_1_status"
POWER = "switch.maro_model_1_heating"
COFFEE = "select.maro_model_1_coffee"
PROFILE = "select.maro_model_1_brew_profile"
RELOAD = "button.maro_model_1_reload_profiles"
MACHINE = (STATUS, POWER, COFFEE, PROFILE)


def requests(maro: FakeMaro, path: str) -> int:
    """Count the requests of a path."""
    return maro.requests.count(("GET", path, f"Bearer {TOKEN}"))


def unavailable(hass: HomeAssistant) -> list[str]:
    """Return the machine's entities that are unavailable."""
    return [e for e in MACHINE if hass.states.get(e).state == STATE_UNAVAILABLE]


async def wait(hass: HomeAssistant, delta: timedelta) -> None:
    """Let time pass for Home Assistant's timers."""
    async_fire_time_changed(hass, dt_util.utcnow() + delta)
    await hass.async_block_till_done()


async def test_setup(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Fetch once at setup, then follow the event stream instead of polling."""
    runtime = setup_entry.runtime_data
    assert runtime.status.update_interval is None
    assert runtime.profiles.update_interval is None
    assert hass.states.get(STATUS).state == "sleeping"
    assert hass.states.get(PROFILE).state == "Classic"

    await until(hass, lambda: runtime.listener.connected)
    assert maro.streams == 1
    await wait(hass, timedelta(seconds=60))
    assert requests(maro, "/api/v1/status") == 1
    assert requests(maro, "/api/v1/profiles") == 1
    assert requests(maro, "/api/v1/events") == 1


async def test_events_update_entities(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Status and profile events update the entities."""
    await until(hass, lambda: setup_entry.runtime_data.listener.connected)

    maro.push_status("brewing")
    await until(hass, lambda: hass.states.get(STATUS).state == "brewing")
    assert hass.states.get(POWER).state == STATE_ON

    maro.push_status("something_new")
    await until(hass, lambda: hass.states.get(STATUS).state == STATE_UNKNOWN)
    maro.push_status("something_new")
    maro.push_status("sleeping")
    await until(hass, lambda: hass.states.get(POWER).state == STATE_OFF)
    assert caplog.text.count("Unknown machine status 'something_new'") == 1

    maro.active = "1/4/5"
    maro.push_profiles()
    await until(hass, lambda: hass.states.get(PROFILE).state == "Turbo")
    assert hass.states.get(COFFEE).state == "Ethiopia Guji"

    assert requests(maro, "/api/v1/status") == 1
    assert requests(maro, "/api/v1/profiles") == 1


async def test_unavailable_after_grace(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A lost stream makes the entities unavailable after the grace time only."""
    listener = setup_entry.runtime_data.listener
    await until(hass, lambda: listener.connected)
    await maro.stop()
    await until(hass, lambda: not listener.connected)

    await wait(hass, UNAVAILABLE_AFTER - timedelta(seconds=1))
    assert unavailable(hass) == []
    assert hass.states.get(STATUS).state == "sleeping"

    await wait(hass, UNAVAILABLE_AFTER + timedelta(seconds=1))
    assert unavailable(hass) == list(MACHINE)
    # The profiles can still be reloaded by hand.
    assert hass.states.get(RELOAD).state != STATE_UNAVAILABLE
    assert caplog.text.count("MARO Model 1 is unavailable") == 1
    assert "Error requesting" not in caplog.text

    # Back by itself, with what the machine reports now.
    maro.status = "idle"
    await maro.start()
    await until(hass, lambda: unavailable(hass) == [])
    assert hass.states.get(STATUS).state == "idle"
    assert hass.states.get(PROFILE).state == "Classic"
    assert caplog.text.count("MARO Model 1 answers again") == 1
    # The events bring everything back, no request needed.
    assert requests(maro, "/api/v1/status") == 1
    assert requests(maro, "/api/v1/profiles") == 1


async def test_reconnect_within_grace(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stream that comes back within the grace time goes unnoticed."""
    listener = setup_entry.runtime_data.listener
    await until(hass, lambda: listener.connected)
    maro.close_streams()
    await until(hass, lambda: maro.streams_opened == 2 and listener.connected)

    await wait(hass, UNAVAILABLE_AFTER * 2)
    assert unavailable(hass) == []
    assert "unavailable" not in caplog.text
    assert "answers again" not in caplog.text

    # A later outage gets its full grace time again.
    await maro.stop()
    await until(hass, lambda: not listener.connected)
    await wait(hass, UNAVAILABLE_AFTER / 2)
    assert unavailable(hass) == []


async def test_setup_machine_off(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int, config_entry: MockConfigEntry
) -> None:
    """Retry the setup of a machine that is switched off until it answers."""
    await maro.stop()
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.reason is not None

    await maro.start()
    await wait(hass, timedelta(minutes=1))
    await until(hass, lambda: config_entry.state is ConfigEntryState.LOADED)
    assert hass.states.get(STATUS).state == "sleeping"


@pytest.mark.parametrize("path", ["/api/v1/status", "/api/v1/profiles"])
async def test_setup_old_firmware(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
    path: str,
) -> None:
    """A machine without the REST API v1 needs a firmware update."""
    maro.answers[path] = (404, "Not Found")
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.error_reason_translation_key == "unsupported_firmware"


async def test_stream_auth_error(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """A rejected token on the stream makes the entities unavailable at once."""
    listener = setup_entry.runtime_data.listener
    await until(hass, lambda: listener.connected)
    setup_entry.runtime_data.client._token = "revoked"
    maro.close_streams()
    await until(
        hass, lambda: list(setup_entry.async_get_active_flows(hass, {"reauth"}))
    )
    assert unavailable(hass) == list(MACHINE)
    assert not setup_entry._background_tasks


async def test_stream_auth_error_while_unavailable(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A machine back with a new token asks for it, logging the outage once."""
    listener = setup_entry.runtime_data.listener
    await until(hass, lambda: listener.connected)
    await maro.stop()
    await until(hass, lambda: not listener.connected)
    await wait(hass, UNAVAILABLE_AFTER + timedelta(seconds=1))
    assert unavailable(hass) == list(MACHINE)

    setup_entry.runtime_data.client._token = "revoked"
    await maro.start()
    await until(
        hass, lambda: list(setup_entry.async_get_active_flows(hass, {"reauth"}))
    )
    assert unavailable(hass) == list(MACHINE)
    assert caplog.text.count("MARO Model 1 is unavailable") == 1


async def test_stream_refused(
    hass: HomeAssistant,
    maro: FakeMaro,
    setup_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stop listening when the machine refuses the stream."""
    listener = setup_entry.runtime_data.listener
    await until(hass, lambda: listener.connected)
    maro.answers["/api/v1/events"] = (400, "Bad Request")
    maro.close_streams()
    await until(hass, lambda: not setup_entry._background_tasks)
    assert unavailable(hass) == list(MACHINE)
    assert "refused the event stream" in caplog.text
    assert maro.streams_opened == 1
    assert requests(maro, "/api/v1/events") == 2


async def test_unload_during_outage(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Unloading while the machine does not answer leaves no timer behind."""
    listener = setup_entry.runtime_data.listener
    await until(hass, lambda: listener.connected)
    await maro.stop()
    await until(hass, lambda: not listener.connected)
    assert listener._cancel_grace is not None

    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert setup_entry.state is ConfigEntryState.NOT_LOADED
    assert not setup_entry._background_tasks
    assert listener._cancel_grace is None


async def test_unload_closes_stream(
    hass: HomeAssistant, maro: FakeMaro, setup_entry: MockConfigEntry
) -> None:
    """Unloading an entry that listens ends its stream."""
    await until(hass, lambda: setup_entry.runtime_data.listener.connected)
    assert maro.streams == 1
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert not setup_entry._background_tasks
    # The machine notices when it sends the next event.
    maro.push_status("idle")
    await until(hass, lambda: maro.streams == 0)
