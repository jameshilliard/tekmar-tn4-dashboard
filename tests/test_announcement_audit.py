import unittest
from collections.abc import AsyncIterator

from tekmar_tn4 import NativeStatusQuery, SnowmeltRole, Tn4Address, Tn4Message

from tekmar_tn4_dashboard.frame_log import Row
from tools.audit_announcements import compare


class AnnouncementAuditTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def query() -> Row:
        q = NativeStatusQuery.snowmelt(SnowmeltRole.ZONE, 2, b"\x22")
        msg = Tn4Message.request_status(q, source=Tn4Address(0, 0))
        return dict(
            layer="tn4",
            port=1,
            direction="tx",
            origin="probe",
            outcome="ack",
            hex=msg.to_bytes().hex(),
            message_id=msg.message_id,
        )

    @staticmethod
    def report(word: int, address: int = 17) -> Row:
        msg = Tn4Message(0x17E, Tn4Address(2, 3), bytes([address, 1, 0x22, word, 0]))
        return dict(
            layer="tn4",
            port=1,
            direction="rx",
            peer="1:02:03",
            hex=msg.to_bytes().hex(),
            message_id=msg.message_id,
        )

    @staticmethod
    async def records(*rows: Row) -> AsyncIterator[Row]:
        for i, row in enumerate(rows, 1):
            yield {"id": i, "run_id": "synthetic", "gateway_ms": 25 * i, **row}

    async def test_unprompted_change_and_return_is_still_a_change(self) -> None:
        records = self.records(
            self.query(),
            self.report(3),
            self.report(5),
            self.report(3),
            self.query(),
            self.report(3),
        )
        r = (await compare(records, 1, 5, "1:02:03"))["0x22"]
        self.assertEqual(r["result"], "announced change observed")
        self.assertEqual(r["unprompted_change_records"], [3, 4])

    async def test_other_role_or_peer_is_not_an_announcement(self) -> None:
        records = self.records(
            self.query(),
            self.report(1),
            self.report(4, 18),
            self.report(4) | {"peer": "1:02:04"},
            self.query(),
            self.report(4),
        )
        r = (await compare(records, 1, 5, "1:02:03"))["0x22"]
        self.assertEqual(r["result"], "read-discovered difference")
        self.assertEqual(r["unprompted_change_records"], [])

    async def test_rejects_gaps_and_intervening_queries(self) -> None:
        for obstruction in (
            {"layer": "system"},
            self.query(),
            self.report(3) | {"early_start": True},
        ):
            with (
                self.subTest(obstruction=obstruction),
                self.assertRaisesRegex(ValueError, "inconclusive"),
            ):
                await compare(
                    self.records(
                        self.query(),
                        self.report(1),
                        obstruction,
                        self.query(),
                        self.report(1),
                    ),
                    1,
                    4,
                    "1:02:03",
                )
