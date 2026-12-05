"""Controls for reported thermostat menu settings, scoped to one observed route."""

from __future__ import annotations

from functools import lru_cache
from typing import TypedDict

from tekmar_tn4 import (
    NativeWriteResult,
    ThermostatMode,
    Tn4Frame,
)
from tekmar_tn4.native_schedule import ScheduleConfiguration, schedule_configurations
from tekmar_tn4.native_target_edit import target_edit_available
from tekmar_tn4.protocol.tn4.payloads.climate import (
    MODE_BLOCKS,
    ThermostatConfiguration,
)
from tekmar_tn4.protocol.tn4.payloads.schedules import (
    SETUP_BLOCK,
    DailyEvents,
    ScheduleBinding,
    ScheduleCycle,
    ScheduleProfile,
)
from tekmar_tn4.protocol.tn4.payloads.sensors import SETUP, SensorSlot
from tekmar_tn4.protocol.tn4.payloads.thermostat import (
    FAN_SETUP,
    HUMIDITY_SETUP,
    TargetSlot,
    TargetTable,
    ThermostatTarget,
)
from tekmar_tn4.protocol.tn4.payloads.writes import BlockPatch, NativeField

from .feed import Feed
from .peers import Tn4Peer


class PageControl(TypedDict):
    setting: str
    baseline: str
    current: dict[str, float]
    choices: tuple[float, ...]
    labels: dict[int, str]
    unit: str


@lru_cache(maxsize=64)
def _choices(target: ThermostatTarget, model: str) -> tuple[float, ...]:
    low, high = target.bounds(model)
    step = target.step(model)
    choices = []
    for i in range(int(low / step), int(high / step) + 1):
        value = i * step
        try:
            target.encode_value(value, model)
        except ValueError:
            continue  # Some models support Off and a disjoint humidity range.
        choices.append(value)
    return tuple(choices)


def _can_patch(frame: Tn4Frame, field: NativeField, raw: int) -> bool:
    # A readable packed report is not necessarily a writable positional image.
    slots = frame.message.block_slots
    if slots is None:
        return False
    try:
        BlockPatch.from_fields(slots.header.block_id, {field: raw}).apply(
            slots.header.support_mask, slots.wire + slots.extension
        )
    except ValueError:
        return False
    return True


def _schedule(peer: Tn4Peer, frame: Tn4Frame) -> ScheduleConfiguration | None:
    ident = peer.blocks.get((0, None))
    if ident is None:
        return None
    profile = ScheduleProfile.from_identification(ident.frame.message.identity_block)
    return next(
        iter(schedule_configurations(profile, {(SETUP_BLOCK, None): frame})), None
    )


class PageSettings:
    def __init__(self, peer: Tn4Peer) -> None:
        self.peer = peer
        relevant = (
            *MODE_BLOCKS,
            FAN_SETUP,
            HUMIDITY_SETUP,
            SETUP,
            SensorSlot.EXTERNAL_1.block,
        )
        self.setup = {
            b: sample.frame.decoded
            for b in relevant
            if (sample := peer.blocks.get((b, None)))
            and (b, None) not in peer.unanswered
            and sample.frame.usable_for_state
            and sample.frame.message.block_slots is not None
        }

    def control(self, block: int, field: str | None) -> PageControl | None:
        peer = self.peer
        identity = peer.identity
        sample = peer.blocks.get((block, None))
        if (
            not identity
            or not (product := identity.product)
            or product.family != "thermostat"
            or not peer.path.node
            or not sample
            or not sample.frame.usable_for_state
            or (
                (cached := peer.cached_blocks.get((block, None))) is not None
                and cached.payload != sample.frame.message.payload
            )
            or (block, None) in peer.unanswered
            or (0, None) in peer.unanswered
        ):
            return None
        frame = sample.frame
        current: dict[str, float] = {}
        labels: dict[int, str] = {}
        unit = ""
        if field is None:
            target = ThermostatTarget(block)
            if not target_edit_available(
                product, identity.z_number, target, self.setup
            ):
                return None
            setting = target.name.lower()
            choices = _choices(target, product.model)
            table = TargetTable.from_report(product.model, target, frame.decoded)
            limit = target.physical_value(table.maximum_raw, product.model)
            if limit is not None:
                choices = tuple(v for v in choices if v <= limit)
            unit = "°C" if target.temperature else "%"
            if not target.temperature:
                labels[0] = "Auto" if target is ThermostatTarget.FAN else "Off"
            for slot in TargetSlot:
                value, raw = table.value(slot), table.raw(slot)
                if (
                    value in choices
                    and value is not None
                    and raw is not None
                    and _can_patch(frame, NativeField[slot.name], raw)
                ):
                    current[slot.name.capitalize()] = value
        elif field == "mode_setting_name":
            config = ThermostatConfiguration.from_blocks(
                product, identity.z_number, self.setup
            )
            if config.mode is None or not _can_patch(
                frame, NativeField.MODE_SETTING, config.mode
            ):
                return None
            setting = "mode"
            labels = {
                m.value: m.name.capitalize()
                for m in ThermostatMode
                if config.offers(m) is True
            }
            choices = tuple(labels)
            current[""] = config.mode
            labels.setdefault(config.mode, config.mode.name.capitalize())
        elif (
            block == SETUP_BLOCK
            and (cfg := _schedule(peer, frame))
            and cfg.binding is not None
        ):
            # These three controls are the documented 553 heating schedule page.
            if product.model != "553":
                return None
            if field == "heating_schedule_id_name":
                setting, wire, selected = (
                    "schedule",
                    NativeField.HEATING_SCHEDULE_ID,
                    int(cfg.binding),
                )
                labels = {
                    v.value: v.name.replace("_", " ").capitalize()
                    for v in ScheduleBinding
                    if v is not ScheduleBinding.UNOCCUPIED
                }
            elif (
                field == "daily_event_count"
                and cfg.binding.owns_table
                and cfg.daily_events in (DailyEvents.TWO, DailyEvents.FOUR)
            ):
                setting, wire, selected = (
                    "events",
                    NativeField.NUM_DAILY_EVENTS,
                    int(cfg.daily_events),
                )
                labels = {DailyEvents.TWO: "2", DailyEvents.FOUR: "4"}
            elif (
                field == "schedule_cycling_rate_name"
                and cfg.binding.owns_table
                and cfg.cycle in (ScheduleCycle.DAILY, ScheduleCycle.SEVEN_DAY)
            ):
                setting, wire, selected = (
                    "cycle",
                    NativeField.SCHEDULE_CYCLING_RATE,
                    int(cfg.cycle),
                )
                labels = {
                    ScheduleCycle.DAILY: "24 hour",
                    ScheduleCycle.SEVEN_DAY: "7 day",
                }
            else:
                return None
            if selected not in labels or not _can_patch(frame, wire, selected):
                return None
            choices = tuple(labels)
            current[""] = selected
        else:
            return None
        if not current or not any(
            v != base for base in current.values() for v in choices
        ):
            return None
        return PageControl(
            setting=setting,
            current=current,
            choices=choices,
            labels=labels,
            unit=unit,
            baseline=frame.message.payload.hex(),
        )


def _remember_result(feed: Feed, peer: Tn4Peer, result: NativeWriteResult) -> None:
    feed.remember_block(peer, result.before)
    batch = result.readback
    if (
        batch
        and not batch.capture_lost
        and batch.tx_result
        and batch.tx_result.completed_frame
        and batch.reports
    ):
        feed.remember_block(peer, batch.require_report())
