"""Select entities for Sony AVR sound settings."""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import SonyAvrError
from .const import DOMAIN
from .coordinator import SonyAvrCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: SonyAvrCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SelectEntity] = []
    if coordinator.sound_field_candidates:
        entities.append(
            SonyAvrEnumSelect(
                coordinator,
                entry,
                target="soundField",
                name="Sound field",
                state_key="sound_field",
                candidates=coordinator.sound_field_candidates,
                unique_suffix="soundfield",
            )
        )
    if coordinator.optimizer_candidates:
        entities.append(
            SonyAvrEnumSelect(
                coordinator,
                entry,
                target="optimizer",
                name="Sound optimizer",
                state_key="optimizer",
                candidates=coordinator.optimizer_candidates,
                unique_suffix="optimizer",
            )
        )
    async_add_entities(entities)


class SonyAvrEnumSelect(CoordinatorEntity[SonyAvrCoordinator], SelectEntity):
    """A select entity backed by a Sony enum-typed sound setting."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SonyAvrCoordinator,
        entry: ConfigEntry,
        *,
        target: str,
        name: str,
        state_key: str,
        candidates: list[dict[str, str]],
        unique_suffix: str,
    ) -> None:
        super().__init__(coordinator)
        self._target = target
        self._state_key = state_key
        self._attr_name = name
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{unique_suffix}"
        self._title_to_value = {c["title"]: c["value"] for c in candidates}
        self._value_to_title = {v: k for k, v in self._title_to_value.items()}
        self._attr_options = list(self._title_to_value.keys())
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
    def current_option(self) -> str | None:
        value = (self.coordinator.data or {}).get(self._state_key)
        return self._value_to_title.get(value, value)

    async def async_select_option(self, option: str) -> None:
        value = self._title_to_value.get(option, option)
        try:
            await self.coordinator.client.call(
                "audio",
                "setSoundSettings",
                [{"settings": [{"target": self._target, "value": value}]}],
                "1.1",
            )
        except SonyAvrError as err:
            _LOGGER.warning("setSoundSettings %s=%s: %s", self._target, value, err)
            return
        new_state = dict(self.coordinator.data or {})
        new_state[self._state_key] = value
        self.coordinator.async_set_updated_data(new_state)
