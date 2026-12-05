import unittest

from tekmar_tn4 import CachedBlock, Tn4Frame, Tn4Message, Tn4Path

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.peers import Tn4Peer
from tekmar_tn4_dashboard.setting_catalog import inspect_settings

_ROUTE = Tn4Path(1, 0x13, 7)
_ZONE = "0f001f 010000010000"
_WEEK = "10007f 2a2a2a2a2a2a2a"
_PRIMARY = "2800cf fa05 fc05 0000 6207"
_SECONDARY = "29000c abcd fa05"


def frame(path: Tn4Path, tick: int, payload: str, method: int = 0x2E7) -> Tn4Frame:
    msg = Tn4Message(method, path.address, bytes.fromhex(payload))
    return Tn4Frame(path.port, tick, msg.to_bytes())


class FeedEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = Feed()

    def identify(self, payload: str, path: Tn4Path = _ROUTE) -> Tn4Peer:
        peer = self.feed.tn4_peer(self.feed.observe(frame(path, 1, payload)))
        assert peer is not None
        return peer

    def report(
        self, peer: Tn4Peer, tick: int, payload: str, *, directed: bool = False
    ) -> Tn4Frame:
        sample = frame(peer.path, tick, payload)
        if directed:
            self.feed.remember_block(peer, sample)
        else:
            self.feed.observe(sample)
        return sample

    def test_schedule_owner_and_format_retire_week_until_a_fresh_report(self) -> None:
        for directed in (False, True):
            with self.subTest(directed=directed):
                self.feed.reset_sources()
                peer = self.identify("00003f 8e9a01 c604 00")  # 553
                self.report(peer, 2, "0f001f 060000010000", directed=not directed)
                old = self.report(peer, 3, _WEEK)
                self.report(peer, 4, _ZONE, directed=directed)  # Member to local owner.
                key = 0x10, None
                self.assertNotIn(key, peer.blocks)
                self.assertFalse(any(s.block == 0x10 for s in inspect_settings(peer)))
                self.feed.remember_block(peer, old)
                self.feed.observe(old)
                self.assertIsNone(self.feed.tn4_state.block(peer.path, *key))
                self.assertNotIn(key, peer.blocks)

                current = self.report(peer, 5, _WEEK, directed=True)
                self.assertTrue(any(s.block == 0x10 for s in inspect_settings(peer)))
                version = peer.block_version
                self.report(peer, 6, _ZONE)
                self.assertEqual(peer.block_version, version)
                self.report(
                    peer, 7, "0f001f 010000010100"
                )  # Only optimum start changed.
                self.assertIs(peer.blocks[key].frame, current)
                self.report(peer, 8, "0f001f 010003010100", directed=directed)
                self.assertNotIn(
                    key, peer.blocks
                )  # Same owner, different repeat cycle.
                self.assertFalse(any(s.block == 0x10 for s in inspect_settings(peer)))

    def test_delayed_format_change_cannot_roll_back_a_newer_directed_row(self) -> None:
        peer = self.identify("00003f 8e9a01 c604 00")
        self.report(peer, 2, _ZONE)
        self.report(peer, 12, _WEEK, directed=True)
        self.report(peer, 5, "0f001f 010003010000")
        self.report(peer, 8, "10007f 29292929292929")
        key = 0x10, None
        self.assertNotIn(key, peer.blocks)
        self.assertIsNone(self.feed.tn4_state.block(peer.path, *key))
        fresh = self.report(peer, 13, _WEEK)
        self.assertIs(peer.blocks[key].frame, fresh)

    def test_shared_target_numbers_do_not_carry_into_another_application(self) -> None:
        peer = self.identify("00003f ee8a01 7604 00")  # 162
        old_setup = self.report(peer, 2, "260001 00", directed=True)
        self.report(peer, 3, _PRIMARY, directed=True)
        old_secondary = self.report(peer, 4, _SECONDARY)
        self.assertIn(
            "setpoint.setpoint_on_off.sleep", {s.id for s in inspect_settings(peer)}
        )
        msg = old_secondary.message
        slots = msg.block_slots
        assert slots is not None
        self.feed.cache_update(CachedBlock(0, 1, peer.path, msg.payload, slots))

        self.report(peer, 5, "260001 03", directed=True)  # PWM also uses 28/29.
        key = 0x29, None
        self.assertNotIn((0x28, None), peer.blocks)
        self.assertNotIn(key, peer.blocks)
        self.assertEqual(
            peer.block_message(key), msg
        )  # Still readable from the gateway cache.
        self.feed.observe(
            old_setup
        )  # A late trace copy cannot change the application back.
        self.feed.remember_block(peer, old_secondary)
        self.report(peer, 6, _PRIMARY)
        offers = {s.id for s in inspect_settings(peer)}
        self.assertIn("setpoint.setpoint_pwm.wake_occupied", offers)
        self.assertNotIn("setpoint.setpoint_pwm.sleep", offers)
        current = self.report(peer, 7, _SECONDARY, directed=True)
        self.report(peer, 8, "260001 03")
        self.assertIs(self.feed.tn4_state.block(peer.path, *key), current)
        self.assertIn(
            "setpoint.setpoint_pwm.sleep", {s.id for s in inspect_settings(peer)}
        )

    def test_timer_header_only_retires_its_own_selector(self) -> None:
        peer = self.identify("00003f ef8a01 9504 00")  # 033
        days = " 01020304050607"
        for selector, header in ((1, "79"), (2, "7a")):
            self.report(peer, selector * 2, "3800ff " + header + days)
            self.report(
                peer, selector * 2 + 1, "3b00ff " + header + days, directed=True
            )
        other = peer.blocks[0x3B, 2].frame
        self.report(peer, 6, "3800ff 59" + days, directed=True)
        self.assertNotIn((0x3B, 1), peer.blocks)
        self.assertIs(peer.blocks[0x3B, 2].frame, other)

    def test_addressed_update_retires_only_the_target_routes_week(self) -> None:
        target = self.identify("00003f 8e9a01 c604 00")
        other = self.identify(
            "00003f 8e9a01 c604 00", Tn4Path(0, _ROUTE.subnet, _ROUTE.node)
        )
        for peer in (target, other):
            self.report(peer, 2, _ZONE, directed=True)
            self.report(peer, 3, _WEEK)
        version = target.block_version
        self.feed.observe(
            frame(Tn4Path(1, 0, 0), 4, "13 07 1000 2b2b2b2b2b2b2b", 0x2DF)
        )
        self.assertNotIn((0x10, None), target.blocks)
        self.assertNotEqual(target.block_version, version)
        self.assertIn((0x10, None), other.blocks)
        self.assertIn((0x0F, None), target.blocks)
