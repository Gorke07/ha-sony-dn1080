"""Sony AVR (Scalar Web API) integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SonyAvrClient, SonyAvrError
from .const import CONF_BASE_URL, DEFAULT_NAME, DEFAULT_PORT, DOMAIN
from .coordinator import SonyAvrCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate v1 entries (pre-rewrite) that stored `host` instead of `base_url`."""
    if CONF_BASE_URL in entry.data:
        return True
    host = entry.data.get(CONF_HOST)
    if not host:
        return False
    new_data = {**entry.data, CONF_BASE_URL: f"http://{host}:{DEFAULT_PORT}/sony"}
    new_data.pop(CONF_HOST, None)
    hass.config_entries.async_update_entry(entry, data=new_data)
    _LOGGER.info("Migrated %s to base_url form", entry.title)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Sony AVR from a config entry."""
    if CONF_BASE_URL not in entry.data:
        await async_migrate_entry(hass, entry)
    base_url = entry.data[CONF_BASE_URL]
    name = entry.data.get(CONF_NAME, DEFAULT_NAME)

    session = async_get_clientsession(hass)
    client = SonyAvrClient(session, base_url)
    coordinator = SonyAvrCoordinator(hass, client, name)

    try:
        await coordinator.async_initialize()
    except SonyAvrError as err:
        raise ConfigEntryNotReady(f"Cannot reach Sony AVR at {base_url}: {err}") from err

    await coordinator.async_config_entry_first_refresh()
    coordinator.start_notifications()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    coordinator: SonyAvrCoordinator | None = hass.data.get(DOMAIN, {}).pop(
        entry.entry_id, None
    )
    if coordinator is not None:
        await coordinator.stop_notifications()
    return unloaded
