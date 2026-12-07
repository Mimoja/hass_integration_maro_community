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

# The supported machines, by the key stored in the config entry. The machine
# does not report its model, so the config flow assumes the only one so far.
MODEL_1: Final = "model_1"
MODELS: Final = {MODEL_1: "Model 1"}
DEFAULT_MODEL: Final = MODEL_1

CONF_CERTIFICATE: Final = "certificate"
CONF_MODEL: Final = "model"

# After the event stream broke for this long, the entities become unavailable.
UNAVAILABLE_AFTER: Final = timedelta(seconds=30)
# The first delay in seconds before reconnecting to the event stream; it
# doubles with each failed attempt.
RECONNECT_DELAY: Final = 1.0
# Seconds at most between attempts, so a machine switched on is back soon.
RECONNECT_MAX_DELAY: Final = 15.0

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

OFF_STATUSES: Final = frozenset({"sleeping", "shutting_down"})
