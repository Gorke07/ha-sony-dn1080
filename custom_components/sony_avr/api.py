"""Async client for Sony's Scalar Web API (Audio Control)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
from aiohttp import ClientSession, WSMsgType

from .const import (
    HTTP_TIMEOUT,
    SERVICE_AUDIO,
    SERVICE_AV_CONTENT,
    SERVICE_GUIDE,
    SERVICE_SYSTEM,
    WS_RECONNECT_BACKOFF,
)

_LOGGER = logging.getLogger(__name__)

NotifyCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]


class SonyAvrError(Exception):
    """Raised on any API failure."""


class SonyAvrApiError(SonyAvrError):
    """JSON-RPC error returned by the device."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class SonyAvrClient:
    """Thin async wrapper for Sony Scalar Web API.

    Handles JSON-RPC over HTTP and persistent WebSocket subscriptions
    for push notifications. The base URL must include the `/sony` prefix
    (e.g. `http://192.168.1.50:10000/sony`).
    """

    def __init__(self, session: ClientSession, base_url: str) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._req_id = 0
        self._req_lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def session(self) -> ClientSession:
        return self._session

    async def call(
        self,
        service: str,
        method: str,
        params: list[Any] | None = None,
        version: str = "1.0",
    ) -> Any:
        """Make a JSON-RPC call to the given service. Returns result[0]."""
        async with self._req_lock:
            self._req_id += 1
            request_id = self._req_id

        payload = {
            "method": method,
            "id": request_id,
            "params": params if params is not None else [],
            "version": version,
        }
        url = f"{self._base_url}/{service}"
        _LOGGER.debug("RPC -> %s %s v%s params=%s", url, method, version, params)
        try:
            async with self._session.post(
                url, json=payload, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
            ) as response:
                if response.status != 200:
                    text = await response.text()
                    raise SonyAvrError(
                        f"HTTP {response.status} from {url}: {text[:200]}"
                    )
                data = await response.json()
        except asyncio.TimeoutError as err:
            raise SonyAvrError(f"Timeout calling {method}") from err
        except aiohttp.ClientError as err:
            raise SonyAvrError(f"Connection error calling {method}: {err}") from err

        if "error" in data:
            code, msg = (data["error"] + [0, ""])[:2]
            raise SonyAvrApiError(code, msg)
        result = data.get("result", [])
        return result[0] if result else None


class SonyAvrNotifier:
    """Maintains WebSocket subscriptions for a Sony AVR.

    Each Sony service (`system`, `audio`, `avContent`) exposes its own
    WebSocket on the same path as the HTTP RPC endpoint. We open one
    socket per service, perform the two-step `switchNotifications`
    handshake (discover + enable), and dispatch incoming notification
    frames to a single callback.

    Reconnects with backoff. Does not raise on failure; the integration
    keeps working via polling fallback.
    """

    SUBSCRIPTIONS: dict[str, list[str]] = {
        SERVICE_SYSTEM: ["notifyPowerStatus"],
        SERVICE_AUDIO: ["notifyVolumeInformation"],
        SERVICE_AV_CONTENT: [
            "notifyPlayingContentInfo",
            "notifyExternalTerminalStatus",
        ],
    }

    def __init__(
        self,
        session: ClientSession,
        base_url: str,
        on_notify: NotifyCallback,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._on_notify = on_notify
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()

    def start(self) -> None:
        """Start one reconnect loop per service."""
        self._stop.clear()
        for service in self.SUBSCRIPTIONS:
            task = asyncio.create_task(
                self._service_loop(service),
                name=f"sony_avr_ws_{service}",
            )
            self._tasks.append(task)

    async def stop(self) -> None:
        """Cancel all WebSocket tasks."""
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                _LOGGER.debug("WS task ended with error", exc_info=True)
        self._tasks.clear()

    async def _service_loop(self, service: str) -> None:
        ws_url = (
            self._base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
            + f"/{service}"
        )
        attempt = 0
        while not self._stop.is_set():
            try:
                async with self._session.ws_connect(
                    ws_url, heartbeat=30, timeout=HTTP_TIMEOUT
                ) as ws:
                    attempt = 0
                    _LOGGER.debug("WS connected %s", ws_url)
                    await self._enable_subscriptions(ws, service)
                    await self._read_loop(ws, service)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                delay = WS_RECONNECT_BACKOFF[
                    min(attempt, len(WS_RECONNECT_BACKOFF) - 1)
                ]
                attempt += 1
                _LOGGER.debug(
                    "WS %s disconnected (%s); reconnect in %ds", service, err, delay
                )
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    return
                except asyncio.TimeoutError:
                    continue

    async def _enable_subscriptions(
        self, ws: aiohttp.ClientWebSocketResponse, service: str
    ) -> None:
        wanted = self.SUBSCRIPTIONS[service]
        # Step 1 — discover what the service supports.
        await ws.send_json(
            {
                "method": "switchNotifications",
                "id": 1,
                "params": [{"enabled": [], "disabled": []}],
                "version": "1.0",
            }
        )
        msg = await ws.receive(timeout=HTTP_TIMEOUT)
        if msg.type is not WSMsgType.TEXT:
            raise SonyAvrError(f"Unexpected WS frame on {service}: {msg.type}")
        info = msg.json()
        result = (info.get("result") or [{}])[0]
        available = (result.get("disabled") or []) + (result.get("enabled") or [])
        enabled = [n for n in available if n.get("name") in wanted]
        if not enabled:
            _LOGGER.debug(
                "WS %s: none of %s available (got %s)",
                service,
                wanted,
                [n.get("name") for n in available],
            )
            return

        # Step 2 — enable. `disabled: None` means "leave the rest alone";
        # passing `[]` would re-enable everything (Sony quirk).
        await ws.send_json(
            {
                "method": "switchNotifications",
                "id": 2,
                "params": [{"enabled": enabled, "disabled": None}],
                "version": "1.0",
            }
        )
        await ws.receive(timeout=HTTP_TIMEOUT)
        _LOGGER.debug(
            "WS %s subscribed: %s", service, [n["name"] for n in enabled]
        )

    async def _read_loop(
        self, ws: aiohttp.ClientWebSocketResponse, service: str
    ) -> None:
        async for msg in ws:
            if msg.type is WSMsgType.TEXT:
                try:
                    frame = msg.json()
                except ValueError:
                    continue
                # Notifications have no `id`; responses do.
                if "id" in frame or "method" not in frame:
                    continue
                params = (frame.get("params") or [{}])[0]
                try:
                    res = self._on_notify(frame["method"], params)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Notification handler failed")
            elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                break
