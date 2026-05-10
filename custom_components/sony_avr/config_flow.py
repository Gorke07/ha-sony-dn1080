"""Config flow for Sony AVR (Scalar Web API)."""
from __future__ import annotations

import logging
import re
from typing import Any
from xml.etree import ElementTree as ET

import aiohttp
import voluptuous as vol

from homeassistant.components import ssdp
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SonyAvrClient, SonyAvrError
from .const import (
    CONF_BASE_URL,
    CONF_MAIN_MAX_VOLUME,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

SCALAR_NS = "urn:schemas-sony-com:av"

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Optional(CONF_NAME, default=DEFAULT_NAME): str,
    }
)


def _base_url_from_host(host: str) -> str:
    return f"http://{host}:{DEFAULT_PORT}/sony"


async def _resolve_base_url(
    session: aiohttp.ClientSession, location: str
) -> str | None:
    """Fetch dd.xml and pull the Scalar Web API base URL."""
    try:
        async with session.get(location, timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                return None
            text = await r.text()
    except (aiohttp.ClientError, TimeoutError):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    for elem in root.iter(f"{{{SCALAR_NS}}}X_ScalarWebAPI_BaseURL"):
        if elem.text:
            return elem.text.strip().rstrip("/")
    return None


async def _validate(
    hass, base_url: str
) -> tuple[str, str | None]:
    """Probe the device. Returns (model, mac_or_none) or raises SonyAvrError."""
    session = async_get_clientsession(hass)
    client = SonyAvrClient(session, base_url)
    info = await client.call("system", "getSystemInformation", [], "1.3")
    mac = (info or {}).get("macAddr")
    iface = await client.call("system", "getInterfaceInformation", [], "1.0")
    model = (iface or {}).get("modelName") or (iface or {}).get("productName") or "Sony AVR"
    return model, mac


def _normalise_mac(mac: str | None) -> str | None:
    if not mac:
        return None
    cleaned = re.sub(r"[^0-9a-fA-F]", "", mac).lower()
    if len(cleaned) != 12:
        return None
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


class SonyAvrConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Sony AVR."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_base_url: str | None = None
        self._discovered_name: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return SonyAvrOptionsFlow(entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            base_url = _base_url_from_host(user_input[CONF_HOST].strip())
            try:
                model, mac = await _validate(self.hass, base_url)
            except SonyAvrError as err:
                _LOGGER.warning("Cannot reach %s: %s", base_url, err)
                errors["base"] = "cannot_connect"
            else:
                unique_id = _normalise_mac(mac) or base_url
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured(updates={CONF_BASE_URL: base_url})
                return self.async_create_entry(
                    title=user_input.get(CONF_NAME) or model,
                    data={
                        CONF_BASE_URL: base_url,
                        CONF_NAME: user_input.get(CONF_NAME) or model,
                    },
                )
        return self.async_show_form(
            step_id="user", data_schema=USER_SCHEMA, errors=errors
        )

    async def async_step_ssdp(
        self, discovery_info: ssdp.SsdpServiceInfo
    ) -> ConfigFlowResult:
        location = discovery_info.ssdp_location
        if not location:
            return self.async_abort(reason="no_host")

        session = async_get_clientsession(self.hass)
        base_url = await _resolve_base_url(session, location)
        if base_url is None:
            return self.async_abort(reason="cannot_connect")

        try:
            model, mac = await _validate(self.hass, base_url)
        except SonyAvrError:
            return self.async_abort(reason="cannot_connect")

        unique_id = _normalise_mac(mac) or base_url
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured(updates={CONF_BASE_URL: base_url})

        self._discovered_base_url = base_url
        self._discovered_name = (
            discovery_info.upnp.get(ssdp.ATTR_UPNP_FRIENDLY_NAME) or model
        )
        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._discovered_base_url is not None
        if user_input is not None:
            return self.async_create_entry(
                title=self._discovered_name or DEFAULT_NAME,
                data={
                    CONF_BASE_URL: self._discovered_base_url,
                    CONF_NAME: self._discovered_name or DEFAULT_NAME,
                },
            )
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"name": self._discovered_name or ""},
        )


class SonyAvrOptionsFlow(OptionsFlow):
    """Per-entry options. Currently exposes a main-zone max volume cap."""

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            cleaned: dict[str, Any] = {}
            raw = user_input.get(CONF_MAIN_MAX_VOLUME)
            if raw is not None:
                cleaned[CONF_MAIN_MAX_VOLUME] = int(raw)
            return self.async_create_entry(title="", data=cleaned)

        current = self._entry.options.get(CONF_MAIN_MAX_VOLUME)
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_MAIN_MAX_VOLUME,
                    description={"suggested_value": current},
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
