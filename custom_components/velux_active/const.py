"""Constants for the Velux Active with Netatmo integration."""

from __future__ import annotations

import logging
from datetime import timedelta

DOMAIN = "velux_active"
MANUFACTURER = "VELUX"
CONTROL_URL = "https://home.netatmo.com/control"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_TOKEN_EXPIRES_AT = "token_expires_at"
CONF_HASH_SIGN_KEY = "hash_sign_key"
CONF_SIGN_KEY_ID = "sign_key_id"
# Gateway the single stored key was paired with. Signed commands are refused
# for windows on any other gateway. Empty for manual/legacy keys (no check).
CONF_SIGN_KEY_GATEWAY_ID = "sign_key_gateway_id"
UPDATE_INTERVAL = timedelta(seconds=30)
DEFAULT_TIMEOUT = 10.0

VELUX_API_URL = "https://app.velux-active.com"
VELUX_APP_TYPE = "app_velux"
VELUX_APP_VERSION = "791304000"

GETCONFIGS_ENDPOINT = "/syncapi/v1/getconfigs"
SETCONFIGS_ENDPOINT = "/syncapi/v1/setconfigs"
SETSTATE_SYNC_ENDPOINT = "/syncapi/v1/setstate"
CONTROLLED_OPENERS_OPTIONS = ("windows", "external_covers")

LOGGER = logging.getLogger(__package__)
