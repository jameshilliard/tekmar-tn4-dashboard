"""One gateway owner; sessions and capture buffers never belong to a browser."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from contextlib import AsyncExitStack, suppress
from functools import partial
from typing import Any

from tekmar_tn4 import (
    AlertInput,
    AlertInputReading,
    BridgeFeature,
    BridgeManagement,
    BridgeMode,
    BridgeStream,
    CaptureGap,
    ClientPresence,
    ClientRole,
    ErrorReason,
    ErrorReporting,
    ErrorSource,
    FirmwareTarget,
    GatewayEndpoint,
    NormalTrace,
    ProtocolError,
    StockFirmwareError,
    Subscriptions,
    TekmarTn4Client,
    TrafficCounters,
    TrpcCommand,
    TrpcMethod,
    TrpcPacket,
    TrpcService,
)
from tekmar_tn4.cli import GATEWAY_COMMANDS, supports_normal_session
from tekmar_tn4.wire_trace import observe_bridge_packets

from . import operations
from .compat import Compatibility
from .device_blocks import refresh_blocks
from .devices import Inventory
from .feed import Feed, Row
from .firmware_watch import finish_programming, managed_gateway
from .frame_renderer import FrameRenderer
from .presentation import client_role, data

_LINK_CHECK_INTERVAL = 15
_OPERATION_TIMEOUT = 300


class Gateway(FrameRenderer):
    def __init__(
        self,
        endpoint: GatewayEndpoint,
        *,
        vendor: bool = False,
        mode: str = "normal",
        errors: bool = True,
        compat_host: str = "127.0.0.1",
        compat_port: int | None = None,
    ) -> None:
        super().__init__(Feed(), vendor=vendor)
        self.endpoint, self.mode, self.errors = (
            endpoint,
            mode,
            errors,
        )
        self.trace_ports = tuple(self.field_ports)
        self.allow_stock = vendor
        self.ack_ports: tuple[int, ...] = ()
        self.error_sources = tuple(ErrorSource)
        self.compat = Compatibility(compat_host, compat_port, self.feed.wake)
        self.scan: asyncio.Task[None] | None = None
        self.task: asyncio.Task[None] | None = None
        self.lock = asyncio.Lock()
        self.client: TekmarTn4Client | None = None
        self.raw: BridgeStream | None = None
        self.traffic: TrafficCounters | None = None
        self.diagnostics: ErrorReporting | None = None
        self.feed.status.update(
            baudrate=endpoint.baudrate,
            transport="TCP" if endpoint.port else "Serial",
            firmware="Stock" if vendor else "Custom",
        )

    def start(self) -> None:
        self.task = asyncio.create_task(self._run(), name="gateway owner")

    def configure_ports(self, ports: range) -> None:
        if ports != self.field_ports:
            self.field_ports = ports
            self.trace_ports = tuple(ports)
            self.ack_ports = ()
            self.error_sources = tuple(
                src for src in ErrorSource if src in ports or src == ErrorSource.GATEWAY
            )
        self.feed.set_ports(ports)

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def _run(self) -> None:
        delay = 1
        while True:
            self.feed.state(
                "Connecting to gateway",
                connection="connecting",
                model=None,
                profile=None,
                alert_inputs=None,
                trace=False,
                errors=False,
            )
            try:
                async with AsyncExitStack() as stack:
                    self.feed.reset_sources()
                    self.inventory = Inventory(self.feed)
                    if self.mode == "raw":
                        stack.enter_context(observe_bridge_packets(self._wire))
                    app = await stack.enter_async_context(
                        managed_gateway(
                            self.endpoint, self.allow_stock, self._firmware_status
                        )
                    )
                    self.vendor = isinstance(app, TekmarTn4Client)
                    self.feed.status["firmware"] = "Stock" if self.vendor else "Custom"
                    if isinstance(app, TekmarTn4Client):
                        self.configure_ports(range(5))
                        self.feed.status.update(revision=None, features=[], panel=None)
                        await self._normal(stack, app, BridgeFeature(0))
                    else:
                        bridge = app
                        info = await bridge.firmware_info()
                        self.feed.status.update(
                            model=info.model,
                            profile=info.profile,
                            revision=info.revision or "unversioned",
                            alert_inputs=[None for _ in AlertInput]
                            if info.target == FirmwareTarget.GATEWAY_485.value
                            else None,
                        )
                        caps = await bridge.identify()
                        self.configure_ports(caps.field_ports)
                        if self.mode != "raw" and caps.mode is BridgeMode.RAW:
                            raise ConnectionError(
                                "Gateway is in Raw mode; waiting for Normal mode"
                            )
                        if not caps.ports:
                            self.feed.status["panel"] = None
                            raise ValueError(
                                "Management-only firmware; install the matching bridge image to monitor field buses"
                            )
                        self.feed.status["panel"] = data(await bridge.panel())
                        self.feed.status.update(
                            features=[
                                f.name.lower()
                                for f in BridgeFeature
                                if f.name and f in caps.features
                            ],
                        )
                        delay = 1
                        if self.mode == "raw":
                            self.raw = await stack.enter_async_context(
                                bridge.stream(
                                    diagnostics=False, ack_ports=self.ack_ports
                                )
                            )
                            if caps.features & BridgeFeature.TRAFFIC_COUNTS:
                                self.traffic = self.raw.traffic
                            self.diagnostics = (
                                self.raw.error_reporting
                                if caps.features & BridgeFeature.ERROR_REPORTING
                                else None
                            )
                            await self._capture(
                                stack,
                                self._drain_raw(self.raw),
                                self.raw.management,
                                traced=True,
                            )
                        else:
                            normal = await stack.enter_async_context(
                                bridge.normal(
                                    select_mode=False,
                                    role=ClientRole.DASHBOARD,
                                )
                            )
                            await self._normal(stack, normal, caps.features)
                raise ConnectionError("Gateway stream ended")
            except asyncio.CancelledError:
                raise
            except StockFirmwareError:
                self.feed.state(
                    "Waiting for manual update mode",
                    connection="offline",
                    trace=False,
                    errors=False,
                    problem=None,
                )
            except Exception as err:
                self.feed.state(
                    "Gateway unavailable",
                    connection="offline",
                    trace=False,
                    errors=False,
                    problem=str(err) or type(err).__name__,
                )
            finally:
                self.client = self.raw = self.diagnostics = self.traffic = None
                self.feed.status["alert_inputs"] = None
            await asyncio.sleep(delay)
            delay = min(15, delay * 2)

    def _firmware_status(self, state: str, message: str) -> None:
        self.feed.state(message, firmware_update=state)

    async def _watch_stock_link(self, client: TekmarTn4Client) -> None:
        # A power cycle does not disconnect an independently powered USB adapter.
        while True:
            await asyncio.sleep(_LINK_CHECK_INTERVAL)
            if (
                await client.request_response(TrpcMethod.PROTOCOL_VERSION, timeout=5)
                is None
            ):
                raise ConnectionError(
                    "Stock gateway stopped responding; checking boot mode"
                )

    async def _watch_capture(self, manager: BridgeManagement, *, traced: bool) -> None:
        expected_mode = BridgeMode.RAW if self.mode == "raw" else BridgeMode.NORMAL
        while True:
            if (
                expected_mode == BridgeMode.NORMAL
                and "normal_subscriptions" in self.feed.status.get("features", ())
            ):
                current = data(await manager.subscriptions())
                if current != self.feed.status.get("subscriptions"):
                    self.feed.status["subscriptions"] = current
                    self.feed.wake()
            await asyncio.sleep(_LINK_CHECK_INTERVAL)
            if expected_mode == BridgeMode.NORMAL and traced:
                # trace_state also verifies that the gateway is still in Normal mode.
                state = await manager.trace_state()
                requested = sum(1 << p for p in self.trace_ports)
                matches = state.port_mask & requested == requested
            else:
                caps = await manager.capabilities()
                matches = caps is not None and caps.mode == expected_mode
            if matches and self.errors and self.diagnostics is not None:
                matches = (
                    frozenset(self.error_sources) <= await self.diagnostics.sources()
                )
            if not matches:
                reason = "Gateway capture configuration changed; reconnecting"
                self.feed.state(reason, connection="offline", trace=False, errors=False)
                raise ConnectionError(reason)
            if "block_cache" in self.feed.status:
                await self._cache_stats(manager)
            if "presence" in self.feed.status:
                self.feed.status["presence"] = data(await manager.presence.stats())
            if "status_cache" in self.feed.status:
                self.feed.status["status_cache"] = data(
                    await manager.status_cache.stats()
                )

    async def _cache_stats(self, manager: BridgeManagement) -> None:
        """Refresh MCU evidence, never send a query to a field device."""
        stats = await manager.block_cache.stats()
        previous = self.feed.status.get("block_cache") or {}
        history = previous.get("changes", [])
        if previous.get("read_discoveries") != stats.read_discoveries:
            history = (
                [
                    {**data(c), "category": c.category}
                    async for c in manager.block_cache.changes()
                ]
                if stats.read_discoveries
                else []
            )
        current = {**data(stats), "changes": history}
        if previous != current:
            self.feed.status["block_cache"] = current
            self.feed.wake()

    async def _cache_updates(self, manager: BridgeManagement) -> None:
        async with manager.watch_block_cache() as updates:
            async for event in updates:
                self.feed.cache_update(event)
                if "block_cache" not in self.feed.status:
                    await self._cache_stats(manager)
        raise ConnectionError("Gateway block cache stream ended")

    async def _presence_updates(self, manager: BridgeManagement) -> None:
        async with manager.watch_presence() as updates:
            async for update in updates:
                self.feed.presence_update(update)
        raise ConnectionError("Gateway presence stream ended")

    async def _operating_updates(self, manager: BridgeManagement) -> None:
        async with manager.watch_status_cache() as updates:
            async for event in updates:
                self.feed.status_update(event)
                if "status_cache" not in self.feed.status:
                    self.feed.status["status_cache"] = data(
                        await manager.status_cache.stats()
                    )
        raise ConnectionError("Gateway operating status stream ended")

    async def _watch_clients(self, clients: ClientPresence) -> None:
        try:
            async for peers in clients.updates():
                self.feed.status["requested_streams"] = data(clients.requested)
                # A u64 connection ID must not pass through a JavaScript Number.
                self.feed.status["link_clients"] = [
                    {
                        "id": f"{peer.session_id:016x}",
                        "application": client_role(peer.role),
                        "version": peer.version,
                        "local": peer.local,
                        "last_seen": peer.last_seen,
                        "wants": data(peer.wants),
                    }
                    for peer in sorted(peers, key=lambda p: (not p.local, p.session_id))
                ]
                self.feed.wake()
        finally:
            self.feed.status.pop("link_clients", None)
            self.feed.status.pop("requested_streams", None)
            self.feed.status.pop("subscriptions", None)
            self.feed.wake()

    async def _normal(
        self, stack: AsyncExitStack, client: TekmarTn4Client, flags: BridgeFeature
    ) -> None:
        manager = BridgeManagement(client)
        if client.clients is not None:
            # The tHA inventory follows stock reports as well as the MCU
            # directories. Announce that need without changing the boot state.
            await stack.enter_async_context(
                client.clients.require(Subscriptions(reporting=True))
            )
        has_local_alerts = self.feed.status.get("alert_inputs") is not None
        if has_local_alerts:
            # Seed replies and unsolicited reports must be applied in receive order.
            stack.enter_context(client.session.observe_messages(self._observe_alert))
        self.traffic = manager.traffic if flags & BridgeFeature.TRAFFIC_COUNTS else None
        self.diagnostics = (
            manager.error_reporting if flags & BridgeFeature.ERROR_REPORTING else None
        )
        has_trace = bool(flags & BridgeFeature.NORMAL_TRACE and self.trace_ports)
        if has_trace:
            trace = await stack.enter_async_context(manager.trace(self.trace_ports))
        else:
            trace = NormalTrace(512)
            stack.enter_context(client.session.trace_packets(trace))
        if has_local_alerts:
            try:
                await manager.read_alert_inputs()
            except (TimeoutError, ProtocolError) as err:
                self.feed.publish(
                    "system", "info", "485 alert snapshot incomplete", notice=str(err)
                )
        self.client = client
        stack.enter_context(self.compat.attach(client))
        stack.enter_context(
            client.session.observe_messages(
                partial(self.inventory.observe, client.session.discard_device_updates)
            )
        )
        async with asyncio.TaskGroup() as tasks:
            link_clients = (
                tasks.create_task(self._watch_clients(client.clients))
                if client.clients is not None
                else None
            )
            operating = (
                tasks.create_task(self._operating_updates(manager))
                if flags & BridgeFeature.NORMAL_STATUS_CACHE
                else None
            )
            presence = (
                tasks.create_task(self._presence_updates(manager))
                if flags & BridgeFeature.NORMAL_PRESENCE
                else None
            )
            cache = (
                tasks.create_task(self._cache_updates(manager))
                if flags & BridgeFeature.NORMAL_BLOCK_CACHE
                else None
            )
            self.scan = tasks.create_task(self.inventory.watch(client))
            stock_link = (
                tasks.create_task(self._watch_stock_link(client))
                if self.vendor
                else None
            )
            try:
                await self._capture(
                    stack,
                    self._normal_frames(trace),
                    None if self.vendor else manager,
                    traced=has_trace,
                )
            finally:
                if link_clients:
                    link_clients.cancel()
                if operating:
                    operating.cancel()
                if presence:
                    presence.cancel()
                if cache:
                    cache.cancel()
                self.scan.cancel()
                self.scan = None
                if stock_link:
                    stock_link.cancel()

    def _observe_alert(self, message: TrpcPacket, command: TrpcCommand | None) -> None:
        reading = AlertInputReading.from_message(message)
        states = self.feed.status.get("alert_inputs")
        if reading is None or states is None:
            return
        if message.service is TrpcService.RESPONSE_REQUEST and (
            command is None
            or command.method_id != message.method_id
            or command.to_message().extra != bytes([reading.channel])
        ):
            return
        if states[reading.channel] is not reading.active:
            updated = states.copy()
            updated[reading.channel] = reading.active
            self.feed.status["alert_inputs"] = updated
            self.feed.wake()

    async def _capture(
        self,
        stack: AsyncExitStack,
        source: Coroutine[Any, Any, None],
        manager: BridgeManagement | None,
        *,
        traced: bool,
    ) -> None:
        # Schedule the main reader only after optional subscriptions have succeeded.
        try:
            reports = (
                await stack.enter_async_context(
                    self.diagnostics.watch(self.error_sources)
                )
                if self.errors and self.diagnostics
                else None
            )
        except BaseException:
            source.close()
            raise
        self.feed.state(
            "Gateway connected",
            connection="online",
            mode=self.mode,
            trace=traced,
            errors=reports is not None,
            problem=None,
            trace_ports=list(self.trace_ports),
            ack_ports=list(self.ack_ports) if self.mode == "raw" else [],
            error_sources=[int(s) for s in self.error_sources]
            if reports is not None
            else [],
        )

        async def seed() -> None:
            diag = self.diagnostics
            if diag is None:
                return
            for src in self.error_sources:
                for reason in ErrorReason:
                    if reason.supports(src):
                        value = await diag.counter(src, reason)
                        self._counter(value)
            self.feed.publish("system", "info", "Gateway error totals synchronized")

        async def counters() -> None:
            assert reports is not None
            async for counter in reports:
                item = self._counter(counter)
                self.feed.publish(
                    "error",
                    "report",
                    counter.reason.name,
                    fields=item,
                    port=int(counter.source)
                    if counter.source != ErrorSource.GATEWAY
                    else None,
                    quality="info",
                    notice=f"{counter.source.name}: {counter.reason.name.replace('_', ' ').lower()}",
                )
            raise ConnectionError("Error reporting stream ended")

        async with asyncio.TaskGroup() as group:
            if manager is not None:
                group.create_task(self._watch_capture(manager, traced=traced))
            if reports is not None:
                group.create_task(seed())
                group.create_task(counters())
            await source
            raise ConnectionError("Frame stream ended")

    def _counter(self, value: Any) -> Row:
        item: Row = data(value)
        item["count"] = str(value.count)
        key = f"{value.source}:{value.reason}"
        previous = self.feed.counters.get(key)
        if previous is None or int(previous["count"]) <= value.count:
            self.feed.counters[key] = item
        return item

    async def _normal_frames(self, trace: NormalTrace) -> None:
        async for event in trace:
            if isinstance(event, CaptureGap):
                self.feed.gap(event)
                continue
            self._wire(event.packet, event.outbound, stamp=event.host_monotonic_ns)

    @staticmethod
    async def _drain_raw(raw: BridgeStream) -> None:
        # The wire observer has already recorded these packets in order with
        # control replies. Loss in this separate consumer is not trace loss.
        while True:
            await raw.read()

    async def command(self, name: str, args: list[str], apply: bool) -> object:
        # Validate before interrupting capture. Never retry an operator operation.
        parsed = operations.arguments(self.endpoint, self.vendor, name, args, apply)
        if name in operations.LOCAL:
            return await operations.execute(parsed)
        if self.endpoint.waiting_for_update:
            raise RuntimeError("Another client is updating the gateway")
        if self.lock.locked():
            raise RuntimeError("Another operation is in progress")
        async with self.lock:
            if self.mode == "raw" and name in GATEWAY_COMMANDS:
                if self.raw is None:
                    raise RuntimeError("Raw gateway is not connected")
                async with asyncio.timeout(_OPERATION_TIMEOUT):
                    return await operations.gateway_command(parsed, self.raw.management)
            if self.mode == "normal" and supports_normal_session(parsed):
                if self.client is None:
                    raise RuntimeError("Normal gateway is not connected")
                async with asyncio.timeout(_OPERATION_TIMEOUT):
                    return await operations.execute(parsed, normal_client=self.client)
            await self.stop()
            self.feed.state(
                "Capture paused for operation", connection="busy", operation=name
            )
            try:
                if self.endpoint.waiting_for_update:
                    raise RuntimeError("Another client is updating the gateway")
                with observe_bridge_packets(
                    lambda p, tx, literal: self._wire(p, tx, literal_header=literal)
                ):
                    if name == "update":
                        return await finish_programming(
                            self.endpoint,
                            operations.execute(parsed, endpoint=self.endpoint),
                        )
                    async with asyncio.timeout(_OPERATION_TIMEOUT):
                        return await operations.execute(
                            parsed, endpoint=None if self.vendor else self.endpoint
                        )
            finally:
                self.feed.state(
                    "Resuming capture", connection="connecting", operation=None
                )
                self.start()

    async def action(self, name: str, values: Row, apply: bool) -> Any:
        if self.lock.locked():
            raise RuntimeError("Another operation is in progress")
        async with self.lock:
            if name == "monitor":
                mode, errors = values.get("mode"), values.get("errors")
                if (
                    mode not in ("normal", "raw")
                    or type(errors) is not bool
                    or (self.vendor and (mode != "normal" or errors))
                ):
                    raise ValueError("Unsupported monitoring configuration")

                def selected(
                    name: str, default: tuple[int, ...], limit: int
                ) -> tuple[int, ...]:
                    raw = values.get(name, list(default))
                    if not isinstance(raw, list) or any(
                        type(v) is not int or v not in range(limit) for v in raw
                    ):
                        raise ValueError(f"Invalid {name}")
                    return tuple(sorted(set(raw)))

                traced = selected(
                    "trace_ports", self.trace_ports, len(self.field_ports)
                )
                acks = selected("ack_ports", self.ack_ports, len(self.field_ports))
                sources = tuple(
                    ErrorSource(s)
                    for s in selected(
                        "error_sources", tuple(int(s) for s in self.error_sources), 6
                    )
                )
                if any(
                    src not in self.field_ports and src != ErrorSource.GATEWAY
                    for src in sources
                ):
                    raise ValueError("Error source is not present on this gateway")
                if (mode != "raw" and acks) or (errors and not sources):
                    raise ValueError(
                        "Link ACKs require Raw; enabled errors need at least one source"
                    )
                if (mode, errors, traced, acks, sources) != (
                    self.mode,
                    self.errors,
                    self.trace_ports,
                    self.ack_ports,
                    self.error_sources,
                ):
                    await self.stop()
                    (
                        self.mode,
                        self.errors,
                        self.trace_ports,
                        self.ack_ports,
                        self.error_sources,
                    ) = mode, errors, traced, acks, sources
                    self.start()
                return {"mode": mode, "errors": errors}
            if self.feed.status["connection"] != "online":
                raise RuntimeError("Gateway is not connected")
            if name == "refresh-blocks":
                if (
                    apply
                    or not self.client
                    or self.vendor
                    or "block_transfers" not in self.feed.status.get("features", ())
                ):
                    raise ValueError(
                        "Block refresh requires a custom gateway in Normal mode"
                    )
                return await refresh_blocks(
                    self.feed,
                    BridgeManagement(self.client),
                    str(values.get("peer", "")),
                )
            if name == "inventory-read" and self.client:
                if self.inventory.read_lock.locked():
                    raise RuntimeError("An inventory read is already running")
                await self.inventory.refresh(self.client)
                return {
                    "inventory": self.feed.status.get("inventory"),
                    "count": len(self.inventory.devices),
                }
            if name == "device-setting" and apply and self.client:
                return await self.inventory.set(self.client, values)
            if name == "trace-state" and self.client and not self.vendor:
                state = await BridgeManagement(self.client).trace_state()
                return {
                    "port_mask": state.port_mask,
                    "gateway_drops": [
                        str(state.gateway_drops[p]) for p in self.field_ports
                    ],
                }
            if name == "error-read" and self.diagnostics:
                source = ErrorSource(int(values["source"]))
                if source not in self.field_ports and source != ErrorSource.GATEWAY:
                    raise ValueError("Error source is not present on this gateway")
                counter = await self.diagnostics.counter(
                    source, ErrorReason[values["reason"]]
                )
                return {**data(counter), "count": str(counter.count)}
            if name == "trpc" and self.client:
                method = TrpcMethod[values["method"]]
                service = values["service"]
                if service not in ("request", "update") or (
                    service == "update" and not apply
                ):
                    raise ValueError("A tRPC Update requires explicit Apply")
                fields_ = values.get("fields", {})
                if not isinstance(fields_, dict) or not all(
                    isinstance(k, str) and type(v) is int for k, v in fields_.items()
                ):
                    raise ValueError("tRPC fields must be integer key/value pairs")
                send = (
                    self.client.update_response
                    if service == "update"
                    else self.client.request_response
                )
                result = await send(method, fields=fields_)
                if result is None:
                    raise TimeoutError(
                        "No matching response; outcome unknown. Not retried."
                    )
                return {
                    "method": result.method_name,
                    "service": result.service_name,
                    "fields": result.body,
                    "extra": result.extra.hex(),
                }
            if name == "raw-send" and self.raw:
                if not apply:
                    raise ValueError("Raw Send requires explicit Apply")
                body, port = bytes.fromhex(values["hex"]), int(values["port"])
                if port not in self.field_ports:
                    raise ValueError("Invalid port")
                async with asyncio.timeout(20):
                    outcome = await self.raw.send(port, body)
                return data(outcome)
            raise ValueError("Operation is not available in this mode")
