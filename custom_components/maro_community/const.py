"""Constants for the MARO Community integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Final

from maro_api import MachineStatus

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
CONF_UPDATE_METHOD: Final = "update_method"
CONF_STATUS_INTERVAL: Final = "status_interval"
CONF_PROFILES_INTERVAL: Final = "profiles_interval"

# How the machine's changes reach Home Assistant: its event stream (server-sent
# events), or polling with the intervals below.
UPDATE_EVENTS: Final = "events"
UPDATE_POLLING: Final = "polling"
UPDATE_METHODS: Final = [UPDATE_EVENTS, UPDATE_POLLING]
DEFAULT_UPDATE_METHOD: Final = UPDATE_EVENTS

# Polling intervals in seconds; 0 disables polling.
DEFAULT_STATUS_INTERVAL: Final = 10
# Profiles rarely change; changes from Home Assistant return them anyway, and
# they can be reloaded on demand.
DEFAULT_PROFILES_INTERVAL: Final = 60

# Failed polls in a row that keep the last data before entities go unavailable.
TOLERATED_FAILED_POLLS: Final = 3
# A machine that does not answer at all for this long is switched off, which
# is a normal state, not an error. With the event stream, it is how long the
# stream may be lost before the status is offline, or unavailable.
OFFLINE_AFTER: Final = timedelta(minutes=2)

# The machine's certificate is issued for this name, not for its address.
CERT_HOSTNAME: Final = "maro-api"

STATUSES: Final = [status.value for status in MachineStatus]

# Not reported by the machine: it has not answered for OFFLINE_AFTER.
STATUS_OFFLINE: Final = "offline"

OFF_STATUSES: Final = frozenset(
    {MachineStatus.SLEEPING, MachineStatus.SHUTTING_DOWN, STATUS_OFFLINE}
)
