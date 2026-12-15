import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tekmar_tn4 import (
    BlockCache,
    BlockCacheSnapshot,
    BridgeManagement,
    CachedBlock,
    CachedStatus,
    CacheRemoval,
    CaptureGap,
    DeviceIdentityMismatchError,
    FailureReason,
    NativeBlockBatch,
    PresenceSnapshot,
    PresenceStats,
    RejectReason,
    StatusSnapshot,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Message,
    Tn4Path,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.device_blocks import (
    describe_report,
    refresh_blocks,
    report_index,
)
from tekmar_tn4_dashboard.feed import Feed, Row
from tekmar_tn4_dashboard.setting_catalog import inspect_settings


def frame(payload: str, tick: int = 1) -> Tn4Frame:
    message = Tn4Message(0x2E7, Tn4Address(0x23, 5), bytes.fromhex(payload))
    return Tn4Frame(1, tick, message.to_bytes())


class InspectorTests(unittest.IsolatedAsyncioTestCase):
    def test_reconnect_rebuilds_climate_without_capture_or_edit_authority(self) -> None:
        feed = Feed()
        path = Tn4Path(1, 0x23, 5)
        identity = BlockCache.decode_delta(
            bytes.fromhex("01 0100 03000000 01 23 05 00003f c1a201 d20405")
        )
        units = BlockCache.decode_delta(
            bytes.fromhex("01 0200 03000000 01 23 05 140002 000100000000")
        )
        assert isinstance(identity, CachedBlock) and isinstance(units, CachedBlock)
        message = Tn4Message(0x36F, path.address, bytes.fromhex("01032a 1806 00 0000"))
        air = CachedStatus(9, 3, 20, False, path, message)
        feed.status_update(StatusSnapshot(3, 25, (air,)))
        self.assertFalse(feed.peers)
        feed.cache_update(BlockCacheSnapshot(3, (units, identity)))
        peer = feed.tn4_peer(self.key)
        assert peer
        self.assertEqual((peer.model, peer.display_unit), ("532", "C"))
        self.assertEqual((peer.count, peer.last, peer.temperature_f), (0, None, 71.0))
        self.assertTrue(peer.calling)
        self.assertTrue(feed.peer_details(peer)["cached_state"])
        self.assertFalse(feed.events or peer.blocks or inspect_settings(peer))
        self.assertFalse(feed.tn4_state.paths)
        feed.observe(frame("00003f c1a201 d20405"))
        self.assertEqual(peer.count, 1)
        self.assertTrue(peer.calling)
        feed.gap(CaptureGap(1))
        fresh = feed.tn4_peer(self.key)
        assert fresh
        self.assertNotEqual(peer.owner, fresh.owner)
        self.assertEqual(fresh.temperature_f, 71)
        self.assertFalse(fresh.blocks)
        feed.status_update(CacheRemoval(9, 4))
        self.assertIsNone(fresh.temperature_f)
        self.assertIsNone(fresh.calling)
        feed.cache_update(BlockCacheSnapshot(4, ()))
        self.assertNotIn(self.key, feed.peers)

    def test_replacement_does_not_inherit_cached_readings(self) -> None:
        feed = Feed()
        identity = BlockCache.decode_delta(
            bytes.fromhex("01 0100 03000000 01 23 05 00003f c1a201 d20405")
        )
        assert isinstance(identity, CachedBlock)
        feed.cache_update(identity)
        old = feed.tn4_peer(self.key)
        assert old
        heat = Tn4Message(0x36F, old.path.address, bytes.fromhex("01032a 1806 00 0000"))
        feed.status_update(CachedStatus(3, 1, 25, False, old.path, heat))
        feed.observe(frame("00003f 499d01 ca04 02"))
        new = feed.tn4_peer(self.key)
        assert new
        self.assertNotEqual(new.owner, old.owner)
        self.assertEqual(new.model, "654")
        self.assertFalse(feed.operating or new.cached_blocks)
        self.assertIsNone(new.temperature_f)

    def test_cached_replacement_retires_old_owner_and_operating_samples(self) -> None:
        prior = BlockCache.decode_delta(
            bytes.fromhex("01 0100 03000000 01 23 05 00003f c1a201 d20405")
        )
        current = BlockCache.decode_delta(
            bytes.fromhex("01 0200 04000000 01 23 05 00003f 499d01 ca04 02")
        )
        assert isinstance(prior, CachedBlock) and isinstance(current, CachedBlock)
        for cached in (True, False):
            with self.subTest(cached=cached):
                feed = Feed()
                if cached:
                    feed.cache_update(prior)
                else:
                    feed.observe(frame("00003f c1a201 d20405"))
                old = feed.tn4_peer(self.key)
                assert old
                heat = Tn4Message(
                    0x36F, old.path.address, bytes.fromhex("01032a 1806 00 0000")
                )
                feed.status_update(CachedStatus(3, 1, 25, False, old.path, heat))
                if cached:
                    self.assertEqual(old.temperature_f, 71)
                    self.assertTrue(old.calling)
                version = feed.operating_version
                feed.cache_update(BlockCacheSnapshot(4, (current,)))
                new = feed.tn4_peer(self.key)
                assert new
                self.assertNotEqual(old.owner, new.owner)
                self.assertEqual(new.model, "654")
                self.assertIsNone(new.temperature_f)
                self.assertIsNone(new.calling)
                self.assertFalse(feed.operating or new.blocks or new.reports)
                self.assertGreater(feed.operating_version, version)
                self.assertFalse(feed.peer_details(new)["operating_samples"])

    def test_retired_slots_are_independent_of_peer_and_capture_history(self) -> None:
        feed = self.feed
        peer = feed.tn4_peer(self.key)
        assert peer
        row = BlockCache.decode_delta(
            bytes.fromhex("01 2a00 03000000 01 23 05 14000201")
        )
        other = BlockCache.decode_delta(
            bytes.fromhex("01 2a00 05000000 00 23 06 14000200")
        )
        assert isinstance(row, CachedBlock) and isinstance(other, CachedBlock)
        feed.cache_update(BlockCacheSnapshot(3, (row,)))
        feed.status_update(
            CachedStatus(42, 1, 10, False, peer.path, self.identity.message)
        )
        self.assertEqual(peer.display_unit, "C")
        feed.cache_update(CacheRemoval(42, 4))
        self.assertIsNone(peer.display_unit)
        self.assertIn(42, feed.operating)
        feed.cache_update(other)
        self.assertNotIn(peer.path, feed.retained)
        self.assertIn(other.path, feed.retained)
        feed.status_update(CacheRemoval(42, 2))
        self.assertFalse(feed.operating)
        self.assertIs(feed.tn4_peer(self.key), peer)
        self.assertEqual(peer.count, 1)
        self.assertFalse(feed.events)

    def test_mcu_snapshot_restores_units_without_fabricating_peers_or_frames(
        self,
    ) -> None:
        feed = Feed()
        row = BlockCache.decode_delta(
            bytes.fromhex("01 2a00 03000000 01 23 05 14000201")
        )
        assert isinstance(row, CachedBlock)
        feed.cache_update(BlockCacheSnapshot(3, (row,)))
        self.assertFalse(feed.peers)
        self.assertFalse(feed.events)
        key = feed.observe(self.identity)
        peer = feed.tn4_peer(key)
        assert peer
        self.assertEqual((peer.count, peer.display_unit), (1, "C"))
        self.assertNotIn((0x14, None), peer.blocks)
        self.assertTrue(
            any(r.get("payload_hex") == "14000201" for r in report_index(feed, key))
        )
        feed.observe(frame("14000200"))
        feed.cache_update(BlockCacheSnapshot(4, ()))
        self.assertIsNone(peer.display_unit)
        self.assertEqual(peer.count, 2)
        self.assertFalse(feed.events)

    def test_presence_retirement_discards_peer_controls_and_cached_samples(
        self,
    ) -> None:
        peer = self.feed.tn4_peer(self.key)
        assert peer
        path = peer.path
        self.feed.retained[path] = {(0, None): self.identity.message}
        self.feed.block_refresh = {"key": self.key}
        self.feed.status_update(
            CachedStatus(0, 1, 10, False, path, Tn4Message(0x1F3, path.address, b""))
        )
        stats = PresenceStats(124, 0, 2, 100, 0, 1, 1, True)
        self.feed.presence_update(PresenceSnapshot(stats, (), frozenset({path})))
        self.assertNotIn(path, self.feed.tn4_state.paths)
        self.assertNotIn(self.key, self.feed.peers)
        self.assertNotIn(path, self.feed.retained)
        self.assertFalse(self.feed.operating)
        self.assertIsNone(self.feed.block_refresh)
        self.assertEqual(self.feed.status["presence"]["cache_evictions"], 1)

    def test_sparse_block_updates_unwrap_against_elapsed_host_time(self) -> None:
        period = 1 << 32
        start = period - 10
        with patch("tekmar_tn4_dashboard.feed.time.monotonic") as clock:
            for elapsed, tick, raw, expected in (
                (0, start, 1, 1),
                (20, 10, 2, 2),  # Actual wrap.
                (21, start, 1, 2),  # Late copy across the wrap.
                (period // 2 + 40, period // 2 + 30, 3, 3),
                (3 * period + 20, 10, 4, 4),
                (3 * period + 21, 9, 3, 4),  # Delayed trace after an addressed reply.
            ):
                clock.return_value = elapsed / 1000
                self.feed.observe(frame(f"050001 {raw:02x}", tick))
                rows = report_index(self.feed, self.key)
                block = next(row for row in rows if row["block"] == 5)
                self.assertEqual(block["payload_hex"], f"050001{expected:02x}")

    def setUp(self) -> None:
        self.feed = Feed()
        self.identity = frame("000007 56 34 12")
        self.key = self.feed.observe(self.identity)
        self.reader = AsyncMock(spec=BridgeManagement)

    def test_indexed_block_offsets_are_relative_to_the_payload(self) -> None:
        for s in ("02", "04"):
            sample = frame("430007" + s + "3412")
            self.feed.observe(sample)
        reports = report_index(self.feed, self.key)
        self.assertEqual(
            [(r["block"], r["selector"], r["payload_hex"]) for r in reports],
            [
                (0, None, "000007563412"),
                (0x43, 2, "430007023412"),
                (0x43, 4, "430007043412"),
            ],
        )
        self.assertEqual(reports[-1]["title"], "Boiler runtime")
        view = describe_report(sample.message)
        self.assertEqual(view["payload_hex"], "430007043412")
        self.assertEqual(
            [(f["end"], f["label"]) for f in view["layout"][0]["children"]],
            [
                (2, "block id: 67 (LE)"),
                (3, "Supported slots: 1, 2, 3"),
                (4, "boiler number: 4"),
                (6, "boiler hours: 4660 (LE)"),
            ],
        )

    def test_mask_and_unmapped_fields_preserve_only_transmitted_bytes(self) -> None:
        for raw, slots, tail, quality in (
            ("520000", "none", [], "good"),
            ("5200091122", "1, 4", [(4, "mapped"), (5, "mapped")], "good"),
            (
                "52000911000022",
                "1, 4",
                [(4, "mapped"), (5, "unused"), (6, "unused"), (7, "mapped")],
                "good",
            ),
            ("520009110022", "1, 4", [(6, "unknown")], "partial"),
            ("62000f1122", "1, 2, 3, 4", [(5, "invalid")], "error"),
        ):
            with self.subTest(raw=raw):
                view = describe_report(frame(raw).message)
                self.assertEqual(view["payload_hex"], raw)
                self.assertEqual(view["quality"], quality)
                fields = view["layout"][0]["children"]
                self.assertEqual(fields[1]["label"], "Supported slots: " + slots)
                self.assertNotIn("bits", fields[1])
                self.assertEqual(
                    [(f["end"], f.get("coverage", "mapped")) for f in fields[2:]], tail
                )

    def test_thermostat_values_are_attached_to_their_bytes(self) -> None:
        for raw, label, notes in (
            ("0500012f", "wake: 74.3 °F", {}),
            ("03000101", "mode setting: 1 · heat", {}),
            ("1000012f", "monday: 07:50", {"event": "wake"}),
        ):
            with self.subTest(raw=raw):
                view = describe_report(frame(raw).message)
                payload = view["layout"][0]
                self.assertEqual(payload["children"][-1]["label"], label)
                self.assertEqual(payload.get("notes", {}), notes)

    def test_only_model_candidates_and_observed_instances_are_listed(self) -> None:
        self.feed.reset_sources()
        # Timer 033 has four separate weekly schedule instances.
        identity = frame("00003f " + (101103).to_bytes(3, "little").hex() + " 950400")
        self.feed.observe(identity)
        report = frame("380007 022f30")
        self.feed.observe(report)
        rows = report_index(self.feed, self.key)
        self.assertNotIn(5, [row["block"] for row in rows])
        schedules = [row for row in rows if row["block"] == 0x38]
        self.assertEqual([row["selector"] for row in schedules], [0, 1, 2, 3])
        self.assertEqual(
            ["layout" in row for row in schedules], [False, False, True, False]
        )
        self.assertNotIn("payload_hex", schedules[0])

    def test_unanswered_candidate_is_not_an_empty_report(self) -> None:
        self.feed.reset_sources()
        identity = frame("00003f a08f01 9e0400")
        self.feed.observe(identity)

        def heat_row() -> Row:
            return next(r for r in report_index(self.feed, self.key) if r["block"] == 5)

        self.assertNotIn("payload_hex", heat_row())
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        self.feed.block_unanswered(peer, (5, None))
        self.assertEqual(heat_row()["no_reply"], True)
        self.assertNotIn("layout", heat_row())
        sample = frame("050000", 2)
        self.feed.observe(sample)
        self.assertEqual(heat_row()["payload_hex"], "050000")
        self.assertNotIn("no_reply", heat_row())

        self.feed.block_unanswered(peer, (5, None))
        before = peer.block_version
        self.feed.remember_block(peer, sample)
        self.assertTrue(heat_row()["no_reply"])
        latest = frame("050000", 3)
        self.feed.observe(latest)
        self.assertGreater(peer.block_version, before)
        self.assertNotIn("no_reply", heat_row())

    def test_reported_availability_limits_boiler_instances(self) -> None:
        self.feed.reset_sources()
        # The 274 advertises a bit mask of the boilers whose runtime can be read.
        self.feed.observe(
            frame("00003f " + (102002).to_bytes(3, "little").hex() + " a40400")
        )
        for tick, mask, selectors in ((2, 0b1010, [1, 3]), (3, 0, [])):
            self.feed.observe(frame(f"350001{mask:02x}", tick))
            rows = report_index(self.feed, self.key)
            self.assertEqual(
                [r["selector"] for r in rows if r["block"] == 0x43], selectors
            )

    async def test_progress_and_unanswered_read_preserve_previous_sample(self) -> None:
        for sample in (frame("03000101"), frame("a8000101")):
            self.feed.observe(sample)
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        before = peer.count
        pending, release = asyncio.Event(), asyncio.Event()

        async def read(
            port: int, query: Tn4BlockQuery, **kwargs: object
        ) -> NativeBlockBatch:
            self.assertEqual(query.target, self.identity.message.source)
            if query.block_id == 3:
                pending.set()
                await release.wait()
                reports = ()
            elif query.block_id == 0xA8:
                reports = (frame("a80000", 2),)
            else:
                reports = (self.identity,)
            return NativeBlockBatch(port, query, TxResult(port, TxStatus.ACK), reports)

        self.reader.read_block_group.side_effect = read
        task = asyncio.create_task(refresh_blocks(self.feed, self.reader, self.key))
        await asyncio.wait_for(pending.wait(), 2)
        job = self.feed.snapshot()["block_refresh"]
        self.assertEqual(
            (job["phase"], job["completed"], job["total"], job["block"]),
            ("reading", 1, 3, 3),
        )
        release.set()
        done = await task
        self.assertEqual(
            (done["phase"], done["completed"], done["missing"], done["empty"]),
            ("complete", 3, ["0x03"], 1),
        )
        self.assertEqual(peer.count, before)
        self.assertEqual(
            peer.details(self.feed.tn4_state)["blocks"]["0x03"]["support_mask"], "0x01"
        )
        self.assertEqual(
            peer.details(self.feed.tn4_state)["blocks"]["0xa8"]["support_mask"], "0x00"
        )
        self.feed.block_refresh = None
        old = next(r for r in report_index(self.feed, self.key) if r["block"] == 3)
        self.assertTrue(old["no_reply"])
        self.assertEqual(old["payload_hex"], "03000101")

    async def test_654_partial_refresh_keeps_settings_and_separates_tx_failures(
        self,
    ) -> None:
        self.feed.reset_sources()
        identity = frame("00003f 499d01 ca04 00")
        peer = self.feed.tn4_peer(self.feed.observe(identity))
        assert peer is not None
        self.feed.observe(frame("350001 01"))
        previous = frame("430007 003412")
        self.feed.observe(previous)
        attempts = []
        timers_and_targets = {
            0x71: "710003 9c04",
            0x72: "720003 0000",
            0x78: "780003 2e04",
            0x74: "740003 1e00",
            0x75: "750003 5a00",
            0x79: "790003 7800",
        }

        async def read(
            port: int, query: Tn4BlockQuery, **kwargs: object
        ) -> NativeBlockBatch:
            b = query.block_id
            attempts.append((b, query.selector))
            if b == 0x35:
                return NativeBlockBatch(port, query, None, (), expired_unsent=True)
            if b == 0x43:
                # No need to wait for the optional counters or even the end of the scan.
                self.assertLessEqual(
                    timers_and_targets.keys(), {s.block for s in inspect_settings(peer)}
                )
                tx = TxResult(port, TxStatus.FAILED, FailureReason.ECHO_MISMATCH)
                return NativeBlockBatch(port, query, tx, ())
            payload = {0xD0: "d00001 02", 0x14: "140000", **timers_and_targets}.get(b)
            reports = (
                (identity,)
                if b == 0
                else (frame(payload, len(attempts)),)
                if payload
                else ()
            )
            tx = (
                TxResult(port, TxStatus.ACK)
                if reports
                else TxResult(port, TxStatus.FAILED, FailureReason.NO_ACK)
            )
            return NativeBlockBatch(port, query, tx, reports)

        self.reader.read_block_group.side_effect = read
        result = await refresh_blocks(self.feed, self.reader, peer.key)
        self.assertEqual(attempts[:3], [(0, None), (0x35, None), (0xD0, None)])
        self.assertEqual({b for b, _ in attempts[3:9]}, set(timers_and_targets))
        self.assertIn((0xD2, 0), attempts[attempts.index((0x43, 0)) + 1 :])
        self.assertEqual(len(attempts), len(set(attempts)))
        self.assertEqual(
            (result["phase"], result["completed"], result["total"]),
            ("partial", len(attempts), len(attempts)),
        )
        self.assertEqual(
            result["failed"],
            {
                "0x35": "TX expired before transmission",
                "0x43 / 0": "TX failed: echo mismatch",
            },
        )
        self.assertEqual(result["empty"], 1)
        self.assertIn("0x73", result["missing"])
        self.assertTrue(result["failed"].keys().isdisjoint(result["missing"]))
        self.assertNotIn((0x35, None), peer.unanswered)
        self.assertNotIn((0x43, 0), peer.unanswered)
        self.assertIs(peer.blocks[0x43, 0].frame, previous)

    async def test_delivery_failure_before_identity_stops_further_reads(self) -> None:
        reading = frame("a8000101")
        self.feed.observe(reading)
        self.reader.read_block_group.return_value = NativeBlockBatch(
            1, Tn4BlockQuery(self.identity.message.source, 0), None, ()
        )
        with self.assertRaisesRegex(RuntimeError, "did not complete"):
            await refresh_blocks(self.feed, self.reader, self.key)
        self.reader.read_block_group.assert_awaited_once()
        progress = self.feed.snapshot()["block_refresh"]
        self.assertEqual((progress["phase"], progress["completed"]), ("stopped", 1))
        self.assertEqual(
            progress["failed"], {"0x00": "No TX completion before deadline"}
        )
        self.assertFalse(progress["missing"])

    async def test_fatal_refresh_evidence_is_not_an_optional_tx_failure(self) -> None:
        self.feed.observe(frame("03000101"))
        self.feed.observe(frame("a8000101"))
        target = self.identity.message.source
        tx = TxResult(1, TxStatus.ACK)
        first = NativeBlockBatch(1, Tn4BlockQuery(target, 0), tx, (self.identity,))
        query = Tn4BlockQuery(target, 3)
        rejected = TxResult(1, TxStatus.REJECTED, RejectReason.PIN_UNAVAILABLE)
        for outcome, error, reason in (
            (
                NativeBlockBatch(1, query, rejected, (), capture_lost=True),
                RuntimeError,
                "lost capture",
            ),
            (
                NativeBlockBatch(1, query, rejected, (frame("03000101"),)),
                RuntimeError,
                "without a completed",
            ),
            (
                NativeBlockBatch(1, query, tx, (self.identity,)),
                RuntimeError,
                "does not match",
            ),
            (ConnectionError("Gateway disconnected"), ConnectionError, "disconnected"),
        ):
            with self.subTest(reason=reason):
                self.reader.reset_mock()
                self.reader.read_block_group.side_effect = [first, outcome]
                with self.assertRaisesRegex(error, reason):
                    await refresh_blocks(self.feed, self.reader, self.key)
                self.assertEqual(self.reader.read_block_group.await_count, 2)
                progress = self.feed.snapshot()["block_refresh"]
                self.assertEqual(progress["phase"], "stopped")
                self.assertEqual(progress["failed"], {})

        other = frame("00003f 499d01 ca04 00")
        self.reader.read_block_group.side_effect = [
            NativeBlockBatch(1, first.query, tx, (other,))
        ]
        with self.assertRaises(DeviceIdentityMismatchError):
            await refresh_blocks(self.feed, self.reader, self.key)

    async def test_replaced_path_does_not_receive_previous_devices_reports(
        self,
    ) -> None:
        async def replace(
            port: int, query: Tn4BlockQuery, **kwargs: object
        ) -> NativeBlockBatch:
            self.feed.reset_sources()
            self.feed.observe(self.identity)
            return NativeBlockBatch(
                port, query, TxResult(port, TxStatus.ACK), (self.identity,)
            )

        self.reader.read_block_group.side_effect = replace
        with self.assertRaisesRegex(RuntimeError, "path changed"):
            await refresh_blocks(self.feed, self.reader, self.key)
        self.assertIsNone(self.feed.block_refresh)
