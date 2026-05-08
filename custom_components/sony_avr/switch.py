"""Switches for Sony AVR boolean sound settings."""
from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SonyAvrError
from .const import DOMAIN
from .coordinator import SonyAvrCoordinator

_LOGGER = logging.getLogger(__name__)

# Level used when the subwoofer mute switch is engaged. -10 dB is the lowest
# trim the DN1080 accepts, which silences the channel without leaving the
# receiver's bass-management menu.
SUBWOOFER_MUTE_LEVEL = -10.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SonyAvrCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = []
    if coordinator.has_pure_direct:
        entities.append(SonyAvrPureDirectSwitch(coordinator, entry))
    if "subwooferLevel" in coordinator.speaker_targets:
        entities.append(SonyAvrSubwooferMute(coordinator, entry))
    async_add_entities(entities)


def _device_info(
    coordinator: SonyAvrCoordinator, entry: ConfigEntry
) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        name=coordinator.device_name,
        manufacturer="Sony",
        model=coordinator.model or "AVR",
        sw_version=coordinator.sw_version,
        connections={(CONNECTION_NETWORK_MAC, coordinator.mac_address)}
        if coordinator.mac_address
        else set(),
    )


class SonyAvrPureDirectSwitch(
    CoordinatorEntity[SonyAvrCoordinator], SwitchEntity
):
    """Toggles the receiver's Pure Direct mode."""

    _attr_has_entity_name = True
    _attr_name = "Pure direct"

    def __init__(
        self, coordinator: SonyAvrCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_pure_direct"
        self._attr_device_info = _device_info(coordinator, entry)

    @property
    def is_on(self) -> bool | None:
        return (self.coordinator.data or {}).get("pure_direct")

    async def async_turn_on(self, **kwargs) -> None:
        await self._set("on")

    async def async_turn_off(self, **kwargs) -> None:
        await self._set("off")

    async def _set(self, value: str) -> None:
        try:
            await self.coordinator.client.call(
                "audio",
                "setSoundSettings",
                [{"settings": [{"target": "pureDirect", "value": value}]}],
                "1.1",
            )
        except SonyAvrError as err:
            _LOGGER.warning("setSoundSettings pureDirect=%s: %s", value, err)
            return
        new_state = dict(self.coordinator.data or {})
        new_state["pure_direct"] = value == "on"
        self.coordinator.async_set_updated_data(new_state)


class SonyAvrSubwooferMute(
    CoordinatorEntity[SonyAvrCoordinator], SwitchEntity, RestoreEntity
):
    """Soft-mute the subwoofer by collapsing its level to -10 dB.

    Sony's API has no native "subwoofer off" toggle. We pin the level to
    the lowest available trim while engaged, and remember the prior trim
    as a restore-state attribute so the slider can be returned to its
    previous position when the switch is flipped off — including across
    Home Assistant restarts.
    """

    _attr_has_entity_name = True
    _attr_name = "Subwoofer mute"
    _attr_icon = "mdi:volume-mute"

    def __init__(
        self, coordinator: SonyAvrCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{entry.unique_id or entry.entry_id}_subwoofer_mute"
        )
        self._attr_device_info = _device_info(coordinator, entry)
        self._saved_level: float | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        if last_state.state == "on":
            saved = last_state.attributes.get("saved_level")
            try:
                self._saved_level = float(saved) if saved is not None else 0.0
            except (TypeError, ValueError):
                self._saved_level = 0.0

    @property
    def is_on(self) -> bool:
        return self._saved_level is not None

    @property
    def extra_state_attributes(self) -> dict[str, float | None]:
        return {"saved_level": self._saved_level}

    async def async_turn_on(self, **kwargs) -> None:
        if self._saved_level is not None:
            return
        levels = (self.coordinator.data or {}).get("speaker_levels") or {}
        try:
            current = float(levels.get("subwooferLevel", 0.0))
        except (TypeError, ValueError):
            current = 0.0
        if await self._write_level(SUBWOOFER_MUTE_LEVEL):
            self._saved_level = current
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        target = self._saved_level if self._saved_level is not None else 0.0
        if await self._write_level(target):
            self._saved_level = None
            self.async_write_ha_state()

    async def _write_level(self, value: float) -> bool:
        formatted = f"{'+' if value >= 0 else ''}{value:.1f}"
        try:
            await self.coordinator.client.call(
                "audio",
                "setSpeakerSettings",
                [{"settings": [{"target": "subwooferLevel", "value": formatted}]}],
                "1.0",
            )
        except SonyAvrError as err:
            _LOGGER.warning("setSpeakerSettings subwooferLevel: %s", err)
            return False
        # Mirror the change into coordinator state so the level slider
        # reflects the new value immediately.
        levels = dict((self.coordinator.data or {}).get("speaker_levels") or {})
        levels["subwooferLevel"] = formatted.lstrip("+")
        new_state = dict(self.coordinator.data or {})
        new_state["speaker_levels"] = levels
        self.coordinator.async_set_updated_data(new_state)
        return True
