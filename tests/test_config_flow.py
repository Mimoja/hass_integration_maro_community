"""Tests of the config flow."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import timedelta
from ipaddress import ip_address
from unittest.mock import patch

from maro_api import certificate_info
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.maro_community.config_flow import _normalize_host
from custom_components.maro_community.const import (
    CONF_CERTIFICATE,
    CONF_MODEL,
    CONF_PROFILES_INTERVAL,
    CONF_STATUS_INTERVAL,
    DOMAIN,
    MODEL_1,
)
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .certs import ServerCertificate, create_server_certificate
from .fake_maro import TOKEN, FakeMaro

MACHINE_ID = "mm1-eg-0-0001"


def builtin_certificate(maro: FakeMaro) -> AbstractContextManager[str]:
    """Make the fake machine's certificate the built-in one."""
    return patch(
        "custom_components.maro_community.config_flow.FINGERPRINT",
        certificate_info(maro.certificate.cert_pem).fingerprint,
    )


async def test_user_flow(hass: HomeAssistant, maro: FakeMaro, maro_port: int) -> None:
    """Set up a machine: address, confirm certificate and token."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 127.0.0.1 "}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["errors"] == {}
    placeholders = result["description_placeholders"]
    assert (
        placeholders["fingerprint"]
        == certificate_info(maro.certificate.cert_pem).fingerprint
    )
    assert placeholders["subject"] == "CN=MARO Model 1 REST API"
    assert placeholders["issuer"] == "CN=MARO Root CA"
    # Nothing, in particular no token, was sent before the confirmation.
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "MARO Model 1"
    assert result["data"] == {
        CONF_HOST: "127.0.0.1",
        CONF_TOKEN: TOKEN,
        CONF_CERTIFICATE: maro.certificate.cert_pem,
        CONF_MODEL: MODEL_1,
    }
    # The ID the machine reports, as discovery finds it.
    assert result["result"].unique_id == MACHINE_ID
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED


async def test_user_flow_known_certificate(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Skip the confirmation of the built-in certificate."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with builtin_certificate(maro):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert result["errors"] == {}
    assert result["description_placeholders"] == {CONF_HOST: "127.0.0.1"}
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: "wrong"}
    )
    assert result["step_id"] == "token"
    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CERTIFICATE] == maro.certificate.cert_pem


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Show an error when the machine is not reachable."""
    await maro.stop()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_gone_before_token(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Show an error when the machine stops answering before the token is checked."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    await maro.stop()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    "server_certificate", [create_server_certificate(dns_names=("localhost",))]
)
async def test_user_flow_invalid_certificate(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Refuse a certificate that is not issued for maro-api."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_certificate"}


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Abort when the address is already configured."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_certificate_replaced(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    other_certificate: ServerCertificate,
) -> None:
    """Fetch the certificate again when it changed after it was shown."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"

    await maro.replace_certificate(other_certificate)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "certificate_mismatch"}
    schema = result["data_schema"].schema
    assert [key.description["suggested_value"] for key in schema] == ["127.0.0.1"]
    # The token was not sent to the certificate nobody confirmed.
    assert maro.requests == []

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"
    assert (
        result["description_placeholders"]["fingerprint"]
        == certificate_info(other_certificate.cert_pem).fingerprint
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_CERTIFICATE] == other_certificate.cert_pem


async def test_reauth_certificate_replaced(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
    other_certificate: ServerCertificate,
) -> None:
    """Go back to the start of the reauth when the certificate changed meanwhile."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "certificate"

    await maro.replace_certificate(other_certificate)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "certificate_mismatch"}


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        (" 192.168.1.50 ", "192.168.1.50"),
        ("FE80:0::0001", "fe80::1"),
        ("[fe80::1]", "fe80::1"),
        ("Maro.Local", "maro.local"),
    ],
)
def test_normalize_host(host: str, expected: str) -> None:
    """Store addresses in one form, so duplicates are found."""
    assert _normalize_host(host) == expected


async def test_reauth_new_certificate(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    other_certificate: ServerCertificate,
) -> None:
    """A changed certificate triggers a reauth to trust the new one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "127.0.0.1",
            CONF_TOKEN: TOKEN,
            CONF_CERTIFICATE: other_certificate.cert_pem,
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert maro.requests == []

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"
    assert result["errors"] == {"base": "certificate_changed"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data[CONF_CERTIFICATE] == maro.certificate.cert_pem
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_new_token(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """A rejected token triggers a reauth asking for a new one."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_TOKEN: "old"}
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    result = config_entry.async_get_active_flows(hass, {"reauth"})
    flow_id = next(iter(result))["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "certificate"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_TOKEN] == TOKEN


async def test_reauth_cannot_connect(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Offer a retry when the machine is unreachable during reauth."""
    config_entry.add_to_hass(hass)
    await maro.stop()
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {}
    assert result["description_placeholders"][CONF_HOST] == "127.0.0.1"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    await maro.start()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "certificate"


async def test_reconfigure_keeps_token(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Reconfigure the address and keep the token."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_HOST: "localhost"}
    )
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_HOST] == "127.0.0.1"
    assert config_entry.data[CONF_TOKEN] == TOKEN
    assert config_entry.unique_id == MACHINE_ID


async def test_reconfigure_other_machine(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """An address of another machine does not take over the entry."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        unique_id="mm1-eg-9-9999",
        data={**config_entry.data, CONF_HOST: "localhost"},
    )
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_machine"
    assert config_entry.data[CONF_HOST] == "localhost"
    assert config_entry.unique_id == "mm1-eg-9-9999"


async def test_reconfigure_loaded_entry(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reload a running entry after reconfiguring it."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data is not runtime
    assert "update listener" not in caplog.text


async def test_options_change_intervals(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Change the polling intervals; the entry reloads with them."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    runtime = config_entry.runtime_data
    assert runtime.status.update_interval == timedelta(seconds=10)
    assert runtime.profiles.update_interval == timedelta(minutes=1)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_STATUS_INTERVAL: 0, CONF_PROFILES_INTERVAL: 86400},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.options == {
        CONF_STATUS_INTERVAL: 0,
        CONF_PROFILES_INTERVAL: 86400,
    }
    assert config_entry.state is ConfigEntryState.LOADED
    runtime = config_entry.runtime_data
    assert runtime.status.update_interval is None
    assert runtime.profiles.update_interval == timedelta(days=1)
    # No poll is pending for the status anymore, one is for the profiles.
    assert runtime.status._unsub_refresh is None
    assert runtime.profiles._unsub_refresh is not None

    # The form shows the current values next time.
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    schema = result["data_schema"].schema
    suggested = {str(key): key.description["suggested_value"] for key in schema}
    assert suggested == {CONF_STATUS_INTERVAL: 0, CONF_PROFILES_INTERVAL: 86400}


async def test_options_reject_negative(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Refuse negative intervals."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    schema = result["data_schema"].schema
    suggested = {str(key): key.description["suggested_value"] for key in schema}
    assert suggested == {CONF_STATUS_INTERVAL: 10, CONF_PROFILES_INTERVAL: 60}

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_STATUS_INTERVAL: -1, CONF_PROFILES_INTERVAL: 0},
        )


async def test_reauth_empty_token(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """An empty token on reauth does not fall back to the rejected one."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "certificate"

    maro.requests.clear()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: ""}
    )
    assert result["step_id"] == "certificate"
    assert result["errors"] == {"base": "invalid_auth"}
    assert maro.requests == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.168.1.50", "192.168.1.50"),
        (" 192.168.1.50 ", "192.168.1.50"),
        ("::1", "::1"),
        ("[::1]", "::1"),
        ("[2001:DB8::1]", "2001:db8::1"),
        ("maro", "maro"),
        ("maro.local", "maro.local"),
        (" MARO.Local ", "maro.local"),
        ("maro.local.", "maro.local"),
        ("my-maro.example.com", "my-maro.example.com"),
        ("a" * 63 + ".local", "a" * 63 + ".local"),
    ],
)
def test_normalize_host_accepts(value: str, expected: str) -> None:
    """IP addresses and host names are accepted and normalized."""
    assert _normalize_host(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "http://maro.local",
        "https://192.168.1.50",
        "maro.local:443",
        "192.168.1.50:443",
        "maro.local/path",
        "user@maro.local",
        "maro local",
        "maro_local",
        "-maro.local",
        "maro-.local",
        "maro..local",
        ".maro.local",
        "a" * 64 + ".local",
        ".".join(["a" * 60] * 5),
        "[maro.local]",
    ],
)
def test_normalize_host_rejects(value: str) -> None:
    """URLs, ports, paths and malformed names are rejected."""
    with pytest.raises(ValueError):
        _normalize_host(value)


async def test_user_flow_invalid_host(hass: HomeAssistant) -> None:
    """A URL instead of an address shows an error on the host field."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "https://192.168.1.50"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_HOST: "invalid_host"}


def _discovery(
    address: str = "127.0.0.1",
    hostname: str = "MM1-EG-0-0001.local.",
    name: str = "MM1-EG-0-0001._maro._tcp.local.",
    properties: dict[str, str] | None = None,
) -> ZeroconfServiceInfo:
    return ZeroconfServiceInfo(
        ip_address=ip_address(address),
        ip_addresses=[ip_address(address)],
        hostname=hostname,
        name=name,
        port=443,
        type="_maro._tcp.local.",
        properties={"model": "mm1"} if properties is None else properties,
    )


async def test_zeroconf_flow(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Set up a discovered machine with its ID as the unique ID."""
    with builtin_certificate(maro):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert maro.requests == []
    flows = hass.config_entries.flow.async_progress()
    assert flows[0]["context"]["title_placeholders"] == {"name": "MM1-EG-0-0001"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == "127.0.0.1"
    assert result["result"].unique_id == MACHINE_ID


async def test_zeroconf_flow_unknown_certificate(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Show any other certificate before asking for the token."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "certificate"


async def test_zeroconf_flow_link_local(hass: HomeAssistant) -> None:
    """Abort when the machine announced only a link-local address."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery("fe80::1")
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "link_local_address"


async def test_zeroconf_flow_cannot_connect(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Abort when the machine announced itself but does not answer."""
    await maro.stop()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("192.0.2.1", "127.0.0.1"),
        ("mm1-eg-0-0001.local", "mm1-eg-0-0001.local"),
    ],
)
async def test_zeroconf_known_machine(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    configured: str,
    expected: str,
) -> None:
    """Follow a new address, but keep a host name the user entered."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        unique_id=MACHINE_ID,
        data={**config_entry.data, CONF_HOST: configured},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == expected


@pytest.mark.parametrize("configured", ["127.0.0.1", "mm1-eg-0-0001.local"])
async def test_zeroconf_adopts_manual_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, configured: str
) -> None:
    """Recognize a machine added by address or name instead of a second entry."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_HOST: configured}
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.unique_id == MACHINE_ID


async def test_zeroconf_flow_added_meanwhile(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Abort a waiting discovery once the machine was added by hand."""
    with builtin_certificate(maro):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
        )
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_machine_configured(
    hass: HomeAssistant,
    maro: FakeMaro,
    maro_port: int,
    config_entry: MockConfigEntry,
) -> None:
    """Abort when the machine is configured under another address."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        unique_id=MACHINE_ID,
        data={**config_entry.data, CONF_HOST: "mm1-eg-0-0001.local"},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["step_id"] == "certificate"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == "mm1-eg-0-0001.local"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_zeroconf_unique_id_from_service_name(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """The unique ID is the service's name, not the host name."""
    with builtin_certificate(maro):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data=_discovery(hostname="maro-kitchen.local."),
        )
    assert result["step_id"] == "token"
    flows = hass.config_entries.flow.async_progress()
    assert flows[0]["context"]["unique_id"] == MACHINE_ID

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MACHINE_ID


@pytest.mark.parametrize(
    ("name", "properties"),
    [
        ("MM1-EG-0-0001._http._tcp.local.", {"model": "mm1"}),
        ("MM1-EG-0-0001._maro._tcp.local.", {}),
        ("MM1-EG-0-0001._maro._tcp.local.", {"model": ""}),
    ],
    ids=["other_service", "no_model", "empty_model"],
)
async def test_zeroconf_not_a_machine(
    hass: HomeAssistant, name: str, properties: dict[str, str]
) -> None:
    """Abort for an announcement that is not a machine's."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=_discovery(name=name, properties=properties),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_a_machine"


async def test_user_flow_takes_over_discovery(
    hass: HomeAssistant, maro: FakeMaro, maro_port: int
) -> None:
    """Adding a discovered machine by hand ends its discovery."""
    with builtin_certificate(maro):
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=_discovery()
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["step_id"] == "token"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MACHINE_ID
    assert hass.config_entries.flow.async_progress() == []
