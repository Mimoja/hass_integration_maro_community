"""Config flow for the MARO Community integration.

The machine's certificate is fetched first. Unless it is the built-in one, it is
shown to the user. Only after the user confirmed it, the API token is sent, over
a connection that trusts nothing but that certificate.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime
from ipaddress import ip_address
import re
from typing import Any

from maro_api import (
    FINGERPRINT,
    CertificateInfo,
    MaroAuthError,
    MaroCertificateError,
    MaroClient,
    MaroConnectionError,
    MaroError,
    async_fetch_certificate,
    certificate_info,
    parse_service,
)
import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CERT_HOSTNAME,
    CONF_CERTIFICATE,
    CONF_MODEL,
    CONF_PROFILES_INTERVAL,
    CONF_STATUS_INTERVAL,
    DEFAULT_MODEL,
    DEFAULT_PROFILES_INTERVAL,
    DEFAULT_STATUS_INTERVAL,
    DOMAIN,
    LOGGER,
    MANUFACTURER,
    MODELS,
)

_HOSTNAME_RE = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*")
HOST_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})
TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
INTERVAL_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=0, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="s"
    )
)
OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_STATUS_INTERVAL): INTERVAL_SELECTOR,
        vol.Required(CONF_PROFILES_INTERVAL): INTERVAL_SELECTOR,
    }
)


class MaroConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a MARO espresso machine."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MaroOptionsFlow:
        """Return the options flow."""
        return MaroOptionsFlow()

    def __init__(self) -> None:
        """Initialize the flow."""
        self._host: str | None = None
        self._certificate: str | None = None
        self._machine_id: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the machine's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = _normalize_host(user_input[CONF_HOST])
            except ValueError:
                errors = {CONF_HOST: "invalid_host"}
            else:
                self._async_abort_entries_match({CONF_HOST: host})
                if not (errors := await self._async_fetch_certificate(host)):
                    return await self._async_step_trust()

        return self._async_show_host_form("user", user_input, errors)

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Set up a machine that announces its REST API over mDNS."""
        if discovery_info.ip_address.is_link_local:
            return self.async_abort(reason="link_local_address")
        host = str(discovery_info.ip_address)
        machine = parse_service(
            discovery_info.name,
            discovery_info.properties,
            host,
            discovery_info.port or 443,
        )
        if machine is None:
            return self.async_abort(reason="not_a_machine")
        # The machine's ID, unique in the fleet, e.g. mm1-eg-0-0001.
        machine_id = machine.id.lower()
        local_name = discovery_info.hostname.lower().removesuffix(".")

        await self.async_set_unique_id(machine_id)
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, machine_id
        )
        # An address follows the machine; a host name the user entered stays.
        updates = {CONF_HOST: host} if entry and _is_ip(entry.data[CONF_HOST]) else None
        self._abort_if_unique_id_configured(updates=updates)

        # A machine added by its address or name before it was discovered.
        for other in self._async_current_entries(include_ignore=False):
            if other.unique_id is None and other.data[CONF_HOST] in (host, local_name):
                self.hass.config_entries.async_update_entry(other, unique_id=machine_id)
                return self.async_abort(reason="already_configured")

        self.context["title_placeholders"] = {"name": machine.id}
        if errors := await self._async_fetch_certificate(host):
            return self.async_abort(reason=errors["base"])
        return await self._async_step_trust()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the machine's address or trust a new certificate."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                host = _normalize_host(user_input[CONF_HOST])
            except ValueError:
                errors = {CONF_HOST: "invalid_host"}
            else:
                if host != entry.data[CONF_HOST]:
                    self._async_abort_entries_match({CONF_HOST: host})
                if not (errors := await self._async_fetch_certificate(host)):
                    return await self._async_step_trust()

        return self._async_show_host_form(
            "reconfigure", user_input or entry.data, errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start when the token or the certificate is no longer accepted."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain the reauth, then fetch the machine's current certificate."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = self._get_reauth_entry().data[CONF_HOST]
            if not (errors := await self._async_fetch_certificate(host)):
                return await self._async_step_trust()

        return self._async_show_reauth_form(errors)

    def _async_show_host_form(
        self, step_id: str, values: Mapping[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(HOST_SCHEMA, values),  # type: ignore[arg-type]
            errors=errors,
        )

    def _async_show_reauth_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={
                CONF_HOST: self._get_reauth_entry().data[CONF_HOST]
            },
            errors=errors,
        )

    def _async_show_start_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Go back to the first step, which fetches the certificate again."""
        if self.source == SOURCE_REAUTH:
            return self._async_show_reauth_form(errors)
        step_id = "reconfigure" if self.source == SOURCE_RECONFIGURE else "user"
        return self._async_show_host_form(step_id, {CONF_HOST: self._host}, errors)

    async def _async_step_trust(self) -> ConfigFlowResult:
        """Skip the confirmation of the built-in certificate."""
        assert self._certificate is not None
        if certificate_info(self._certificate).fingerprint == FINGERPRINT:
            return await self.async_step_token()
        return await self.async_step_certificate()

    async def async_step_token(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API token; the machine presents the built-in certificate."""
        return await self._async_step_credentials("token", user_input)

    async def async_step_certificate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the certificate to trust and ask for the API token."""
        return await self._async_step_credentials("certificate", user_input)

    async def _async_step_credentials(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        assert self._host is not None
        assert self._certificate is not None
        errors: dict[str, str] = {}

        previous = self._previous_entry_data()
        # Reconfiguring may keep the token.
        token_required = previous is None or self.source == SOURCE_REAUTH

        if user_input is not None:
            token = user_input.get(CONF_TOKEN) or ""
            if not token and not token_required:
                token = (previous or {}).get(CONF_TOKEN, "")
            if not token:
                errors = {"base": "invalid_auth"}
            else:
                errors = await self._async_validate(
                    self._host, token, self._certificate
                )
            if errors.get("base") == "certificate_mismatch":
                # Trusting the certificate shown would never work.
                return self._async_show_start_form(errors)
            if not errors:
                data = {
                    CONF_HOST: self._host,
                    CONF_TOKEN: token,
                    CONF_CERTIFICATE: self._certificate,
                }
                if self.source in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
                    entry = (
                        self._get_reauth_entry()
                        if self.source == SOURCE_REAUTH
                        else self._get_reconfigure_entry()
                    )
                    if entry.unique_id not in (None, self._machine_id):
                        return self.async_abort(reason="wrong_machine")
                    return self.async_update_reload_and_abort(
                        entry, unique_id=self._machine_id, data_updates=data
                    )
                # Added by hand meanwhile, while this discovery waited.
                self._async_abort_entries_match({CONF_HOST: self._host})
                # A setup by hand takes over a discovery of the same machine.
                await self.async_set_unique_id(
                    self._machine_id, raise_on_progress=False
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"{MANUFACTURER} {MODELS[DEFAULT_MODEL]}",
                    data={**data, CONF_MODEL: DEFAULT_MODEL},
                )
        elif (
            step_id == "certificate"
            and previous is not None
            and not _same_certificate(previous[CONF_CERTIFICATE], self._certificate)
        ):
            errors["base"] = "certificate_changed"

        placeholders = {CONF_HOST: self._host}
        if step_id == "certificate":
            info = certificate_info(self._certificate)
            placeholders |= {
                "subject": info.subject,
                "issuer": info.issuer,
                "not_before": info.not_before.date().isoformat(),
                "not_after": info.not_after.date().isoformat(),
                "fingerprint": info.fingerprint,
            }
        token_key = vol.Required if token_required else vol.Optional
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({token_key(CONF_TOKEN): TOKEN_SELECTOR}),  # type: ignore[arg-type]
            description_placeholders=placeholders,
            errors=errors,
        )

    def _previous_entry_data(self) -> Mapping[str, Any] | None:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry().data
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry().data
        return None

    async def _async_fetch_certificate(self, host: str) -> dict[str, str]:
        """Fetch and check the certificate the machine presents."""
        try:
            pem = await async_fetch_certificate(host)
            validate_certificate(certificate_info(pem))
        except MaroConnectionError as err:
            LOGGER.debug("Cannot fetch the certificate of %s: %s", host, err)
            return {"base": "cannot_connect"}
        except MaroCertificateError as err:
            LOGGER.warning("The certificate of %s is not usable: %s", host, err)
            return {"base": "invalid_certificate"}

        self._host = host
        self._certificate = pem
        return {}

    async def _async_validate(
        self, host: str, token: str, certificate: str
    ) -> dict[str, str]:
        """Check the token over a connection trusting only the certificate."""
        client = MaroClient(
            host,
            token,
            session=async_get_clientsession(self.hass),
            fingerprint=certificate_info(certificate).fingerprint,
        )
        try:
            info = await client.get_info()
        except MaroAuthError:
            return {CONF_TOKEN: "invalid_auth"}
        except MaroCertificateError as err:
            LOGGER.warning("The certificate of %s changed meanwhile: %s", host, err)
            return {"base": "certificate_mismatch"}
        except MaroError as err:
            LOGGER.debug("Cannot connect to %s: %s", host, err)
            return {"base": "cannot_connect"}
        self._machine_id = info.id.lower()
        return {}


class MaroOptionsFlow(OptionsFlowWithReload):
    """Change the polling intervals; the entry reloads with them."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the polling intervals in seconds; 0 disables polling."""
        if user_input is not None:
            return self.async_create_entry(
                data={key: int(value) for key, value in user_input.items()}
            )

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA,  # type: ignore[arg-type]
                {
                    CONF_STATUS_INTERVAL: DEFAULT_STATUS_INTERVAL,
                    CONF_PROFILES_INTERVAL: DEFAULT_PROFILES_INTERVAL,
                    **self.config_entry.options,
                },
            ),
        )


def _normalize_host(host: str) -> str:
    """Return the canonical form of an IP address or host name.

    Raises ValueError for anything else, e.g. a URL, a port or a path.
    """
    host = host.strip()
    with suppress(ValueError):
        return str(ip_address(host.removeprefix("[").removesuffix("]")))
    host = host.lower().removesuffix(".")
    if len(host) > 253 or not _HOSTNAME_RE.fullmatch(host):
        raise ValueError(f"Invalid host: {host}")
    return host


def _is_ip(host: str) -> bool:
    try:
        ip_address(host)
    except ValueError:
        return False
    return True


def validate_certificate(info: CertificateInfo) -> None:
    """Check a certificate is usable before asking the user to trust it."""
    if CERT_HOSTNAME not in info.dns_names:
        raise MaroCertificateError(
            f"The certificate is not issued for {CERT_HOSTNAME}: {info.dns_names}"
        )
    now = datetime.now(UTC)
    if not info.not_before <= now <= info.not_after:
        raise MaroCertificateError(
            f"The certificate is only valid from {info.not_before} to {info.not_after}"
        )


def _same_certificate(first: str, second: str) -> bool:
    return certificate_info(first).fingerprint == certificate_info(second).fingerprint
