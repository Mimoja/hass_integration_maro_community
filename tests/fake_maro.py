"""A fake MARO Model 1 REST API v1 with its event stream, served over TLS 1.3."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
import ssl
import tempfile
from typing import Any

from aiohttp import web

from homeassistant.core import HomeAssistant

from .certs import ServerCertificate

TOKEN = "secret-token"
READY = {"idle", "sleeping", "preheating", "preheated"}


async def until(hass: HomeAssistant, condition: Callable[[], bool]) -> None:
    """Wait for the events of the fake machine to arrive."""
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)
            await hass.async_block_till_done()


def server_ssl_context(certificate: ServerCertificate) -> ssl.SSLContext:
    """Create the server's SSL context; this blocks, so not in the event loop."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    with tempfile.TemporaryDirectory() as tmp:
        cert = Path(tmp, "cert.pem")
        key = Path(tmp, "key.pem")
        cert.write_text(certificate.cert_pem)
        key.write_text(certificate.key_pem)
        context.load_cert_chain(cert, key)
    return context


def _ignore_rejected_handshakes(loop: asyncio.AbstractEventLoop) -> None:
    """Don't fail tests when a client rightly aborts the TLS handshake."""
    previous = loop.get_exception_handler()

    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if context.get("message", "").startswith(
            "Error on transport creation for incoming connection"
        ) and isinstance(context.get("exception"), (ConnectionError, ssl.SSLError)):
            return
        if previous is not None:
            previous(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(handler)


@dataclass
class FakeMaro:
    """State and server of the fake machine."""

    certificate: ServerCertificate
    ssl_context: ssl.SSLContext
    status: str = "sleeping"
    update: str | None = None
    active: str | None = "1/2/3"
    profiles: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "id": "1/2/3",
                "name": "Classic",
                "coffee": "Fazenda Santa Ines",
                "roaster": "Kaffeerösterei",
                "mode": "expert",
            },
            {
                "id": "1/4/5",
                "name": "Turbo",
                "coffee": "Ethiopia Guji",
                "roaster": "Kaffeerösterei",
                "mode": "extreme",
            },
        ]
    )
    requests: list[tuple[str, str, str | None]] = field(default_factory=list)
    # Overrides the answer of a path: (status, body).
    answers: dict[str, tuple[int, str]] = field(default_factory=dict)
    port: int = 0
    streams_opened: int = 0
    _streams: list[asyncio.Queue[bytes | None]] = field(default_factory=list)
    _runner: web.AppRunner | None = None

    async def start(self) -> None:
        """Start serving on a free port of 127.0.0.1."""
        _ignore_rejected_handshakes(asyncio.get_running_loop())
        app = web.Application(middlewares=[self._auth])
        app.router.add_get("/api/v1/info", self._get_info)
        app.router.add_get("/api/v1/status", self._get_status)
        app.router.add_get("/api/v1/events", self._get_events)
        app.router.add_post("/api/v1/action", self._post_action)
        app.router.add_get("/api/v1/profiles", self._get_profiles)
        app.router.add_post("/api/v1/profiles", self._post_profiles)

        self._runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(
            self._runner, "127.0.0.1", self.port, ssl_context=self.ssl_context
        )
        await site.start()
        self.port = self._runner.addresses[0][1]

    async def replace_certificate(self, certificate: ServerCertificate) -> None:
        """Present another certificate from now on, on the same port."""
        await self.stop()
        self.certificate = certificate
        self.ssl_context = server_ssl_context(certificate)
        await self.start()

    async def stop(self) -> None:
        """Stop serving, ending every stream, as when the machine is switched off."""
        self.close_streams()
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    @property
    def streams(self) -> int:
        """Return the number of open streams."""
        return len(self._streams)

    def send(self, raw: bytes) -> None:
        """Write raw bytes to every open stream."""
        for queue in self._streams:
            queue.put_nowait(raw)

    def push_status(self, status: str) -> None:
        """Change the status and tell every stream."""
        self.status = status
        self.send(_event("status", self._status_body()))

    def push_profiles(self) -> None:
        """Tell every stream about the current profiles."""
        self.send(_event("profiles", self._profiles_body()))

    def close_streams(self) -> None:
        """End every open stream, as when the machine evicts them."""
        for queue in self._streams:
            queue.put_nowait(None)

    @web.middleware
    async def _auth(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.requests.append(
            (request.method, request.path, request.headers.get("Authorization"))
        )
        if request.path in self.answers:
            status, body = self.answers[request.path]
            return web.Response(status=status, text=body, content_type="text/plain")
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            raise web.HTTPUnauthorized
        return await handler(request)

    def _profiles_body(self) -> dict[str, Any]:
        return {"active": self.active, "profiles": self.profiles}

    def _status_body(self) -> dict[str, Any]:
        return {"status": self.status, "update": self.update}

    def _profiles(self) -> web.Response:
        return web.json_response(self._profiles_body())

    def _status(self) -> web.Response:
        return web.json_response(self._status_body())

    async def _get_info(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "id": "MM1-EG-0-0001",
                "model": "mm1",
                "app_version": "v2.3.0",
                "os_version": "v2.3.0",
                "api_version": 1,
            }
        )

    async def _get_status(self, request: web.Request) -> web.Response:
        return self._status()

    async def _get_events(self, request: web.Request) -> web.StreamResponse:
        self.streams_opened += 1
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        queue.put_nowait(_event("status", self._status_body()))
        queue.put_nowait(_event("profiles", self._profiles_body()))
        self._streams.append(queue)
        try:
            while (raw := await queue.get()) is not None:
                await response.write(raw)
        finally:
            self._streams.remove(queue)
        return response

    async def _post_action(self, request: web.Request) -> web.Response:
        body = await request.json()
        if body.get("action") not in ("preheat", "sleep"):
            raise web.HTTPBadRequest
        if self.status not in READY:
            raise web.HTTPConflict
        if body["action"] == "preheat" and self.status == "sleeping":
            self.status = "preheating"
        elif body["action"] == "sleep":
            self.status = "sleeping"
        self.push_status(self.status)
        return self._status()

    async def _get_profiles(self, request: web.Request) -> web.Response:
        return self._profiles()

    async def _post_profiles(self, request: web.Request) -> web.Response:
        body = await request.json()
        if not isinstance(body.get("active"), str):
            raise web.HTTPBadRequest
        if self.status not in READY:
            raise web.HTTPConflict
        if body["active"] not in {p["id"] for p in self.profiles}:
            raise web.HTTPNotFound
        self.active = body["active"]
        self.push_profiles()
        return self._profiles()


def _event(name: str, data: dict[str, Any]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()
