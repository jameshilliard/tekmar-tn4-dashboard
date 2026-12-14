import asyncio
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import aiosqlite
from tekmar_tn4 import Packet
from tekmar_tn4.protocol.packet import TYPE_NORMAL_TRACE, TYPE_TN4
from tekmar_tn4.protocol.tpck import serialize

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.frame_log import FrameLog, FrameRange, Row
from tekmar_tn4_dashboard.frame_renderer import FrameRenderer, ReplayDecoder
from tekmar_tn4_dashboard.main import main


class FrameLogCliTests(unittest.TestCase):
    def test_frame_log_option_is_shared_by_live_and_disconnected_dashboards(
        self,
    ) -> None:
        for link in ([], ["--tcp", "192.0.2.1:3001"], ["--serial", "/dev/ttyUSB0"]):
            with (
                self.subTest(link=link),
                patch(
                    "sys.argv",
                    ["tekmar-tn4-dashboard", "--frame-log", "example.sqlite3", *link],
                ),
                patch("tekmar_tn4_dashboard.main.create_app") as app,
                patch("tekmar_tn4_dashboard.main.uvicorn.run"),
            ):
                main()
                self.assertEqual(app.call_args.args[0] is not None, bool(link))
                self.assertEqual(app.call_args.kwargs["frame_log"].read_only, not link)
                self.assertIsNone(app.call_args.kwargs["frame_log"].max_records)

    def test_size_option_requires_positive_budget_and_live_recording(self) -> None:
        live = ["--tcp", "192.0.2.1:3001"]
        log = ["--frame-log", "example.sqlite3"]
        for args, budget in ((live, "8"), (log, "8"), (live + log, "0")):
            with (
                self.subTest(args=args, budget=budget),
                patch("sys.argv", ["dashboard", *args, "--frame-log-mib", budget]),
                patch("sys.stderr"),
                self.assertRaises(SystemExit) as error,
            ):
                main()
            self.assertEqual(error.exception.code, 2)
        with (
            patch("sys.argv", ["dashboard", *live, *log, "--frame-log-mib", "8"]),
            patch("tekmar_tn4_dashboard.main.create_app") as app,
            patch("tekmar_tn4_dashboard.main.uvicorn.run"),
        ):
            main()
        self.assertEqual(app.call_args.kwargs["frame_log"].max_bytes, 8 * 1024**2)

    def test_no_arguments_does_not_invent_a_live_endpoint(self) -> None:
        with (
            patch("sys.argv", ["tekmar-tn4-dashboard"]),
            patch("tekmar_tn4_dashboard.main.create_app") as app,
            patch("tekmar_tn4_dashboard.main.uvicorn.run"),
        ):
            main()
        self.assertIsNone(app.call_args.args[0])
        self.assertIsNone(app.call_args.kwargs["frame_log"])


class FrameLogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(TemporaryDirectory())) / "frames.sqlite3"

    @staticmethod
    def offer_frames(log: FrameLog, count: int) -> None:
        for seq in range(1, count + 1):
            log.offer(
                {
                    "seq": seq,
                    "at": float(count + 1 - seq),
                    "layer": "tn4",
                    "direction": "rx",
                    "quality": "good",
                    "wire_hex": "ab" * (1200 if seq % 2 else 150),
                },
                1,
                local_alerts=False,
            )

    async def test_size_retention_keeps_newest_ids_not_newest_timestamps(self) -> None:
        async with FrameLog(self.path, max_mib=1) as log:
            empty = await log.summary()
            self.assertEqual(empty["through_id"], 0)
            self.assertIsNone(empty["earliest_at"])
            self.assertEqual(empty["captured_quality"], {})
            self.offer_frames(log, 900)
        self.assertEqual((log.written, log.dropped), (900, 0))
        summary = await log.summary()
        self.assertTrue(summary["retention_truncated"])
        self.assertEqual(summary["latest_id"], 900)
        self.assertEqual(summary["records"], 901 - summary["oldest_id"])
        self.assertEqual(summary["earliest_at"], 1)
        self.assertEqual(summary["latest_at"], summary["records"])
        self.assertEqual(summary["database_bytes"], log.status()["database_bytes"])
        self.assertLessEqual(summary["database_bytes"], 1024**2)
        self.assertLessEqual(self.path.stat().st_size, 1024**2)

    async def test_lower_budget_trims_only_when_opened_for_writing(self) -> None:
        async with FrameLog(self.path) as log:
            self.offer_frames(log, 900)
        async with FrameLog(self.path, read_only=True, max_mib=1) as reader:
            summary = await reader.summary()
            self.assertGreater(summary["database_bytes"], 1024**2)
            self.assertEqual(summary["records"], 900)
            self.assertFalse(summary["retention_truncated"])
        async with FrameLog(self.path, max_mib=1) as writer:
            trimmed = await writer.summary()
            self.assertLessEqual(trimmed["database_bytes"], 1024**2)
            self.assertEqual(trimmed["archive_id"], summary["archive_id"])
            self.assertGreater(trimmed["oldest_id"], 1)
            self.assertEqual(trimmed["through_id"], 900)
            self.offer_frames(writer, 1)
        self.assertEqual((await writer.summary())["latest_id"], 901)

    async def test_restart_retention_stable_watermark_and_read_only(self) -> None:
        async def record(n: int) -> FrameLog:
            feed = Feed(capacity=1)
            async with FrameLog(self.path, 4) as archive:
                feed.frame_log = archive
                renderer = FrameRenderer(feed)
                feed.state("Not a frame", connection="online")
                for _ in range(n):
                    renderer._wire(Packet(6, bytes.fromhex("02 07010000 8000")), False)
            return archive

        first = await record(3)
        first_page = await first.page(FrameRange(), 2)
        self.assertEqual(first_page["next_after_id"], 2)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        reopened = await record(2)
        page = await reopened.page(
            FrameRange(after_id=2, through_id=first_page["through_id"]), 10
        )
        self.assertEqual([r["id"] for r in page["records"]], [3])
        async with FrameLog(self.path, read_only=True) as reader:
            all_rows = await reader.page(FrameRange(), 10)
            self.assertTrue(all_rows["retention_truncated"])
            self.assertEqual([r["id"] for r in all_rows["records"]], [2, 3, 4, 5])
            self.assertEqual([r["seq"] for r in all_rows["records"]], [3, 4, 2, 3])
            self.assertNotEqual(first.run_id, reopened.run_id)
            with self.assertRaises(ValueError):
                await reader.page(FrameRange(through_id=6), 1)

    async def test_burst_overflow_is_a_durable_gap_not_a_blocking_write(self) -> None:
        with (
            patch("tekmar_tn4_dashboard.frame_log._QUEUE", 4),
            patch("tekmar_tn4_dashboard.frame_log._BATCH", 2),
        ):
            async with FrameLog(self.path) as archive:
                feed = Feed()
                feed.frame_log = archive
                renderer = FrameRenderer(feed)
                with self.assertLogs("tekmar_tn4_dashboard.frame_log", "WARNING"):
                    for _ in range(6):
                        renderer._wire(Packet(6, b""), False)
                self.assertEqual(feed.seq, 6)
                first_drop_at = feed.events[-2]["at"]
        rows = (await archive.page(FrameRange(), 5))["records"]
        self.assertEqual(archive.dropped, 2)
        self.assertEqual([r["seq"] for r in rows[:-1]], [1, 2, 3, 4])
        self.assertEqual(rows[-1]["fields"], {"dropped": 2, "first_seq": 5})
        self.assertEqual(rows[-1]["at"], first_drop_at)
        self.assertEqual(rows[-1]["name"], "Frame log gap")

    async def test_reader_sees_committed_frames_while_writer_waits_for_lock(
        self,
    ) -> None:
        feed = Feed()
        renderer = FrameRenderer(feed)
        async with FrameLog(self.path) as seed:
            feed.frame_log = seed
            renderer._wire(Packet(6, b""), False)
        baseline = await seed.page(FrameRange(), 4)

        async with FrameLog(self.path) as log, aiosqlite.connect(self.path) as locker:
            feed.frame_log = log
            entered = asyncio.Event()
            write = log._insert

            async def notify(db: aiosqlite.Connection, batch: list[Row]) -> None:
                entered.set()
                await write(db, batch)

            await locker.execute("BEGIN IMMEDIATE")
            with patch.object(log, "_insert", side_effect=notify):
                renderer._wire(Packet(6, b""), False)
                async with asyncio.timeout(3):
                    await entered.wait()
                    self.assertEqual(await log.page(FrameRange(), 4), baseline)
                self.assertEqual(log.written, 0)
                await locker.rollback()
        self.assertEqual(log.written, 1)
        self.assertEqual((await log.page(FrameRange(), 4))["latest_id"], 2)

    async def test_recovery_separates_consecutive_overflow_intervals(self) -> None:
        with patch("tekmar_tn4_dashboard.frame_log._QUEUE", 4):
            log = FrameLog(self.path)
        entered, resume = asyncio.Event(), asyncio.Event()
        insert = log._insert

        async def hold_first(db: aiosqlite.Connection, rows: list[Row]) -> None:
            entered.set()
            await resume.wait()
            await insert(db, rows)

        feed = Feed()
        feed.frame_log = log
        renderer = FrameRenderer(feed)
        with (
            patch("tekmar_tn4_dashboard.frame_log._BATCH", 2),
            patch.object(log, "_insert", side_effect=hold_first),
            self.assertLogs("tekmar_tn4_dashboard.frame_log", "WARNING"),
        ):
            async with log:
                try:
                    for _ in range(6):
                        renderer._wire(Packet(6, b""), False)
                    async with asyncio.timeout(3):
                        await entered.wait()
                    for _ in range(3):
                        renderer._wire(Packet(6, b""), False)
                finally:
                    resume.set()
        rows = (await log.page(FrameRange(), 10))["records"]
        self.assertEqual(
            [r.get("seq", r.get("fields", {}).get("first_seq")) for r in rows],
            [1, 2, 3, 4, 5, 7, 8],
        )
        self.assertEqual(
            [r["fields"]["dropped"] for r in rows if r["direction"] == "gap"], [2, 2]
        )
        self.assertEqual((log.written, log.dropped), (5, 4))

    async def test_failed_prune_rolls_back_insert_before_retry(self) -> None:
        feed = Feed()
        renderer = FrameRenderer(feed)
        async with FrameLog(self.path, 1) as seed:
            feed.frame_log = seed
            renderer._wire(Packet(6, b""), False)
        baseline = await seed.page(FrameRange(), 4)

        async with (
            FrameLog(self.path, 1) as log,
            aiosqlite.connect(self.path) as control,
        ):
            feed.frame_log = log
            await control.execute("""CREATE TRIGGER fail_prune BEFORE DELETE ON frames
                BEGIN SELECT RAISE(ABORT, 'simulated prune failure'); END""")
            failed = asyncio.Event()
            with patch(
                "tekmar_tn4_dashboard.frame_log._LOGGER.exception",
                side_effect=lambda _: failed.set(),
            ):
                renderer._wire(Packet(6, b""), False)
                async with asyncio.timeout(3):
                    await failed.wait()
                self.assertEqual(await log.page(FrameRange(), 4), baseline)
            await control.execute("DROP TRIGGER fail_prune")
            renderer._wire(Packet(6, b""), False)
        self.assertEqual((log.written, log.dropped, log.error), (1, 1, None))
        retained = (await log.page(FrameRange(), 4))["records"]
        self.assertEqual([(r["id"], r["seq"]) for r in retained], [(3, 3)])

    async def test_full_vacuum_persists_and_reclaims_space_when_pruned(self) -> None:
        async def record(count: int, keep: int) -> None:
            feed = Feed()
            async with FrameLog(self.path, keep) as log:
                feed.frame_log = log
                renderer = FrameRenderer(feed)
                for _ in range(count):
                    renderer._wire(Packet(0x20, bytes(240)), False)

        await record(150, 200)
        before = self.path.stat().st_size
        await record(1, 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA auto_vacuum").fetchone(), (1,))
            self.assertEqual(db.execute("PRAGMA freelist_count").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT id FROM frames").fetchall(), [(151,)])
        self.assertLess(self.path.stat().st_size, before)

    async def test_only_writer_converts_owned_legacy_log_preserving_ids(self) -> None:
        async with FrameLog(self.path) as log:
            feed = Feed()
            feed.frame_log = log
            FrameRenderer(feed)._wire(Packet(6, b""), False)
        original = await log.page(FrameRange(), 4)
        for mode in ("INCREMENTAL", "NONE"):
            with self.subTest(mode=mode):
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute(f"PRAGMA auto_vacuum={mode}")
                    db.execute("VACUUM")
                with self.assertRaisesRegex(ValueError, "auto_vacuum=FULL"):
                    async with FrameLog(self.path, read_only=True):
                        self.fail("read-only replay must not convert a database")
                async with FrameLog(self.path):
                    pass
                async with FrameLog(self.path, read_only=True) as reader:
                    self.assertEqual(await reader.page(FrameRange(), 4), original)

    async def test_unrelated_database_and_missing_replay_file(self) -> None:
        with self.assertRaises(sqlite3.OperationalError):
            async with FrameLog(self.path, read_only=True):
                self.fail("missing read-only log accepted")
        self.assertFalse(self.path.exists())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA auto_vacuum=NONE")
            db.execute("CREATE TABLE unrelated(value)")
        with self.assertRaisesRegex(ValueError, "frame log"):
            async with FrameLog(self.path):
                self.fail("unrelated database accepted")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA auto_vacuum").fetchone(), (0,))
            self.assertEqual(
                db.execute("SELECT name FROM sqlite_master").fetchall(),
                [("unrelated",)],
            )

    async def test_write_failure_does_not_stop_capture_and_is_recorded_after_recovery(
        self,
    ) -> None:
        feed = Feed()
        async with FrameLog(self.path) as archive:
            feed.frame_log = archive
            renderer = FrameRenderer(feed)
            failed = asyncio.Event()
            with (
                patch(
                    "tekmar_tn4_dashboard.frame_log._LOGGER.exception",
                    side_effect=lambda _: failed.set(),
                ),
                patch.object(
                    archive,
                    "_insert",
                    side_effect=sqlite3.OperationalError("disk full"),
                ),
            ):
                renderer._wire(Packet(6, b""), False)
                async with asyncio.timeout(3):
                    await failed.wait()
                self.assertEqual(archive.status()["write_error"], "OperationalError")
            renderer._wire(Packet(6, b""), False)
        rows = (await archive.page(FrameRange(), 10))["records"]
        self.assertEqual(feed.seq, 2)
        self.assertEqual([r["direction"] for r in rows], ["gap", "host_rx"])
        self.assertEqual(rows[0]["fields"], {"dropped": 1, "first_seq": 1})
        self.assertIsNone(archive.status()["write_error"])

    async def test_capture_and_replay_use_same_decoder_for_each_dialect(self) -> None:
        feed = Feed()
        live = FrameRenderer(feed, observe_devices=False)
        body = bytes.fromhex(
            "7d7041c2 8020"
        )  # Valid NetworkError, not an invalid link frame.
        async with FrameLog(self.path) as archive:
            feed.frame_log = archive
            live._wire(
                Packet(TYPE_NORMAL_TRACE, bytes(6) + body + b"\x01"), False, stamp=42
            )
            for tx in (True, False):
                live._wire(Packet(TYPE_TN4, bytes.fromhex("00 02 00000000") + body), tx)
            live._wire(Packet(TYPE_TN4, bytes(6) + body), False, literal_header=True)
            live._wire(
                Packet(TYPE_TN4, bytes.fromhex("04 01 00000000 02 0800 aa")),
                False,
                literal_header=True,
            )
            live._wire(Packet(6, bytes.fromhex("02 07010000 8000")), False)
        stored = (await archive.page(FrameRange(), 10))["records"]
        self.assertEqual(
            [r["wire_format"] for r in stored], ["tpck", "raw", "raw", "tpck"]
        )
        self.assertEqual([r["seq"] for r in stored], [1, 2, 3, 4])
        replay = ReplayDecoder()
        for row in stored:
            with self.subTest(row=row["id"]):
                result = await asyncio.to_thread(replay.replay, row)
                for k in (
                    "wire_hex",
                    "name",
                    "quality",
                    "reason",
                    "fields",
                    "direction",
                ):
                    self.assertEqual(result.get(k), row.get(k), k)
        self.assertEqual(stored[2]["quality"], "error")

    async def test_tn4_observations_replay_with_identical_fields_and_spans(
        self,
    ) -> None:
        cases = (
            ("6e700047 000027 563412 00", "good"),  # Sparse identity
            ("6e700046 000041 aa bb cc", "partial"),  # Ambiguous slots
            ("6e700044 000007 aa", "error"),  # Missing slot bytes
            ("7230004b 02 a5 30 3412 28 81 82 20 45 fe", "partial"),
        )
        feed = Feed()
        async with FrameLog(self.path) as archive:
            feed.frame_log = archive
            renderer = FrameRenderer(feed, observe_devices=False)
            for body, _ in cases:
                renderer._wire(
                    Packet(TYPE_NORMAL_TRACE, bytes(6) + bytes.fromhex(body) + b"\x01"),
                    False,
                )
        async with FrameLog(self.path, read_only=True) as reader:
            saved = (await reader.page(FrameRange(), 10))["records"]
        replay = ReplayDecoder()
        for (wire, quality), live, archived in zip(
            cases, feed.events, saved, strict=True
        ):
            with self.subTest(wire=wire):
                result = replay.replay(archived)
                self.assertEqual(result["quality"], quality)
                self.assertEqual(result["hex"], bytes.fromhex(wire).hex())
                for key in ("fields", "reason", "layout", "endpoints", "wire_hex"):
                    self.assertEqual(result[key], live[key], key)

    async def test_archived_485_clock_replays_calendar_notice_without_changing_capture(
        self,
    ) -> None:
        packet = Packet(TYPE_TN4, bytes.fromhex("0002 02000000 71f00045 2a61e11c18"))
        archived = {
            "wire_hex": serialize(packet, literal_header=True).hex(),
            "wire_format": "485",
            "direction": "host_rx",
            "field_port_count": 4,
            "local_alerts": True,
            "quality": "partial",
        }
        current = ReplayDecoder().replay(archived)
        self.assertEqual(current["wire_hex"], archived["wire_hex"])
        self.assertEqual(current["quality"], "good")
        self.assertIn("weekday", current["notice"])
        self.assertEqual(archived["quality"], "partial")

    async def test_historical_485_data_envelopes_remain_replayable(self) -> None:
        wire = "ca0c010002020000007d7041c28020a135"
        replay = ReplayDecoder()
        for dialect in ("485", "tpck"):
            for direction in ("host_rx", "host_tx"):
                with self.subTest(dialect=dialect, direction=direction):
                    row = replay.replay(
                        {
                            "wire_hex": wire,
                            "wire_format": dialect,
                            "direction": direction,
                            "field_port_count": 4,
                            "local_alerts": True,
                        }
                    )
                    self.assertEqual(
                        (row["wire_hex"], row["wire_format"]), (wire, dialect)
                    )
                    self.assertEqual(
                        (row["name"], row["quality"]), ("NetworkError", "good")
                    )
                    self.assertEqual(
                        (row["layer"], row["direction"]), ("host", direction)
                    )
                    self.assertEqual((row["ports"], row["timestamp_ds"]), ((1,), 2))
                    self.assertTrue(row["layout"])
