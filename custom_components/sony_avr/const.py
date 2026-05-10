"""Constants for the Sony AVR (Scalar Web API) integration."""
from __future__ import annotations

DOMAIN = "sony_avr"

DEFAULT_PORT = 10000
DEFAULT_NAME = "Sony AVR"
HTTP_TIMEOUT = 10
WS_RECONNECT_BACKOFF = (5, 10, 20, 30, 60)
POLL_FALLBACK_SECONDS = 600

SERVICE_SYSTEM = "system"
SERVICE_AUDIO = "audio"
SERVICE_AV_CONTENT = "avContent"
SERVICE_GUIDE = "guide"

MAIN_OUTPUT = "extOutput:zone?zone=1"

POWER_ACTIVE = "active"
POWER_STANDBY = "standby"
POWER_OFF = "off"

CONF_BASE_URL = "base_url"
CONF_MAIN_MAX_VOLUME = "main_max_volume"
