"""Constants for the MARO Community integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Final

# Not "maro", which is left free for an official integration.
DOMAIN: Final = "maro_community"
LOGGER = logging.getLogger(__package__)

CARD_URL: Final = f"/{DOMAIN}/maro-community-card.js"

MANUFACTURER: Final = "MARO"
DEFAULT_PORT: Final = 443

# The supported machines, by the key stored in the config entry. The machine
# does not report its model, so the config flow assumes the only one so far.
MODEL_1: Final = "model_1"
MODELS: Final = {MODEL_1: "Model 1"}
DEFAULT_MODEL: Final = MODEL_1

CONF_CERTIFICATE: Final = "certificate"
CONF_MODEL: Final = "model"
CONF_STATUS_INTERVAL: Final = "status_interval"
CONF_PROFILES_INTERVAL: Final = "profiles_interval"

# Polling intervals in seconds; 0 disables polling.
DEFAULT_STATUS_INTERVAL: Final = 10
# Profiles rarely change; changes from Home Assistant return them anyway, and
# they can be reloaded on demand.
DEFAULT_PROFILES_INTERVAL: Final = 60

# Failed polls in a row that keep the last data before entities go unavailable.
TOLERATED_FAILED_POLLS: Final = 3
# A machine that does not answer at all for this long is switched off, which
# is a normal state, not an error.
OFFLINE_AFTER: Final = timedelta(minutes=2)

# The machine's certificate is issued for this name, not for its address.
CERT_HOSTNAME: Final = "maro-api"

STATUSES: Final = [
    "sleeping",
    "starting",
    "idle",
    "circulating",
    "brewing",
    "cleaning",
    "hotwater",
    "steaming",
    "cooling",
    "flushing",
    "water_empty",
    "water_full",
    "preheating",
    "preheated",
    "panic",
    "shutting_down",
    "service",
]

# Not reported by the machine: it has not answered for OFFLINE_AFTER.
STATUS_OFFLINE: Final = "offline"

OFF_STATUSES: Final = frozenset({"sleeping", "shutting_down", STATUS_OFFLINE})

ACTION_PREHEAT: Final = "preheat"
ACTION_SLEEP: Final = "sleep"
