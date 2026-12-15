import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from tekmar_tn4 import (
    CaptureGap,
    DeviceTraffic,
    DiscoveredDevice,
    ErrorSource,
    FrameCounts,
    GatewayEndpoint,
    GatewayTraceGap,
    NormalTrace,
    NormalTraceState,
    Packet,
    PortTraffic,
    TekmarTn4Client,
    Tn4Frame,
    Tn4Message,
    Tn4Path,
    TrafficCounters,
    TrpcCommand,
    TrpcPacket,
)

from tekmar_tn4_dashboard.app import create_app
from tekmar_tn4_dashboard.devices import Inventory, controls
from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.gateway import Gateway
from tekmar_tn4_dashboard.main import default_baudrate, operator_key
from tekmar_tn4_dashboard.operations import arguments, display_result
from tekmar_tn4_dashboard.tn4_layout import tn4_spans
from tekmar_tn4_dashboard.trace_view import (
    tn4_quality,
    trpc_quality,
    trpc_spans,
    trpc_view,
)
from tekmar_tn4_dashboard.wire_layout import diagram, group

ENDPOINT = GatewayEndpoint.tcp("192.0.2.1", 3001)


class LaunchDefaultsTests(unittest.TestCase):
    def test_custom_serial_uses_verified_high_baud_only(self) -> None:
        self.assertEqual(default_baudrate(vendor=False, serial=True), 187500)
        self.assertEqual(default_baudrate(vendor=True, serial=True), 9600)
        self.assertEqual(default_baudrate(vendor=False, serial=False), 9600)


class FeedTests(unittest.TestCase):
    def test_shared_diagnostic_masks_and_counters(self):
        for data, label in (
            ("00 0bf04b54 81", "Add: Bus 0"),
            ("03 0cf04b54 a2", "Add: Bus 1, Gateway"),
            ("03 0bf04b54 00", "Set: Off"),
            ("04 0bf04b54 03 " + "00" * 20, "Bus 4 drops: 0"),
            ("04 0cf04b54 0102 01000000 02000000", "Count: 2"),
        ):
            msg = TrpcPacket.from_bytes(bytes.fromhex(data))
            parts = trpc_spans(msg.to_packet(), msg)
            self.assertEqual(parts[-1]["label"], label)
            self.assertEqual(trpc_quality(msg.to_packet(), msg, parts)[0], "good")

    def test_update_trace_separates_owner_and_phase(self) -> None:
        for service, phase, label in (
            (0, 1, "Acquire"),
            (3, 1, "Granted"),
            (3, 2, "Complete"),
            (3, 3, "Busy"),
        ):
            msg = TrpcPacket.from_bytes(
                bytes([service])
                + bytes.fromhex("1bf04b54")
                + bytes([phase])
                + bytes.fromhex("0123456789abcdef")
            )
            packet = msg.to_packet()
            parts = trpc_spans(packet, msg)
            self.assertEqual(trpc_quality(packet, msg, parts)[0], "good")
            self.assertEqual([p["size"] for p in parts], [1, 4, 1, 8])
            self.assertEqual(parts[2]["label"], label)
            self.assertEqual(parts[3]["label"], "Update ID: efcdab8967452301")
        for data in ("00 1bf04b54 03 0123456789abcdef", "03 1bf04b54 02 00"):
            msg = TrpcPacket.from_bytes(bytes.fromhex(data))
            self.assertEqual(trpc_view(msg.to_packet(), msg)[2], "partial")

    def test_client_announcements_have_distinct_trace_fields(self) -> None:
        for service in (0, 2):
            msg = TrpcPacket.from_bytes(
                bytes([service])
                + bytes.fromhex("1af04b54 0102 0123456789abcdef 0e0320")
                + b"0.1.0"
            )
            packet = msg.to_packet()
            parts = trpc_spans(packet, msg)
            self.assertEqual(trpc_quality(packet, msg, parts)[0], "good")
            self.assertEqual([p["size"] for p in parts], [1, 4, 1, 1, 8, 1, 1, 1, 5])
            self.assertIn("Blocks", parts[5]["label"])
            self.assertIn("Bus 1", parts[6]["label"])
            self.assertIn("Gateway", parts[7]["label"])
            self.assertIn("0.1.0", parts[8]["label"])
            self.assertEqual(parts[3]["label"], "tekmarshark")
            self.assertIn("efcdab8967452301", parts[4]["label"])
            bad = TrpcPacket.from_bytes(packet.data[:11])
            self.assertEqual(trpc_view(bad.to_packet(), bad)[2], "partial")

    def test_subscription_snapshot_only_contains_enabled_streams(self) -> None:
        msg = TrpcPacket.from_bytes(bytes.fromhex("04 1cf04b54 1f1f3f"))
        parts = trpc_spans(msg.to_packet(), msg)
        self.assertEqual([p["size"] for p in parts], [1, 4, 1, 1, 1])
        self.assertIn("Enabled", parts[2]["label"])
        self.assertIn("Gateway", parts[4]["label"])
        extra = TrpcPacket.from_bytes(bytes.fromhex("04 1cf04b54 1f1f3f 060120"))
        self.assertEqual(trpc_view(extra.to_packet(), extra)[2], "partial")

    def test_thermostat_card_retains_independently_reported_channels(self) -> None:
        feed = Feed()
        for tick, (data, temperature, calling) in enumerate(
            (
                ("01 03 29 0e06 00 0000", 70, True),
                ("21 00 00 ffff 00 0000", 70, True),
                ("21 00 00 1806 00 0000", 71, True),
                ("01 00 00 ffff 00 0000", 71, False),
                ("22 00 00 ffff 00 0000", None, False),
            )
        ):
            frame = Tn4Frame(0, tick, bytes.fromhex("76f01088 " + data))
            peer = feed.tn4_peer(feed.observe(frame))
            assert peer is not None
            self.assertEqual((peer.temperature_f, peer.calling), (temperature, calling))

    def test_local_alert_snapshot_and_reports_follow_wire_order(self) -> None:
        gateway = Gateway(ENDPOINT)
        feed = gateway.feed
        active = TrpcPacket.from_bytes(bytes.fromhex("02 00100000 0101"))
        clear = TrpcPacket.from_bytes(bytes.fromhex("04 00100000 0100"))
        query = Mock(spec=TrpcCommand, method_id=0x1000)
        query.to_message.return_value = TrpcPacket.from_bytes(
            bytes.fromhex("01 00100000 01")
        )
        gateway._observe_alert(active, None)
        self.assertIsNone(feed.status.get("alert_inputs"))
        feed.status["alert_inputs"] = [None, None, None]
        gateway._observe_alert(clear, query)
        self.assertEqual(feed.status["alert_inputs"], [None, False, None])
        gateway._observe_alert(active, None)
        self.assertEqual(feed.snapshot()["status"]["alert_inputs"], [None, True, None])
        wait = feed.changed
        gateway._observe_alert(active, None)  # Periodic refresh, no state change.
        gateway._observe_alert(clear, None)  # Unsolicited response, not a report.
        query.to_message.return_value = TrpcPacket.from_bytes(
            bytes.fromhex("01 00100000 02")
        )
        gateway._observe_alert(clear, query)  # Wrong echoed channel.
        gateway._observe_alert(
            TrpcPacket.from_bytes(bytes.fromhex("02 00100000 0109")), None
        )
        self.assertFalse(wait.is_set())
        gateway._observe_alert(
            TrpcPacket.from_bytes(bytes.fromhex("02 00100000 01ff")), None
        )
        self.assertTrue(wait.is_set())
        self.assertEqual(feed.status["alert_inputs"], [None, None, None])

    def test_485_alert_trace_identifies_bytes_without_marking_an_alert_as_an_error(
        self,
    ) -> None:
        for wire, labels, quality in (
            ("01 00100000 00", ["Input 1"], "good"),
            ("02 00100000 0201", ["Input 3", "Alert"], "good"),
            ("04 00100000 0100", ["Input 2", "Clear"], "good"),
            ("04 00100000 00ff", ["Input 1", "Unknown"], "good"),
            ("02 00100000 0202", ["Unrecognized alert fields"], "partial"),
        ):
            with self.subTest(wire=wire):
                message = TrpcPacket.from_bytes(bytes.fromhex(wire))
                packet = message.to_packet()
                name, payload, status, _, _ = trpc_view(
                    packet, message, local_alerts=True
                )
                self.assertEqual((name, status), ("AlertInput", quality))
                params = payload["children"][-1]["children"]
                self.assertEqual([f["label"] for f in params], labels)
                self.assertEqual(trpc_view(packet, message)[2], "partial")
                diagram(packet, payload)  # Every wire byte is accounted for.

    def capture(
        self,
        gateway: Gateway,
        path: Tn4Path,
        mid: int,
        payload: bytes,
        flags: int = 0,
    ) -> None:
        body = Tn4Message(mid, path.address, payload).to_bytes()
        packet = Packet(1, bytes([0, path.port]) + bytes(4) + body + bytes([flags]))
        gateway._wire(packet, False, literal_header=True)

    def test_replacement_clears_details_without_erasing_trace(self) -> None:
        gateway = Gateway(ENDPOINT)
        feed = gateway.feed
        path = Tn4Path(1, 0x23, 5)

        def identify(number: int) -> None:
            self.capture(
                gateway,
                path,
                0x2E7,
                bytes.fromhex("000027") + number.to_bytes(3, "little") + b"\x01",
            )

        identify(104103)
        self.capture(gateway, path, 0x2E7, bytes.fromhex("4b0003 3412"))
        register_seq = feed.seq
        key = feed.events[-1]["peer"]
        identify(104103)
        self.assertIn("0x4b", feed.peer_details(feed.peers[key])["blocks"])
        identify(104104)
        self.assertEqual(feed.peer_details(feed.peers[key])["model"], "403")
        self.assertEqual(set(feed.peer_details(feed.peers[key])["blocks"]), {"0x00"})
        self.assertEqual(feed.peer_details(feed.peers[key])["count"], 1)
        self.assertEqual(feed.history.frame(register_seq)["record"]["peer"], key)

    def test_move_retires_both_assignments_but_not_duplicate_notice(self) -> None:
        gateway = Gateway(ENDPOINT)
        old, new = Tn4Path(1, 0x23, 5), Tn4Path(1, 0x23, 6)
        block = bytes.fromhex("4b0003 3412")
        for path in (old, new):
            self.capture(gateway, path, 0x2E7, block)
        move = bytes([old.subnet, old.node])
        self.capture(gateway, new, 0x3E7, move)
        key = gateway.feed.events[-1]["peer"]
        self.assertEqual(set(gateway.feed.peers), {key})
        self.assertNotIn("blocks", gateway.feed.peer_details(gateway.feed.peers[key]))
        self.capture(gateway, new, 0x2E7, block)
        self.capture(gateway, new, 0x3E7, move)
        self.assertIn(
            "0x4b", gateway.feed.peer_details(gateway.feed.peers[key])["blocks"]
        )

    def test_extended_raw_local_echo_is_tx_not_a_peer(self) -> None:
        gateway = Gateway(ENDPOINT)
        path = Tn4Path(3, 0x23, 5)
        identity = bytes.fromhex("00003f 8e9a01 c60402")
        self.capture(gateway, path, 0x2E7, identity, 5)
        feed = gateway.feed
        echo = feed.events[-1]
        self.assertEqual(echo["direction"], "tx")
        self.assertTrue(feed.history.frame(echo["seq"])["record"]["local_echo"])
        self.assertFalse(feed.peers or echo["peer"] or echo["endpoints"].get("from"))
        self.capture(gateway, path, 0x2E7, identity)
        self.assertTrue(feed.peers)
        self.assertEqual((feed.ports[3]["rx"], feed.ports[3]["tx"]), (1, 1))

    def test_port_traffic_snapshot_keeps_direction_counters_separate(self) -> None:
        feed = Feed()
        for direction in ("rx", "rx", "rx_invalid", "tx"):
            feed.publish("tn4", direction, "Synthetic frame", port=1)
        stats = feed.snapshot()["ports"][1]
        self.assertEqual((stats["rx"], stats["tx"], stats["invalid"]), (2, 1, 1))
        self.assertEqual(stats["port"], 1)
        self.assertIsInstance(stats["last"], float)
        self.assertIsNone(feed.ports[0]["last"])

    def test_bit_meanings_belong_to_the_correct_thermostat_byte_and_range(self) -> None:
        for status, expected in ((0x13, "Occupied (2-event)"), (0x1F, "unknown")):
            body = (
                bytes.fromhex("76f00608 00")
                + bytes([status])
                + bytes.fromhex("2b0a06000000")
            )
            frame = Tn4Frame(1, 0, body)
            _, payload = tn4_spans(frame, frame.decoded)
            status_bits = payload["children"][1]["bits"]
            by_name = {b["label"]: b for b in status_bits}
            self.assertEqual(
                (by_name["Demand"]["lo"], by_name["Demand"]["meaning"]), (1, "Active")
            )
            self.assertEqual(by_name["Enabled"]["meaning"], "Enabled")
            schedule = by_name["Schedule"]
            self.assertEqual(
                (schedule["hi"], schedule["lo"], schedule["meaning"]), (4, 2, expected)
            )
            self.assertEqual(
                schedule.get("coverage"), "unknown" if status == 0x1F else None
            )

    def test_normal_transfer_headers_and_embedded_native_bytes(self) -> None:
        for wire, last, quality in (
            ("0401f04b54 020005bf06", "Feature flags: 1727", "good"),
            ("0012f04b54 03df03", "NetworkInitRequest: 0x3DF", "good"),
            ("0012f04b54 03ff02 07e001", "tN4 payload", "good"),
            ("0312f04b54 031f02 0401", "tN4 payload", "good"),
            ("0012f04b54 03ff02", "SceneReport: 0x2FF", "error"),
            ("0212f04b54 0301", "TX: No ACK", "good"),
            ("0212f04b54 03ff", "TX: Expired before send", "good"),
            ("0212f04b54 03fc", "TX: 0xfc", "partial"),
            (
                "010ff04b54 02120100004003000000",
                "Selector: 0",
                "good",
            ),
            (
                "0011f04b54 02120103000000 0703010409000409",
                "Proposed fields: 00 04 09",
                "partial",
            ),
            ("0211f04b54 020100ff", "Update TX: 255", "good"),
            ("0210f04b54 020201", "Request TX: 1", "good"),
            (
                "0210f04b54 020001000000 76f0060800032b0a06000000",
                "Native frame",
                "good",
            ),
            ("020ff04b54 02000101000000 6e712846030007010409", "Native frame", None),
            (
                "020ff04b54 02040101000000 6e712846030007010409",
                "Native frame",
                None,
            ),
            ("020ff04b54 02000101000000 6e", "Invalid native frame", "error"),
        ):
            with self.subTest(wire=wire):
                packet = Packet(6, bytes.fromhex(wire))
                msg = TrpcPacket.from_packet(packet)
                spans = trpc_spans(packet, msg)
                diagram(packet, group("tRPC", spans))
                self.assertEqual(spans[-1]["label"], last)
                if quality is not None:
                    self.assertEqual(trpc_quality(packet, msg, spans)[0], quality)
                if last == "Native frame":
                    self.assertEqual(len(spans[-1]["children"]), 2)

    def test_build_response_maps_the_target_and_revision(self) -> None:
        revision = b"0123456789abcdef" * 2 + b"01234567"
        for target, model, profile, text, label in (
            ("e2010200", 482, 2, revision, revision.decode()),
            ("e5010100", 485, 1, b"unversioned".ljust(40, b"\0"), "unversioned"),
        ):
            with self.subTest(model=model):
                packet = Packet(
                    6,
                    bytes.fromhex("04 04f04b54")
                    + b"TEKMARFW"
                    + bytes.fromhex(target)
                    + text,
                )
                msg = TrpcPacket.from_packet(packet)
                spans = trpc_spans(packet, msg)
                self.assertEqual(
                    [(s["size"], s["label"]) for s in spans[2:]],
                    [
                        (8, "Signature: TEKMARFW"),
                        (2, f"Model: {model}"),
                        (2, f"Hardware profile: {profile}"),
                        (40, f"Revision: {label}"),
                    ],
                )
                self.assertEqual(trpc_quality(packet, msg, spans)[0], "good")
                diagram(packet, group("tRPC", spans))

    def test_build_requires_a_complete_identity_on_reply_only(self) -> None:
        for service, body, quality in [
            (1, b"", "good"),
            (4, b"", "error"),
            (4, b"TEKMARFW", "partial"),
            (4, b"0" * 40, "partial"),
            (4, b"TEKMARFW" + bytes.fromhex("e5010100") + b"!" * 40, "partial"),
        ]:
            with self.subTest(service=service, body=body):
                packet = Packet(6, bytes([service]) + bytes.fromhex("04f04b54") + body)
                msg = TrpcPacket.from_packet(packet)
                spans = trpc_spans(packet, msg)
                self.assertEqual(trpc_quality(packet, msg, spans)[0], quality)
                if quality == "partial":
                    self.assertEqual(spans[-1]["coverage"], "unknown")
                diagram(packet, group("tRPC", spans))

    def test_block_bitmap_and_continuation_map_to_their_exact_wire_bytes(self) -> None:
        for wire, label, expected in [
            ("010ff04b54 02120100004003000000", "Node mask: 0x40000001 (1, 31)", 4),
            (
                "020ff04b54 02040101000000 6e712846030007010409",
                "Read result: more peers",
                1,
            ),
        ]:
            packet = Packet(6, bytes.fromhex(wire))
            spans = trpc_spans(packet, TrpcPacket.from_packet(packet))
            (item,) = [s for s in spans if s["label"] == label]
            self.assertEqual(item["size"], expected)

    def test_every_byte_is_shown_once_and_unknown_is_not_green(self) -> None:
        for body, quality in [
            ("76f00608 00032b0a06000000", "good"),
            ("52300002 ca35", "partial"),
            (
                "57c00002 ca35",
                "partial",
            ),  # 486 SnowSensorReq: name, not a payload layout.
            ("70300002 00ff", "error"),  # ModeSyncReport needs three bytes.
            ("76f00601 00", "error"),
        ]:
            frame = Tn4Frame(1, 20, bytes.fromhex(body))
            fields = frame.decoded
            header, payload = tn4_spans(frame, fields)
            self.assertEqual(
                sum(s["size"] for g in (header, payload) for s in g["children"]),
                len(frame.body),
            )
            assessment = tn4_quality(frame, fields, payload)
            self.assertEqual(assessment.quality, quality)
            self.assertTrue(assessment.reason)
        packet = Packet(6, bytes.fromhex("023701000001003406"))
        spans = trpc_spans(packet, TrpcPacket.from_packet(packet))
        self.assertEqual(sum(s["size"] for s in spans), len(packet.data))
        self.assertEqual(spans[2]["label"], "address: 1")

    def test_loss_and_device_metadata_are_distinct(self) -> None:
        feed = Feed(3)
        for _ in range(7):
            feed.publish("tn4", "rx", "Unknown", port=4)
        state = feed.snapshot(1)
        self.assertEqual((state["type"], state["skipped"]), ("snapshot", 3))
        self.assertEqual(state["ports"][4]["rx"], 7)
        self.assertEqual(feed.snapshot(6)["events"][0]["seq"], 7)
        frame = Tn4Frame(1, 10, bytes.fromhex("76f00608 00032b0a06000000"))
        key = feed.observe(frame)
        self.assertIsNotNone(feed.peer_details(feed.peers[key])["temperature_f"])
        self.assertIsNone(feed.peer_details(feed.peers[key])["model"])
        feed.gap(CaptureGap(2))
        self.assertFalse(feed.peers)
        self.assertIn("2 records", feed.events[-1]["reason"])

    def test_gateway_gap_preserves_native_cards_on_other_ports(self) -> None:
        feed = Feed()
        keys = []
        for port in (1, 3):
            frame = Tn4Frame(port, 10, bytes.fromhex("6e7351c9 00003f 499d01 ca04 02"))
            keys.append(feed.observe(frame))
        feed.gap(GatewayTraceGap(2, 1 << 1))
        self.assertEqual(list(feed.peers), [keys[1]])
        self.assertEqual(feed.peer_details(feed.peers[keys[1]])["model"], "654")
        self.assertEqual(
            feed.peer_details(feed.peers[keys[1]])["software_version"], "J1226C"
        )
        self.assertEqual(feed.snapshot()["peers"][0]["software_version"], "J1226C")
        self.assertEqual(feed.tn4_state.paths, (Tn4Path(3, 0x35, 7),))
        self.assertEqual(feed.events[-1]["ports"], [1])
        feed.gap(CaptureGap(1))
        self.assertFalse(feed.peers or feed.tn4_state.paths)

    def test_server_owns_transport_and_apply(self) -> None:
        for words in (
            ["--ser", "elsewhere"],
            ["--tcp=127.0.0.1:80"],
            ["--confirm"],
            ["--auto-update"],
            ["--help"],
        ):
            with self.assertRaises(ValueError):
                arguments(ENDPOINT, False, "panel", words, False)
        with self.assertRaises(ValueError):
            arguments(ENDPOINT, False, "update", [], False)
        good = arguments(
            ENDPOINT, False, "set-climate-mode", ["1", "0x14", "6", "heat"], False
        )
        self.assertFalse(good.confirm)
        self.assertEqual(good.tcp, "192.0.2.1:3001")

    def test_cli_results_preserve_large_integers_and_plain_output(self) -> None:
        self.assertEqual(
            display_result(
                '{\n"presses": 18446744073709551615, "small": 9007199254740991\n}'
            ),
            {"presses": "18446744073709551615", "small": 9007199254740991},
        )
        self.assertEqual(
            display_result('{"count":9007199254740993}\n{"count":0}'),
            [{"count": "9007199254740993"}, {"count": 0}],
        )
        self.assertEqual(display_result("No response"), "No response")
        self.assertEqual(display_result(""), "")

    def test_optional_key_is_private_and_reusable(self) -> None:
        with TemporaryDirectory() as dest:
            path = Path(dest) / "operator.key"
            key = operator_key(path)
            self.assertEqual(key, operator_key(path))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class ServerTests(unittest.TestCase):
    def make_client(
        self, token: str | None = None, operator_host: str | None = None
    ) -> tuple[TestClient, Gateway]:
        gateway = Gateway(ENDPOINT)
        self.enterContext(patch.object(gateway, "start"))
        self.enterContext(patch.object(gateway, "stop", new_callable=AsyncMock))
        app = create_app(gateway, token, operator_host=operator_host)
        return self.enterContext(TestClient(app)), gateway

    def test_cache_policy_covers_assets_live_data_and_error_responses(self) -> None:
        with TestClient(
            create_app(None, mcp_token="test-key"), raise_server_exceptions=False
        ) as client:
            with patch.object(Feed, "snapshot", side_effect=RuntimeError("test fault")):
                failure = client.get("/api/state")
            asset = client.get("/static/traces.js")
            for response, status in (
                (failure, 500),
                (asset, 200),
                (client.get("/"), 200),
                (client.get("/api/state"), 200),
                (client.get("/static/console.css"), 200),
                (client.head("/static/traces.js"), 200),
                (
                    client.get(
                        "/static/traces.js",
                        headers={"If-None-Match": asset.headers["etag"]},
                    ),
                    304,
                ),
                (client.get("/static/missing.js"), 404),
                (client.get("/missing"), 404),
                (client.get("/mcp"), 401),
            ):
                with self.subTest(url=response.request.url, status=status):
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(
                        response.headers.get_list("cache-control"),
                        ["no-cache, no-store"],
                    )

    def test_websocket_and_read_only_pages_cannot_send_commands(self) -> None:
        client, gw = self.make_client()
        with patch.object(gw, "command", new_callable=AsyncMock) as send:
            gw.feed.publish("tn4", "rx", "AirGroupMemberStatus", port=1, hex="00")
            for url in ("/", "/api/state", "/api/catalog", "/static/instruments.js"):
                self.assertEqual(client.get(url).status_code, 200)
            with client.websocket_connect("/ws") as ws:
                self.assertEqual(
                    ws.receive_json()["events"][-1]["name"], "AirGroupMemberStatus"
                )
            send.assert_not_awaited()

    def test_hardware_traffic_is_read_only_and_reports_saturated_counts(self) -> None:
        client, gw = self.make_client()
        self.assertEqual(client.get("/api/traffic/ports").status_code, 409)
        reader = AsyncMock(spec=TrafficCounters)
        gw.traffic = reader
        count = FrameCounts(2**32 - 1, 2**31, 1, 0)
        reader.port.side_effect = [PortTraffic(p, count, 1, 0, 2) for p in range(5)]
        result = client.get("/api/traffic/ports").json()
        self.assertEqual(result[4]["rx_valid"], str(2**32 - 1))
        self.assertEqual(result[0]["tx_attempts"], str(2**31 + 1))
        path = Tn4Path(2, 0x42, 1)
        reader.device.return_value = DeviceTraffic(path, count)
        self.assertEqual(client.get("/api/traffic/2/66/1").json()["tx_ack"], str(2**31))
        reader.device.assert_awaited_once_with(path)
        self.assertEqual(client.get("/api/traffic/2/66/32").status_code, 422)

    def test_485_uses_only_advertised_ports_and_keeps_gateway_error_source(
        self,
    ) -> None:
        client, gw = self.make_client()
        gw.configure_ports(range(4))
        self.assertEqual(gw.trace_ports, (0, 1, 2, 3))
        self.assertEqual(
            gw.error_sources, (*map(ErrorSource, range(4)), ErrorSource.GATEWAY)
        )
        self.assertEqual(
            [p["port"] for p in client.get("/api/state").json()["ports"]],
            list(range(4)),
        )
        gw.trace_ports = (1,)
        gw.configure_ports(range(4))
        self.assertEqual(gw.trace_ports, (1,))
        self.assertEqual(client.get("/api/traffic/4/0/1").status_code, 422)
        gw.configure_ports(range(5))
        self.assertEqual(gw.trace_ports, tuple(range(5)))

    def test_trace_drop_totals_are_exact_at_the_browser_boundary(self) -> None:
        client, gw = self.make_client()
        gw.feed.status["connection"] = "online"
        gw.client = AsyncMock(spec=TekmarTn4Client)
        drops = (0, 1, 2**30 - 1, 2**30 + 1, 2**32 - 1)
        with patch("tekmar_tn4_dashboard.gateway.BridgeManagement", autospec=True) as m:
            m.return_value.trace_state.return_value = NormalTraceState(31, drops)
            resp = client.post(
                "/api/operations", json={"name": "trace-state", "confirmed": True}
            )
            m.return_value.trace_state.assert_awaited_once_with()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json()["result"],
            {"port_mask": 31, "gateway_drops": list(map(str, drops))},
        )

    def test_block_inspection_is_passive_and_refresh_starts_on_request(
        self,
    ) -> None:
        client, gw = self.make_client()
        path = Tn4Path(1, 0x23, 5)
        sample = Tn4Frame(
            1,
            1,
            Tn4Message(
                0x2E7, path.address, bytes.fromhex("62000f 01000000")
            ).to_bytes(),
        )
        key = gw.feed.observe(sample)
        url = f"/api/peers/{key}/blocks"
        with patch.object(
            gw, "action", new_callable=AsyncMock, return_value={}
        ) as action:
            identity, block = client.get(url).json()["blocks"]
            self.assertEqual(
                identity, {"block": 0, "selector": None, "title": "Identification"}
            )
            self.assertEqual(client.get(url + "/0").status_code, 404)
            self.assertEqual(block["block"], 0x62)
            self.assertEqual(block["payload_hex"], sample.message.payload.hex())
            self.assertEqual(
                client.get(url + "/98").json()["payload_hex"],
                sample.message.payload.hex(),
            )
            self.assertEqual(client.get(url + "/98?selector=1").status_code, 404)
            op = {"name": "refresh-blocks", "values": {"peer": key}}
            action.assert_not_awaited()
            self.assertEqual(client.post("/api/operations", json=op).status_code, 200)
            action.assert_awaited_once_with("refresh-blocks", {"peer": key}, False)

    def test_only_read_only_refreshes_skip_review(self) -> None:
        client, gw = self.make_client("test-key")
        url = "/api/operations"
        headers = {"Authorization": "Bearer test-key"}
        with patch.object(
            gw, "action", new_callable=AsyncMock, return_value={}
        ) as action:
            for name in ("refresh-blocks", "inventory-read"):
                op = {"name": name}
                self.assertEqual(client.post(url, json=op).status_code, 401)
                self.assertEqual(
                    client.post(
                        url, json=op, headers=headers | {"Origin": "http://other.test"}
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    client.post(
                        url, json={**op, "apply": True}, headers=headers
                    ).status_code,
                    422,
                )
            for name in (
                "device-setting",
                "raw-send",
                "monitor",
                "trpc",
            ):
                self.assertEqual(
                    client.post(url, json={"name": name}, headers=headers).status_code,
                    422,
                )
            action.assert_not_awaited()
            self.assertEqual(
                client.post(
                    url, json={"name": "inventory-read"}, headers=headers
                ).status_code,
                200,
            )
            action.assert_awaited_once_with("inventory-read", {}, False)

    def test_device_menu_requires_a_catalog_setting_and_live_block_support(
        self,
    ) -> None:
        client, gw = self.make_client()
        gw.client = AsyncMock(spec=TekmarTn4Client)
        gw.feed.status.update(connection="online", features=["block_transfers"])
        path = Tn4Path(1, 0x23, 5)
        for tick, report in enumerate(("00003f c1a201 d204 00", "030005 010003")):
            msg = Tn4Message(0x2E7, path.address, bytes.fromhex(report))
            key = gw.feed.observe(Tn4Frame(path.port, tick, msg.to_bytes()))
        catalog = client.get(f"/api/peers/{key}/settings").json()
        mode = next(s for s in catalog["settings"] if s["id"] == "thermostat.mode")
        guide = client.get(f"/api/peers/{key}/blocks").json()["display_pages"]
        self.assertEqual(guide["owner"], catalog["owner"])
        menu_mode = next(
            item
            for menu in guide["menus"]
            for item in menu["items"]
            if item["label"] == "Mode"
        )
        self.assertEqual(menu_mode["block"], mode["block"])
        self.assertNotIn("control", menu_mode)
        change = {
            "peer": key,
            "owner": catalog["owner"],
            "setting": mode["id"],
            "baseline": mode["baseline"],
            "value": 0,
        }
        # Even a fully specified, confirmed legacy request cannot dispatch a write.
        legacy = {
            "name": "page-setting",
            "confirmed": True,
            "apply": True,
            "values": {**change, "setting": "mode", "period": ""},
        }
        with patch.object(gw, "action", new_callable=AsyncMock) as action:
            self.assertEqual(
                client.post("/api/operations", json=legacy).status_code, 422
            )
            action.assert_not_awaited()

        url = "/api/settings/preview"
        self.assertEqual(client.post(url, json=change).status_code, 200)
        for field, invalid in (
            ("owner", "0" * 32),
            ("setting", "thermostat.mode.wake"),
            ("baseline", "00"),
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    client.post(url, json={**change, field: invalid}).status_code, 409
                )
        for mode_name, connection, features in (
            ("raw", "online", ["block_transfers"]),
            ("normal", "online", []),
            ("normal", "offline", ["block_transfers"]),
        ):
            with self.subTest(mode=mode_name, connection=connection, features=features):
                gw.mode = mode_name
                gw.feed.status.update(connection=connection, features=features)
                self.assertEqual(client.post(url, json=change).status_code, 409)

    def test_structured_tool_descriptors_include_subcommands_and_known_registers(
        self,
    ) -> None:
        client, _ = self.make_client()
        spec = client.get("/api/catalog").json()
        self.assertEqual(spec["native_methods"][str(0x17C)], "SnowSensorReq")
        self.assertEqual(spec["native_methods"][str(0x303)], "ModeSyncReport")
        cmd = next(c for c in spec["commands"] if c["name"] == "read-status")
        variants = cmd["parameters"][0]["variants"]
        self.assertIn("selector", [p["name"] for p in variants["humidity"]])
        self.assertTrue(all(b["fields"] for b in spec["blocks"]))
        self.assertIn(
            {"name": "address", "width": 2},
            spec["method_fields"]["CURRENT_TEMPERATURE"],
        )

    def test_no_key_by_default_but_confirmation_and_origin_required(self) -> None:
        client, gw = self.make_client()
        op = {"name": "panel", "confirmed": True}
        with patch.object(
            gw, "command", new_callable=AsyncMock, return_value="ok"
        ) as send:
            self.assertEqual(
                client.post("/api/operations", json={"name": "panel"}).status_code, 422
            )
            self.assertEqual(
                client.post(
                    "/api/operations", headers={"Origin": "http://other.test"}, json=op
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(
                    "/api/operations", headers={"Host": "other.test"}, json=op
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post("/api/operations", json=op).json(), {"result": "ok"}
            )
            send.assert_awaited_once_with("panel", [], False)

    def test_operator_alias_is_exact_and_still_checks_origin(self) -> None:
        client, _ = self.make_client(operator_host="dashboard.example")
        for host, origin, expected in (
            ("dashboard.example", "http://dashboard.example", 200),
            ("sub.dashboard.example", "http://sub.dashboard.example", 403),
            ("dashboard.example", "http://other.example", 403),
        ):
            with self.subTest(host=host, origin=origin):
                self.assertEqual(
                    client.post(
                        "/api/operator", headers={"Host": host, "Origin": origin}
                    ).status_code,
                    expected,
                )

    def test_auth_is_opt_in_and_device_apply_is_separate(self) -> None:
        client, gw = self.make_client("test-key")
        op = {
            "name": "device-setting",
            "confirmed": True,
            "values": {"address": 1, "setting": "heat", "value": 20},
        }
        self.assertEqual(client.post("/api/operations", json=op).status_code, 401)
        gw.feed.status["connection"] = "online"
        with patch.object(gw.inventory, "set", new_callable=AsyncMock) as write:
            self.assertEqual(
                client.post(
                    "/api/operations",
                    json=op,
                    headers={"Authorization": "Bearer test-key"},
                ).status_code,
                422,
            )
            write.assert_not_awaited()


class DeviceTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_schema_query_never_interrupts_capture(self) -> None:
        gw = Gateway(ENDPOINT)
        with patch.object(gw, "start") as start, patch.object(gw, "stop") as stop:
            async with gw.lock:
                self.assertTrue(await gw.command("write-fields", [], False))
            start.assert_not_called()
            stop.assert_not_awaited()
            self.assertEqual(gw.feed.seq, 0)

    async def test_only_dedicated_records_trace_normal_bus_activity(self) -> None:
        gw = Gateway(ENDPOINT)
        gw.configure_ports(range(4))
        trace = NormalTrace(16)
        body = bytes.fromhex("7f700000")
        copy = Packet(1, bytes.fromhex("00 08 02000000") + body)
        for tx in (False, True):
            trace.record(copy, outbound=tx)
        for port in (3, 2, 3):
            trace.record(
                Packet(
                    0xD0, bytes((0, port)) + bytes.fromhex("c8000000") + body + b"\x00"
                ),
                outbound=False,
            )
        trace.record(
            Packet(
                0xD0, bytes.fromhex("01 03 c9000000") + body + bytes.fromhex("06 00")
            ),
            outbound=False,
        )
        trace.record(Packet(1, b"\x01"), outbound=False)
        trace.record(Packet(1, b"\xff"), outbound=False)
        trace.finish()
        await gw._normal_frames(trace)
        rx1, rx2, repeat, sent, rejection, unknown = gw.feed.events
        self.assertEqual(
            [
                (r["layer"], r["direction"], r["port"], r["gateway_ms"])
                for r in (rx1, rx2, repeat, sent)
            ],
            [
                ("tn4", "rx", 3, 200),
                ("tn4", "rx", 2, 200),
                ("tn4", "rx", 3, 200),
                ("tn4", "tx", 3, 201),
            ],
        )
        self.assertEqual((sent["origin"], sent["outcome"]), ("stock_host", "ack"))
        self.assertEqual(rejection["name"], "485 native submission rejected")
        self.assertEqual((unknown["layer"], unknown["quality"]), ("tpck", "partial"))
        self.assertEqual([p["rx"] for p in gw.feed.ports], [0, 0, 1, 2])

    async def test_ordered_gateway_loss_is_not_an_invalid_frame(self) -> None:
        gateway = Gateway(ENDPOINT)
        trace = NormalTrace(4)
        count = (1 << 31) + 5
        for body in (
            bytes.fromhex("00 02 01000000 76f00608 00032b0a06000000 01"),
            bytes.fromhex("05 14") + count.to_bytes(4, "little"),
            bytes.fromhex("05 00 01000000"),
        ):
            trace.record(Packet(0xD0, body), outbound=False)
        trace.finish()
        await gateway._normal_frames(trace)
        frame, gap, malformed = gateway.feed.events
        self.assertEqual(frame["port"], 2)
        self.assertTrue(frame["ack"])
        self.assertFalse(frame["early_start"])
        self.assertEqual(
            frame["layout"][3]["children"][-1]["children"][0]["label"], "RX flags"
        )
        self.assertEqual(gap["fields"], {"dropped": str(count)})
        self.assertEqual(gap["ports"], [2, 4])
        self.assertEqual(gap["quality"], "info")
        self.assertEqual(
            gap["layout"][3]["children"][2]["label"], f"Dropped records: {count}"
        )
        self.assertEqual(malformed["quality"], "error")
        self.assertFalse(gateway.feed.peers)

    async def test_typed_device_edit_checks_support_and_changes_only_one_setting(
        self,
    ) -> None:
        inv = Inventory(Feed())
        dev = DiscoveredDevice(address=1, type_code=101103)
        self.assertNotIn("cool", controls(dev))
        client = AsyncMock()
        inv.devices[1] = dev
        with self.assertRaises(ValueError):
            await inv.set(client, {"address": 1, "setting": "cool", "value": 123})
        client.set_latest_cool_setpoint_celsius.assert_not_awaited()

    async def test_inventory_always_uses_request_only_options(self) -> None:
        inv = Inventory(Feed())
        from tekmar_tn4 import DiscoveryResult, GatewayInfo

        client = AsyncMock()
        client.discover.return_value = DiscoveryResult(GatewayInfo(), ())
        client.poll_devices.return_value = ()
        await inv.refresh(client)
        client.discover.assert_awaited_once_with(
            timeout=60, manage_reporting=False, setback_enable=None
        )
        client.update_response.assert_not_awaited()
        self.assertEqual(inv.feed.status["inventory"], "ready")
