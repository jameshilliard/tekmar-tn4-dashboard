from __future__ import annotations

import asyncio
import secrets
import socket
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import MutableHeaders
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from tekmar_tn4 import (
    TN4_MESSAGE_NAMES,
    DeviceMode,
    ErrorReason,
    FrameCounts,
    TekmarError,
    ThaSetback,
    Tn4Path,
    TrafficCounters,
    TrpcMethod,
    WritableBlock,
)
from tekmar_tn4.protocol.trpc import method_spec

from .compat import Compatibility
from .device_blocks import (
    THERMOSTAT_SETTINGS,
    describe_report,
    report_index,
    thermostat_model_blocks,
)
from .device_pages import display_pages
from .feed import Feed
from .frame_log import FrameLog
from .frame_pins import FramePins
from .gateway import Gateway
from .mcp_server import MCP_BODY_LIMIT, MCP_PATH, McpAccess, diagnostics_server
from .operations import catalog
from .operator_mcp import OPERATOR_MCP_PATH, operator_server
from .peers import Tn4Peer
from .settings_routes import settings_routes
from .settings_service import APPLY_SECONDS, SettingsService
from .viewfinder import viewfinder_routes
from .wiring import wiring_map


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=60)
    args: list[str] = Field(default_factory=list, max_length=80)
    values: dict[str, Any] = Field(default_factory=dict, max_length=20)
    confirmed: bool = False
    apply: bool = False


def origin_allowed(origin: str | None, host: str) -> bool:
    if origin is None:
        return True  # Non-browser clients may omit Origin.
    try:
        url = urlsplit(origin)
    except ValueError:
        return False
    return url.scheme in {"http", "https"} and url.netloc == host


def _uncached(app: ASGIApp) -> ASGIApp:
    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return

        async def send_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-cache, no-store"
            await send(message)

        await app(scope, receive, send_headers)

    return serve


def create_app(
    gateway: Gateway | None,
    token: str | None = None,
    *,
    operator_host: str | None = None,
    mcp_enabled: bool = True,
    mcp_token: str | None = None,
    operator_mcp_token: str | None = None,
    frame_log: FrameLog | None = None,
) -> ASGIApp:
    if frame_log is not None and frame_log.read_only != (gateway is None):
        raise ValueError("A dashboard without a gateway opens its frame log read-only")
    if operator_mcp_token is not None and (
        not mcp_enabled
        or gateway is None
        or gateway.vendor
        or not operator_mcp_token.strip()
        or operator_mcp_token == mcp_token
    ):
        raise ValueError(
            "Operator MCP requires a live custom gateway, MCP enabled and a separate operator credential"
        )
    local_names = {socket.gethostname(), socket.getfqdn(), "localhost"}
    if operator_host:
        local_names.add(operator_host.lower())
    feed = gateway.feed if gateway is not None else Feed()
    feed.frame_log = frame_log
    if gateway is None:
        feed.status["connection"] = "archive_only" if frame_log else "offline"
        feed.set_ports(range(0))
    clients = (
        gateway.compat if gateway is not None else Compatibility("", None, feed.wake)
    )

    def live() -> Gateway:
        if gateway is None:
            raise HTTPException(409, "No live gateway configured")
        return gateway

    pins = FramePins(frame_log, feed.wake) if frame_log is not None else None
    settings = SettingsService(feed, gateway)
    servers: list[tuple[MCPServer, Route]] = []

    def mount_mcp(
        server: MCPServer, path: str, key: str | None, *, operator: bool = False
    ) -> None:
        http = server.streamable_http_app(
            streamable_http_path=path,
            stateless_http=True,
            json_response=True,
            max_request_body_size=MCP_BODY_LIMIT,
            # Allow LAN and VPN aliases. McpAccess separately checks browser origins.
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=False
            ),
        )
        access = (
            McpAccess(http, key, timeout=APPLY_SECONDS + 5)
            if operator
            else McpAccess(http, key)
        )
        servers.append((server, Route(path, access, methods=["GET", "POST", "DELETE"])))

    if mcp_enabled:
        mount_mcp(
            diagnostics_server(
                feed, pins, operator_enabled=operator_mcp_token is not None
            ),
            MCP_PATH,
            mcp_token,
        )
        if operator_mcp_token is not None:
            mount_mcp(
                operator_server(settings),
                OPERATOR_MCP_PATH,
                operator_mcp_token,
                operator=True,
            )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if frame_log is not None:
                await stack.enter_async_context(frame_log)
                feed.presence.prior = await frame_log.previous_sources()
            for server, _route in servers:
                await stack.enter_async_context(server.session_manager.run())
            if gateway is None:
                yield
                return
            await gateway.compat.start()
            try:
                gateway.start()
                yield
            finally:
                try:
                    await gateway.compat.stop()
                finally:
                    await gateway.stop()

    app = FastAPI(
        title="tekmarshark",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    assets = Path(__file__).parent / "static"
    app.include_router(viewfinder_routes(pins))
    app.router.routes.extend(route for _server, route in servers)
    app.mount("/static", StaticFiles(directory=assets), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(
            assets / "index.html",
            headers={
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            },
        )

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        return {
            **feed.snapshot(),
            "clients": clients.snapshot(),
            "wiring": wiring_map(feed),
        }

    @app.get("/api/clients")
    async def client_sessions() -> dict[str, Any]:
        return clients.snapshot()

    @app.get("/api/clients/{client_id}/trace")
    async def client_trace(client_id: int, after: int = 0) -> dict[str, Any]:
        history = clients.traces.get(client_id)
        if history is None:
            raise HTTPException(404, "Connection is no longer in the client history")
        return history.read(max(0, after))

    @app.get("/api/peers/{key}")
    async def peer(key: str) -> dict[str, Any]:
        if key not in feed.peers:
            raise HTTPException(404, "Source not observed on this connection")
        record = feed.peer_details(feed.peers[key])
        return {**record, "display_pages": display_pages(record.get("model"))}

    @app.get("/api/devices/{address}")
    async def device(address: int) -> dict[str, Any]:
        row = feed.inventory.get(address)
        if row is None:
            raise HTTPException(404, "Device not in the current inventory")
        sources = [
            feed.peer_details(p)
            for p in feed.peers.values()
            if isinstance(p, Tn4Peer)
            and p.address == address
            and p.path.port == row.get("port")
            and (p.model == row.get("model") or not (p.model or p.family))
        ]
        return {
            **row,
            "native_sources": sources,
            "display_pages": display_pages(row.get("model")),
            "model_blocks": thermostat_model_blocks(row["model"])
            if not sources and row.get("family") == "thermostat" and row.get("model")
            else [],
        }

    @app.get("/api/peers/{key}/operating")
    async def operating(key: str, owner: str) -> dict[str, Any]:
        peer = feed.tn4_peer(key)
        if peer is None or peer.owner.hex != owner:
            raise HTTPException(404, "Operating samples no longer belong to this peer")
        return {"version": feed.operating_version, "rows": feed.status_samples(key)}

    @app.get("/api/peers/{key}/blocks")
    async def blocks(key: str) -> dict[str, Any]:
        if (peer := feed.tn4_peer(key)) is None:
            raise HTTPException(404, "tN4 device is no longer on this connection")
        return {
            "blocks": report_index(feed, key),
            "version": peer.block_version,
            "display_pages": display_pages(peer.model, peer),
        }

    @app.get("/api/peers/{key}/blocks/{block}")
    async def report(
        key: str, block: int, selector: int | None = None
    ) -> dict[str, Any]:
        peer = feed.tn4_peer(key)
        message = peer.block_message((block, selector)) if peer is not None else None
        if message is None:
            raise HTTPException(404, "No matching block report on this connection")
        return describe_report(message)

    @app.get("/api/catalog")
    async def commands() -> dict[str, Any]:
        return {
            "live": gateway is not None,
            "archive": frame_log is not None,
            "commands": catalog(gateway.vendor) if gateway is not None else [],
            "methods": [m.name for m in TrpcMethod],
            "method_fields": {
                m.name: [{"name": f.name, "width": f.size} for f in spec.fields]
                for m in TrpcMethod
                if (spec := method_spec(m))
            },
            "reasons": [r.name for r in ErrorReason],
            "vendor": gateway.vendor if gateway else False,
            "locked": token is not None,
            "modes": [m.name for m in DeviceMode],
            "setbacks": {s.name: int(s) for s in ThaSetback},
            "thermostat_settings": THERMOSTAT_SETTINGS,
            "native_methods": dict(TN4_MESSAGE_NAMES),
            "blocks": [
                {"id": b.value, "name": b.name, "fields": [f.label for f in b.fields]}
                for b in WritableBlock
            ],
        }

    def traffic() -> TrafficCounters:
        counters = live().traffic
        if counters is None:
            raise HTTPException(409, "Firmware traffic counters are unavailable")
        return counters

    def counts(c: FrameCounts) -> dict[str, str]:
        return {
            k: str(getattr(c, k))
            for k in ("rx_valid", "tx_attempts", "tx_ack", "tx_no_ack", "tx_failed")
        }

    @app.get("/api/traffic/ports")
    async def traffic_ports() -> list[dict[str, Any]]:
        reader = traffic()
        result = []
        try:
            for port in live().field_ports:
                t = await reader.port(port)
                result.append(
                    {
                        "port": port,
                        **counts(t.counts),
                        "rx_invalid": str(t.rx_invalid),
                        "rx_untracked": str(t.rx_untracked),
                        "tx_unattributed": str(t.tx_unattributed),
                    }
                )
        except (OSError, TekmarError, TimeoutError) as err:
            raise HTTPException(503, "Gateway counter read failed") from err
        return result

    @app.get("/api/traffic/devices")
    async def traffic_devices() -> list[dict[str, Any]]:
        try:
            return [
                {
                    "port": d.path.port,
                    "subnet": d.path.subnet,
                    "node": d.path.node,
                    **counts(d.counts),
                }
                async for d in traffic().devices()
            ]
        except (OSError, TekmarError, TimeoutError) as err:
            raise HTTPException(503, "Gateway counter read failed") from err

    @app.get("/api/traffic/{port}/{subnet}/{node}")
    async def traffic_device(
        port: int, subnet: int, node: int
    ) -> dict[str, str] | None:
        if (
            port not in live().field_ports
            or subnet not in range(256)
            or node not in range(32)
        ):
            raise HTTPException(422, "Invalid native path")
        try:
            d = await traffic().device(Tn4Path(port, subnet, node))
        except (OSError, TekmarError, TimeoutError) as err:
            raise HTTPException(503, "Gateway counter read failed") from err
        return counts(d.counts) if d is not None else None

    def operator(
        request: Request, authorization: Annotated[str | None, Header()] = None
    ) -> None:
        live()
        if not origin_allowed(
            request.headers.get("origin"), request.headers.get("host", "")
        ):
            raise HTTPException(403, "Cross-origin operation denied")
        server = request.scope.get("server")
        if request.url.hostname not in local_names and (
            not server or request.url.hostname != server[0]
        ):
            raise HTTPException(403, "Unrecognized operator host")
        if token is not None and not secrets.compare_digest(
            (authorization or "").encode(), f"Bearer {token}".encode()
        ):
            raise HTTPException(401, "Operator key required")

    @app.post("/api/operator", dependencies=[Depends(operator)])
    async def authenticate() -> dict[str, bool]:
        return {"operator": True}

    app.include_router(settings_routes(settings, operator))

    @app.post("/api/operations", dependencies=[Depends(operator)])
    async def operate(op: Operation) -> dict[str, Any]:
        if op.name in {"refresh-blocks", "inventory-read"}:
            if op.apply:
                raise HTTPException(422, "Refresh operations are read-only")
        elif not op.confirmed:
            raise HTTPException(422, "Explicit operator confirmation is required")
        try:
            if op.name in {
                "monitor",
                "trace-state",
                "error-read",
                "trpc",
                "raw-send",
                "inventory-read",
                "refresh-blocks",
                "device-setting",
            }:
                result = await live().action(op.name, op.values, op.apply)
            else:
                result = await live().command(op.name, op.args, op.apply)
        except (KeyError, TypeError, ValueError) as err:
            raise HTTPException(422, str(err)) from err
        except TimeoutError as err:
            raise HTTPException(504, "Operation timed out; no automatic retry") from err
        except Exception as err:
            raise HTTPException(409, str(err) or type(err).__name__) from err
        feed.publish("operator", "result", op.name, fields={"applied": op.apply})
        return {"result": result}

    @app.websocket("/ws")
    async def events(ws: WebSocket) -> None:
        if not origin_allowed(ws.headers.get("origin"), ws.headers.get("host", "")):
            await ws.close(code=1008)
            return
        await ws.accept()

        async def stream() -> None:
            cursor = None
            previous_wiring = None
            while True:
                update = feed.snapshot(cursor)
                wiring = wiring_map(feed)
                if update["type"] == "snapshot" or wiring != previous_wiring:
                    update["wiring"] = previous_wiring = wiring
                update["clients"] = clients.snapshot()
                update["pins_revision"] = pins.revision if pins is not None else None
                cursor = update["seq"]
                ready = feed.changed
                await ws.send_json(update)
                try:
                    async with asyncio.timeout(10):
                        await ready.wait()
                except TimeoutError:
                    pass
                await asyncio.sleep(0.08)

        async def disconnect() -> None:
            while (await ws.receive())["type"] != "websocket.disconnect":
                pass  # No commands are accepted over the monitoring socket.

        try:
            async with asyncio.TaskGroup() as group:
                sender = group.create_task(stream())
                try:
                    await disconnect()
                finally:
                    sender.cancel()
        except* (WebSocketDisconnect, OSError):
            pass

    return _uncached(app)
