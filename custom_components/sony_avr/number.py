"""Speaker level number entities for Sony AVR."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SonyAvrError
from .const import DOMAIN
from .coordinator import SonyAvrCoordinator

_LOGGER = logging.getLogger(__name__)

# Friendly labels for the API targets the device may expose. Anything not in
# this map still works — we fall back to a derived title.
TARGET_LABELS: dict[str, str] = {
    "frontLLevel": "Front Left Level",
    "frontRLevel": "Front Right Level",
    "centerLevel": "Center Level",
    "surroundLLevel": "Surround Left Level",
    "surroundRLevel": "Surround Right Level",
    "surroundBackLLevel": "Surround Back Left Level",
    "surroundBackRLevel": "Surround Back Right Level",
    "surroundcBackLevel": "Surround Back Level",
    "heightLLevel": "Height Left Level",
    "heightRLevel": "Height Right Level",
    "subwooferLevel": "Subwoofer Level",
    "bassLevel": "Bass",
    "trebleLevel": "Treble",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SonyAvrCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[NumberEntity] = []
    for target, meta in coordinator.speaker_targets.items():
        entities.append(SonyAvrSpeakerLevel(coordinator, entry, target, meta))
    for target, meta in coordinator.eq_targets.items():
        entities.append(SonyAvrEqLevel(coordinator, entry, target, meta))
    async_add_entities(entities)


class SonyAvrSpeakerLevel(CoordinatorEntity[SonyAvrCoordinator], NumberEntity):
    """A single speaker-level trim, in dB."""

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "dB"
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: SonyAvrCoordinator,
        entry: ConfigEntry,
        target: str,
        meta: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._target = target
        self._attr_name = TARGET_LABELS.get(target, _humanise(target))
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{target}"
        self._attr_native_min_value = meta["min"]
        self._attr_native_max_value = meta["max"]
        self._attr_native_step = meta["step"]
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

    @property
    def native_value(self) -> float | None:
        levels = (self.coordinator.data or {}).get("speaker_levels") or {}
        raw = levels.get(self._target)
        if raw is None:
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    async def async_set_native_value(self, value: float) -> None:
        # Sony expects a signed string with one decimal place.
        formatted = f"{'+' if value >= 0 else ''}{value:.1f}"
        try:
            await self.coordinator.client.call(
                "audio",
                "setSpeakerSettings",
                [{"settings": [{"target": self._target, "value": formatted}]}],
                "1.0",
            )
        except SonyAvrError as err:
            _LOGGER.warning("setSpeakerSettings %s=%s: %s", self._target, formatted, err)
            return
        # No push notification for speaker settings; refresh manually.
        levels = dict((self.coordinator.data or {}).get("speaker_levels") or {})
        levels[self._target] = formatted.lstrip("+")
        new_state = dict(self.coordinator.data or {})
        new_state["speaker_levels"] = levels
        self.coordinator.async_set_updated_data(new_state)


class SonyAvrEqLevel(CoordinatorEntity[SonyAvrCoordinator], NumberEntity):
    """A single EQ band trim (e.g. Bass, Treble), in dB."""

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "dB"
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: SonyAvrCoordinator,
        entry: ConfigEntry,
        target: str,
        meta: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._target = target
        self._is_integer = bool(meta.get("is_integer"))
        self._attr_name = TARGET_LABELS.get(target, _humanise(target))
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{target}"
        self._attr_native_min_value = meta["min"]
        self._attr_native_max_value = meta["max"]
        self._attr_native_step = meta["step"]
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

    @property
    def native_value(self) -> float | None:
        levels = (self.coordinator.data or {}).get("eq_levels") or {}
        raw = levels.get(self._target)
        if raw is None:
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    async def async_set_native_value(self, value: float) -> None:
        if self._is_integer:
            ivalue = int(round(value))
            formatted = f"{'+' if ivalue >= 0 else ''}{ivalue}"
        else:
            formatted = f"{'+' if value >= 0 else ''}{value:.1f}"
        try:
            await self.coordinator.client.call(
                "audio",
                "setCustomEqualizerSettings",
                [{"settings": [{"target": self._target, "value": formatted}]}],
                "1.0",
            )
        except SonyAvrError as err:
            _LOGGER.warning(
                "setCustomEqualizerSettings %s=%s: %s", self._target, formatted, err
            )
            return
        levels = dict((self.coordinator.data or {}).get("eq_levels") or {})
        levels[self._target] = formatted.lstrip("+")
        new_state = dict(self.coordinator.data or {})
        new_state["eq_levels"] = levels
        self.coordinator.async_set_updated_data(new_state)


def _humanise(target: str) -> str:
    """Convert e.g. 'surroundBackLLevel' → 'Surround Back L Level'."""
    out = []
    for ch in target:
        if ch.isupper() and out and out[-1] != " ":
            out.append(" ")
        out.append(ch)
    return "".join(out).title()
