import unittest

from tekmar_tn4 import (
    DeviceIdentity,
    DevicePresence,
    PresenceChange,
    PresenceEvent,
    PresenceSnapshot,
    PresenceStats,
    Tn4Frame,
    Tn4Path,
)
from tekmar_tn4.protocol.tn4 import Tn4Address, Tn4Message

from tekmar_tn4_dashboard.device_blocks import report_index
from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.settings_service import SettingConflict, SettingsService
from tekmar_tn4_dashboard.wiring import wiring_map


def directory(*devices: DevicePresence) -> PresenceSnapshot:
    return PresenceSnapshot(
        PresenceStats(120, len(devices), 1, 14, 0, 0, 0, True), devices
    )


def master(port: int, subnet: int, node: int, slots: bytes) -> Tn4Frame:
    message = Tn4Message(0x3FF, Tn4Address(subnet, node), slots)
    return Tn4Frame(port, 0, message.to_bytes())


class WiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.feed = Feed()
        self.feed.status.update(mode="normal", model=482, connection="online")

    def test_gateway_terminal_pairs_and_alerts(self) -> None:
        for model, expected in (
            (482, [(3, 4), (5, 6), (7, 8), (9, 10), (11, 12)]),
            (485, [(1, 2), (3, 4), (5, 6), (7, 8)]),
        ):
            self.feed.status.update(model=model, alert_inputs=[True, False, None])
            plan = wiring_map(self.feed)
            self.assertEqual(
                [(b["common_terminal"], b["tn4_terminal"]) for b in plan["buses"]],
                expected,
            )
            self.assertFalse(plan["sources"])
            if model == 482:
                self.assertFalse(plan["alerts"])
            else:
                self.assertEqual(plan["buses"][0]["label"], "Boiler (0)")
                self.assertEqual(
                    [a["terminals"] for a in plan["alerts"]],
                    [[9, 10], [11, 12], [13, 14]],
                )
                self.assertEqual(
                    [a["active"] for a in plan["alerts"]], [True, False, None]
                )
        for state in ({"mode": "raw"}, {"mode": "normal", "connection": "offline"}):
            self.feed.status.update(state)
            self.assertTrue(
                all(a["active"] is None for a in wiring_map(self.feed)["alerts"])
            )

    def test_presence_is_authoritative_and_replaced_on_resync(self) -> None:
        # Same node seen on two ports. Only directory evidence permits a merge.
        for port in (2, 3):
            self.feed.observe(master(port, 6, 9, b"\x06"))
        one = DevicePresence(Tn4Path(2, 6, 9), frozenset((2,)), 4)
        two = DevicePresence(Tn4Path(3, 6, 9), frozenset((3,)), 4)
        self.feed.presence_update(directory(one, two))
        separate = wiring_map(self.feed)
        self.assertEqual(separate["basis"], "presence")
        self.assertEqual([s["port"] for s in separate["sources"]], [2, 3])
        self.assertTrue(all(not s["also_received_on"] for s in separate["sources"]))
        self.feed.presence_update(
            directory(DevicePresence(two.path, frozenset((2, 3)), 4))
        )
        (source,) = wiring_map(self.feed)["sources"]
        self.assertEqual(source["key"], "3:06:09")
        self.assertEqual(source["also_received_on"], [2])
        self.feed.presence_update(directory())
        self.assertEqual(wiring_map(self.feed)["sources"], [])

    def test_master_labels_only_its_own_announced_loop(self) -> None:
        for port, subnet in enumerate((4, 5, 6)):
            self.feed.observe(master(port, subnet, 31, b"\x04\x00\x05"))
        self.feed.observe(master(3, 4, 31, b""))
        self.assertEqual(
            [s["master_loop"] for s in wiring_map(self.feed)["sources"]],
            ["Boiler", "Mix 2", None, None],
        )
        self.feed.observe(master(0, 4, 31, b"\x06"))
        self.assertIsNone(wiring_map(self.feed)["sources"][0]["master_loop"])

    def test_shared_control_requires_reciprocal_unopposed_master_paths(self) -> None:
        paths = [Tn4Path(port, subnet, 31) for port, subnet in ((0, 4), (3, 7))]
        peers = []
        for path in paths:
            key = self.feed.observe(
                master(path.port, path.subnet, path.node, b"\x04\x07")
            )
            peer = self.feed.tn4_peer(key)
            assert peer is not None
            peer.identity = DeviceIdentity(103301, 1191, 1, 1)
            peers.append(peer)

        def present(path: Tn4Path) -> DevicePresence:
            return DevicePresence(path, frozenset((0, 3)), 1)

        self.assertEqual(wiring_map(self.feed)["inferred_controllers"], [])
        boiler, mix = map(present, paths)
        self.feed.presence_update(
            directory(boiler, DevicePresence(paths[1], frozenset((3,)), 1))
        )
        self.assertEqual(wiring_map(self.feed)["inferred_controllers"], [])
        self.feed.presence_update(directory(boiler, mix))
        plan = wiring_map(self.feed)
        self.assertEqual(plan["inferred_controllers"], [[peers[1].key, peers[0].key]])
        self.assertEqual(
            [s["expansion"] for s in plan["sources"]], ["Boil Exp.", "Mix Exp."]
        )
        self.assertEqual([s["port"] for s in plan["sources"]], [0, 3])
        self.assertEqual(
            plan["receive_aliases"], {"3:04:1F": peers[0].key, "0:07:1F": peers[1].key}
        )
        for i, peer in enumerate(peers):
            payload = bytes((2, 0, 1, i))
            msg = Tn4Message(0x2E7, peer.path.address, payload)
            self.feed.remember_block(peer, Tn4Frame(peer.path.port, 1, msg.to_bytes()))
        for i, peer in enumerate(peers):
            row = next(r for r in report_index(self.feed, peer.key) if r["block"] == 2)
            self.assertEqual(row["comparison"]["key"], peers[1 - i].key)
            self.assertFalse(row["comparison"]["same_payload"])
            self.assertEqual(bytes.fromhex(row["payload_hex"])[-1], i)
        peers[1].identity = DeviceIdentity(103301, 1191, 2, 1)
        self.assertEqual(wiring_map(self.feed)["inferred_controllers"], [])
        peers[1].identity = peers[0].identity
        self.feed.observe(master(4, 4, 31, b"\x04\x07"))
        self.feed.presence_update(
            directory(
                boiler, mix, DevicePresence(Tn4Path(4, 4, 31), frozenset((4,)), 1)
            )
        )
        self.assertEqual(wiring_map(self.feed)["inferred_controllers"], [])

    def test_receive_path_cannot_control_and_is_released_by_delta(self) -> None:
        path = Tn4Path(0, 4, 31)
        key = self.feed.observe(master(3, 4, 31, b""))
        self.feed.presence_update(directory(DevicePresence(path, frozenset((0, 3)), 1)))
        self.assertIsNotNone(self.feed.tn4_peer(key))
        self.assertIsNone(self.feed.control_peer(key))
        with self.assertRaises(SettingConflict):
            SettingsService(self.feed, None).list(key)
        self.feed.presence_update(
            PresenceEvent(
                PresenceChange.RETURNED,
                2,
                16,
                DevicePresence(path, frozenset((0,)), 15),
            )
        )
        self.assertEqual(wiring_map(self.feed)["receive_aliases"], {})
        self.assertEqual(self.feed.primary_key(key), key)

    def test_trace_has_no_implicit_aliases_or_targets(self) -> None:
        self.feed.status["mode"] = "raw"
        self.feed.observe(master(2, 3, 0, b""))
        self.feed.publish("tn4", "tx", "MasterQuery", port=1)
        self.feed.publish("tn4", "rx_invalid", "Bad end", port=0)
        self.assertEqual(wiring_map(self.feed)["sources"], [])
        for port in (0, 1):
            self.feed.observe(master(port, 3, 7, b""))
        plan = wiring_map(self.feed)
        self.assertEqual(plan["basis"], "trace")
        self.assertEqual(len(plan["sources"]), 2)
        self.assertEqual([s["also_received_on"] for s in plan["sources"]], [[], []])

    def test_inventory_does_not_invent_a_wire_address(self) -> None:
        self.feed.status.update(model=None, firmware="Stock")
        self.feed.inventory[23] = dict(key="tha:23", address=23, port=0, model="545")
        plan = wiring_map(self.feed)
        self.assertEqual(plan["basis"], "inventory")
        (source,) = plan["sources"]
        self.assertIsNone(source["node"])
        self.assertIsNone(source["subnet"])
        self.assertEqual(source["address"], 23)
        self.feed.status["firmware"] = "Custom"
        self.assertTrue(
            all(b["tn4_terminal"] is None for b in wiring_map(self.feed)["buses"])
        )
