"""A fake MARO Model 1 REST API served over TLS 1.3."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from pathlib import Path
import ssl
import tempfile
from typing import Any

from aiohttp import web

from .certs import ServerCertificate

TOKEN = "secret-token"
READY = {"idle", "sleeping", "preheating", "preheated"}
# While in one of these statuses, the machine cannot heat the cup tray and
# reports null instead of its target temperature.
CUP_TRAY_UNHEATED = {"sleeping", "circulating", "brewing", "steaming"}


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
    active: str | None = "1/2/3"
    cup_tray: float = 45
    preheat_percent: int = 0
    # False answers like firmware before 2.2.2, without "machine" in the status.
    reports_machine: bool = True
    # None fails when asked for it.
    machine_id: str | None = "maro-1234"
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
    port: int = 0
    _stream_status: int = 200
    _token_revoked: bool = False
    _runner: web.AppRunner | None = None
    _streams: list[asyncio.Queue[bytes | None]] = field(default_factory=list)

    async def start(self) -> None:
        """Start serving on a free port of 127.0.0.1."""
        _ignore_rejected_handshakes(asyncio.get_running_loop())
        app = web.Application(middlewares=[self._auth])
        app.router.add_get("/api/v1/status", self._get_status)
        app.router.add_get("/api/v1/info", self._get_info)
        app.router.add_post("/api/v1/action", self._post_action)
        app.router.add_get("/api/v1/profiles", self._get_profiles)
        app.router.add_post("/api/v1/profiles", self._post_profiles)
        app.router.add_get("/api/v1/events", self._get_events)

        self._runner = web.AppRunner(app)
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
        """Stop serving, closing the event streams."""
        for stream in self._streams:
            stream.put_nowait(None)
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    @web.middleware
    async def _auth(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.requests.append(
            (request.method, request.path, request.headers.get("Authorization"))
        )
        if (
            self._token_revoked
            or request.headers.get("Authorization") != f"Bearer {TOKEN}"
        ):
            raise web.HTTPUnauthorized
        return await handler(request)

    def turn_stream_away(self, status: int) -> None:
        """Answer new requests for the event stream with this HTTP status."""
        self._stream_status = status

    def revoke_token(self) -> None:
        """Reject the token in new requests; open event streams continue."""
        self._token_revoked = True

    def set_status(self, status: str) -> None:
        """Change the status, as the machine does on its own."""
        self.status = status
        self._push("status")

    def set_preheat_percent(self, percent: int) -> None:
        """Heat up further; only reported while preheating."""
        self.preheat_percent = percent
        self._push("status")

    def set_cup_tray(self, temperature: float) -> None:
        """Change the cup tray, as on the machine's screen."""
        self.cup_tray = 0 if temperature <= 30 else round(temperature)
        self._push("status")

    def set_profiles(
        self, active: str | None, profiles: list[dict[str, Any]] | None = None
    ) -> None:
        """Change the profiles, as on the machine's screen."""
        self.active = active
        if profiles is not None:
            self.profiles = profiles
        self._push("profiles")

    def _status_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {"status": self.status, "update": None}
        if self.reports_machine:
            heating_up = self.status == "preheating"
            body["machine"] = {
                "heater": {
                    "cup_tray_target": None
                    if self.status in CUP_TRAY_UNHEATED
                    else self.cup_tray,
                    "preheat_percent": self.preheat_percent if heating_up else None,
                },
                "active_profile": self.active,
            }
        return body

    def _profiles_body(self) -> dict[str, Any]:
        return {"active": self.active, "profiles": self.profiles}

    def _status(self) -> web.Response:
        return web.json_response(self._status_body())

    def _profiles(self) -> web.Response:
        return web.json_response(self._profiles_body())

    def _event(self, event: str) -> bytes:
        body = self._status_body() if event == "status" else self._profiles_body()
        return f"event: {event}\ndata: {json.dumps(body)}\n\n".encode()

    def _push(self, event: str) -> None:
        for stream in self._streams:
            stream.put_nowait(self._event(event))

    async def _get_events(self, request: web.Request) -> web.StreamResponse:
        if self._stream_status != 200:
            return web.Response(status=self._stream_status)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        stream: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._streams.append(stream)
        try:
            await response.write(self._event("status") + self._event("profiles"))
            while (message := await stream.get()) is not None:
                await response.write(message)
        finally:
            self._streams.remove(stream)
        return response

    async def _get_status(self, request: web.Request) -> web.Response:
        return self._status()

    async def _get_info(self, request: web.Request) -> web.Response:
        if self.machine_id is None:
            raise web.HTTPInternalServerError
        return web.json_response(
            {
                "id": self.machine_id,
                "model": "mm1",
                "app_version": "",
                "os_version": "",
                "api_version": 1,
            }
        )

    async def _post_action(self, request: web.Request) -> web.Response:
        body = await request.json()
        actions = {"preheat", "sleep"}
        if self.reports_machine:
            actions.add("set_cup_tray")
        if body.get("action") not in actions:
            raise web.HTTPBadRequest
        temperature = (body.get("data") or {}).get("temperature")
        if body["action"] == "set_cup_tray" and (
            not isinstance(temperature, (int, float)) or temperature > 55
        ):
            raise web.HTTPBadRequest
        if self.status not in READY:
            raise web.HTTPConflict
        if body["action"] == "set_cup_tray":
            self.set_cup_tray(temperature)
            return self._status()
        if body["action"] == "preheat" and self.status == "sleeping":
            self.status = "preheating"
            self.preheat_percent = 0
        elif body["action"] == "sleep":
            self.status = "sleeping"
        self._push("status")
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
        self._push("profiles")
        return self._profiles()
