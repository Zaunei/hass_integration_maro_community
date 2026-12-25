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

# Seconds between recovery checks while the machine is offline or unavailable.
STATUS_INTERVAL: Final = 10

# Seconds between attempts to open an event stream the machine refused.
STREAM_RETRY_SECONDS: Final = 60
# Statuses that refuse the event stream only for now, handled like a lost
# connection rather than a refusal.
STREAM_TRANSIENT_STATUSES: Final = frozenset({408, 429})

# Failed refreshes in a row, e.g. with update_entity, that keep the last data
# before entities go unavailable.
TOLERATED_FAILED_REFRESHES: Final = 3
# A machine that does not answer at all for this long is switched off, which
# is a normal state, not an error. With the event stream, it is how long the
# stream may be lost before the status is offline, or unavailable.
OFFLINE_AFTER: Final = timedelta(minutes=2)

# The machine's certificate is issued for this name, not for its address.
CERT_HOSTNAME: Final = "maro-api"

# The cup tray's temperatures in °C. The machine switches it off at this one and
# below, and refuses more than the maximum.
CUP_TRAY_OFF: Final = 30
CUP_TRAY_MAX: Final = 55

STATUSES: Final = [status.value for status in MachineStatus]

# Not reported by the machine: it has not answered for OFFLINE_AFTER.
STATUS_OFFLINE: Final = "offline"

OFF_STATUSES: Final = frozenset(
    {MachineStatus.SLEEPING, MachineStatus.SHUTTING_DOWN, STATUS_OFFLINE}
)
