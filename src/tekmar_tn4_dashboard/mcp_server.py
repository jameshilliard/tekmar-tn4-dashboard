"""Gateway-passive MCP diagnostics and local presentation tools."""

from __future__ import annotations

import asyncio
import heapq
import secrets
from collections.abc import Iterator
from typing import Annotated, Literal
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .archive_tools import archive_tools
from .feed import Feed, Row
from .frame_pins import FramePins
from .history import TIMELINE_MINUTES, TraceQuery
from .mcp_schema import (
    EndTime,
    IncludeHex,
    IncludeLayout,
    Layer,
    MessageId,
    PageSize,
    Port,
    Quality,
    StartTime,
)
from .peers import TrpcPeer
from .viewfinder import viewfinder_tools
from .wiring import wiring_map

_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_DEVICE_SUMMARY = (
    "key",
    "address",
    "port",
    "subnet",
    "node",
    "model",
    "family",
    "temperature_f",
    "calling",
    "last",
    "count",
    "message",
)
_DEVICE_SECTIONS = {
    "identity": ("identity",),
    "readings": (
        "values",
        "cached_state",
        "climate",
        "heat_stage1_active",
        "water",
        "snowmelt",
        "setpoint",
        "io",
    ),
    "configuration": ("settings", "blocks", "plant", "schedule", "setback_events"),
    "diagnostics": ("fault", "line", "group_reports"),
}
_MAX_REQUESTS = 8
_REQUEST_SECONDS = 15
MCP_BODY_LIMIT = 16 * 1024
MCP_PATH = "/mcp"

DeviceKey = Annotated[
    str,
    Field(
        pattern=r"^(?:[0-4]:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}|[tT][hH][aA]:[0-9]{1,5})$",
        description="Native port:SS:NN (hex subnet/node) or tha:decimal address",
    ),
]
Direction = Annotated[
    Literal[
        "rx",
        "tx",
        "rx_invalid",
        "host_tx",
        "host_rx",
        "report",
        "gap",
        "info",
        "result",
    ],
    Field(
        description="rx/tx are received/transmitted by the gateway on tN4; host_tx/host_rx are relative to the serial host."
    ),
]


def diagnostics_server(
    feed: Feed, pins: FramePins | None = None, *, operator_enabled: bool = False
) -> MCPServer:
    mcp = MCPServer(
        "tekmarshark",
        log_level="WARNING",
        instructions=(
            "Passive diagnostics for this tekmar gateway. Start with network_status, "
            "locate the interval with bus_timeline, then use trace_search and trace_frame. "
            "Times marked at are Unix seconds; gateway_ms is wrapping firmware uptime. "
            "Reported traffic describes captured evidence, not everything on the bus. "
            "Count bus observations using layer=tn4. Equal payloads on separate ports or repeated transmissions are distinct. "
            "New Normal captures use the dedicated bus trace; older 485 archives can contain additional host envelopes. "
            "A link ACK is not application acceptance. "
            "Check retention, capture gaps, and connection state before concluding "
            "that a port or device was silent. For historical parser testing check archive_summary, then use "
            "archive_search, archive_frame and archive_coverage with a fixed through_id. "
            "For device identity use list_devices then device_state; use gateway_errors for lifetime totals. "
            "Never substitute an in-memory seq for an archive ID. For a visual finding "
            "inspect archive_frame(include_layout=true), then viewfinder_pin with archive_id, frame_id, "
            "a factual note and optionally a zero-based physical wire byte. Give the user the returned path on this dashboard. "
            "Only pin tools edit presentation data; tools never send frames or change device settings."
            + (
                " An independently authorized operator endpoint is available at /mcp/operator for explicitly approved device changes."
                if operator_enabled
                else ""
            )
        ),
    )

    @mcp.tool(title="Check gateway and recording status", annotations=_READ_ONLY)
    async def network_status() -> Row:
        """Start here: check gateway connection, trace coverage, ports and frame_log health.

        archive_only has no live gateway. Check recorder drops/errors and compare
        database_bytes to retention_bytes. Check archive_summary for retained
        times and IDs; use bus_timeline for gaps in the live history.
        gateway.block_cache and gateway.status_cache report row counts as used;
        capacity is an ID range, not a storage quota. status_cache.arena_capacity
        is total shared SRAM in bytes. Subtract payload_used from payload_capacity
        for free bytes in the same sample. Never add capacities. Blocks, samples,
        device presence, inventory and counters all share this arena. families
        counts occupied slots. evictions counts rows displaced by pressure;
        missed_reports counts rejected samples. Both accumulate since boot.
        presence.evicted_rows counts reclaimed blocks, cache_evictions whole
        devices. Capacity eviction alone does not establish a disconnect.
        alias_groups counts endpoints with confirmed alternate paths, not devices.
        subscriptions is the MCU's enabled selection. requested_streams combines
        this dashboard's needs with recent announcements, not a gateway lock.
        A peer may be missing or late. link_clients lists those sessions with
        each session's wants; trace_mask and error_mask use bit n for bus n,
        and bit 5 for gateway errors. A missing announcement is not a release.
        block_cache.read_discoveries is a since-boot total. block_cache.changes
        is a short recent sample. Filter by category: telemetry (sensor and
        counter changes), setting_candidate (possible settings) or other.
        Compare block, route and gateway_ms with traces; a difference alone
        is not proof of a silent setting edit.
        This tool reads dashboard memory and sends no gateway or field-bus requests.
        """
        keys = (
            "connection",
            "mode",
            "trace",
            "errors",
            "trace_ports",
            "error_sources",
            "ack_ports",
            "baudrate",
            "transport",
            "firmware",
            "model",
            "profile",
            "revision",
            "features",
            "firmware_update",
            "panel",
            "alert_inputs",
            "block_cache",
            "status_cache",
            "presence",
            "subscriptions",
            "requested_streams",
            "link_clients",
        )
        return {
            "gateway": {k: feed.status[k] for k in keys if k in feed.status},
            "ports": [dict(port) for port in feed.ports],
            "inventory_devices": len(feed.inventory),
            "observed_sources": len(feed.peers),
            "trace_coverage": feed.history.coverage(),
            "timeline_minutes": TIMELINE_MINUTES,
            "frame_log": feed.frame_log.status()
            if feed.frame_log
            else {"enabled": False},
        }

    @mcp.tool(
        title="Map gateway terminals and observed tN4 routes", annotations=_READ_ONLY
    )
    async def wiring_diagram() -> Row:
        """Read the Wiring tab's map from dashboard memory. No probing, edits or I/O.

        Check connection first. Match sources.port to buses.port for terminal
        numbers. Presence lists each logical address once; also_received_on
        names other MCU-confirmed RX paths, not extra devices. Trace lists
        individual RX paths without merging; inventory only identifies a tHA
        address and port. master_loop labels the sender's own announced subnet,
        not the gateway connector. For a 402, expansion is the likely printed
        port label for that loop (C to C and tN4 to tN4). inferred_controllers
        groups source keys in top-to-bottom connector order where both masters
        agree and reception is reciprocal. This is a diagram inference, not
        a serial number or a wiring test. Use each key with device_state.
        Alerts are separate gateway inputs; null means unknown. No RX does not
        prove an empty bus. Physical cable order, expanders, conductor colors
        and the number of enclosures cannot be inferred from these routes.
        """
        return wiring_map(feed)

    @mcp.tool(title="Read cached MCU operating samples", annotations=_READ_ONLY)
    async def operating_status(
        key: DeviceKey | None = None,
        after_slot: Annotated[
            int,
            Field(
                ge=-1,
                le=0xFFFE,
                description="Exclusive MCU slot cursor; -1 starts at the first occupied slot.",
            ),
        ] = -1,
        limit: PageSize = 32,
    ) -> Row:
        """Inspect the mirrored Normal-mode MCU RAM directory, not the trace archive.

        Omit key for all sources or supply the tN4 key returned by list_devices.
        Use next_after_slot to page through this live snapshot; slots can change
        after a resync. observed_seconds is gateway uptime when last verified in
        this snapshot/delta, not Unix time. Unchanged repeats refresh MCU RAM
        without a delta. capture_gap marks a sample not reconfirmed after loss.
        predates_return means a peer was heard again after silence but has not
        reconfirmed this value. Treat either flag as historical, not current.
        I/O fields may include a label and count from the last matching discovery,
        not the latest frame. Use trace_search for exact traffic. Check
        network_status.gateway.status_cache for pressure and family counts.
        An empty result is unknown, not off/healthy. This sends no requests to
        the gateway or field devices and never enables tracing or reporting.
        """
        rows = [
            r
            for r in feed.status_samples(key.upper() if key else None)
            if r["slot"] > after_slot
        ]
        return {
            "available": "status_cache" in feed.status,
            "rows": rows[:limit],
            "next_after_slot": rows[limit - 1]["slot"] if len(rows) > limit else None,
        }

    @mcp.tool(
        title="Check last-heard devices and confirmed routes", annotations=_READ_ONLY
    )
    async def device_presence(
        after_key: DeviceKey | None = None, limit: PageSize = 32
    ) -> Row:
        """Read the dashboard's MCU presence snapshot. No bus or gateway requests.

        Results are logical source addresses, not TX targets or inferred devices.
        last_heard_at is Unix time for confirmed RX on any listed port. Quiet is
        not disconnected. prior_address_at is evidence at that address in an earlier
        retained capture, not a serial-number match. Page using next_after_key.
        A reconnect or route change may replace the membership between calls.
        """
        records = [
            r
            for r in feed.presence_records()
            if str(r["key"]) > (after_key or "").upper()
        ]
        return {
            "available": "presence" in feed.status,
            "devices": records[:limit],
            "next_after_key": records[limit - 1]["key"]
            if len(records) > limit
            else None,
        }

    @mcp.tool(title="Locate bus activity and capture gaps", annotations=_READ_ONLY)
    async def bus_timeline(
        minutes: Annotated[
            int,
            Field(
                ge=1,
                le=TIMELINE_MINUTES,
                description="Look-back interval in minutes, ending now or at end_at.",
            ),
        ] = 30,
        port: Port | None = None,
        max_buckets: Annotated[
            int,
            Field(
                ge=1,
                le=60,
                description="Maximum summary buckets; smaller values give a coarser timeline.",
            ),
        ] = 12,
        end_at: EndTime | None = None,
    ) -> Row:
        """Summarize recent RX, TX outcomes, invalid frames, error reports and capture loss.

        Uses minute summaries even after individual records expire. Bucket and total
        counts are observations, not firmware lifetime counters. Missing metrics
        mean none were captured; the last bucket may be partial. A multi-port
        gateway drop count is shared across its listed ports. To inspect an older
        interval, specify end_at (rounded down to a minute boundary, exclusive).
        """
        return feed.history.timeline(minutes, port, max_buckets, end_at=end_at)

    @mcp.tool(title="Search the live trace buffer", annotations=_READ_ONLY)
    async def trace_search(
        port: Port | None = None,
        layer: Layer | None = None,
        direction: Direction | None = None,
        device: DeviceKey | None = None,
        message_id: MessageId | None = None,
        name: Annotated[
            str, Field(max_length=100, description="Exact event or tRPC method name.")
        ]
        | None = None,
        quality: Quality | None = None,
        start_at: StartTime | None = None,
        end_at: EndTime | None = None,
        before_seq: Annotated[
            int,
            Field(
                ge=0,
                description="Exclusive live cursor for earlier records; mutually exclusive with after_seq.",
            ),
        ]
        | None = None,
        after_seq: Annotated[
            int,
            Field(
                ge=0,
                description="Exclusive live cursor for later records; mutually exclusive with before_seq.",
            ),
        ]
        | None = None,
        limit: PageSize = 20,
        include_hex: IncludeHex = False,
    ) -> Row:
        """Page through captured tN4, tRPC and gateway events with optional exact filters.

        Default is newest first; page backward using next_before_seq. after_seq
        reads forward; use next_after_seq to continue or poll with the same filters.
        Cursors are exclusive and reset on service restart. start_at is inclusive
        and end_at exclusive. device matches observed or addressed endpoints;
        message_id is a numeric tN4 ID and name also matches tRPC method names.
        The port filter matches records tagged with a physical port. When correlating
        across layers, omit port, layer and direction and use a time range. Use
        trace_frame for decoded fields. Payload hex is omitted unless requested.
        """
        if before_seq is not None and after_seq is not None:
            raise ToolError("Choose before_seq or after_seq, not both")
        if start_at is not None and end_at is not None and start_at >= end_at:
            raise ToolError("start_at must be earlier than end_at")
        query = TraceQuery(
            port=port,
            layer=layer,
            direction=direction,
            device=device.upper() if device else None,
            message_id=message_id,
            name=name,
            quality=quality,
            start_at=start_at,
            end_at=end_at,
        )
        return await asyncio.to_thread(
            feed.history.snapshot().search,
            query,
            limit=limit,
            before_seq=before_seq,
            after_seq=after_seq,
            include_hex=include_hex,
        )

    @mcp.tool(title="Inspect a live trace record", annotations=_READ_ONLY)
    async def trace_frame(
        seq: Annotated[
            int,
            Field(
                ge=0,
                description="Live sequence from trace_search; resets on server restart.",
            ),
        ],
        include_layout: IncludeLayout = False,
    ) -> Row:
        """Inspect one record, including decoded fields, endpoints and captured hex.

        Wire bytes are reconstructed from accepted TPCK packets. Set include_layout
        for the annotated byte/bit diagram if it is still in the smaller web history.
        A missing record is reported with the current coverage, not as an error.
        """
        result = feed.history.frame(seq)
        if include_layout:
            result["layout"] = next(
                (
                    r.get("layout")
                    for r in reversed(feed.events)
                    if result["record"] is not None and r["seq"] == seq
                ),
                None,
            )
        return result

    def device_summary(row: Row, plan: Row) -> Row:
        result = {k: row[k] for k in _DEVICE_SUMMARY if k in row}
        key = row["key"]
        home = feed.primary_key(key)
        if home != key:
            result["receive_only_for"] = home
        for pair in plan["inferred_controllers"]:
            if home in pair:
                result["controller_paths"] = pair
                if peer := feed.tn4_peer(home):
                    result["master_loop"] = peer.master_loop
                break
        return result

    def records() -> Iterator[Row]:
        yield from feed.inventory.values()
        for peer in feed.peers.values():
            if isinstance(peer, TrpcPeer):
                if peer.address not in feed.inventory:
                    yield dict(peer.reading())
            else:
                yield dict(peer.summary())

    @mcp.tool(title="List observed devices and bus sources", annotations=_READ_ONLY)
    async def list_devices(
        port: Port | None = None,
        after_key: DeviceKey | None = None,
        limit: PageSize = 20,
        include_rx_paths: Annotated[
            bool,
            Field(
                description="Include alternate receive-only copies of confirmed primary routes."
            ),
        ] = False,
    ) -> Row:
        """List cached devices and native sources without running discovery.

        Inventory and native sources have separate keys; a source alone is not a
        confirmed device identity. Count zero and last null can indicate a retained
        identity before the first live frame. Page with next_after_key using the
        same filter. Confirmed alternate receive paths are hidden unless
        include_rx_paths is true; receive_only_for names their primary key.
        controller_paths groups inferred loops of one enclosure. Use each
        loop's own key for its independent readings and configuration.
        """
        after = after_key.upper() if after_key else ""
        plan = wiring_map(feed)
        page = heapq.nsmallest(
            limit + 1,
            (
                row
                for row in records()
                if (port is None or port == row.get("port"))
                and (include_rx_paths or feed.primary_key(row["key"]) == row["key"])
                and row["key"].upper() > after
            ),
            key=lambda row: row["key"].upper(),
        )
        more = len(page) > limit
        return {
            "next_after_key": page[limit - 1]["key"] if more else None,
            "devices": [device_summary(row, plan) for row in page[:limit]],
        }

    @mcp.tool(title="Inspect one device's cached state", annotations=_READ_ONLY)
    async def device_state(
        key: DeviceKey,
        section: Annotated[
            Literal["summary", "identity", "readings", "configuration", "diagnostics"],
            Field(
                description="Select one section; readings and configuration have paginated native maps."
            ),
        ] = "summary",
        after_report: Annotated[
            str,
            Field(
                max_length=80,
                description="Exclusive report or block key from next_after_report; retain the same device and section.",
            ),
        ]
        | None = None,
        limit: PageSize = 16,
    ) -> Row:
        """Inspect cached state for a device key; no gateway or device reads are issued.

        Readings and configuration page the report/block map with next_after_report.
        For tN4 readings, cached_state marks derived MCU state. Values lists only
        reports captured this session. Use operating_status for sample ages and
        uncertainty, and diagnostics for group reports. heat_stage1_active is
        output feedback, not a demand indication.
        This always inspects the exact key, including a receive-only path.
        Follow receive_only_for for the primary or controller_paths for the
        other loops. Reports and settings are never joined between loops.
        """
        row = None
        if key.lower().startswith("tha:"):
            address = int(key[4:])
            row = feed.inventory.get(address)
            key = f"tha:{address}"
        else:
            key = key.upper()
        if row is None and (peer := feed.peers.get(key)) is not None:
            row = feed.peer_details(peer)
        if row is None:
            return {"key": key, "found": False}
        detail = {k: row[k] for k in _DEVICE_SECTIONS.get(section, ()) if k in row}
        cursor = None
        report_key = {"readings": "values", "configuration": "blocks"}.get(section)
        if report_key is not None and (reports := detail.get(report_key)):
            page = heapq.nsmallest(
                limit + 1, (k for k in reports if k > (after_report or ""))
            )
            if len(page) > limit:
                cursor = page[limit - 1]
            detail[report_key] = {k: reports[k] for k in page[:limit]}
        return {
            "found": True,
            "device": device_summary(row, wiring_map(feed)),
            "section": section,
            "data": detail,
            "next_after_report": cursor,
        }

    @mcp.tool(title="Inspect cached gateway error counters", annotations=_READ_ONLY)
    async def gateway_errors(
        port: Port | None = None,
        nonzero_only: Annotated[
            bool,
            Field(
                description="Omit zero counters unless inspecting the full set of cached reasons."
            ),
        ] = True,
        limit: PageSize = 32,
    ) -> Row:
        """Get cached firmware lifetime error totals, highest counts first.

        Counts are decimal strings, saturating at 4294967295. They are not
        counts within the trace window. Without port, include UART/gateway errors.
        """
        matching = [
            row
            for row in feed.counters.values()
            if (port is None or row.get("source") == f"port_{port}")
            and (not nonzero_only or int(row["count"]))
        ]
        page = sorted(matching, key=lambda row: -int(row["count"]))[:limit]
        return {
            "reporting_enabled": bool(feed.status["errors"]),
            "matching": len(matching),
            "counters": page,
        }

    archive_tools(mcp, feed, _READ_ONLY)
    viewfinder_tools(mcp, pins, _READ_ONLY)
    return mcp


def _authority(value: str) -> tuple[str, int | None] | None:
    try:
        url = urlsplit("//" + value)
        if (
            url.hostname
            and url.username is None
            and not (url.path or url.query or url.fragment)
        ):
            return url.hostname, url.port
    except ValueError:
        pass
    return None


class McpAccess:
    """Check optional credentials and browser origins, and bound concurrent requests."""

    def __init__(
        self, app: ASGIApp, token: str | None, *, timeout: int = _REQUEST_SECONDS
    ) -> None:
        self.app = app
        self.token = f"Bearer {token}".encode() if token is not None else None
        self.active = 0
        self.timeout = timeout

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        origins = headers.getlist("origin")
        if origins:
            hosts = headers.getlist("host")
            host = _authority(hosts[0]) if len(hosts) == 1 else None
            if (
                len(origins) != 1
                or host is None
                or not self._origin_matches(
                    origins[0], scope.get("scheme", "http"), host
                )
            ):
                await PlainTextResponse("Invalid MCP Origin", 403)(scope, receive, send)
                return
        authorization = headers.getlist("authorization")
        if self.token is not None and (
            len(authorization) != 1
            or not secrets.compare_digest(authorization[0].encode(), self.token)
        ):
            await PlainTextResponse(
                "MCP key required", 401, headers={"WWW-Authenticate": "Bearer"}
            )(scope, receive, send)
            return
        if self.active >= _MAX_REQUESTS:
            await PlainTextResponse("MCP is busy", 503, headers={"Retry-After": "1"})(
                scope, receive, send
            )
            return

        responded = False

        async def track_response(message: Message) -> None:
            nonlocal responded
            if message["type"] == "http.response.start":
                responded = True
            await send(message)

        self.active += 1
        try:
            async with asyncio.timeout(self.timeout):
                await self.app(scope, receive, track_response)
        except TimeoutError:
            if responded:
                raise
            await PlainTextResponse("MCP request timed out", 408)(scope, receive, send)
        finally:
            self.active -= 1

    @staticmethod
    def _origin_matches(origin: str, scheme: str, host: tuple[str, int | None]) -> bool:
        if scheme not in {"http", "https"} or not origin.startswith(scheme + "://"):
            return False
        origin_host = _authority(origin[len(scheme) + 3 :])
        default_port = 443 if scheme == "https" else 80
        return origin_host is not None and (
            origin_host[0],
            default_port if origin_host[1] is None else origin_host[1],
        ) == (host[0], default_port if host[1] is None else host[1])
