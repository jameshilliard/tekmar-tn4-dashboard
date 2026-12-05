import unittest
from unittest.mock import AsyncMock

from tekmar_tn4 import (
    BridgeManagement,
    DailyEvents,
    DeviceIdentity,
    NativeBlockBatch,
    NativeWriteResult,
    NativeWriteStatus,
    ScheduleConfiguration,
    ScheduleSetupChange,
    ScheduleSetupResult,
    ScheduleTarget,
    TargetSlot,
    ThermostatMode,
    ThermostatTarget,
    ThermostatTargetChange,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Message,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.device_pages import ScreenItem, display_pages
from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.peers import Tn4Peer
from tekmar_tn4_dashboard.setting_catalog import (
    Setting,
    apply_setting,
    inspect_settings,
)


class DevicePageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.feed = Feed()
        self.tick = 0
        self.key = ""

    def observe(self, payload: bytes) -> None:
        msg = Tn4Message(0x2E7, Tn4Address(0x13, 3), payload)
        self.tick += 1
        self.key = self.feed.observe(Tn4Frame(1, self.tick, msg.to_bytes()))

    def identify(self, product: int, j: int) -> None:
        self.observe(
            bytes.fromhex("00003f")
            + product.to_bytes(3, "little")
            + j.to_bytes(2, "little")
            + bytes(1)
        )

    def items(self, model: str) -> dict[str, ScreenItem]:
        guide = display_pages(model, self.feed.tn4_peer(self.key))
        assert guide is not None
        return {
            item["label"]: item for menu in guide["menus"] for item in menu["items"]
        }

    @property
    def peer(self) -> Tn4Peer:
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        return peer

    def settings(self) -> dict[str, Setting]:
        return {s.id: s for s in inspect_settings(self.peer)}

    def test_model_specific_pages_and_supported_slots_only(self) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("050014 2f25"))  # Occupied and Away, no Wake.
        self.observe(bytes.fromhex("0d0006 02fe"))
        items = self.items("532")
        self.assertEqual(
            items["Set room"]["values"],
            {"Occupied": "74.3 °F / 23.5 °C", "Away": "65.3 °F / 18.5 °C"},
        )
        self.assertEqual(items["Sensor 1"]["values"], {"": "Floor"})
        self.assertEqual(items["Sensor 2"]["values"], {"": "Unknown (254)"})
        self.assertNotIn("Set cool room", items)
        # A compact read can fill the display but is not a positional write baseline.
        editable = {s.block for s in self.settings().values()}
        self.assertNotIn(items["Set room"]["block"], editable)
        self.assertNotIn(items["Sensor 1"]["block"], editable)
        self.feed.block_unanswered(self.peer, (5, None))
        stale = self.items("532")["Set room"]
        self.assertEqual(stale["state"], "Last report · no reply")
        self.assertEqual(stale["values"], items["Set room"]["values"])
        self.assertEqual(self.items("530")["Set heat room"]["values"], {})
        self.assertIsNone(display_pages("999", self.peer))

    def test_display_unit_follows_supported_route_preferences_without_changing_targets(
        self,
    ) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("05001f 2828282828"))
        setting = self.settings()["thermostat.heat.wake"]
        for report, unit, expected in (
            ("140002 fe00", "F", "68 °F"),  # Positional: ignore padding.
            ("140002 01", "C", "20.0 °C"),  # Compact, same device and target.
            ("140002 ff", None, "68 °F / 20.0 °C"),
            ("140001 01", None, "68 °F / 20.0 °C"),  # Access, not units.
        ):
            self.observe(bytes.fromhex(report))
            self.assertEqual(self.peer.summary()["display_unit"], unit)
            item = self.items("532")["Set room"]
            self.assertEqual(item["values"]["Wake"], expected)
            self.assertEqual(
                self.settings()[setting.id].model_dump(), setting.model_dump()
            )

    def test_absent_empty_unknown_and_zero_are_distinct(self) -> None:
        self.identify(105102, 1222)
        self.observe(bytes.fromhex("09000100"))
        self.observe(bytes.fromhex("a40000"))
        self.observe(bytes.fromhex("030001fe"))
        self.observe(bytes.fromhex("0f000d 060302"))
        items = self.items("553")
        self.assertEqual(items["Fan"]["values"], {"Wake": "Auto"})
        self.assertEqual(items["Humidity minimum"]["state"], "Field not reported")
        self.assertEqual(items["Humidity maximum"]["state"], "Not reported")
        self.assertEqual(items["Mode"]["values"], {"": "Unknown (254)"})
        self.assertEqual(items["Schedule"]["values"], {"": "Member 1"})
        self.assertEqual(items["Event per day"]["values"], {"": "4"})
        self.assertEqual(items["24 hour / 7 day"]["values"], {"": "7 day"})
        settings = self.settings()
        self.assertNotIn("thermostat.mode", settings)
        self.assertNotIn("schedule.heat.binding", settings)

    async def test_exact_period_and_only_real_readback_updates_display(self) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("05001f 2c202a2521"))
        peer = self.peer
        before = peer.blocks[5, None].frame
        msg = Tn4Message(0x2E7, peer.path.address, bytes.fromhex("05001f 2c202b2521"))
        after = Tn4Frame(peer.path.port, 15, msg.to_bytes())
        setting = self.settings()["thermostat.heat.occupied"]
        link = AsyncMock(spec=BridgeManagement)
        link.write_thermostat_target.return_value = NativeWriteResult(
            NativeWriteStatus.UNCONFIRMED, before, msg
        )
        with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
            await apply_setting(self.feed, link, peer, setting, 21.5)
        self.assertIs(before, peer.blocks[5, None].frame)
        link.write_thermostat_target.assert_awaited_once()
        batch = NativeBlockBatch(
            peer.path.port,
            Tn4BlockQuery(peer.path.address, 5),
            TxResult(peer.path.port, TxStatus.ACK),
            (after,),
        )
        link.write_thermostat_target.return_value = NativeWriteResult(
            NativeWriteStatus.CONFIRMED, before, msg, readback=batch
        )
        self.assertEqual(
            await apply_setting(self.feed, link, peer, setting, 21.5), "confirmed"
        )
        link.write_thermostat_target.assert_awaited_with(
            peer.path.port,
            peer.path.address,
            ThermostatTargetChange(ThermostatTarget.HEAT, TargetSlot.OCCUPIED, 21.5),
            expected_identity=peer.identity,
            expected_report=before,
            preview=False,
        )
        self.assertIs(after, peer.blocks[5, None].frame)
        self.assertEqual(
            self.items("532")["Set room"]["values"]["Occupied"], "70.7 °F / 21.5 °C"
        )
        with self.assertRaises(ValueError):
            await apply_setting(self.feed, link, peer, setting, 22)
        self.assertEqual(link.write_thermostat_target.await_count, 2)

    async def test_mode_options_route_lifetime_and_misses_guard_writes(self) -> None:
        self.identify(107201, 1234)
        self.observe(bytes.fromhex("030005 010003"))
        mode = self.settings()["thermostat.mode"]
        self.assertEqual(
            [c.value for c in mode.choices], [ThermostatMode.OFF, ThermostatMode.HEAT]
        )
        link = AsyncMock(spec=BridgeManagement)
        peer = self.peer
        frame = peer.blocks[3, None].frame
        link.write_thermostat_mode.return_value = NativeWriteResult(
            NativeWriteStatus.UNCHANGED, frame, frame.message
        )
        with self.assertRaises(ValueError):
            await apply_setting(self.feed, link, peer, mode, ThermostatMode.AUTO)
        await apply_setting(self.feed, link, peer, mode, ThermostatMode.OFF)
        link.write_thermostat_mode.assert_awaited_once_with(
            peer.path.port,
            peer.path.address,
            ThermostatMode.OFF,
            expected_identity=peer.identity,
            expected_report=frame,
            preview=False,
        )
        self.feed.block_unanswered(peer, (3, None))
        self.assertNotIn(mode.id, self.settings())
        with self.assertRaises(ValueError):
            await apply_setting(self.feed, link, peer, mode, ThermostatMode.OFF)
        self.feed.reset_sources()
        self.identify(107201, 1234)
        self.observe(frame.message.payload)
        self.assertEqual(self.settings()[mode.id].baseline, mode.baseline)
        self.assertNotEqual(self.peer.owner, peer.owner)
        for old_or_new in (peer, self.peer):
            with self.assertRaises(ValueError):
                await apply_setting(
                    self.feed, link, old_or_new, mode, ThermostatMode.OFF
                )
        self.assertEqual(link.write_thermostat_mode.await_count, 1)

    async def test_schedule_format_requires_its_owner_and_exact_setup(self) -> None:
        self.identify(105102, 1222)
        self.observe(bytes.fromhex("0f001f 010000010000"))
        peer = self.peer
        events = self.settings()["schedule.heat.events"]
        link = AsyncMock(spec=BridgeManagement)

        def configure(
            port: int,
            target: ScheduleTarget,
            change: ScheduleSetupChange,
            *,
            expected_identity: DeviceIdentity,
            expected_config: ScheduleConfiguration,
            preview: bool,
        ) -> ScheduleSetupResult:
            self.assertEqual(
                (port, target.address), (peer.path.port, peer.path.address)
            )
            self.assertEqual(change, ScheduleSetupChange(daily_events=DailyEvents.FOUR))
            self.assertIs(expected_config.setup, peer.blocks[15, None].frame)
            self.assertIs(expected_identity, peer.identity)
            self.assertFalse(preview)
            return ScheduleSetupResult(
                NativeWriteStatus.BASELINE_CHANGED, expected_config
            )

        link.configure_schedule.side_effect = configure
        with self.assertRaisesRegex(RuntimeError, "baseline changed"):
            await apply_setting(self.feed, link, peer, events, DailyEvents.FOUR)
        self.observe(bytes.fromhex("0f001f 060000010000"))
        settings = self.settings()
        self.assertIn("schedule.heat.binding", settings)
        self.assertNotIn(events.id, settings)
        self.assertNotIn("schedule.heat.cycle", settings)
        with self.assertRaises(ValueError):
            await apply_setting(self.feed, link, peer, events, DailyEvents.FOUR)
        self.assertEqual(link.configure_schedule.await_count, 1)

    def test_targets_require_equipment_and_representable_reported_slots(self) -> None:
        self.identify(105102, 1222)
        self.observe(bytes.fromhex("a4001f 001419ff50"))
        self.assertNotIn("thermostat.humidify.wake", self.settings())
        self.observe(bytes.fromhex("a30001 01"))
        settings = self.settings()
        humidity = settings["thermostat.humidify.wake"]
        self.assertEqual(
            [v for v in range(101) if humidity.accepts(v)], [0, *range(20, 81)]
        )
        self.assertFalse(humidity.accepts(20.5))
        self.assertNotIn("thermostat.humidify.sleep", settings)
        self.assertEqual(humidity.current, 0)
        self.observe(bytes.fromhex("07003f 28292a2b2c32"))
        self.assertNotIn("thermostat.floor.wake", self.settings())
        self.observe(bytes.fromhex("0d0002 02"))
        floor = self.settings()["thermostat.floor.wake"]
        self.assertTrue(floor.accepts(25))
        self.assertFalse(floor.accepts(25.5))

    def test_snow_and_outdoor_measurements_use_decoded_units(self) -> None:
        self.identify(105801, 1226)
        self.observe(bytes.fromhex("7200030000"))
        self.observe(bytes.fromhex("7400030000"))
        self.observe(bytes.fromhex("7500035a00"))
        self.observe(bytes.fromhex("7900037800"))
        self.observe(bytes.fromhex("d0000102"))
        items = self.items("654")
        self.assertEqual(items["Idling"]["values"], {"": "Off"})
        self.assertEqual(items["Manual melt run time"]["values"], {"": "0 min"})
        self.assertEqual(items["Additional melt time"]["values"], {"": "1 h 30 min"})
        self.assertEqual(items["Storm run time"]["values"], {"": "2 h"})
        self.assertEqual(items["Application mode"]["values"], {"": "Mixing"})
        self.feed.reset_sources()
        self.identify(103301, 1191)
        self.observe(bytes.fromhex("4e00035203"))
        self.assertEqual(
            self.items("402")["Outdoor low"]["values"], {"": "0 °F / -17.8 °C"}
        )
