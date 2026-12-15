import asyncio
import unittest
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from tekmar_tn4 import (
    BlockCacheStats,
    BridgeCapabilities,
    BridgeFeature,
    BridgeMode,
    CaptureGap,
    ClientRole,
    FirmwareInfo,
    GatewayEndpoint,
    LinkClient,
    NullTransport,
    Packet,
    PanelState,
    ReadDiscoveredChange,
    SlotChange,
    Subscriptions,
    TekmarTn4Client,
    Tn4Path,
)
from tekmar_tn4.normal_trace import NormalTraceState
from tekmar_tn4.raw import decode_raw_packet
from tekmar_tn4.wire_trace import current_observer

from tekmar_tn4_dashboard.frame_log import FrameLog, FrameRange
from tekmar_tn4_dashboard.gateway import Gateway

ENDPOINT = GatewayEndpoint.tcp("127.0.0.1", 3001)
MODULE = "tekmar_tn4_dashboard.gateway"


def application(features):
    app = Mock()
    caps = BridgeCapabilities(8, BridgeMode.NORMAL, 5, features)
    app.identify = AsyncMock(return_value=caps)
    app.firmware_info = AsyncMock(return_value=FirmwareInfo(482, 2, None))
    app.panel = AsyncMock(return_value={})
    return app


class CaptureSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_active_peer_blocks_exclusive_commands_without_stopping_capture(self):
        endpoint = GatewayEndpoint.tcp("127.0.0.1", 3001)
        gateway = Gateway(endpoint)
        with (
            patch.object(GatewayEndpoint, "waiting_for_update", True),
            patch.object(gateway, "stop") as stop,
            patch(MODULE + ".operations.execute") as execute,
        ):
            with self.assertRaisesRegex(RuntimeError, "Another client"):
                await gateway.command("update", [], True)
            stop.assert_not_awaited()
            execute.assert_not_awaited()

    async def test_manual_update_uses_original_endpoint_and_outlives_request(self):
        gateway = Gateway(ENDPOINT)
        started, release = asyncio.Event(), asyncio.Event()

        async def installer(endpoint, **kwargs):
            self.assertIs(endpoint, ENDPOINT)
            started.set()
            await release.wait()
            return True

        with (
            patch(MODULE + "._OPERATION_TIMEOUT", 0.01),
            patch("tekmar_tn4.cli.install_firmware", installer),
            patch.object(gateway, "start") as resume,
        ):
            task = asyncio.create_task(gateway.command("update", [], True))
            async with asyncio.timeout(2):
                await started.wait()
            await asyncio.sleep(0.04)
            self.assertFalse(task.done())
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            resume.assert_not_called()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            resume.assert_called_once()

    async def test_clients_keep_exact_ids_and_leave_with_the_session(self):
        gateway = Gateway(ENDPOINT)
        changed = asyncio.Event()
        local = LinkClient(
            7, ClientRole.DASHBOARD, "1.0", True, 11, Subscriptions(trace_mask=3)
        )
        foreign = LinkClient(
            2**64 - 1, ClientRole.PYTHON, "2.0", False, 12, Subscriptions()
        )

        async def updates():
            yield foreign, local
            await changed.wait()
            yield (local,)
            await asyncio.Future()

        clients = Mock(updates=updates, requested=local.wants)
        wake = gateway.feed.changed
        task = asyncio.create_task(gateway._watch_clients(clients))
        try:
            async with asyncio.timeout(2):
                await wake.wait()
                first, second = gateway.feed.snapshot()["status"]["link_clients"]
                self.assertEqual(first["application"], "tekmarshark")
                self.assertTrue(first["local"])
                self.assertEqual(first["wants"]["trace_mask"], 3)
                self.assertEqual(
                    gateway.feed.status["requested_streams"]["trace_mask"], 3
                )
                self.assertFalse(second["wants"]["trace_mask"])
                self.assertEqual(second["id"], "ffffffffffffffff")
                self.assertEqual(second["version"], "2.0")
                wake = gateway.feed.changed
                changed.set()
                await wake.wait()
                self.assertEqual(gateway.feed.status["link_clients"], [first])
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertNotIn("link_clients", gateway.feed.snapshot()["status"])
        self.assertNotIn("requested_streams", gateway.feed.status)

    async def test_raw_panel_read_uses_the_active_stream(self):
        gateway = Gateway(ENDPOINT, mode="raw")
        gateway.raw = Mock()
        panel = PanelState(0, 0, 2**31, 0, 0, 0, False)
        gateway.raw.management.panel = AsyncMock(return_value=panel)
        with patch.object(
            gateway, "stop", side_effect=AssertionError("capture interrupted")
        ):
            result = await gateway.command("panel", [], False)
        self.assertEqual(result["test_presses"], 2**31)
        gateway.raw.management.panel.assert_awaited_once_with()

    async def test_panel_read_preserves_capture_and_compatibility_socket(self):
        gateway = Gateway(ENDPOINT, compat_port=0)

        class Device(NullTransport):
            async def write_packet(self, packet):
                panel = bytes.fromhex("0107f04b54")
                version = bytes.fromhex("01870100000000")
                payload = {panel: bytes(28), version: bytes.fromhex("0600")}[
                    packet.data
                ]
                self.queue_packet(Packet(6, b"\x04" + packet.data[1:5] + payload))

        async with TekmarTn4Client(Device()) as client, asyncio.timeout(3):
            gateway.client = client
            await gateway.compat.start()
            self.addAsyncCleanup(gateway.compat.stop)
            with (
                gateway.compat.attach(client),
                patch.object(
                    gateway, "stop", side_effect=AssertionError("capture interrupted")
                ),
                patch(
                    "tekmar_tn4.cli.open_gateway",
                    side_effect=AssertionError("second connection"),
                ),
            ):
                reader, writer = await asyncio.open_connection(
                    "127.0.0.1", gateway.compat.snapshot()["port"]
                )
                try:
                    panel = await gateway.command("panel", [], False)
                    self.assertIs(panel["testing"], False)
                    writer.write(b"0601870100000000\n")
                    await writer.drain()
                    self.assertEqual(
                        (await reader.readline()).strip().upper(), b"0604870100000600"
                    )
                finally:
                    writer.close()
                    await writer.wait_closed()

    async def test_recent_differences_are_not_lifetime_setting_counts(self):
        gateway = Gateway(ENDPOINT)
        manager = Mock()
        cache = manager.block_cache
        cache.stats = AsyncMock(
            return_value=BlockCacheStats(
                capacity=512,
                used=15,
                generation=1,
                missed_reports=0,
                read_discoveries=51,
                history_capacity=8,
                payload_capacity=4096,
                payload_used=150,
                alias_groups=0,
                reporting=True,
            )
        )

        async def history():
            for block in (0x15, 0x14):
                yield ReadDiscoveredChange(
                    block, 123, Tn4Path(0, 1, 1), block, None, (SlotChange(1, 0, 1),)
                )

        cache.changes = Mock(side_effect=history)
        await gateway._cache_stats(manager)
        await gateway._cache_stats(manager)
        cache.changes.assert_called_once_with()
        manager.read_block.assert_not_called()
        summary = gateway.feed.status["block_cache"]
        self.assertEqual(summary["read_discoveries"], 51)
        self.assertEqual(
            [row["category"] for row in summary["changes"]],
            ["telemetry", "setting_candidate"],
        )

    async def test_normal_reconnect_does_not_take_over_raw_mode(self):
        gateway = Gateway(ENDPOINT)
        app = application(BridgeFeature.NORMAL_TRACE)
        app.identify.return_value = BridgeCapabilities(
            8, BridgeMode.RAW, 5, BridgeFeature.RAW
        )
        attempted = asyncio.Event()

        @asynccontextmanager
        async def connect(*_args):
            try:
                yield app
            finally:
                attempted.set()

        with patch(MODULE + ".managed_gateway", connect):
            gateway.start()
            try:
                async with asyncio.timeout(2):
                    await attempted.wait()
                app.normal.assert_not_called()
                app.panel.assert_not_awaited()
                self.assertIn("Raw mode", gateway.feed.status["problem"])
            finally:
                await gateway.stop()

    async def test_normal_capture_is_rearmed_on_an_open_link_after_reset(self):
        gateway = Gateway(ENDPOINT, errors=False)
        app = application(BridgeFeature.NORMAL_TRACE)
        mask, starts = 0, 0
        enabled, restored = asyncio.Event(), asyncio.Event()

        class Device(NullTransport):
            async def write_packet(self, packet):
                nonlocal mask, starts
                oid = packet.data[1:5]
                service = packet.data[0]
                if oid == bytes.fromhex("01f04b54") and service == 1:
                    data = bytes.fromhex("08000504")
                elif oid == bytes.fromhex("0bf04b54") and service == 1:
                    data = bytes([mask]) + bytes(5 * 4)
                elif oid == bytes.fromhex("0bf04b54") and service == 0:
                    data = packet.data[5:]
                    (mask,) = data
                    if mask == 31:
                        starts += 1
                        (enabled if starts == 1 else restored).set()
                else:
                    raise AssertionError(packet)
                self.queue_packet(Packet(6, bytes([service + 3]) + oid + data))

        @asynccontextmanager
        async def connect(*_args):
            yield app

        @asynccontextmanager
        async def normal(**_kwargs):
            async with TekmarTn4Client(Device()) as client:
                yield client

        async def idle_inventory(*_args):
            await asyncio.Future()

        app.normal = normal
        with (
            patch(MODULE + ".managed_gateway", connect),
            patch(MODULE + "._LINK_CHECK_INTERVAL", 0.01),
            patch(MODULE + ".Inventory.watch", idle_inventory),
        ):
            gateway.start()
            try:
                async with asyncio.timeout(5):
                    await enabled.wait()
                    # Device restarted without delivering EOF to the host.
                    mask = 0
                    await restored.wait()
                    while gateway.feed.status["connection"] != "online":
                        await gateway.feed.changed.wait()
                self.assertEqual(mask, 31)
                self.assertTrue(gateway.feed.status["trace"])
                self.assertEqual(starts, 2)
            finally:
                await gateway.stop()

    async def test_quiet_normal_gateway_checks_subscriptions_not_device_traffic(self):
        for changed in ("trace", "errors"):
            gateway = Gateway(ENDPOINT)
            gateway.trace_ports = (1,)
            sources = frozenset(gateway.error_sources)
            gateway.error_sources = (gateway.error_sources[0],)
            manager = AsyncMock()
            gateway.feed.status["features"] = ["normal_subscriptions"]
            manager.subscriptions.return_value = Subscriptions(
                reporting=True, trace_mask=31
            )
            gateway.diagnostics = manager.error_reporting
            mask = 31  # Other listeners are monitoring additional ports.
            normal = NormalTraceState(mask, (0,) * 5)
            manager.trace_state.side_effect = [
                normal,
                NormalTraceState(0, (0,) * 5) if changed == "trace" else normal,
            ]
            manager.error_reporting.sources.side_effect = [sources, frozenset()]
            with (
                patch(MODULE + "._LINK_CHECK_INTERVAL", 0),
                self.assertRaisesRegex(
                    ConnectionError, "capture configuration changed"
                ),
            ):
                await gateway._watch_capture(manager, traced=True)
            self.assertEqual(manager.trace_state.await_count, 2)
            streams = gateway.feed.status["subscriptions"]
            self.assertEqual(streams["trace_mask"], 31)
            self.assertNotIn("requested_streams", gateway.feed.status)
            self.assertEqual(gateway.feed.status["connection"], "offline")
            self.assertFalse(
                gateway.feed.status["trace"] or gateway.feed.status["errors"]
            )
            manager.request_identity.assert_not_called()

    async def test_raw_wire_order_and_reconnect_after_gateway_only_reset(self):
        gateway = Gateway(ENDPOINT, mode="raw", errors=False)
        app = application(BridgeFeature.RAW)
        capture = Packet(1, bytes.fromhex("00 01 04000000 7ff00000 01"))
        result = Packet(1, bytes.fromhex("02 01 00"))
        gap = Packet(1, bytes.fromhex("05 06 03000000"))
        reset, drained, restored = (asyncio.Event() for _ in range(3))
        connections = 0

        @asynccontextmanager
        async def connect(*_args):
            nonlocal connections
            connections += 1
            yield app

        @asynccontextmanager
        async def stream(**_kwargs):
            observer = current_observer()
            self.assertIsNotNone(observer)
            reader = Mock()
            reader.management = AsyncMock()

            async def capabilities():
                return BridgeCapabilities(
                    7,
                    BridgeMode.NORMAL
                    if reset.is_set() and connections == 1
                    else BridgeMode.RAW,
                    5,
                    BridgeFeature.RAW,
                )

            reader.management.capabilities.side_effect = capabilities
            records = deque()
            if connections == 1:
                for packet in (capture, result, gap):
                    observer(packet, False, True)
                records.extend(
                    (decode_raw_packet(capture), decode_raw_packet(gap), CaptureGap(1))
                )
            else:
                observer(capture, False, True)
                restored.set()

            async def read():
                if records:
                    return records.popleft()
                drained.set()
                await asyncio.Future()

            reader.read = read
            yield reader

        app.stream = stream
        with TemporaryDirectory() as directory:
            async with FrameLog(Path(directory) / "trace.db") as archive:
                gateway.feed.frame_log = archive
                with (
                    patch(MODULE + ".managed_gateway", connect),
                    patch(MODULE + "._LINK_CHECK_INTERVAL", 0.01),
                ):
                    gateway.start()
                    try:
                        async with asyncio.timeout(5):
                            await drained.wait()
                            reset.set()  # The underlying link has not closed.
                            await restored.wait()
                    finally:
                        await gateway.stop()
            rows = (await archive.page(FrameRange(), 20))["records"]
            self.assertEqual(
                [(r["direction"], r["name"]) for r in rows],
                [
                    ("rx", "MasterPresent"),
                    ("host_rx", "TX result"),
                    ("gap", "Capture gap"),
                    ("rx", "MasterPresent"),
                ],
            )
            for port, count in ((0, 0), (1, 4), (2, 1)):
                filtered = (await archive.page(FrameRange(port=port), 20))["records"]
                self.assertEqual(len(filtered), count)
            self.assertEqual(connections, 2)
