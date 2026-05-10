"""Media player platform for Sony AVR (one entity per zone)."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SonyAvrError
from .const import CONF_MAIN_MAX_VOLUME, DOMAIN, MAIN_OUTPUT, POWER_ACTIVE
from .coordinator import SonyAvrCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SonyAvrCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        SonyAvrMediaPlayer(
            coordinator,
            entry,
            zone_uri=zone["uri"],
            zone_title=zone["title"],
            is_main=zone["uri"] == MAIN_OUTPUT,
        )
        for zone in coordinator.zones
    ]
    async_add_entities(entities)


class SonyAvrMediaPlayer(CoordinatorEntity[SonyAvrCoordinator], MediaPlayerEntity):
    """A single zone of a Sony AVR.

    The main zone uses `setPowerStatus` for power; sub-zones use
    `setActiveTerminal` so the receiver can stay awake while a single
    output is silenced.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SonyAvrCoordinator,
        entry: ConfigEntry,
        *,
        zone_uri: str,
        zone_title: str,
        is_main: bool,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._zone_uri = zone_uri
        self._is_main = is_main
        if is_main:
            self._attr_name = None
            unique_suffix = "main"
        else:
            self._attr_name = zone_title
            unique_suffix = zone_uri.replace(":", "_").replace("?", "_").replace(
                "=", "_"
            )
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{unique_suffix}"
        self._attr_supported_features = (
            MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.VOLUME_SET
            | MediaPlayerEntityFeature.VOLUME_STEP
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.SELECT_SOURCE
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

    def _zone_state(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get("zones") or {}).get(
            self._zone_uri, {}
        )

    def _effective_max_volume(self, zs: dict[str, Any]) -> int:
        """Device-reported max, optionally capped by the main-zone override."""
        device_max = zs.get("max_volume", 100) or 100
        if self._is_main:
            override = self._entry.options.get(CONF_MAIN_MAX_VOLUME)
            if isinstance(override, (int, float)) and override > 0:
                return min(int(device_max), int(override))
        return int(device_max)

    @property
    def state(self) -> MediaPlayerState | None:
        data = self.coordinator.data or {}
        if not data.get("available"):
            return None
        device_on = data.get("power") == POWER_ACTIVE
        if self._is_main:
            return MediaPlayerState.ON if device_on else MediaPlayerState.OFF
        # Sub-zone: device must be on AND the terminal must be active.
        if not device_on:
            return MediaPlayerState.OFF
        return (
            MediaPlayerState.ON
            if self._zone_state().get("active")
            else MediaPlayerState.OFF
        )

    @property
    def volume_level(self) -> float | None:
        zs = self._zone_state()
        if "volume" not in zs:
            return None
        max_v = self._effective_max_volume(zs)
        return max(0.0, min(1.0, zs["volume"] / max_v))

    @property
    def is_volume_muted(self) -> bool | None:
        return self._zone_state().get("mute")

    @property
    def source(self) -> str | None:
        uri = self._zone_state().get("source_uri")
        if not uri:
            return None
        for src in self.coordinator.sources:
            if src["uri"] == uri:
                return src["title"]
        return uri

    @property
    def source_list(self) -> list[str] | None:
        return [s["title"] for s in self.coordinator.sources] or None

    async def async_turn_on(self) -> None:
        if self._is_main:
            await self._call(
                "system", "setPowerStatus", [{"status": "active"}], "1.1"
            )
        else:
            await self._call(
                "avContent",
                "setActiveTerminal",
                [{"uri": self._zone_uri, "active": "active"}],
                "1.0",
            )

    async def async_turn_off(self) -> None:
        if self._is_main:
            await self._call(
                "system", "setPowerStatus", [{"status": "standby"}], "1.1"
            )
        else:
            await self._call(
                "avContent",
                "setActiveTerminal",
                [{"uri": self._zone_uri, "active": "inactive"}],
                "1.0",
            )

    async def async_set_volume_level(self, volume: float) -> None:
        zs = self._zone_state()
        max_v = self._effective_max_volume(zs)
        target = max(0, min(int(round(volume * max_v)), max_v))
        await self._call(
            "audio",
            "setAudioVolume",
            [{"output": self._zone_uri, "volume": str(target)}],
            "1.1",
        )

    async def async_volume_up(self) -> None:
        await self._call(
            "audio",
            "setAudioVolume",
            [{"output": self._zone_uri, "volume": "+1"}],
            "1.1",
        )

    async def async_volume_down(self) -> None:
        await self._call(
            "audio",
            "setAudioVolume",
            [{"output": self._zone_uri, "volume": "-1"}],
            "1.1",
        )

    async def async_mute_volume(self, mute: bool) -> None:
        await self._call(
            "audio",
            "setAudioMute",
            [{"output": self._zone_uri, "mute": "on" if mute else "off"}],
            "1.1",
        )

    async def async_select_source(self, source: str) -> None:
        uri = next(
            (s["uri"] for s in self.coordinator.sources if s["title"] == source),
            source,
        )
        await self._call(
            "avContent",
            "setPlayContent",
            [{"output": self._zone_uri, "uri": uri}],
            "1.2",
        )

    async def _call(
        self, service: str, method: str, params: list, version: str
    ) -> None:
        try:
            await self.coordinator.client.call(service, method, params, version)
        except SonyAvrError as err:
            _LOGGER.warning("%s failed: %s", method, err)
            return
        await self.coordinator.async_request_refresh()
