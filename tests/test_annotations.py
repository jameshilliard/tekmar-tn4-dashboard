import unittest

from tekmar_tn4 import (
    Packet,
    Tn4Address,
    Tn4Frame,
    Tn4Message,
    Tn4Targets,
    TrpcPacket,
)
from tekmar_tn4.management import BridgeMethod

from tekmar_tn4_dashboard.endpoints import tn4_endpoints, trpc_endpoints
from tekmar_tn4_dashboard.gateway import Gateway
from tekmar_tn4_dashboard.tn4_layout import tn4_spans
from tekmar_tn4_dashboard.trace_view import (
    embedded_frame,
    management_fields,
    tn4_quality,
)
from tekmar_tn4_dashboard.wire_layout import Span, diagram, field, group, opaque

from .test_dashboard import ENDPOINT


def annotated_native(message_id: int, payload: bytes) -> tuple[Tn4Frame, Span]:
    message = Tn4Message(message_id, Tn4Address(0x42, 7), payload)
    frame = Tn4Frame(3, 0, message.to_bytes())
    return frame, tn4_spans(frame, frame.decoded)[1]


class AnnotationTests(unittest.TestCase):
    def test_unmapped_words_codes_and_snow_keys_are_localized(self) -> None:
        for mid, data, unknown in (
            (0x2E7, "7500013c", [2]),
            (0x2E7, "75000203", [2]),
            (0x2E7, "7500033c00", []),
            (0x2E7, "030001ff", [2]),
            (0x2E7, "14000207", [2]),
            (0x2E7, "0f0001ff", [2]),
            (0x17F, "09021999", [3]),
            (0x17F, "0701ff", []),
            (0x17E, "09029934ab190400", [2, 3]),
            (0x17E, "0901199900", [3]),
            (0x17E, "09011bff04", [3]),
            (0x17E, "09012affff", []),
            (0x38F, "060100", [0]),
        ):
            with self.subTest(mid=mid, data=data):
                frame, payload = annotated_native(mid, bytes.fromhex(data))
                parts = payload["children"]
                self.assertEqual(sum(p["size"] for p in parts), len(frame.body) - 4)
                self.assertEqual(
                    [i for i, p in enumerate(parts) if p.get("coverage") == "unknown"],
                    unknown,
                )
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload).quality,
                    "partial" if unknown else "good",
                )

    def test_snow_flags_and_inactive_substate(self) -> None:
        for high, quality in (("02", "good"), ("06", "partial")):
            frame, payload = annotated_native(
                0x17E, bytes.fromhex(f"09022109{high}1b0201")
            )
            parts = payload["children"]
            self.assertEqual(
                tn4_quality(frame, frame.decoded, payload).quality, quality
            )
            self.assertEqual([p["size"] for p in parts], [1] * 8)
            self.assertEqual(parts[3]["bits"][4]["label"].lower(), "drift")
            self.assertEqual(parts[3]["bits"][4]["meaning"], "1")
            self.assertEqual(parts[4]["bits"][1]["meaning"], "1")
            self.assertIn("inactive", parts[6]["label"])
            self.assertIn("off", parts[7]["label"])
            self.assertNotIn("running", parts[6]["label"].lower())

    def test_annotated_outputs_and_io_temperature(self) -> None:
        for mid, body, label, meanings in (
            (0x36F, "00402000060900c0", "Outputs", ["disabled", "on"]),
            (0x367, "01c600", "Demand", ["purge", "maximum"]),
            (0x25F, "0c00000000", "Fan status", ["unavailable", "off"]),
        ):
            _, payload = annotated_native(mid, bytes.fromhex(body))
            bits = next(p["bits"] for p in payload["children"] if p["label"] == label)
            for meaning in meanings:
                self.assertIn(meaning, [b.get("meaning", "").lower() for b in bits])
        _, payload = annotated_native(0x1F3, bytes.fromhex("010204050006"))
        self.assertIn("68.6", payload["children"][-1]["label"])

    def test_invalid_trailer_does_not_create_an_endpoint(self) -> None:
        for kind in (1, 0xD0):
            gw = Gateway(ENDPOINT)
            gw._wire(
                Packet(kind, bytes.fromhex("0402000000004f380089180000d28e2f")),
                False,
                literal_header=kind == 1,
            )
            event = gw.feed.events[-1]
            self.assertEqual(event["quality"], "error")
            self.assertIn("EOF bit 7", event["reason"])
            self.assertTrue(event["fields"]["ack_sampled"])
            self.assertFalse(event.get("peer"))
            self.assertFalse(event.get("endpoints"))

    def test_semantic_coverage_does_not_depend_on_display_labels(self) -> None:
        for message_id, wire, quality in (
            (0x2E7, "00 00 07 03 02 01", "good"),
            (0x323, "00 00 20 0100 30", "partial"),
            (0x2E7, "00 00 07 aa", "error"),
        ):
            with self.subTest(wire=wire):
                frame, _ = annotated_native(message_id, bytes.fromhex(wire))
                assessment = tn4_quality(
                    frame,
                    {"unknown_label": "unsupported"},
                    {"unknown_notes": ["example"]},
                )
                self.assertEqual(assessment.quality, quality)

    def test_documented_padding_is_visible_but_never_unmapped(self) -> None:
        for ident, raw, index, ranges in (
            (0x20F, "03 ff", 1, [(7, 5), (3, 1)]),
            (0x31F, "2a 64 e1 1c 18", 2, [(7, 5)]),
        ):
            with self.subTest(ident=ident):
                frame, payload = annotated_native(ident, bytes.fromhex(raw))
                bits = payload["children"][index]["bits"]
                pads = [b for b in bits if b["label"] == "Padding"]
                self.assertEqual([(b["hi"], b["lo"]) for b in pads], ranges)
                self.assertTrue(all(b["coverage"] == "unused" for b in pads))
                self.assertNotIn("unknown_notes", payload)
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload).quality, "good"
                )

    def test_gateway_access_preserves_unknown_bits_and_extensions(self) -> None:
        for wire, reserved, quality in (
            ("01", "unused", "good"),
            ("02", "unused", "good"),
            ("03", "unused", "good"),
            ("05", "unknown", "partial"),
            ("82", "unknown", "partial"),
            ("01 00", "unused", "partial"),
        ):
            with self.subTest(wire=wire):
                frame, payload = annotated_native(0x200, bytes.fromhex(wire))
                bits = payload["children"][0]["bits"]
                self.assertEqual(
                    [(b["hi"], b["lo"], b["label"]) for b in bits],
                    [(7, 2, "Reserved"), (1, 1, "Access open"), (0, 0, "Request")],
                )
                self.assertEqual(bits[0]["coverage"], reserved)
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload).quality, quality
                )

    def test_peer_counter_layout_matches_supported_words(self) -> None:
        for wire, widths, quality in (
            ("00", [], "good"),
            ("0f 01000000", [4], "good"),
            ("ff 01000000 02000000", [4, 4], "good"),
            ("f0 02000000", [4], "good"),
            ("7f 01000000 020000", [4, 1, 1, 1], "partial"),
            ("0f 01000000 abcd", [4, 2], "partial"),
        ):
            with self.subTest(wire=wire):
                frame, payload = annotated_native(0x2E7, bytes.fromhex("6200 " + wire))
                parts = payload["children"][2:]
                self.assertEqual([part["size"] for part in parts], widths)
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload).quality, quality
                )
                if "transmitted_message_count" in frame.decoded:
                    self.assertEqual(
                        parts[-1]["label"], "transmitted message count: 2 (LE)"
                    )
                elif quality == "partial":
                    self.assertEqual(parts[-1]["coverage"], "unknown")

    def test_clock_notice_coexists_with_link_notice_and_unmapped_extension(
        self,
    ) -> None:
        gw = Gateway(ENDPOINT)
        for tail, quality in (("", "good"), (" 35", "partial")):
            with self.subTest(tail=tail):
                frame, payload = annotated_native(
                    0x31F, bytes.fromhex("2a 61 e1 1c 18 03" + tail)
                )
                packet = Packet(
                    0xD0, bytes.fromhex("00 03 2a000000") + frame.body + b"\x03"
                )
                gw._wire(packet, False)
                event = gw.feed.events[-1]
                self.assertEqual(event["quality"], quality)
                self.assertIn("interframe gap", event["notice"])
                self.assertIn("weekday", event["notice"])
                self.assertNotIn("local_datetime", event["fields"])
                self.assertIn(
                    "weekday", embedded_frame(3, frame.body)["notes"]["notice"]
                )
                if tail:
                    self.assertEqual(payload["children"][-1]["coverage"], "unknown")

    def test_clock_without_date_displays_the_whole_sentinel(self) -> None:
        frame, payload = annotated_native(0x31F, bytes.fromhex("2a 61 ff ff ff"))
        octet = payload["children"][2]
        self.assertEqual(octet["label"], "Calendar date not supplied (0xFF)")
        self.assertNotIn("bits", octet)
        assessment = tn4_quality(frame, frame.decoded, payload)
        self.assertEqual(assessment.quality, "good")
        self.assertIsNone(assessment.notice)

    def test_extended_status_fields_map_to_their_wire_bytes(self) -> None:
        for msg, raw, widths, quality in (
            (0x179, "02 03", [1, 1], "good"),
            (0x303, "01 02 03", [1, 1, 1], "good"),
            (0x303, "01 02 ff", [1, 1, 1], "partial"),
            (0x305, "01 03", [1, 1], "good"),
            (0x305, "81 03", [1, 1], "partial"),
            (0x390, "05 00 030000", [1, 1, 3], "partial"),
            (0x393, "01 28 05", [1, 1, 1], "good"),
            (0x394, "01 02", [1, 1], "good"),
            (0x394, "01 ff", [1, 1], "partial"),
            (0x322, "23 00000800 20000000", [1, 4, 4], "good"),
            (0x2D7, "4400 05 01000000 01 00", [2, 1, 4, 1, 1], "good"),
        ):
            with self.subTest(msg=msg, raw=raw):
                frame, payload = annotated_native(msg, bytes.fromhex(raw))
                self.assertEqual([p["size"] for p in payload["children"]], widths)
                self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], quality)

    def test_rh_report_projected_values_and_unresolved_bytes(self) -> None:
        frame, payload = annotated_native(
            0x323, bytes.fromhex("02 a5 32 4605 30 ca2f 00 64 35")
        )
        parts = payload["children"]
        self.assertEqual([p["size"] for p in parts], [1, 1, 1, 2, 1, 2, 1, 1, 1])
        self.assertEqual(
            [p["label"] for p in parts],
            [
                "External sensor byte count: 2",
                "RH flags",
                "Control RH: 50% RH",
                "Dew point: 50 °F / 10 °C (LE)",
                "internal sensor raw: 48",
                "External RH sensor data (raw)",
                "Humidify target: 0% RH",
                "Dehumidify target: 100% RH",
                "RH extension",
            ],
        )
        self.assertEqual(
            [i for i, p in enumerate(parts) if p.get("coverage")], [1, 5, 8]
        )
        self.assertTrue(all(parts[i]["coverage"] == "unknown" for i in (1, 5, 8)))
        self.assertEqual(
            parts[1]["bits"],
            [{"hi": 7, "lo": 0, "label": "Unmapped", "coverage": "unknown"}],
        )
        self.assertNotIn("notes", payload)
        self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], "partial")

    def test_rh_report_optional_targets_and_invalid_measurements(self) -> None:
        for tail, expected in (
            ("", []),
            ("34", ["Humidify target: 52% RH"]),
            ("34 ff", ["Humidify target: 52% RH", "Dehumidify target: raw 255"]),
        ):
            with self.subTest(tail=tail):
                frame, payload = annotated_native(
                    0x323, bytes.fromhex("00 00 fe ffff 3f " + tail)
                )
                parts = payload["children"]
                self.assertEqual([p["label"] for p in parts[5:]], expected)
                self.assertEqual(parts[2]["label"], "Control RH: raw 254")
                self.assertEqual(parts[2]["coverage"], "unknown")
                self.assertEqual(parts[3]["label"], "Dew point: unavailable (LE)")
                self.assertNotIn("coverage", parts[3])
                self.assertNotIn("notes", payload)
                if len(expected) == 2:
                    self.assertEqual(parts[-1]["coverage"], "unknown")
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload)[0], "partial"
                )

    def test_rh_short_payload_does_not_consume_sensor_bytes_as_targets(self) -> None:
        mandatory = bytes.fromhex("03 12 2a 4605 22 78 00 23")
        for n in range(len(mandatory)):
            with self.subTest(length=n):
                frame, payload = annotated_native(0x323, mandatory[:n])
                parts = payload["children"]
                self.assertEqual(sum(p["size"] for p in parts), n)
                self.assertFalse(any("target" in p["label"].lower() for p in parts))
                self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], "error")
                if n in (4, 7, 8):
                    self.assertEqual(parts[-1]["coverage"], "invalid")

    def test_addressed_requests_and_replies_have_filterable_endpoints(self) -> None:
        msg = Tn4Message.request_block(
            5, source=Tn4Address(0, 0), target=Tn4Targets(0x42, 0b101)
        )
        frame = Tn4Frame(4, 0, msg.to_bytes())
        self.assertEqual(
            tn4_endpoints(frame, received=False),
            {"to": ["4:42:01", "4:42:03"]},
        )
        self.assertEqual(tn4_endpoints(frame, received=True)["from"], ["4:00:00"])
        opaque_msg = Tn4Message(0x123, Tn4Address(0x42, 35), b"")
        frame = Tn4Frame(4, 0, opaque_msg.to_bytes())
        self.assertEqual(tn4_endpoints(frame, received=True), {"from": ["4:42:03"]})
        self.assertEqual(tn4_endpoints(frame, received=False), {})
        for address in (42, 65535):
            packet = Packet(
                6,
                bytes.fromhex("02 37010000") + address.to_bytes(2, "little") + bytes(2),
            )
            self.assertEqual(
                trpc_endpoints(TrpcPacket.from_packet(packet)),
                {"device": ["tha:42"]} if address == 42 else {},
            )
        identity = Packet(
            6,
            b"\x01"
            + BridgeMethod.NORMAL_IDENTITY.to_bytes(4, "little")
            + bytes((4, 0x42, 3)),
        )
        self.assertEqual(
            trpc_endpoints(TrpcPacket.from_packet(identity)), {"device": ["4:42:03"]}
        )

    def test_valid_fault_and_link_failure_are_not_invalid_frames(self) -> None:
        gw = Gateway(ENDPOINT)
        native = Tn4Message(
            0x3D7, Tn4Address(0x42, 7), bytes.fromhex("80 20")
        ).to_bytes()
        for packet, notice in [
            (Packet(1, bytes(6) + native), "Outdoor Sensor Error"),
            (
                Packet(6, bytes.fromhex("02 07010000 8000")),
                "Device-reported network fault",
            ),
            (
                Packet(
                    6,
                    b"\x02"
                    + BridgeMethod.ERROR.to_bytes(4, "little")
                    + bytes.fromhex("01000000 01"),
                ),
                "Gateway busy",
            ),
            (Packet(1, bytes.fromhex("02 04 02 01")), "no ack"),
            (Packet(1, bytes.fromhex("03 04 01")), "send in progress"),
        ]:
            with self.subTest(packet=packet):
                gw._wire(packet, False, literal_header=packet.type == 1)
                event = gw.feed.events[-1]
                self.assertEqual(event["quality"], "good")
                self.assertIn(notice, event["notice"])
        gw._wire(
            Packet(1, bytes.fromhex("04 04 00000000 02 0800 aa")),
            False,
            literal_header=True,
        )
        event = gw.feed.events[-1]
        self.assertEqual(event["quality"], "error")
        self.assertIn("crc", event["reason"])

    def test_gateway_diagnostic_counters_keep_32_bit_boundaries(self) -> None:
        gw = Gateway(ENDPOINT)
        values = bytes.fromhex("ffffffff 02000000 03000000 04000000")
        totals = values + bytes.fromhex("05000000 06000000 07000000")
        for method, body, last in (
            (3, b"\x01" + values[:8], "Dropped invalid: 2"),
            (7, totals, "Testing: 7"),
            (10, values * 3, "Channel 4 last capture: 4"),
            (14, bytes.fromhex("2000 0100 ffffffff"), "Generation: 4294967295"),
            (14, bytes.fromhex("0200"), "Index: 2"),
            (14, bytes.fromhex("01 42 07 01") + values, "TX failed: 4"),
            (14, bytes.fromhex("0000 01 42 07") + values, "TX failed: 4"),
            (14, b"\x01" + totals, "TX unattributed: 7"),
            (20, values, "Max host processing (us): 4"),
            (20, b"\x01" + values, "Last miss uptime (ms): 4"),
        ):
            with self.subTest(method=method, size=len(body)):
                packet = Packet(6, bytes([4, method, 0xF0, 0x4B, 0x54]) + body)
                gw._wire(packet, False)
                event = gw.feed.events[-1]
                self.assertEqual(event["quality"], "good")
                fields = event["layout"][3]["children"][-1]["children"]
                self.assertEqual(fields[-1]["label"], last)

    def test_normal_operations_distinguish_idle_occupied_and_unknown_ports(
        self,
    ) -> None:
        gw = Gateway(ENDPOINT)
        gw._wire(Packet(6, bytes.fromhex("01 1df04b54")), True)
        self.assertEqual(gw.feed.events[-1]["quality"], "good")
        for mask, label in (("00", "All ports idle"), ("11", "Occupied: Bus 0, Bus 4")):
            gw._wire(Packet(6, bytes.fromhex("04 1df04b54 " + mask)), False)
            event = gw.feed.events[-1]
            self.assertEqual(event["quality"], "good")
            fields = event["layout"][3]["children"][-1]["children"]
            self.assertEqual(fields[-1]["label"], label)
        gw._wire(Packet(6, bytes.fromhex("04 1df04b54 20")), False)
        self.assertNotEqual(gw.feed.events[-1]["quality"], "good")

    def test_busy_rejection_includes_the_request_key(self) -> None:
        gw = Gateway(ENDPOINT)
        busy = bytes.fromhex("04 06f04b54 0ff04b54 01")
        key = bytes.fromhex("03 15 02000000 1400 0000")
        gw._wire(Packet(6, busy + key), False)
        event = gw.feed.events[-1]
        self.assertEqual(event["quality"], "good")
        self.assertEqual(event["notice"], "Gateway busy")
        fields = event["layout"][3]["children"][-1]["children"]
        self.assertEqual(fields[-2]["label"], "Bus: 3")
        self.assertEqual(fields[-1]["label"], "Request key: " + key[1:].hex(" "))
        for body in (busy, bytes.fromhex("04 06f04b54 01000000 01 03")):
            gw._wire(Packet(6, body), False)
            self.assertEqual(gw.feed.events[-1]["quality"], "error")

    def test_compact_trace_labels_keep_wire_header_and_record_bus(self) -> None:
        gw = Gateway(ENDPOINT)
        gw._wire(Packet(0xD0, bytes.fromhex("00 00 2a000000 ca352f00 01")), False)
        record, header, payload, _ = gw.feed.events[-1]["layout"][3]["children"]
        self.assertEqual(
            [(f["label"], f.get("column")) for f in record["children"]],
            [("RX", None), ("Bus 0", "bus"), ("Gateway: 42 ms", None)],
        )
        self.assertEqual(
            [f["compact_label"] for f in header["children"]],
            ["P3", "0x0A3", "S52", "N3C·0B"],
        )
        self.assertEqual([f["end"] for f in header["children"]], [11, 13, 15, 16])
        self.assertTrue(all(f["bits"] for f in header["children"]))
        self.assertFalse(payload["children"])

    def test_unmapped_bits_are_distinguished_from_mapped_neighbors(self) -> None:
        for ident, raw in [(0x123, "2f"), (0x36F, "80 01 25 1006 00 0000")]:
            frame = Tn4Frame(
                0,
                0,
                Tn4Message(ident, Tn4Address(1, 5), bytes.fromhex(raw)).to_bytes(),
            )
            header, payload = tn4_spans(frame, frame.decoded)
            if ident == 0x123:
                bits = header["children"][0]["bits"]
                self.assertEqual([b.get("coverage") for b in bits], [None, "unknown"])
                self.assertEqual(payload["children"][0]["coverage"], "unknown")
            else:
                bits = payload["children"][0]["bits"]
                self.assertEqual(
                    [b.get("coverage") for b in bits], ["unknown", None, None, None]
                )
                self.assertNotIn("notes", payload)
            self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], "partial")

    def test_octets_and_bit_groups_cover_the_original_frame(self) -> None:
        for message, payload in [
            (0x323, "02 35 2a 4605 25 00ca 2f 35"),
            (0x36F, "a0 43 24 11 06 30 00 40"),
            (0x2E7, "15 00 0c 34 12"),
            (0x2E7, "15 00 0c aa bb 34 12"),
            (0x17E, "09 01 1b 04 02"),
            (0x123, "ca 35 2f"),
        ]:
            with self.subTest(message=message, payload=payload):
                body = Tn4Message(
                    message, Tn4Address(0x42, 7), bytes.fromhex(payload)
                ).to_bytes()
                frame = Tn4Frame(3, 123, body)
                header, contents = tn4_spans(frame, frame.decoded)
                spans = [*header["children"], *contents["children"]]
                self.assertEqual(sum(s["size"] for s in spans), len(body))
                for s in spans:
                    if bits := s.get("bits"):
                        self.assertEqual(
                            [i for b in bits for i in range(b["hi"], b["lo"] - 1, -1)],
                            list(reversed(range(8))),
                        )
                if message == 0x2E7:
                    self.assertIn("minimum room temp", spans[-1]["label"])
                if message == 0x123:
                    self.assertEqual(spans[-1]["kind"], "unknown")
                    self.assertEqual(
                        tn4_quality(frame, frame.decoded, contents)[0], "partial"
                    )

    def test_shutdown_and_lock_bits_with_zero_reserved_bits(self) -> None:
        for ident, sample, reserved_low, expected in [
            (
                0x30F,
                0x15,
                5,
                [
                    ("Away", "Active"),
                    ("Sleep", "Inactive"),
                    ("Occupied", "Active"),
                    ("Unoccupied", "Inactive"),
                    ("Wake", "Active"),
                ],
            ),
            (0x2EF, 0x02, 2, [("Address lock", "Locked"), ("Access lock", "Unlocked")]),
        ]:
            with self.subTest(ident=ident):
                frame, payload = annotated_native(ident, bytes([sample]))
                self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], "good")
                self.assertNotIn("notes", payload)
                (status,) = payload["children"]
                reserved, *flags = status["bits"]
                self.assertEqual(
                    reserved,
                    {
                        "label": "Reserved",
                        "hi": 7,
                        "lo": reserved_low,
                        "coverage": "unused",
                    },
                )
                self.assertEqual([(b["label"], b["meaning"]) for b in flags], expected)
                self.assertEqual(
                    [(b["hi"], b["lo"]) for b in flags],
                    [(i, i) for i in reversed(range(reserved_low))],
                )

    def test_stage_commands_show_the_five_byte_selection_and_its_targets(self) -> None:
        for ident in (0x35F, 0x397, 0x39F, 0x3A7, 0x3AF, 0x3B7, 0x3BF):
            with self.subTest(ident=ident):
                frame, payload = annotated_native(
                    ident, bytes.fromhex("52 ab 81 02 80")
                )
                self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], "good")
                subnet, output, mask = payload["children"]
                self.assertEqual([s["size"] for s in (subnet, output, mask)], [1, 1, 3])
                self.assertEqual(subnet["label"], "target subnet: 82")
                self.assertEqual(
                    [
                        (b["label"], b["hi"], b["lo"], b["meaning"])
                        for b in output["bits"]
                    ],
                    [("Stage", 7, 7, "1"), ("Output level", 6, 0, "43")],
                )
                self.assertEqual(mask["label"], "target nodes mask: 0x800281 (LE)")
                self.assertNotIn("notes", payload)
                self.assertEqual(
                    tn4_endpoints(frame, received=True),
                    {
                        "from": ["3:42:07"],
                        "to": ["3:52:01", "3:52:08", "3:52:0A", "3:52:18"],
                    },
                )

    def test_reserved_bits_extensions_and_short_masks_are_not_fully_decoded(
        self,
    ) -> None:
        for ident in (0x2EF, 0x30F):
            with self.subTest(ident=ident):
                frame, payload = annotated_native(ident, b"\x80")
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload)[0], "partial"
                )
                self.assertEqual(
                    payload["children"][0]["bits"][0]["coverage"], "unknown"
                )
        for ident, raw in ((0x22F, bytes(13)), (0x39F, bytes(6))):
            with self.subTest(ident=ident):
                frame, payload = annotated_native(ident, raw)
                self.assertEqual(frame.decoded["extension_hex"], "00")
                self.assertEqual(
                    tn4_quality(frame, frame.decoded, payload)[0], "partial"
                )
                self.assertEqual(payload["children"][-1]["coverage"], "unknown")
        frame, payload = annotated_native(0x397, bytes(4))
        self.assertEqual(tn4_quality(frame, frame.decoded, payload)[0], "error")
        self.assertEqual(payload["children"][-1]["coverage"], "invalid")
        self.assertNotIn("to", tn4_endpoints(frame, received=True))

    def test_escapes_belong_to_one_nested_field_in_wire_order(self) -> None:
        frame = diagram(
            Packet(6, bytes.fromhex("ca 2f 35")),
            group(
                "Payload",
                [
                    field(1, "First"),
                    group("Inner", [field(2, "Next two")]),
                ],
            ),
        )
        self.assertEqual(frame["wire_hex"], "ca03062fca2f2f2f353735")
        self.assertEqual(frame["escapes"], [3, 5, 7])
        items = frame["layout"]
        self.assertEqual([p.get("end") for p in items], [1, 2, 3, None, 10, 11])
        self.assertEqual(items[3]["children"][0]["end"], 5)
        self.assertEqual(items[3]["children"][1]["children"][0]["end"], 9)
        self.assertNotIn("end", items[3])

    def test_unknown_empty_and_escaped_framing_fields(self) -> None:
        frame = opaque(Packet(0x35, b""))
        self.assertEqual(frame["escapes"], [2, 4])
        self.assertEqual(frame["layout"][3]["children"], [])
        self.assertEqual(
            frame["layout"][-1]["end"], len(bytes.fromhex(frame["wire_hex"]))
        )
        frame = opaque(Packet(0, bytes(0x2F)))
        self.assertEqual(frame["escapes"], [1, 51])

    def test_485_raw_send_keeps_reserved_length_literal_and_labels_timestamp(
        self,
    ) -> None:
        gateway = Gateway(ENDPOINT)
        body = bytes.fromhex("12300025 2fca35") + bytes(34)
        packet = Packet(1, bytes.fromhex("0004 00000000") + body)
        gateway._wire(packet, True, literal_header=True)
        row = gateway.feed.events[-1]
        self.assertEqual(row["direction"], "host_tx")
        self.assertEqual(row["port"], 4)
        self.assertEqual(row["hex"], body.hex())
        self.assertTrue(row["wire_hex"].startswith("ca2f01000400000000"))
        self.assertEqual(row["escapes"], [13, 15, 17])
        timestamp = row["layout"][3]["children"][0]["children"][2]
        self.assertEqual(timestamp["label"], "TX timestamp: 0")
        self.assertEqual(timestamp["end"], 9)

    def test_mode_selection_includes_raw_options(self) -> None:
        packet = Packet(6, bytes.fromhex("03 02f04b54 0100"))
        self.assertEqual(
            management_fields(TrpcPacket.from_packet(packet)),
            [(1, "Mode: Raw"), (1, "Raw extensions: Off")],
        )

    def test_raw_rx_trailing_flags_stay_out_of_native_body(self) -> None:
        gateway = Gateway(ENDPOINT)
        body = bytes.fromhex("00 02 01000000 12300001 35 03")
        gateway._wire(Packet(1, body), False, literal_header=True)
        row = gateway.feed.events[-1]
        self.assertTrue(row["ack"])
        self.assertTrue(row["early_start"])
        self.assertFalse(gateway.feed.peers)
        self.assertEqual(row["hex"], "1230000135")
        self.assertEqual(row["escapes"], [13])
        field = row["layout"][3]["children"][-1]["children"][0]
        self.assertEqual((field["label"], field["end"]), ("RX flags", 16))

    def test_raw_loss_marker_is_not_a_result_or_a_second_capture(self) -> None:
        gateway = Gateway(ENDPOINT)
        packet = Packet(1, bytes.fromhex("05 12 03000000"))
        gateway._wire(packet, False, literal_header=True)
        row = gateway.feed.events[-1]
        self.assertEqual(row["direction"], "gap")
        self.assertEqual(row["fields"], {"dropped": "3"})
        self.assertEqual(row["ports"], [1, 4])
        self.assertEqual(row["layout"][3]["label"], "Raw capture")

    def test_truncated_uart_packet_is_visible_as_an_error(self) -> None:
        gateway = Gateway(ENDPOINT)
        packet = Packet(6, b"\x01")
        gateway._wire(packet, False)
        row = gateway.feed.events[-1]
        self.assertEqual(row["quality"], "error")
        self.assertIn("header", row["reason"])
        self.assertEqual(row["wire_hex"], "ca0106010835")
