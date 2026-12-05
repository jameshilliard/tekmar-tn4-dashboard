from collections.abc import AsyncIterator
from unittest import IsolatedAsyncioTestCase

from tekmar_tn4_dashboard.frame_log import Row
from tools.audit_status_sweep import compare_sweep


def frame(wire: str, **attrs: object) -> Row:
    body = bytes.fromhex(wire)
    return {
        "run_id": "test",
        "layer": "tn4",
        "port": 1,
        "direction": "rx",
        "wire_format": "tpck",
        "message_id": (int.from_bytes(body[:4], "big") >> 20) & 1023,
        "hex": wire,
        **attrs,
    }


async def events(*rows: Row) -> AsyncIterator[Row]:
    for i, row in enumerate(rows, 1):
        yield {"id": i, "gateway_ms": i * 1100, **row}


READ = frame("32700000", direction="tx", origin="sweep", outcome="ack")
COLD = frame("32f01082 1206")
WARM = frame("32f01082 2206")


class StatusSweepTest(IsolatedAsyncioTestCase):
    async def test_first_change_in_reply_vs_already_announced(self) -> None:
        sample = await compare_sweep(
            events(COLD, READ, WARM, WARM, WARM, WARM, WARM, COLD, READ, COLD)
        )
        self.assertEqual(
            sample["services"]["OUTDOOR"],
            {
                "reads": 2,
                "compared_fields": 2,
                "unprompted_changes": 1,
                "read_window_changes": 1,
            },
        )
        self.assertEqual(
            [
                (v["previous_id"], v["request_id"], v["reply_id"])
                for v in sample["examples"]
            ],
            [(1, 2, 3)],
        )

    async def test_gap_overlap_alias_and_echo_are_not_counterexamples(self) -> None:
        for rows in (
            (COLD, READ, {**WARM, "port": 0}),
            (COLD, READ, {**WARM, "local_echo": True}),
            (COLD, READ, {**READ, "direction": "rx"}, WARM),
            (COLD, READ, {**WARM, "direction": "rx_invalid"}, WARM),
            (COLD, READ, {**WARM, "run_id": "other"}),
        ):
            with self.subTest(rows=rows):
                self.assertFalse((await compare_sweep(events(*rows)))["examples"])

    async def test_io_change_and_discovery_share_a_channel_value(self) -> None:
        change = frame("1f201086 010203010100")
        read = frame("1f600002 0102", direction="tx", origin="sweep", outcome="ack")
        answer = frame("1f50108d 01020304573100000000010000")
        sample = await compare_sweep(events(change, read, answer))
        self.assertEqual(sample["examples"][0]["field"], "io.1.2.3.1.value")
        self.assertEqual(sample["examples"][0]["after"], 0)

    async def test_valid_peer_after_gap_establishes_a_new_baseline(self) -> None:
        sample = await compare_sweep(
            events(
                WARM,
                {**COLD, "direction": "rx_invalid"},
                COLD,
                {**READ, "gateway_ms": 9000},
                {**WARM, "gateway_ms": 10000},
            )
        )
        self.assertEqual(sample["services"]["OUTDOOR"]["read_window_changes"], 1)
        self.assertEqual(sample["examples"][0]["previous_id"], 3)

    async def test_clock_progress_is_not_an_equipment_change(self) -> None:
        read = frame("31700000", direction="tx", origin="sweep", outcome="ack")
        sample = await compare_sweep(
            events(frame("31f01085 0109010119"), read, frame("31f01085 0209010119"))
        )
        self.assertFalse(sample["examples"])
        self.assertEqual(
            sample["services"]["CLOCK"]["clock_advances_or_adjustments"], 1
        )
