"""Sensor entities for Sony AVR (now-playing introspection)."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MAIN_OUTPUT
from .coordinator import SonyAvrCoordinator

_LOGGER = logging.getLogger(__name__)

# Fields that getPlayingContentInfo / notifyPlayingContentInfo may include and
# that contain useful "what's playing" detail. The first present value wins as
# the sensor's primary state. Field names follow Sony's Audio Control API spec —
# DN1080 may expose a subset.
_FORMAT_FIELDS = (
    "audioInfo",
    "audioCodec",
    "audioFormat",
    "audioChannel",
    "dolbyDigitalFormat",
    "dispNum",
)

# These fields are already represented elsewhere (source on media_player).
# Hide them from the sensor's attribute dump.
_ATTR_BLACKLIST = {"output", "uri", "source"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SonyAvrCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SonyAvrAudioFormatSensor(coordinator, entry)])


class SonyAvrAudioFormatSensor(
    CoordinatorEntity[SonyAvrCoordinator], SensorEntity
):
    """Surfaces whatever format/now-playing info DN1080 returns for the main zone.

    Sony's API for STR-DN1080 returns a small `getPlayingContentInfo`
    payload (typically just output/uri/source/title), so the state may be
    `None` for HDMI inputs that don't report format. We still expose the
    full payload as attributes so users can see what the device reports
    and build templates against it.
    """

    _attr_has_entity_name = True
    _attr_name = "Audio format"
    _attr_icon = "mdi:music-clef-treble"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: SonyAvrCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{entry.unique_id or entry.entry_id}_audio_format"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            name=coordinator.device_name,
            manufacturer="Sony",
            model=coordinator.model or "AVR",
            sw_version=coordinator.sw_version,
            connections={(CONNECTION_NETWORK_MAC, coordinator.mac_address)}
            if coordinator.mac_address
            else set(),
        )

    def _info(self) -> dict[str, Any]:
        zones = (self.coordinator.data or {}).get("zones") or {}
        return (zones.get(MAIN_OUTPUT) or {}).get("playing_info") or {}

    @property
    def native_value(self) -> str | None:
        info = self._info()
        for field in _FORMAT_FIELDS:
            value = info.get(field)
            if value:
                return str(value)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            k: v for k, v in self._info().items() if k not in _ATTR_BLACKLIST
        }
