"""Synthetic end-device reports and a management link with no transport."""

import unittest
from calendar import Day
from dataclasses import replace
from datetime import time
from unittest.mock import Mock, create_autospec

from tekmar_tn4 import (
    BridgeManagement,
    DailyEvents,
    NativeBlockBatch,
    NativeField,
    NativeWriteResult,
    NativeWriteStatus,
    SceneResponse,
    ScheduleBinding,
    ScheduleChange,
    ScheduleEvent,
    ScheduleSetupChange,
    ScheduleSetupResult,
    SetpointApplication,
    SetpointSlot,
    SetpointTargetChange,
    SnowmeltApplication,
    SnowmeltBlock,
    TargetSlot,
    ThermostatTarget,
    ThermostatTargetChange,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Message,
    TxResult,
    TxStatus,
)
from tekmar_tn4.protocol.tn4.message import RxFlag

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.peers import BlockSample, Tn4Peer
from tekmar_tn4_dashboard.setting_catalog import (
    Setting,
    apply_setting,
    inspect_settings,
)


class SettingCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.feed = Feed()
        self.link = create_autospec(BridgeManagement, instance=True, spec_set=True)
        self.clock = 0
        self.key = ""

    def report(self, payload: str) -> Tn4Frame:
        msg = Tn4Message(0x2E7, Tn4Address(0x13, 7), bytes.fromhex(payload))
        self.clock += 1
        frame = Tn4Frame(1, self.clock, msg.to_bytes())
        self.key = self.feed.observe(frame)
        return frame

    def identify(self, product: int, j: int, z: int = 0) -> Tn4Peer:
        self.feed.reset_sources()
        payload = product.to_bytes(3, "little") + j.to_bytes(2, "little") + bytes([z])
        self.report("00003f" + payload.hex())
        return self.peer

    @property
    def peer(self) -> Tn4Peer:
        peer = self.feed.tn4_peer(self.key)
        assert peer is not None
        return peer

    def settings(self) -> dict[str, Setting]:
        items = inspect_settings(self.peer)
        mapping = {s.id: s for s in items}
        self.assertEqual(len(mapping), len(items))
        return mapping

    async def apply(self, setting: Setting, value: int | float) -> str:
        return await apply_setting(self.feed, self.link, self.peer, setting, value)

    def unchanged(self, frame: Tn4Frame) -> NativeWriteResult:
        return NativeWriteResult(NativeWriteStatus.UNCHANGED, frame, frame.message)

    def test_json_contract_and_thermostat_not_in_page_templates(self) -> None:
        self.identify(99301, 1118)  # 541 has no dashboard page template.
        self.report("050014 00172a0021")
        offers = self.settings()
        self.assertEqual(
            set(offers), {"thermostat.heat.occupied", "thermostat.heat.away"}
        )
        s = offers["thermostat.heat.occupied"]
        self.assertEqual(
            s.model_dump(),
            {
                "id": s.id,
                "label": s.label,
                "group": s.group,
                "description": s.description,
                "block": 5,
                "baseline": "05001400172a0021",
                "current": 21,
                "unit": "\u00b0C",
                "choices": [],
                "min": 0.5,
                "max": 127.0,
                "step": 0.5,
            },
        )
        self.assertTrue(all((s.label, s.group, s.description)))
        self.assertTrue(s.accepts(20.5))
        for bad in (
            True,
            False,
            None,
            "20.5",
            float("inf"),
            float("nan"),
            20.25,
            0,
            127.5,
            10**1000,
        ):
            self.assertFalse(s.accepts(bad))
        self.report(
            "050014 2a21"
        )  # Readable packed image cannot preserve its siblings.
        self.assertFalse(self.settings())

    async def test_thermostat_write_repeated_baseline_and_real_readback(self) -> None:
        self.identify(99301, 1118)
        before = self.report("05001f 20282a2a20")
        s = self.settings()["thermostat.heat.occupied"]
        self.report(before.message.payload.hex())
        after = replace(
            before,
            timestamp_ms=self.clock + 1,
            body=Tn4Message(
                0x2E7, before.message.source, bytes.fromhex("05001f 20282b2a20")
            ).to_bytes(),
        )
        batch = NativeBlockBatch(
            1,
            Tn4BlockQuery(self.peer.path.address, 5),
            TxResult(1, TxStatus.ACK),
            (after,),
        )
        self.link.write_thermostat_target.return_value = NativeWriteResult(
            NativeWriteStatus.CONFIRMED, before, after.message, readback=batch
        )
        self.assertEqual(await self.apply(s, 21.5), "confirmed")
        self.link.write_thermostat_target.assert_awaited_once_with(
            1,
            self.peer.path.address,
            ThermostatTargetChange(ThermostatTarget.HEAT, TargetSlot.OCCUPIED, 21.5),
            expected_identity=self.peer.identity,
            expected_report=before,
            preview=False,
        )
        self.assertIs(self.peer.blocks[5, None].frame, after)
        with self.assertRaises(ValueError):
            await self.apply(s, 22)
        self.link.write_block.assert_not_awaited()

    def test_disjoint_humidity_fan_and_installed_equipment(self) -> None:
        self.identify(105102, 1222)
        self.report("09001f 006432ff14")
        self.report("a4001f 001419ff50")
        self.report("a5001f 001419ff50")
        self.report("07003f 28292a2b2c32")
        self.assertFalse(self.settings())
        self.report("a30003 0100")
        fan_setup = self.report("080003 0400")
        self.report("0d0002 02")
        offers = self.settings()
        s = offers["thermostat.humidify.wake"]
        self.assertEqual((s.current, s.min, s.max, s.choices), (0, 20, 80, []))
        self.assertEqual(s.model_dump()["specials"], [{"value": 0, "label": "Off"}])
        self.assertTrue(s.accepts(0) and s.accepts(20))
        self.assertFalse(s.accepts(19) or s.accepts(20.5))
        self.assertNotIn("thermostat.humidify.sleep", offers)
        self.assertNotIn("thermostat.dehumidify.wake", offers)
        self.assertEqual(offers["thermostat.fan.wake"].specials[0].label, "Auto")
        self.assertEqual(offers["thermostat.floor.wake"].max, 25)
        self.peer.cached_blocks[8, None] = replace(
            fan_setup.message, payload=bytes.fromhex("0800030000")
        )
        self.assertNotIn("thermostat.fan.wake", self.settings())

    async def test_snowmelt_stored_temperatures_off_and_real_zero(self) -> None:
        self.identify(105801, 1226)
        self.report("d00001 02")
        self.report("710003 9c04")
        idle = self.report("720003 0000")
        self.report("780003 2e04")  # 22.0 F.
        offers = self.settings()
        self.assertTrue(offers["snowmelt.melt_setpoint"].accepts(32))
        self.assertFalse(offers["snowmelt.melt_setpoint"].accepts(-1))
        s = offers["snowmelt.idle_setpoint"]
        self.assertEqual(s.current, s.specials[0].value)
        self.assertEqual(s.model_dump()["choices"], [])
        self.assertTrue(s.accepts(20) and s.accepts(32) and s.accepts(45.1))
        self.assertFalse(s.accepts(0) or s.accepts(45.11) or s.accepts(95.1))
        self.link.write_snowmelt_setpoint.return_value = self.unchanged(idle)
        await self.apply(s, 32)
        self.link.write_snowmelt_setpoint.assert_awaited_once_with(
            1,
            self.peer.path.address,
            SnowmeltBlock.IDLE_SETPOINT,
            0.0,
            expected_application=SnowmeltApplication.MIXING,
            expected_identity=self.peer.identity,
            expected_report=idle,
            preview=False,
        )
        await self.apply(s, s.current)
        self.assertIsNone(self.link.write_snowmelt_setpoint.await_args.args[3])
        self.report("d00001 04")  # Sensor-only.
        self.assertFalse(self.settings())
        self.link.set_snowmelt_group.assert_not_awaited()

    async def test_654_stored_timer_bounds_and_reviewed_dependency_guards(self) -> None:
        self.identify(105801, 1226)
        manual = self.report("740003 1e00")
        additional = self.report("750003 5a00")
        storm = self.report("790003 5802")
        self.assertFalse(self.settings())
        app = self.report("d00001 00")
        self.report(
            "140001 02"
        )  # Front-panel User is not a remote add-time prohibition.
        self.report("780003 0000")
        offers = self.settings()
        self.assertNotIn("snowmelt.storm_time", offers)
        for id, frame, low, high in (
            ("snowmelt.melt_run_time", manual, 30, 1440),
            ("snowmelt.additional_melt_time", additional, 0, 360),
        ):
            s = offers[id]
            self.assertEqual(
                (s.unit, s.min, s.max, s.step, s.choices), ("min", low, high, 1, [])
            )
            self.assertFalse(
                s.accepts(low - 1) or s.accepts(high + 1) or s.accepts(30.5)
            )
            self.link.write_snowmelt_timer.return_value = self.unchanged(frame)
            self.assertEqual(await self.apply(s, high), "unchanged")
            timer, number = self.link.write_snowmelt_timer.await_args.args
            self.assertIs(timer.report, frame)
            self.assertEqual((timer.dependencies, number), ((app,), high))
        self.report("780003 7e04")
        s = self.settings()["snowmelt.storm_time"]
        self.assertEqual((s.block, s.baseline), (121, storm.message.payload.hex()))
        self.report("780003 7f04")  # Still enabled but not the reviewed Storm evidence.
        with self.assertRaises(ValueError):
            await self.apply(s, 90)
        self.assertEqual(self.link.write_snowmelt_timer.await_count, 2)
        self.report("740003 0000")
        self.report("750003 6901")
        self.report("790001 01")
        self.assertFalse(
            any(i.block in (116, 117, 121) for i in self.settings().values())
        )
        self.identify(108402, 1200)  # No model-only crossover to 671.
        self.report("d00001 00")
        self.report("750003 5a00")
        self.assertFalse(self.settings())

    async def test_setpoint_targets_only_for_reported_application_and_slot(
        self,
    ) -> None:
        for code in SetpointApplication:
            with self.subTest(app=code):
                self.identify(101102, 1142)
                self.report(f"260001 {code.value:02x}")
                block = code.target_block
                self.report(f"{block:02x}00cf fa05 fc05 0000 6207")
                secondary = self.report(f"{block + 1:02x}000c abcd fa05")
                offers = self.settings()
                prefix = "setpoint." + code.name.lower()
                self.assertEqual(
                    set(offers),
                    {
                        prefix + "." + s
                        for s in ("wake_occupied", "unoccupied_sleep", "sleep")
                    },
                )
                s = offers[prefix + ".sleep"]
                self.assertEqual(
                    (s.block, s.current, s.max, s.unit), (block + 1, 68, 104, "\u00b0F")
                )
                self.assertFalse(s.accepts(104.1) or s.accepts(67.99))
                self.link.write_setpoint_target.return_value = self.unchanged(secondary)
                await self.apply(s, 68)
                self.link.write_setpoint_target.assert_awaited_with(
                    1,
                    self.peer.path.address,
                    SetpointTargetChange(code, SetpointSlot.SLEEP, 20),
                    expected_report=secondary,
                    expected_identity=self.peer.identity,
                    preview=False,
                )
                self.feed.block_unanswered(self.peer, (block, None))
                with self.assertRaises(ValueError):
                    await self.apply(s, 68)
        self.identify(101101, 1141)
        self.report("260001 01")
        self.report("2a00ff d804 fa05 fa05 6207")
        self.report("2b000f fa05 fa05")
        offers = self.settings()
        self.assertEqual(set(offers), {"setpoint.hot_tub.wake_occupied"})
        s = offers["setpoint.hot_tub.wake_occupied"]
        self.assertEqual((s.specials[0].value, s.specials[0].label), (s.current, "Off"))
        self.assertFalse(s.accepts(0))
        self.report("260001 02")  # An old tub table is not a DHW target.
        self.assertFalse(self.settings())

    async def test_preferences_and_plant_monitors_are_not_generic_writers(self) -> None:
        for product, j in (
            (104103, 1206),
            (102304, 1182),
            (107201, 1234),
            (99202, 1128),
            (105102, 1222),
            (105801, 1226),
        ):
            self.identify(product, j)
            before = self.report("140003 0201aadeadbc")
            s = self.settings()["display.temperature_units"]
            self.assertEqual(
                s.model_dump()["choices"],
                [
                    {"value": 0, "label": "Fahrenheit"},
                    {"value": 1, "label": "Celsius"},
                ],
            )
            self.link.write_block.return_value = self.unchanged(before)
            await self.apply(s, 0)
            self.link.write_block.assert_awaited_with(
                1,
                Tn4BlockQuery(self.peer.path.address, 20),
                {NativeField.TEMPERATURE_UNITS: 0},
                expected_report=before,
                expected_identity=self.peer.identity,
                preview=False,
            )
        self.identify(104103, 1206)
        for payload in (
            "1400030201",
            "2400ff 0102030405060708",
            "25003f 010203040506",
            "430007 011234",
            "440007 811234",
            "4c0003 1234",
        ):
            self.report(payload)
        self.assertFalse(self.settings())
        self.identify(101102, 1142)
        self.report("140003 0201aadeadbc")
        self.assertFalse(self.settings())

    async def test_stored_scene_responses_do_not_announce_scenes(self) -> None:
        self.identify(101102, 1142)
        before = self.report("0e00fc 0708040502ff0101")
        offers = self.settings()
        self.assertEqual(
            set(offers),
            {
                "scene.1.response",
                "scene.4.response",
                "scene.5.response",
                "scene.8.response",
            },
        )
        s = offers["scene.4.response"]
        self.assertFalse(s.accepts(SceneResponse.SLEEP))
        self.link.write_block.return_value = self.unchanged(before)
        await self.apply(s, SceneResponse.AWAY)
        self.assertEqual(
            self.link.write_block.await_args.args[2], {NativeField.PERMANENT_SCENE_4: 4}
        )
        self.identify(105801, 1226)
        frame = self.report("0e0080 0908070605040301")
        self.assertFalse(self.settings())
        application = self.report("d00001 02")
        s = self.settings()["scene.away.participation"]
        self.assertEqual([c.label for c in s.choices], ["None", "Away"])
        self.link.write_snowmelt_scene_participation.return_value = self.unchanged(
            frame
        )
        await self.apply(s, 0)
        self.link.write_snowmelt_scene_participation.assert_awaited_once_with(
            1,
            self.peer.path.address,
            enabled=False,
            expected_report=frame,
            expected_application_report=application,
            expected_identity=self.peer.identity,
            preview=False,
        )
        self.link.write_block.assert_awaited_once()
        self.report("0e0084 0908070605040301")
        self.assertFalse(self.settings())
        self.identify(107201, 1234)
        self.report("0e0080 0908070605040301")  # 532 physical switch.
        self.assertFalse(self.settings())

    async def test_member_assignment_not_a_calendar_and_owner_edits_are_guarded(
        self,
    ) -> None:
        self.identify(105102, 1222)
        self.report("0f001f 060000010000")
        self.report("10007f 2a2a2a2a2a2a2a")
        self.assertEqual(set(self.settings()), {"schedule.heat.binding"})
        self.assertFalse(
            self.settings()["schedule.heat.binding"].accepts(ScheduleBinding.UNOCCUPIED)
        )
        setup = self.report("0f001f 010000010000")
        self.report("10007f 2a2a2a2a2a2a2a")  # Fresh under the new owner's format.
        s = self.settings()["schedule.heat.events"]
        self.assertTrue(s.accepts(DailyEvents.FOUR))
        self.link.configure_schedule.side_effect = lambda *a, **kw: ScheduleSetupResult(
            NativeWriteStatus.UNCHANGED, kw["expected_config"]
        )
        await self.apply(s, DailyEvents.FOUR)
        call = self.link.configure_schedule.await_args
        self.assertEqual(
            call.args[2], ScheduleSetupChange(daily_events=DailyEvents.FOUR)
        )
        self.assertIs(call.kwargs["expected_config"].setup, setup)
        time_id = "schedule.heat.zone.occupied.monday-to-sunday"
        s = self.settings()[time_id]
        self.assertEqual((s.current, s.unit), (420, "min"))
        self.assertIn("07:00", [c.label for c in s.choices])
        self.assertFalse(s.accepts(425))
        self.report("0f001f 010003010000")  # Same row, different grouping.
        with self.assertRaises(ValueError):
            await self.apply(s, 430)
        self.report("0f003f 010003010001")  # Supported RTC is preserved, not editable.
        self.assertIn("schedule.heat.events", self.settings())
        self.report("0f001f 010003010001")  # Unsupported nonzero positional byte.
        self.assertNotIn("schedule.heat.events", self.settings())

    async def test_correct_weekday_rotation_display_event_and_original_row(
        self,
    ) -> None:
        self.identify(105103, 1213, 5)  # Early 552 reports a rotated calendar.
        setup = self.report("0f001f 010003010000")
        before = self.report("10007f 002a0102030405")
        s = self.settings()["schedule.heat.zone.occupied.monday"]
        self.assertEqual(
            (s.block, s.current, s.baseline), (16, 420, before.message.payload.hex())
        )
        self.link.write_schedule_time.return_value = self.unchanged(before)
        await self.apply(s, 450)
        call = self.link.write_schedule_time.await_args
        self.assertEqual(
            call.args[2],
            ScheduleChange(ScheduleEvent.OCCUPIED, Day.MONDAY, time(7, 30)),
        )
        self.assertIs(call.kwargs["expected_report"], before)
        self.assertIs(call.kwargs["expected_config"].setup, setup)
        self.assertEqual(call.kwargs["expected_identity"], self.peer.identity)
        self.report("0f001f 010000010000")
        self.report("10007f 002a0102030405")
        self.assertFalse(any(s.block == 16 for s in self.settings().values()))

    async def test_timer_selectors_are_independent_and_no_ownership_edits(self) -> None:
        self.identify(101103, 1173)
        for block in range(0x38, 0x3C):
            self.report(f"{block:02x}00ff 79 01020304050607")
            self.report(f"{block:02x}00ff 7a 20212223242526")
        offers = self.settings()
        one = offers["schedule.system-2.master_2.occupied.monday"]
        two = offers["schedule.system-3.master_3.occupied.monday"]
        self.assertEqual((one.current, two.current), (10, 320))
        self.assertFalse(any(s.endswith(".binding") for s in offers))
        self.assertIn("schedule.system-2.events", offers)
        self.link.write_schedule_time.return_value = self.unchanged(
            self.peer.blocks[56, 2].frame
        )
        await self.apply(two, -1)
        call = self.link.write_schedule_time.await_args
        self.assertEqual(call.args[1].system, 3)
        self.assertIsNone(call.args[2].at)
        self.assertIs(call.kwargs["expected_report"], self.peer.blocks[56, 2].frame)
        self.report("3b00ff 5a 20212223242526")  # System 3 headers disagree.
        offers = self.settings()
        self.assertNotIn("schedule.system-3.events", offers)
        self.assertNotIn("schedule.system-3.master_3.unoccupied.monday", offers)
        self.assertIn(one.id, offers)

    async def test_schedule_format_dependencies_and_early_master_guard(self) -> None:
        self.identify(105102, 1222)
        self.report("0f001f 010003010000")  # Local, seven-day, two-event.
        self.report("10007f 10111213141516")
        self.assertNotIn(
            "schedule.heat.cycle", self.settings()
        )  # Would merge different times.
        self.report("10007f 10101010101010")
        s = self.settings()["schedule.heat.cycle"]
        self.report(
            "10007f 11111111111111"
        )  # Could still merge, but review was of different times.
        with self.assertRaises(ValueError):
            await self.apply(s, 0)
        self.link.configure_schedule.assert_not_awaited()
        self.identify(99202, 1128, 5)
        self.report("0f001f 020003010000")  # An early 545 rewrite can lose mastership.
        self.assertFalse(self.settings())
        self.identify(99202, 1128, 12)
        self.report("0f001f 020303010000")
        self.report("10007f 10101010101010")
        offers = self.settings()
        self.assertEqual(
            set(offers), {"schedule.heat.binding", "schedule.cool.binding"}
        )

    async def test_source_key_cache_readonly_identity_and_stale_owner(self) -> None:
        peer = self.identify(105801, 1226)
        app = self.report("d00001 01")
        frame = self.report("750003 5a00")
        key = 117, None
        s = self.settings()["snowmelt.additional_melt_time"]
        for bad in (
            replace(frame, port=2),
            replace(frame, rx_flags=RxFlag.LOCAL_ECHO),
            replace(
                frame,
                body=replace(frame.message, source=Tn4Address(0x12, 7)).to_bytes(),
            ),
            app,  # Correct peer but wrong block stored under this key.
        ):
            peer.blocks[key] = BlockSample(bad, 1)
            with self.assertRaises(ValueError):
                await self.apply(s, 60)
        peer.blocks[key] = BlockSample(frame, 1)
        for k in ((0, None), (0xD0, None), key):
            cached = peer.blocks[k].frame.message
            peer.cached_blocks[k] = replace(cached, source=Tn4Address(0x13, 8))
            self.assertFalse(self.settings())
            peer.cached_blocks[k] = replace(cached, payload=cached.payload + bytes(1))
            self.assertFalse(self.settings())
            del peer.cached_blocks[k]
            peer.unanswered[k] = True
            self.assertFalse(self.settings())
            del peer.unanswered[k]
        self.feed.frame_log = Mock(read_only=True)
        with self.assertRaisesRegex(ValueError, "read-only"):
            await self.apply(s, 60)
        self.feed.frame_log = None
        with self.assertRaises(ValueError):
            await self.apply(Setting.model_validate(s.model_dump()), 60)
        peer.identity = replace(peer.identity, z_number=4)
        self.assertFalse(self.settings())
        self.identify(105801, 1226)
        self.report("d00001 01")
        self.report("750003 5a00")
        with self.assertRaisesRegex(ValueError, "route changed"):
            await self.apply(s, 60)
        self.link.write_snowmelt_timer.assert_not_awaited()

    async def test_no_retry_or_synthetic_readback_after_uncertain_edit(self) -> None:
        self.identify(107201, 1234)
        frame = self.report("030005 010003")
        s = self.settings()["thermostat.mode"]
        self.assertEqual(s.choices[0].label, "Off")
        for status in (
            NativeWriteStatus.UNCONFIRMED,
            NativeWriteStatus.LINK_FAILED,
            NativeWriteStatus.BASELINE_CHANGED,
        ):
            self.link.write_thermostat_mode.return_value = NativeWriteResult(
                status, frame, frame.message
            )
            with self.assertRaisesRegex(RuntimeError, "no automatic retry"):
                await self.apply(s, 0)
        self.assertEqual(self.link.write_thermostat_mode.await_count, 3)
        self.assertIs(self.peer.blocks[3, None].frame, frame)
        self.assertEqual(s.baseline, self.settings()[s.id].baseline)

    async def test_foreign_or_lost_readback_is_not_confirmation(self) -> None:
        self.identify(107201, 1234)
        frame = self.report("030005 010003")
        s = self.settings()["thermostat.mode"]
        query = Tn4BlockQuery(self.peer.path.address, 3)
        for batch in (
            None,
            NativeBlockBatch(
                1, query, TxResult(1, TxStatus.ACK), (replace(frame, port=2),)
            ),
            NativeBlockBatch(
                1, query, TxResult(1, TxStatus.ACK), (frame,), capture_lost=True
            ),
        ):
            self.link.write_thermostat_mode.return_value = NativeWriteResult(
                NativeWriteStatus.CONFIRMED, frame, frame.message, readback=batch
            )
            with self.assertRaisesRegex(RuntimeError, "readback"):
                await self.apply(s, 0)
            self.assertIs(self.peer.blocks[3, None].frame, frame)
        self.assertEqual(self.link.write_thermostat_mode.await_count, 3)
