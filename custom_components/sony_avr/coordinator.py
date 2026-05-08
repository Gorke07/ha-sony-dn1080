"""State coordinator for a Sony AVR."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import SonyAvrApiError, SonyAvrClient, SonyAvrError, SonyAvrNotifier
from .const import (
    MAIN_OUTPUT,
    POLL_FALLBACK_SECONDS,
    POWER_ACTIVE,
)

_LOGGER = logging.getLogger(__name__)

# Pretty names for known output URIs. Anything not in this map falls back to the
# label/title returned by the device.
_ZONE_TITLES = {
    "extOutput:zone?zone=1": "Main Zone",
    "extOutput:zone?zone=2": "Zone 2",
    "extOutput:zone?zone=4": "HDMI Zone",
}


def _extract_range(
    candidate: list[dict[str, Any]] | None,
) -> tuple[float, float, float] | None:
    """Return (min, max, step) from a Sony candidate list.

    Sony exposes numeric ranges in two shapes depending on the target:
      • `[{min, max, step, isAvailable}]` — a single descriptor (EQ-style).
      • `[{value: "-10.0", isAvailable}, …]` — an enumeration (speaker-level
        style). We support both.
    """
    if not candidate:
        return None
    range_descriptor = next(
        (c for c in candidate if "min" in c and "max" in c), None
    )
    if range_descriptor is not None:
        try:
            return (
                float(range_descriptor["min"]),
                float(range_descriptor["max"]),
                float(range_descriptor.get("step", 1)),
            )
        except (TypeError, ValueError):
            return None
    enumerated: list[float] = []
    for entry in candidate:
        if not entry.get("isAvailable", True) or "value" not in entry:
            continue
        try:
            enumerated.append(float(entry["value"]))
        except (TypeError, ValueError):
            continue
    if len(enumerated) < 2:
        return None
    enumerated.sort()
    return enumerated[0], enumerated[-1], round(
        enumerated[1] - enumerated[0], 2
    )


class SonyAvrCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Owns connection state, runs initial discovery, dispatches WS events."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: SonyAvrClient,
        name: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{name} coordinator",
            update_interval=timedelta(seconds=POLL_FALLBACK_SECONDS),
        )
        self.client = client
        self.device_name = name
        self.mac_address: str | None = None
        self.model: str | None = None
        self.sw_version: str | None = None
        self.serial: str | None = None
        # Static config discovered once
        self.sources: list[dict[str, str]] = []
        self.zones: list[dict[str, str]] = []
        self.sound_field_candidates: list[dict[str, str]] = []
        self.optimizer_candidates: list[dict[str, str]] = []
        self.has_pure_direct: bool = False
        self.speaker_targets: dict[str, dict[str, Any]] = {}
        self.eq_targets: dict[str, dict[str, Any]] = {}
        self._notifier: SonyAvrNotifier | None = None

    @property
    def main_zone_uri(self) -> str:
        return MAIN_OUTPUT

    async def async_initialize(self) -> None:
        """One-time setup. Reads device info and capability lists."""
        info = await self.client.call("system", "getSystemInformation", [], "1.3")
        self.mac_address = (info or {}).get("macAddr")
        self.serial = (info or {}).get("serial")
        self.sw_version = (info or {}).get("version")

        try:
            iface = await self.client.call(
                "system", "getInterfaceInformation", [], "1.0"
            )
            self.model = (iface or {}).get("modelName") or (iface or {}).get(
                "productName"
            )
        except SonyAvrError:
            pass

        await self._discover_terminals()
        await self._discover_sound_fields()
        await self._discover_speakers()
        await self._discover_eq()

    async def _discover_terminals(self) -> None:
        """Read external terminal list to learn inputs and zones."""
        try:
            terminals = await self.client.call(
                "avContent", "getCurrentExternalTerminalsStatus", [], "1.0"
            )
        except SonyAvrError as err:
            _LOGGER.debug("Cannot enumerate terminals: %s", err)
            self.sources = []
            self.zones = [{"uri": MAIN_OUTPUT, "title": "Main Zone"}]
            return

        sources: list[dict[str, str]] = []
        zones: list[dict[str, str]] = []
        for term in terminals or []:
            uri = term.get("uri", "")
            title = term.get("label") or term.get("title") or uri
            if uri.startswith("extInput:"):
                sources.append({"uri": uri, "title": title})
            elif uri.startswith("extOutput:zone?"):
                zones.append(
                    {"uri": uri, "title": _ZONE_TITLES.get(uri, title)}
                )
        # Always expose at least the main zone, even if discovery fails.
        if not any(z["uri"] == MAIN_OUTPUT for z in zones):
            zones.insert(0, {"uri": MAIN_OUTPUT, "title": "Main Zone"})
        self.sources = sources
        self.zones = zones

    async def _discover_sound_fields(self) -> None:
        try:
            result = await self.client.call(
                "audio", "getSoundSettings", [{"target": ""}], "1.1"
            )
        except SonyAvrError as err:
            _LOGGER.debug("Cannot read sound settings: %s", err)
            return
        for setting in result or []:
            target = setting.get("target")
            if target == "soundField":
                self.sound_field_candidates = [
                    {"value": c["value"], "title": c.get("title", c["value"])}
                    for c in setting.get("candidate", [])
                    if c.get("isAvailable", True)
                ]
            elif target == "optimizer":
                self.optimizer_candidates = [
                    {"value": c["value"], "title": c.get("title", c["value"])}
                    for c in setting.get("candidate", [])
                    if c.get("isAvailable", True)
                ]
            elif target == "pureDirect":
                self.has_pure_direct = setting.get("isAvailable", True)

    async def _discover_speakers(self) -> None:
        # The roster call (target="") on DN1080 omits the per-target candidate
        # list — it only returns each setting's current value. Use it just to
        # learn which targets exist, then re-query each one individually to get
        # the real value range.
        try:
            roster = await self.client.call(
                "audio", "getSpeakerSettings", [{"target": ""}], "1.0"
            )
        except SonyAvrError as err:
            _LOGGER.debug("Cannot read speaker settings: %s", err)
            return
        wanted: list[str] = []
        for entry in roster or []:
            target = entry.get("target")
            if (
                target
                and entry.get("isAvailable", False)
                and entry.get("type") == "doubleNumberTarget"
            ):
                wanted.append(target)

        for target in wanted:
            try:
                detail = await self.client.call(
                    "audio",
                    "getSpeakerSettings",
                    [{"target": target}],
                    "1.0",
                )
            except SonyAvrError as err:
                _LOGGER.debug("Cannot read %s candidates: %s", target, err)
                continue
            entry = (detail or [{}])[0]
            range_meta = _extract_range(entry.get("candidate"))
            if range_meta is None:
                # Fall back to the documented DN1080 range so the slider works
                # even if the device echoed nothing useful.
                range_meta = (-10.0, 10.0, 0.5)
            lo, hi, step = range_meta
            self.speaker_targets[target] = {
                "min": lo,
                "max": hi,
                "step": step,
                "current": entry.get("currentValue", "0.0"),
            }

    async def _discover_eq(self) -> None:
        """Same per-target dance as `_discover_speakers` for the EQ bands."""
        try:
            roster = await self.client.call(
                "audio", "getCustomEqualizerSettings", [{"target": ""}], "1.0"
            )
        except SonyAvrError as err:
            _LOGGER.debug("Cannot read EQ settings: %s", err)
            return
        wanted: list[tuple[str, str]] = []
        for entry in roster or []:
            target = entry.get("target")
            entry_type = entry.get("type", "")
            if target and entry.get("isAvailable", False) and entry_type in (
                "doubleNumberTarget",
                "integerTarget",
            ):
                wanted.append((target, entry_type))

        for target, entry_type in wanted:
            try:
                detail = await self.client.call(
                    "audio",
                    "getCustomEqualizerSettings",
                    [{"target": target}],
                    "1.0",
                )
            except SonyAvrError as err:
                _LOGGER.debug("Cannot read %s candidates: %s", target, err)
                continue
            entry = (detail or [{}])[0]
            range_meta = _extract_range(entry.get("candidate"))
            if range_meta is None:
                # DN1080's documented EQ range is integer dB from -10 to +10.
                range_meta = (-10.0, 10.0, 1.0)
            lo, hi, step = range_meta
            self.eq_targets[target] = {
                "min": lo,
                "max": hi,
                "step": step,
                "is_integer": entry_type == "integerTarget",
                "current": entry.get("currentValue", "0"),
            }

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self._read_state()
        except SonyAvrError as err:
            raise UpdateFailed(str(err)) from err

    async def _read_state(self) -> dict[str, Any]:
        state: dict[str, Any] = dict(self.data or {})
        state["available"] = True

        power = await self.client.call("system", "getPowerStatus", [], "1.1")
        state["power"] = (power or {}).get("status", "unknown")

        zones_state = dict(state.get("zones", {}))
        for z in self.zones:
            zones_state.setdefault(z["uri"], {})

        try:
            volumes = await self.client.call(
                "audio", "getVolumeInformation", [{"output": ""}], "1.1"
            )
        except SonyAvrError:
            volumes = None
        for entry in volumes or []:
            uri = entry.get("output") or MAIN_OUTPUT
            zones_state.setdefault(uri, {}).update(
                {
                    "volume": entry.get("volume", 0),
                    "mute": entry.get("mute") == "on",
                    "min_volume": entry.get("minVolume", 0),
                    "max_volume": entry.get("maxVolume", 100),
                    "step": entry.get("step", 1),
                }
            )

        # Read terminal active states (sub-zones use this for "power").
        try:
            terminals = await self.client.call(
                "avContent", "getCurrentExternalTerminalsStatus", [], "1.0"
            )
        except SonyAvrError:
            terminals = None
        for term in terminals or []:
            uri = term.get("uri", "")
            if not uri.startswith("extOutput:zone?"):
                continue
            zones_state.setdefault(uri, {})["active"] = (
                term.get("active") == "active"
            )

        if state["power"] == POWER_ACTIVE:
            await self._read_zone_sources(zones_state)
            try:
                sound = await self.client.call(
                    "audio", "getSoundSettings", [{"target": ""}], "1.1"
                )
                for setting in sound or []:
                    target = setting.get("target")
                    if target == "soundField":
                        state["sound_field"] = setting.get("currentValue")
                    elif target == "optimizer":
                        state["optimizer"] = setting.get("currentValue")
                    elif target == "pureDirect":
                        state["pure_direct"] = setting.get("currentValue") == "on"
            except SonyAvrError:
                pass

            if self.speaker_targets:
                try:
                    levels = await self.client.call(
                        "audio", "getSpeakerSettings", [{"target": ""}], "1.0"
                    )
                except SonyAvrError:
                    levels = None
                if levels:
                    state["speaker_levels"] = {
                        e["target"]: e.get("currentValue", "0.0")
                        for e in levels
                        if e.get("target") in self.speaker_targets
                    }

            if self.eq_targets:
                try:
                    eq_levels = await self.client.call(
                        "audio",
                        "getCustomEqualizerSettings",
                        [{"target": ""}],
                        "1.0",
                    )
                except SonyAvrError:
                    eq_levels = None
                if eq_levels:
                    state["eq_levels"] = {
                        e["target"]: e.get("currentValue", "0")
                        for e in eq_levels
                        if e.get("target") in self.eq_targets
                    }

        state["zones"] = zones_state
        return state

    async def _read_zone_sources(self, zones_state: dict[str, dict[str, Any]]) -> None:
        try:
            playing = await self.client.call(
                "avContent", "getPlayingContentInfo", [{"output": ""}], "1.2"
            )
        except SonyAvrApiError as err:
            _LOGGER.debug("getPlayingContentInfo: %s", err)
            return
        except SonyAvrError:
            return
        if isinstance(playing, dict):
            playing = [playing]
        for entry in playing or []:
            uri = entry.get("output") or MAIN_OUTPUT
            zone = zones_state.setdefault(uri, {})
            zone["source_uri"] = entry.get("uri", "") or entry.get("source", "")
            zone["playing_info"] = entry

    def start_notifications(self) -> None:
        if self._notifier is not None:
            return
        self._notifier = SonyAvrNotifier(
            self.client.session,
            self.client.base_url,
            self._handle_notification,
        )
        self._notifier.start()

    async def stop_notifications(self) -> None:
        if self._notifier is not None:
            await self._notifier.stop()
            self._notifier = None

    async def _handle_notification(self, method: str, params: dict[str, Any]) -> None:
        if not self.data:
            return
        new_state = dict(self.data)
        zones = dict(new_state.get("zones", {}))

        if method == "notifyPowerStatus":
            new_state["power"] = params.get("status", new_state.get("power"))
            if params.get("status") == POWER_ACTIVE:
                self.hass.async_create_task(self.async_request_refresh())

        elif method == "notifyVolumeInformation":
            uri = params.get("output") or MAIN_OUTPUT
            zone = dict(zones.get(uri, {}))
            zone.update(
                {
                    "volume": params.get("volume", zone.get("volume", 0)),
                    "mute": params.get("mute") == "on",
                    "min_volume": params.get("minVolume", zone.get("min_volume", 0)),
                    "max_volume": params.get(
                        "maxVolume", zone.get("max_volume", 100)
                    ),
                    "step": params.get("step", zone.get("step", 1)),
                }
            )
            zones[uri] = zone

        elif method == "notifyPlayingContentInfo":
            uri = params.get("output") or MAIN_OUTPUT
            zone = dict(zones.get(uri, {}))
            zone["source_uri"] = params.get("uri", "") or params.get("source", "")
            zone["playing_info"] = params
            zones[uri] = zone

        elif method == "notifyExternalTerminalStatus":
            uri = params.get("uri", "")
            if uri.startswith("extOutput:zone?"):
                zone = dict(zones.get(uri, {}))
                zone["active"] = params.get("active") == "active"
                zones[uri] = zone
            else:
                return
        else:
            return

        new_state["zones"] = zones
        self.async_set_updated_data(new_state)
