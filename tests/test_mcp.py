import asyncio
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import aiosqlite
from fastapi.testclient import TestClient
from tekmar_tn4 import (
    BlockCache,
    CachedBlock,
    CachedStatus,
    CaptureGap,
    GatewayEndpoint,
    GatewayTraceGap,
    Packet,
    StatusCache,
    StatusSnapshot,
    Tn4Path,
)
from tekmar_tn4.protocol.tn4 import Tn4Address, Tn4Frame, Tn4Message

from tekmar_tn4_dashboard.app import create_app
from tekmar_tn4_dashboard.feed import Feed, Row
from tekmar_tn4_dashboard.frame_log import FrameLog
from tekmar_tn4_dashboard.frame_renderer import FrameRenderer
from tekmar_tn4_dashboard.gateway import Gateway
from tekmar_tn4_dashboard.history import History, TraceQuery

HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}


class HistoryTests(unittest.TestCase):
    def test_count_and_age_retention_are_independent_of_web_history(self) -> None:
        with (
            patch("time.time", return_value=1200) as wall,
            patch("time.monotonic", return_value=0) as clock,
        ):
            feed = Feed(capacity=1)
            feed.history = History(capacity=2, seconds=10)
            for _ in range(3):
                feed.publish("tn4", "rx", "State", port=0, hex="0000")
            feed.reset_sources()
            history = feed.history
            self.assertEqual(len(feed.events), 1)
            self.assertEqual(history.coverage()["oldest_seq"], 2)
            self.assertEqual(history.frame(2)["record"]["hex"], "0000")
            forward = history.snapshot().search(
                TraceQuery(), limit=1, before_seq=None, after_seq=0, include_hex=False
            )
            self.assertTrue(forward["history_truncated"])
            self.assertEqual(forward["next_after_seq"], 2)
            self.assertNotIn("hex", forward["records"][0])

            clock.return_value = 11
            wall.return_value = 1211
            self.assertEqual(history.coverage()["retained"], 0)
            self.assertEqual(history.coverage()["evicted_records"], 3)
            self.assertIsNone(history.frame(3)["record"])
            self.assertEqual(
                history.timeline(10, None, 12)["totals"]["ports"],
                [
                    {"port": 0, "rx": 3},
                ],
            )

    def test_timeline_keeps_loss_scoped_and_wraps_after_six_hours(self) -> None:
        with patch("time.time", return_value=1200) as wall:
            feed = Feed()
            feed.state("Connected", connection="online")
            feed.publish("tn4", "rx", "Reading", port=2)
            feed.publish("tn4", "tx", "Query", port=2, outcome="no_ack")
            feed.publish("tn4", "rx_invalid", "Invalid tN4 frame", port=3)
            feed.gap(GatewayTraceGap(9, 0b01100))
            feed.gap(GatewayTraceGap(3, 0b00010))
            feed.gap(CaptureGap(4))
            snapshot = feed.history.snapshot()
            for port, masks in ((1, [[1]]), (2, [[2, 3]]), (3, [[2, 3]]), (4, [])):
                result = snapshot.search(
                    TraceQuery(port=port, direction="gap"),
                    limit=10,
                    after_seq=0,
                    before_seq=None,
                    include_hex=False,
                )
                self.assertEqual([row["ports"] for row in result["records"]], masks)
            timeline = feed.history.timeline(30, 2, 4)
            self.assertTrue(timeline["history_truncated"])
            self.assertEqual(
                timeline["totals"],
                {
                    "ports": [{"port": 2, "rx": 1, "tx": 1, "tx_no_ack": 1}],
                    "gateway": {"entered_online": 1, "host_drops": 4},
                    "gateway_capture_drops": [{"ports": [2, 3], "count": "9"}],
                },
            )
            wall.return_value += 6 * 3600
            feed.publish("tn4", "rx", "New reading", port=4)
            timeline = feed.history.timeline(360, None, 12)
            self.assertLessEqual(len(timeline["buckets"]), 12)
            self.assertEqual(timeline["totals"]["ports"], [{"port": 4, "rx": 1}])
            self.assertEqual(timeline["totals"]["gateway_capture_drops"], [])

    def test_timeline_can_narrow_around_a_historical_minute(self) -> None:
        with patch("time.time", return_value=1200) as wall:
            feed = Feed()
            feed.publish("tn4", "rx", "First reading", port=0)
            wall.return_value = 1260
            feed.publish("tn4", "rx", "Second reading", port=1)
            wall.return_value = 1321
            historical = feed.history.timeline(1, None, 1, end_at=1265)
            self.assertEqual(historical["end_at"], 1260)
            self.assertEqual(historical["totals"]["ports"], [{"port": 0, "rx": 1}])
            unavailable = feed.history.timeline(1, None, 1, end_at=1200)
            self.assertTrue(unavailable["history_truncated"])
            self.assertEqual(unavailable["buckets"], [])


class McpHttpTests(unittest.TestCase):
    def server(
        self,
        *,
        token: str | None = None,
        enabled: bool = True,
    ) -> tuple[TestClient, Gateway]:
        gateway = Gateway(GatewayEndpoint.tcp("192.0.2.1", 3001))
        self.enterContext(patch.object(gateway, "start"))
        self.enterContext(patch.object(gateway, "stop", new_callable=AsyncMock))
        app = create_app(gateway, mcp_enabled=enabled, mcp_token=token)
        return self.enterContext(
            TestClient(app, base_url="http://127.0.0.1:8482")
        ), gateway

    @staticmethod
    def call(
        client: TestClient,
        method: str,
        params: Row | None = None,
        **headers: str,
    ) -> Row:
        response = client.post(
            "/mcp",
            headers={**HEADERS, **headers},
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )
        response.raise_for_status()
        return response.json()

    def tool(self, client: TestClient, name: str, **arguments: object) -> Row:
        result = self.call(
            client, "tools/call", {"name": name, "arguments": arguments}
        )["result"]
        self.assertFalse(result.get("isError", False), result)
        return result["structuredContent"]

    def test_protocol_and_annotated_tools_share_the_dashboard(self) -> None:
        client, gateway = self.server()
        result = self.call(
            client,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "diagnostics test", "version": "1"},
            },
        )
        self.assertEqual(result["result"]["serverInfo"]["name"], "tekmarshark")
        self.assertIn("viewfinder_pin", result["result"]["instructions"])
        tools = self.call(client, "tools/list")["result"]["tools"]
        self.assertEqual(
            {t["name"] for t in tools},
            {
                "network_status",
                "wiring_diagram",
                "operating_status",
                "bus_timeline",
                "trace_search",
                "trace_frame",
                "list_devices",
                "device_presence",
                "device_state",
                "gateway_errors",
                "archive_summary",
                "archive_search",
                "archive_frame",
                "archive_coverage",
                "viewfinder_pin",
                "viewfinder_pins",
                "viewfinder_frame",
                "viewfinder_unpin",
            },
        )
        self.assertEqual(
            {t["name"] for t in tools if not t["annotations"]["readOnlyHint"]},
            {"viewfinder_pin", "viewfinder_unpin"},
        )
        for tool in tools:
            with self.subTest(tool=tool["name"]):
                self.assertTrue(tool["title"] and tool["description"])
                annotations = tool["annotations"]
                self.assertFalse(annotations["openWorldHint"])
                self.assertTrue(annotations["idempotentHint"])
                self.assertNotEqual(
                    annotations["destructiveHint"], annotations["readOnlyHint"]
                )
                for key, prop in tool["inputSchema"]["properties"].items():
                    options = [prop, *prop.get("anyOf", ())]
                    self.assertTrue(any(s.get("description") for s in options), key)
        gateway.feed.state(
            "Connected",
            connection="online",
            mode="normal",
            trace=True,
            model=485,
            profile=1,
        )
        status = self.tool(client, "network_status")["gateway"]
        self.assertEqual(
            (status["mode"], status["model"], status["profile"]), ("normal", 485, 1)
        )
        self.assertEqual(client.get("/").status_code, 200)
        state = client.get("/api/state").json()
        self.assertEqual(state["status"]["mode"], "normal")
        self.assertEqual(state["wiring"], self.tool(client, "wiring_diagram"))
        with client.websocket_connect("/ws") as socket:
            first = socket.receive_json()
            self.assertEqual(first["status"]["mode"], "normal")
            self.assertEqual(first["wiring"], state["wiring"])

    def test_wiring_only_changes_on_topology_or_input_changes(self) -> None:
        client, gateway = self.server()
        feed = gateway.feed
        feed.set_ports(range(4))
        feed.state("Connected", connection="online", mode="normal", model=485)
        with client.websocket_connect("/ws") as socket:
            self.assertEqual(len(socket.receive_json()["wiring"]["buses"]), 4)
            assert client.portal is not None
            client.portal.call(feed.publish, "system", "info", "Unrelated event")
            self.assertNotIn("wiring", socket.receive_json())

            def alert() -> None:
                feed.state("Input change", alert_inputs=[None, True, False])

            client.portal.call(alert)
            changed = socket.receive_json()["wiring"]
            self.assertIs(changed["alerts"][1]["active"], True)
            self.assertEqual(self.tool(client, "wiring_diagram"), changed)

    def test_operating_snapshot_is_not_a_capture_or_a_new_peer(self) -> None:
        client, gateway = self.server()
        feed = gateway.feed
        self.assertFalse(self.tool(client, "operating_status")["available"])
        path = Tn4Path(0, 1, 2)
        row = CachedStatus(
            305,
            2,
            70,
            True,
            path,
            Tn4Message(0x3D7, path.address, bytes.fromhex("0000")),
        )
        feed.status["status_cache"] = {"generation": 2}
        seq = feed.seq
        feed.status_update(StatusSnapshot(2, 80, (row,)))
        result = self.tool(client, "operating_status", key="0:01:02")
        self.assertTrue(result["available"])
        self.assertEqual(
            [
                (r["slot"], r["observed_seconds"], r["capture_gap"])
                for r in result["rows"]
            ],
            [(305, 70, True)],
        )
        self.assertEqual(
            self.tool(client, "operating_status", after_slot=305)["rows"], []
        )
        self.assertEqual(feed.seq, seq)
        self.assertNotIn("0:01:02", feed.peers)
        feed.status_update(StatusSnapshot(3, 81, ()))
        self.assertEqual(self.tool(client, "operating_status")["rows"], [])

    def test_device_readings_distinguish_restored_output_from_capture(self) -> None:
        client, gateway = self.server()
        root = BlockCache.decode_delta(
            bytes.fromhex("01 0300 01000000 00 01 02 00003f c1a201 d20405")
        )
        assert isinstance(root, CachedBlock)
        relay = StatusCache.decode_delta(
            bytes.fromhex(
                "01 0400 07000000 41000000 02 00 01 02 f201 01020001 0100 06 773100000000"
            )
        )
        assert isinstance(relay, CachedStatus)
        gateway.feed.cache_update(root)
        gateway.feed.status_update(relay)
        state = self.tool(client, "device_state", key="0:01:02", section="readings")
        self.assertEqual(state["device"]["count"], 0)
        self.assertIsNone(state["device"]["last"])
        self.assertEqual(state["data"]["values"], {})
        self.assertTrue(state["data"]["cached_state"])
        self.assertTrue(state["data"]["heat_stage1_active"])

    def test_visible_samples_follow_returns_without_crossing_route_owners(self) -> None:
        client, gateway = self.server()
        feed = gateway.feed
        path = Tn4Path(0, 1, 2)
        message = Tn4Message(0x3D7, path.address, bytes.fromhex("0000"))
        key = feed.observe(Tn4Frame(0, 1, message.to_bytes()))
        feed.status_update(
            CachedStatus(5, 2, 10, False, path, message, predates_return=True)
        )
        peer = client.get(f"/api/peers/{key}").json()
        url = f"/api/peers/{key}/operating?owner={peer['operating_owner']}"
        before = client.get(url).json()
        self.assertEqual(before["rows"], peer["operating_samples"])
        self.assertEqual(
            before["rows"], self.tool(client, "operating_status", key=key)["rows"]
        )
        self.assertTrue(before["rows"][0]["predates_return"])
        self.assertFalse(before["rows"][0]["capture_gap"])
        feed.status_update(CachedStatus(5, 3, 190, False, path, message))
        after = client.get(url).json()
        self.assertFalse(after["rows"][0]["predates_return"])
        self.assertGreater(after["version"], before["version"])
        self.assertEqual(after["version"], feed.snapshot()["operating_version"])
        feed.reset_sources()
        feed.observe(Tn4Frame(0, 2, message.to_bytes()))
        self.assertEqual(client.get(url).status_code, 404)

    def test_operating_cache_pressure_and_retained_channel_fields(self) -> None:
        client, gateway = self.server()
        feed = gateway.feed
        stats = {
            "used": 1,
            "capacity": 100,
            "payload_used": 15,
            "payload_capacity": 620,
            "arena_capacity": 22532,
            "families": {"io": 1},
            "evictions": 3,
            "missed_reports": 5,
        }
        feed.status["status_cache"] = stats
        row = StatusCache.decode_delta(
            bytes.fromhex(
                "01 0101 02000000 41000000 02 00 01 02 f301 010203010100 06 773100000000"
            )
        )
        assert isinstance(row, CachedStatus)
        feed.status_update(row)
        status = self.tool(client, "network_status")["gateway"]
        self.assertEqual(status["status_cache"], stats)
        (sample,) = self.tool(client, "operating_status")["rows"]
        self.assertEqual(sample["message_id"], 0x1F3)
        self.assertEqual(sample["fields"]["label_text"], "w1")
        self.assertEqual(sample["fields"]["channel_count"], 6)

    def test_search_cursors_and_data_expansion(self) -> None:
        client, gateway = self.server()
        for _ in range(3):
            gateway.feed.publish(
                "tn4",
                "tx",
                "BlockRequest",
                port=2,
                message_id=727,
                peer=None,
                endpoints={"to": ["2:4A:01"]},
                hex="6d700000",
                wire_hex="ca000135",
                fields={"block": 1},
                layout=[{"label": "Header"}],
            )
        gateway.feed.publish("tn4", "rx", "Reading", port=0)
        first = self.tool(client, "trace_search", limit=1, port=2, device="2:4a:01")
        self.assertEqual(first["next_before_seq"], 3)
        self.assertEqual(first["records"][0]["message_id"], 727)
        self.assertNotIn("wire_hex", first["records"][0])
        older = self.tool(client, "trace_search", before_seq=3, port=2, limit=2)
        self.assertEqual([r["seq"] for r in older["records"]], [2, 1])
        self.assertIsNone(older["next_before_seq"])
        newer = self.tool(client, "trace_search", after_seq=2, port=2, include_hex=True)
        self.assertEqual(newer["next_after_seq"], 4)
        self.assertEqual(newer["records"][0]["wire_hex"], "ca000135")
        frame = self.tool(client, "trace_frame", seq=3, include_layout=True)
        self.assertEqual(frame["record"]["fields"], {"block": 1})
        self.assertEqual(frame["layout"], [{"label": "Header"}])
        self.assertIsNone(self.tool(client, "trace_frame", seq=999)["record"])
        error = self.call(
            client,
            "tools/call",
            {
                "name": "trace_search",
                "arguments": {"limit": 65},
            },
        )
        self.assertTrue(error["result"]["isError"])

    def test_offline_archive_replays_current_parser_against_saved_verdict(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "capture.sqlite3"

        async def seed() -> None:
            async with FrameLog(path) as archive:
                feed = Feed()
                feed.frame_log = archive
                renderer = FrameRenderer(feed)
                # Simulate recording before the current tRPC decoder understood this method.
                with patch(
                    "tekmar_tn4_dashboard.trace_view.trpc_quality",
                    return_value=("partial", "Not mapped yet", None),
                ):
                    renderer._wire(Packet(6, bytes.fromhex("02 07010000 8000")), False)
                feed.gap(CaptureGap(4))

        asyncio.run(seed())
        app = create_app(None, frame_log=FrameLog(path, read_only=True))
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            self.assertFalse(client.get("/api/catalog").json()["live"])
            self.assertEqual(client.post("/api/operator").status_code, 409)
            with client.websocket_connect("/ws") as stream:
                self.assertTrue(
                    stream.receive_json()["status"]["frame_log"]["read_only"]
                )
            status = self.tool(client, "network_status")
            self.assertTrue(status["frame_log"]["read_only"])
            self.assertEqual(status["gateway"]["connection"], "archive_only")
            summary = self.tool(client, "archive_summary")
            self.assertEqual(summary["records"], 2)
            self.assertEqual(summary["through_id"], 2)
            self.assertEqual(summary["captured_quality"], {"partial": 1, "info": 1})
            self.assertEqual(summary["gap_markers"], 1)
            self.assertEqual(summary["first_gap_id"], 2)
            self.assertEqual(summary["last_gap_id"], 2)
            self.assertIsNone(summary["retention_bytes"])
            self.assertEqual(
                summary["database_bytes"], status["frame_log"]["database_bytes"]
            )
            page = self.tool(client, "archive_search", captured_quality="partial")
            self.assertEqual(summary["archive_id"], page["archive_id"])
            self.assertEqual([r["id"] for r in page["records"]], [1])
            self.assertNotIn("wire_hex", page["records"][0])
            first = self.tool(client, "archive_coverage", limit=1)
            self.assertEqual(first["transitions"], {"partial -> good": 1})
            end = self.tool(
                client,
                "archive_coverage",
                after_id=first["next_after_id"],
                through_id=first["through_id"],
            )
            self.assertEqual(end["current"], {"not_a_frame": 1})
            self.assertEqual(
                self.tool(
                    client, "archive_coverage", limit=1, through_id=first["through_id"]
                ),
                first,
            )
            frame = self.tool(client, "archive_frame", frame_id=1, include_layout=True)
            self.assertEqual(frame["captured"]["quality"], "partial")
            self.assertEqual(frame["current"]["quality"], "good")
            self.assertIn("layout", frame["current"])
            self.assertFalse(self.tool(client, "archive_frame", frame_id=99)["found"])

    def test_live_dashboard_can_query_newly_committed_frames_over_mcp(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "live.sqlite3"
        archive = FrameLog(path)
        gateway = Gateway(GatewayEndpoint.tcp("192.0.2.1", 3001))
        self.enterContext(patch.object(gateway, "start"))
        committed = threading.Event()
        write = archive._insert

        async def notify(db: aiosqlite.Connection, batch: list[Row]) -> None:
            await write(db, batch)
            committed.set()

        with (
            patch.object(archive, "_insert", side_effect=notify),
            TestClient(create_app(gateway, frame_log=archive)) as client,
        ):
            self.assertTrue(client.get("/api/catalog").json()["live"])
            client.portal.call(
                gateway._wire, Packet(6, bytes.fromhex("02 07010000 8000")), False
            )
            self.assertTrue(committed.wait(3))
            summary = self.tool(client, "archive_summary")
            self.assertEqual(summary["captured_quality"], {"good": 1})
            self.assertEqual(summary["gap_markers"], 0)
            self.assertIsNone(summary["first_gap_id"])
            self.assertEqual(summary["retention_bytes"], archive.max_bytes)
            self.assertEqual(summary["database_bytes"], archive.database_bytes)
            self.assertEqual(
                self.tool(client, "archive_coverage")["current"], {"good": 1}
            )
            self.assertEqual(
                self.tool(client, "archive_frame", frame_id=1)["captured"]["name"],
                "NetworkError",
            )

    def test_device_pages_and_precise_error_counts_are_cached(self) -> None:
        client, gateway = self.server()
        for mid in (1, 2):
            message = Tn4Message(mid, Tn4Address(1, 2), b"")
            gateway.feed.observe(Tn4Frame(1, mid, message.to_bytes()))
        gateway.feed.inventory[23] = {"key": "tha:23", "port": 2, "address": 23}
        gateway.feed.counters["example"] = {
            "source": "port_1",
            "reason": "crc",
            "last_seen_ms": 4,
            "count": str(2**32 - 1),
        }
        devices = self.tool(client, "list_devices", limit=1)
        self.assertEqual(devices["next_after_key"], "1:01:02")
        self.assertEqual(
            self.tool(client, "list_devices", port=2)["devices"][0]["address"], 23
        )
        state = self.tool(
            client, "device_state", key="1:01:02", section="readings", limit=1
        )
        self.assertEqual(state["next_after_report"], "0x001")
        self.assertEqual(state["data"]["values"], {"0x001": {}})
        self.assertEqual(
            self.tool(client, "gateway_errors", port=1)["counters"][0]["count"],
            str(2**32 - 1),
        )

    def test_origin_host_token_and_request_size(self) -> None:
        client, _ = self.server(token="test-diagnostics-key")
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        auth = {**HEADERS, "Authorization": "Bearer test-diagnostics-key"}
        for extra, status in (
            ({"Origin": "https://untrusted.example"}, 403),
            ({"Origin": "http://127.0.0.1:9000"}, 403),
            ({"Origin": "null"}, 403),
            ({"Host": "another.example", "Authorization": "Bearer other"}, 401),
            ({"Authorization": "Bearer other"}, 401),
            ({"Origin": "http://127.0.0.1:8482"}, 200),
        ):
            response = client.post("/mcp", json=payload, headers={**auth, **extra})
            self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(
            client.post("/mcp", json=payload, headers=HEADERS).status_code, 401
        )
        too_large = client.post(
            "/mcp",
            content=b" " * (17 * 1024),
            headers={**auth, "Content-Type": "application/json"},
        )
        self.assertEqual(too_large.status_code, 413)
        self.assertEqual(client.get("/api/state").status_code, 200)

    def test_mcp_can_be_disabled(self) -> None:
        client, _ = self.server(enabled=False)
        self.assertEqual(client.get("/mcp").status_code, 404)
        self.assertEqual(client.get("/").status_code, 200)

    def test_host_alias_needs_no_configuration_or_dns(self) -> None:
        client, _ = self.server()
        with patch(
            "socket.getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")
        ):
            for authority in (
                "new-alias.invalid:8482",
                "gateway",
                "[2001:db8::1]:8482",
            ):
                with self.subTest(authority=authority):
                    self.assertIn(
                        "result", self.call(client, "tools/list", Host=authority)
                    )
                    self.assertIn(
                        "result",
                        self.call(
                            client,
                            "tools/list",
                            Host=authority,
                            Origin="http://" + authority,
                        ),
                    )
