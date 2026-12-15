"""Editable stored settings evidenced by one end device's own block reports.

This is not a list of every field with a known update encoding. In particular,
the plant exchange/setup octets have no verified per-model adjustment domains.
Status, counter resets, scene selection and melt/group activation are not settings.
"""

from __future__ import annotations

import math
from calendar import Day
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import time
from fractions import Fraction
from functools import lru_cache
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from tekmar_tn4 import (
    BridgeManagement,
    DailyEvents,
    DeviceIdentity,
    NativeField,
    NativeScene,
    NativeWeeklySchedule,
    NativeWriteResult,
    NativeWriteStatus,
    SceneResponse,
    SceneSetup,
    ScheduleBinding,
    ScheduleChange,
    ScheduleChannel,
    ScheduleConfiguration,
    ScheduleCycle,
    ScheduleEvent,
    ScheduleProfile,
    ScheduleSetupChange,
    ScheduleSetupResult,
    SetpointApplication,
    SetpointSlot,
    SetpointTargetChange,
    SnowmeltApplication,
    SnowmeltBlock,
    SnowmeltSetpoint,
    SnowmeltTimerSetting,
    TargetSlot,
    ThermostatMode,
    ThermostatTarget,
    ThermostatTargetChange,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Path,
    WeeklyEvent,
    WritableBlock,
    settings_for_report,
    snowmelt_scene_participation,
    target_setup_block,
)
from tekmar_tn4.native_scene import scene_response_fields
from tekmar_tn4.native_schedule import schedule_binding_field, schedules_from_reports
from tekmar_tn4.native_setpoint import SetpointBook
from tekmar_tn4.native_snowmelt import SnowmeltConfiguration
from tekmar_tn4.protocol.tn4 import BlockKey
from tekmar_tn4.protocol.tn4.message import schedule_slot, schedule_time
from tekmar_tn4.protocol.tn4.payloads.climate import HEATING_SETUP
from tekmar_tn4.protocol.tn4.payloads.layouts import SNOW_SLAB_TARGETS
from tekmar_tn4.protocol.tn4.payloads.schedules import SETUP_BLOCK
from tekmar_tn4.protocol.tn4.payloads.writes import BlockPatch
from tekmar_tn4.units import celsius_to_fahrenheit, fahrenheit_to_celsius

from .feed import Feed
from .page_settings import PageSettings, _remember_result
from .peers import Tn4Peer

type Number = int | float
type _Editor = (
    NativeField
    | NativeScene
    | TargetSlot
    | SnowmeltApplication
    | SnowmeltTimerSetting
    | tuple[SetpointApplication, SetpointSlot]
    | tuple[ScheduleConfiguration, NativeField]
    | tuple[ScheduleConfiguration, ScheduleEvent, Day]
)

_F = "\N{DEGREE SIGN}F"
# Presentation-only option for Off on positive Fahrenheit scales, or Disabled
# for a calendar time. It is never passed to a temperature or time encoder.
_OFF = -1


class Choice(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, allow_inf_nan=False)
    value: Number
    label: str


@dataclass(frozen=True, slots=True)
class _Review:
    id: str
    owner: UUID
    path: Tn4Path
    identity: DeviceIdentity
    frame: Tn4Frame
    editor: _Editor
    dependencies: tuple[Tn4Frame, ...]

    def still_matches(self, other: _Review) -> bool:
        # A repeated identical report is valid; a new owner of the route is not.
        return (
            self.id == other.id
            and self.owner == other.owner
            and self.path == other.path
            and self.identity == other.identity
            and self.frame.same_block_report(other.frame)
            and len(self.dependencies) == len(other.dependencies)
            and all(
                a.same_block_report(b)
                for a, b in zip(self.dependencies, other.dependencies, strict=True)
            )
        )


class Setting(BaseModel):
    """Only the public presentation fields serialize; writes use a reviewed offer."""

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )
    id: str
    label: str
    group: str
    description: str
    block: int
    current: Number
    unit: str
    baseline: str
    choices: list[Choice] = Field(default_factory=list)
    specials: list[Choice] = Field(default_factory=list, exclude_if=lambda v: not v)
    min: Number | None = Field(default=None, exclude_if=lambda v: v is None)
    max: Number | None = Field(default=None, exclude_if=lambda v: v is None)
    step: Number | None = Field(default=None, exclude_if=lambda v: v is None)
    _review: _Review | None = PrivateAttr(default=None)

    def accepts(self, value: object) -> bool:
        """Validate a JSON number without coercing strings, booleans or wire codes."""
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        if isinstance(value, float) and not math.isfinite(value):
            return False
        if self.choices:
            return any(value == c.value for c in self.choices)
        if any(value == c.value for c in self.specials):
            return True
        if self.min is None or self.max is None or not self.min <= value <= self.max:
            return False
        if self.step is None or self.step <= 0:
            return False
        # Compare the decimal UI grid, not a modulo of binary floats.
        return (Fraction(str(value)) - Fraction(str(self.min))) % Fraction(
            str(self.step)
        ) == 0


@dataclass(frozen=True, slots=True)
class _Range:
    low: Number
    high: Number
    step: Number
    special: Choice | None = None


type _Domain = list[Choice] | _Range


def _choices(pairs: Iterable[tuple[Number, str]]) -> list[Choice]:
    return [Choice(value=v, label=label) for v, label in pairs]


def _name(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _target_in_f(
    celsius: float | None, off: bool, bounds_f: tuple[float, float], supports_off: bool
) -> tuple[Number, _Domain] | None:
    # degH has a uniform 0.1 Fahrenheit grid, not a 0.1 Celsius grid.
    low, high = bounds_f
    if off and supports_off:
        current: Number = _OFF
    elif (
        celsius is not None
        and low <= (f := round(celsius_to_fahrenheit(celsius), 1)) <= high
    ):
        current = f
    else:
        return None
    domain = _Range(
        low, high, 0.1, Choice(value=_OFF, label="Off") if supports_off else None
    )
    return current, domain


def _observed(peer: Tn4Peer) -> dict[BlockKey, Tn4Frame]:
    reports = {}
    for key, sample in peer.blocks.items():
        frame = sample.frame
        slots = frame.message.block_slots
        if (
            key in peer.unanswered
            or not frame.usable_for_state
            or frame.port != peer.path.port
            or slots is None
            or not slots.header.identifiable
            or slots.header.key != key
        ):
            continue
        query = Tn4BlockQuery(peer.path.address, *key)
        if not query.matches(frame.message):
            continue
        cached = peer.cached_blocks.get(key)
        if cached is not None and (
            not query.matches(cached) or cached.payload != frame.message.payload
        ):
            continue
        reports[key] = frame
    return reports


class _Catalog:
    def __init__(
        self, peer: Tn4Peer, identity: DeviceIdentity, reports: dict[BlockKey, Tn4Frame]
    ) -> None:
        self.peer = peer
        self.identity = identity
        self.reports = reports
        self.unusable = (peer.block_keys | peer.unanswered.keys()) - reports.keys()
        self.fields = {
            key: settings_for_report(key[0], report, identity)
            for key, report in reports.items()
            if key[0] in WritableBlock
        }
        self.items: list[Setting] = []

    def add(
        self,
        key: BlockKey,
        editor: _Editor,
        id: str,
        label: str,
        group: str,
        description: str,
        current: Number,
        unit: str,
        domain: _Domain,
        *dependencies: Tn4Frame,
    ) -> None:
        frame = self.reports[key]
        choices: list[Choice] = []
        specials: list[Choice] = []
        low: Number | None = None
        high: Number | None = None
        step: Number | None = None
        if isinstance(domain, list):
            if len(domain) < 2:
                return
            choices = domain
        else:
            low, high, step = domain.low, domain.high, domain.step
            if domain.special is not None:
                specials.append(domain.special)
            if low > high or (low == high and not specials):
                return
        setting = Setting(
            id=id,
            label=label,
            group=group,
            description=description,
            block=int(key[0]),
            current=current,
            unit=unit,
            baseline=frame.message.payload.hex(),
            choices=choices,
            specials=specials,
            min=low,
            max=high,
            step=step,
        )
        if not setting.accepts(current):
            return
        setting._review = _Review(
            id,
            self.peer.owner,
            self.peer.path,
            self.identity,
            frame,
            editor,
            dependencies,
        )
        self.items.append(setting)

    def thermostat(self) -> None:
        # PageSettings supplies the model/revision-specific physical choices and
        # prerequisites. Feed only corroborated reports into its equipment setup.
        page = PageSettings(
            replace(
                self.peer, blocks={key: self.peer.blocks[key] for key in self.reports}
            )
        )
        product = self.identity.product
        if product is None:
            return
        for block in (HEATING_SETUP, *ThermostatTarget):
            key = block, None
            fields = self.fields.get(key)
            if not fields:
                continue
            mode = block == HEATING_SETUP
            control = page.control(block, "mode_setting_name" if mode else None)
            if not control:
                continue
            if mode:
                required = {
                    b for m in ThermostatMode for b in m.setup_dependencies(product)
                }
            else:
                setup_block = target_setup_block(product, ThermostatTarget(block))
                required = set() if setup_block is None else {setup_block}
            dependencies = [
                self.reports[b, None]
                for b in sorted(required)
                if (b, None) in self.reports
            ]
            values, labels, unit = (
                control["choices"],
                control["labels"],
                control["unit"],
            )
            domain: _Domain
            special = (
                Choice(value=0, label=labels[0])
                if not mode and 0 in labels and len(values) > 32
                else None
            )
            numeric = tuple(v for v in values if special is None or v != special.value)
            if (
                (not labels or special)
                and len(numeric) > 1
                and all(
                    b - a == numeric[1] - numeric[0]
                    for a, b in zip(numeric[:-1], numeric[1:], strict=True)
                )
            ):
                domain = _Range(
                    numeric[0], numeric[-1], numeric[1] - numeric[0], special
                )
            else:
                domain = _choices(
                    (v, labels.get(int(v), f"{v:g} {unit}".strip())) for v in values
                )
            for period, current in control["current"].items():
                field = (
                    NativeField.MODE_SETTING if mode else NativeField[period.upper()]
                )
                if field not in fields:
                    continue
                if mode:
                    self.add(
                        key,
                        field,
                        "thermostat.mode",
                        "Operating mode",
                        "Thermostat",
                        "Allowed thermostat operating mode.",
                        current,
                        unit,
                        domain,
                        *dependencies,
                    )
                else:
                    target = ThermostatTarget(block)
                    label = {
                        ThermostatTarget.HEAT: "Room heating",
                        ThermostatTarget.COOL: "Room cooling",
                        ThermostatTarget.FLOOR: "Floor heating",
                        ThermostatTarget.FAN: "Fan run time",
                        ThermostatTarget.HUMIDIFY: "Minimum humidity",
                        ThermostatTarget.DEHUMIDIFY: "Maximum humidity",
                    }[target]
                    self.add(
                        key,
                        TargetSlot[period.upper()],
                        f"thermostat.{target.name.lower()}.{period.lower()}",
                        f"{label}: {period}",
                        "Thermostat",
                        f"Stored {label.lower()} target for the {period.lower()} period.",
                        current,
                        unit,
                        domain,
                        *dependencies,
                    )

    def snowmelt(self, app: SnowmeltApplication) -> None:
        application = self.reports[SnowmeltBlock.APPLICATION_MODE, None]
        for block in SNOW_SLAB_TARGETS:
            key = block, None
            if NativeField.SLAB_TARGET not in self.fields.get(key, {}):
                continue
            target = SnowmeltSetpoint.from_frame(self.reports[key])
            value = _target_in_f(
                target.celsius,
                target.is_off,
                target.bounds_fahrenheit,
                target.supports_off,
            )
            if value is not None:
                label = _name(block.name).replace("setpoint", "slab target")
                self.add(
                    key,
                    app,
                    f"snowmelt.{block.name.lower()}",
                    label,
                    "Snowmelt",
                    "Stored slab temperature; changing it does not start an operation.",
                    value[0],
                    _F,
                    value[1],
                    application,
                )
        for block, label, description in (
            (
                SnowmeltBlock.MELT_RUN_TIME,
                "Manual melt run time",
                "Duration used when a melt is started manually.",
            ),
            (
                SnowmeltBlock.ADDITIONAL_MELT_TIME,
                "Additional melt time",
                "Extra drying time after automatic or tracked melting.",
            ),
            (
                SnowmeltBlock.STORM_TIME,
                "Storm run time",
                "Duration of slab preheating when Storm is started.",
            ),
        ):
            key = block, None
            if (frame := self.reports.get(key)) is None or not self.fields.get(key):
                continue
            timer = SnowmeltTimerSetting.from_reports(
                block, frame, self.identity, self.reports
            )
            if timer:
                self.add(
                    key,
                    timer,
                    f"snowmelt.{block.name.lower()}",
                    label,
                    "Snowmelt",
                    description,
                    timer.minutes,
                    "min",
                    _Range(*timer.bounds_minutes, 1),
                    *timer.dependencies,
                )

    def setpoints(self) -> None:
        book = SetpointBook(
            reports={b: frame for (b, s), frame in self.reports.items() if s is None}
        )
        device = book.snapshot(self.peer.path, self.identity)
        if device is None or (app := device.assignment.application) is None:
            return
        primary = self.reports.get((app.target_block, None))
        if primary is None:
            return  # A secondary row alone cannot establish the primary maximum.
        for slot in SetpointSlot:
            key = app.target_block + int(slot.secondary), None
            target = device.writable_target(slot)
            if (
                not target
                or slot.value not in self.fields.get(key, {})
                or target.bounds_celsius is None
            ):
                continue
            low, high = target.bounds_celsius
            value = _target_in_f(
                target.celsius,
                target.is_off,
                (
                    round(celsius_to_fahrenheit(low), 1),
                    round(celsius_to_fahrenheit(high), 1),
                ),
                target.supports_off,
            )
            if value is not None:
                label = _name(slot.name).replace(" ", " / ")
                group = {
                    SetpointApplication.DHW: "DHW",
                    SetpointApplication.SETPOINT_ON_OFF: "On/off setpoint",
                    SetpointApplication.SETPOINT_PWM: "PWM setpoint",
                }.get(app, _name(app.name))
                self.add(
                    key,
                    (app, slot),
                    f"setpoint.{app.name.lower()}.{slot.name.lower()}",
                    f"{label} target",
                    group,
                    "Stored target for the configured application, not its live demand.",
                    value[0],
                    _F,
                    value[1],
                    self.reports[WritableBlock.APPLICATION_SETUP, None],
                    primary,
                )

    def scenes(self, family: str) -> None:
        key = WritableBlock.SCENE_SETUP, None
        if not (fields := self.fields.get(key)) or self.peer.model == "161":
            return
        setup = SceneSetup(self.reports[key])
        if self.peer.model == "654":
            field = NativeField.SCENES_ENABLED
            application = self.reports[SnowmeltBlock.APPLICATION_MODE, None]
            enabled = snowmelt_scene_participation(
                self.reports[key], self.identity, application
            )
            if enabled is not None:
                self.add(
                    key,
                    field,
                    "scene.away.participation",
                    "Away scene response",
                    "Scenes",
                    "Whether this snowmelt control participates in the Away scene.",
                    int(enabled),
                    "",
                    _choices(((0, "None"), (1, "Away"))),
                    application,
                )
            return
        # An enabled flag can report a physical DIP switch. Participation,
        # away/hold durations and fixed responses are not response selectors.
        responses = (
            (
                SceneResponse.UNOCCUPIED,
                SceneResponse.OCCUPIED,
                SceneResponse.AWAY,
                SceneResponse.SCHEDULE,
            )
            if family in ("snowmelt_control", "setpoint_control")
            else tuple(SceneResponse)
        )
        domain = _choices((r.value, _name(r.name)) for r in responses)
        context = (
            (self.reports[SnowmeltBlock.APPLICATION_MODE, None],)
            if family == "snowmelt_control"
            else ()
        )
        for scene in NativeScene:
            current = setup.configured_response(scene)
            if (
                not isinstance(current, SceneResponse)
                or not scene_response_fields(scene, current).keys() <= fields.keys()
            ):
                continue
            self.add(
                key,
                scene,
                f"scene.{scene.value}.response",
                f"Scene {scene.value} response",
                "Scenes",
                "Stored response on this device; does not select the system scene.",
                current.value,
                "",
                domain,
                *context,
            )

    def preferences(self) -> None:
        key = WritableBlock.PREFERENCES, None
        field = NativeField.TEMPERATURE_UNITS
        current = self.fields.get(key, {}).get(field)
        if current is not None:
            self.add(
                key,
                field,
                "display.temperature_units",
                "Temperature units",
                "Display",
                "Temperature scale on this device's display.",
                current,
                "",
                _choices(((0, "Fahrenheit"), (1, "Celsius"))),
            )

    def _format_supported(
        self,
        cfg: ScheduleConfiguration,
        cycle: ScheduleCycle,
        events: DailyEvents,
    ) -> bool:
        """A format change must not merge conflicting times or activate unknown ones."""
        for event in events.events:
            query = cfg.target.query(event)
            key = query.block_id, query.selector
            if key in self.unusable:
                return False
            frame = self.reports.get(key)
            if frame is None:
                # The semantic writer reads all resulting rows before any update.
                # Do not advertise a table for an unevidenced, member-only model.
                if (
                    not cfg.profile.product
                    or query.block_id not in cfg.profile.product.candidate_blocks
                ):
                    return False
                continue
            if not cfg.header_matches(frame):
                return False
            try:
                days = WeeklyEvent.from_frame(frame, profile=cfg.profile).days
            except ValueError:
                return False
            if any(day > schedule_slot(None) for day in days) or any(
                days[d] != days[other] for d in Day for other in cycle.days_for(d)
            ):
                return False
        return True

    def schedules(self, profile: ScheduleProfile) -> None:
        weeks = [
            week
            for week in schedules_from_reports(profile, self.reports)
            if week.config.binding is not None
            and not (
                week.config.target.channel is ScheduleChannel.COOL
                and profile.shares_heating_schedule
            )
        ]
        for week in weeks:
            cfg = week.config
            binding = cfg.binding
            if binding is None:
                continue
            indexed = cfg.target.system is not None
            queries = tuple(cfg.target.query(event) for event in ScheduleEvent)
            row_keys = tuple((q.block_id, q.selector) for q in queries)
            row_reports = tuple(self.reports[k] for k in row_keys if k in self.reports)
            if indexed and any(not cfg.header_matches(f) for f in row_reports):
                continue
            app_key = (SnowmeltBlock.APPLICATION_MODE, None)
            context = (
                (self.reports[app_key],)
                if profile.product and profile.product.family == "snowmelt_control"
                else ()
            )
            setup = cfg.target.query(ScheduleEvent.WAKE)
            key = (setup.block_id, setup.selector) if indexed else (SETUP_BLOCK, None)
            scope = (
                f"system-{cfg.target.system}" if indexed else cfg.target.channel.value
            )
            prefix = f"schedule.{scope}"
            group = (
                f"System {cfg.target.system} schedule"
                if indexed
                else (
                    "Schedule"
                    if profile.shares_heating_schedule
                    else f"{scope.capitalize()} schedule"
                )
            )
            limited = self.peer.model in ("553", "654")
            binding_field = schedule_binding_field(
                cfg.target, profile, cfg.setup.decoded
            )
            if not indexed:
                bindings = (
                    (v, _name(v.name))
                    for v in ScheduleBinding
                    if not (limited and v is ScheduleBinding.UNOCCUPIED)
                    and not (
                        v.owns_table
                        and not binding.owns_table
                        and not (
                            cfg.cycle is not None
                            and cfg.daily_events in (DailyEvents.TWO, DailyEvents.FOUR)
                            and self._format_supported(cfg, cfg.cycle, cfg.daily_events)
                        )
                    )
                )
                self.schedule_option(
                    key,
                    cfg,
                    binding_field,
                    prefix + ".binding",
                    "Assignment",
                    group,
                    "Schedule used by this device.",
                    binding,
                    bindings,
                    *context,
                    *row_reports,
                )
            # Heat/cool assignments are separate but the stored calendar is not.
            # Never attribute the shared rows or format to one of two claiming owners.
            if (
                not binding.owns_table
                or sum(
                    1
                    for w in weeks
                    if w.config.target.system == cfg.target.system
                    and w.config.binding is not None
                    and w.config.binding.owns_table
                )
                != 1
            ):
                continue
            if cfg.cycle is None or cfg.daily_events not in (
                DailyEvents.TWO,
                DailyEvents.FOUR,
            ):
                continue
            if limited and cfg.cycle not in (
                ScheduleCycle.DAILY,
                ScheduleCycle.SEVEN_DAY,
            ):
                continue
            # A 033 format edit changes all four row headers, even inactive rows.
            # Never offer it on the strength of just one timer row.
            format_ready = not indexed or all(
                (report := self.reports.get((q.block_id, q.selector))) is not None
                and cfg.header_matches(report)
                and {NativeField.SCHEDULE_CYCLING_RATE, NativeField.NUM_DAILY_EVENTS}
                <= self.fields.get((q.block_id, q.selector), {}).keys()
                for q in (cfg.target.query(e) for e in ScheduleEvent)
            )
            if format_ready:
                cycles = {
                    ScheduleCycle.DAILY: "24 hour",
                    ScheduleCycle.FIVE_TWO: "5-2 day",
                    ScheduleCycle.FIVE_ONE_ONE: "5-1-1 day",
                    ScheduleCycle.SEVEN_DAY: "7 day",
                }
                self.schedule_option(
                    key,
                    cfg,
                    NativeField.SCHEDULE_CYCLING_RATE,
                    prefix + ".cycle",
                    "Repeat cycle",
                    group,
                    "Grouping of weekdays for the owned schedule.",
                    cfg.cycle,
                    (
                        (v, label)
                        for v, label in cycles.items()
                        if (
                            not limited
                            or v in (ScheduleCycle.DAILY, ScheduleCycle.SEVEN_DAY)
                        )
                        and (
                            v == cfg.cycle
                            or self._format_supported(cfg, v, cfg.daily_events)
                        )
                    ),
                    *context,
                    *row_reports,
                )
                self.schedule_option(
                    key,
                    cfg,
                    NativeField.NUM_DAILY_EVENTS,
                    prefix + ".events",
                    "Daily events",
                    group,
                    "Number of events in the owned schedule.",
                    cfg.daily_events,
                    (
                        (v, label)
                        for v, label in (
                            (DailyEvents.TWO, "2 events"),
                            (DailyEvents.FOUR, "4 events"),
                        )
                        if v == cfg.daily_events
                        or self._format_supported(cfg, cfg.cycle, v)
                    ),
                    *context,
                    *row_reports,
                )
            self.schedule_times(
                week, f"{prefix}.{binding.name.lower()}", group, *context
            )

    def schedule_option(
        self,
        key: BlockKey,
        cfg: ScheduleConfiguration,
        field: NativeField,
        id: str,
        label: str,
        group: str,
        description: str,
        current: int,
        options: Iterable[tuple[int, str]],
        *dependencies: Tn4Frame,
    ) -> None:
        fields = self.fields.get(key, {})
        slots = cfg.setup.message.block_slots
        if slots is None or field not in fields:
            return
        choices = []
        for value, name in options:
            changes = {field: value}
            if cfg.target.system is None:
                # configure_schedule preserves other supported setup fields. Ask
                # the actual writer profile about each candidate (early 545/546).
                binding = schedule_binding_field(
                    cfg.target, cfg.profile, cfg.setup.decoded
                )
                for sibling in (
                    binding,
                    NativeField.NUM_DAILY_EVENTS,
                    NativeField.SCHEDULE_CYCLING_RATE,
                ):
                    if sibling in fields:
                        changes.setdefault(sibling, fields[sibling])
            try:
                BlockPatch.from_fields(key[0], changes).for_schedule(cfg.profile).apply(
                    slots.header.support_mask, slots.wire + slots.extension
                )
            except ValueError:
                continue
            choices.append(Choice(value=value, label=name))
        self.add(
            key,
            (cfg, field),
            id,
            label,
            group,
            description,
            current,
            "",
            choices,
            *dependencies,
        )

    def schedule_times(
        self, week: NativeWeeklySchedule, prefix: str, group: str, *context: Tn4Frame
    ) -> None:
        cfg = week.config
        cycle = cfg.cycle
        if cycle is None:
            return
        for row in week.rows:
            if not row.matching_header or row.report is None:
                continue
            key = row.query.block_id, row.query.selector
            fields = self.fields.get(key, {})
            for day in Day:
                days = cycle.days_for(day)
                if day != days[0]:
                    continue
                raw = row.days[day]
                if (
                    raw is None
                    or not 0 <= raw <= schedule_slot(None)
                    or not all(
                        fields.get(NativeField[Day(d).name]) == raw
                        and row.days[d] == raw
                        for d in days
                    )
                ):
                    continue
                clock = row.time_on(day)
                current = _OFF if clock is None else clock.hour * 60 + clock.minute
                day_label = day.name.capitalize()
                if len(days) > 1:
                    day_label += " to " + Day(days[-1]).name.capitalize()
                event = row.display_event
                self.add(
                    key,
                    (cfg, event, day),
                    f"{prefix}.{event.name.lower()}.{day_label.lower().replace(' ', '-')}",
                    f"{_name(event.name)}: {day_label}",
                    group,
                    f"Local start time for {_name(event.name).lower()} on {day_label}; Disabled skips it.",
                    current,
                    "min",
                    _time_choices(),
                    cfg.setup,
                    *context,
                )


@lru_cache(maxsize=1)
def _time_choices() -> list[Choice]:
    choices = [Choice(value=_OFF, label="Disabled")]
    for slot in range(schedule_slot(None)):
        if (at := schedule_time(slot)) is not None:
            choices.append(
                Choice(value=at.hour * 60 + at.minute, label=at.strftime("%H:%M"))
            )
    return choices


def inspect_settings(peer: Tn4Peer) -> list[Setting]:
    """Inspect last corroborated reports, without discovery, I/O or changing state."""
    identity = peer.identity
    if not peer.path.node or identity is None or (product := identity.product) is None:
        return []
    reports = _observed(peer)
    ident = reports.get((0, None))
    if (
        not ident
        or DeviceIdentity.from_report(ident.message.identity_block) != identity
    ):
        return []
    catalog = _Catalog(peer, identity, reports)
    catalog.preferences()
    if product.family == "thermostat":
        catalog.thermostat()
    elif product.family == "snowmelt_control":
        app = SnowmeltConfiguration.from_blocks(reports).application
        if app is None or not app.control_writes_supported:
            return catalog.items
        catalog.snowmelt(app)
    elif product.family == "setpoint_control":
        catalog.setpoints()
    if product.family in ("thermostat", "snowmelt_control", "setpoint_control"):
        catalog.scenes(product.family)
    catalog.schedules(ScheduleProfile.from_identification(ident.message.identity_block))
    return catalog.items


async def _write(
    link: BridgeManagement, review: _Review, value: Number
) -> NativeWriteResult | ScheduleSetupResult:
    frame, identity, path = review.frame, review.identity, review.path
    slots = frame.message.block_slots
    if slots is None:
        raise ValueError("Missing setting report")
    block, selector = slots.header.key
    editor = review.editor
    match editor:
        case NativeField.MODE_SETTING:
            return await link.write_thermostat_mode(
                path.port,
                path.address,
                ThermostatMode(int(value)),
                expected_report=frame,
                expected_identity=identity,
                preview=False,
            )
        case TargetSlot() as slot:
            return await link.write_thermostat_target(
                path.port,
                path.address,
                ThermostatTargetChange(ThermostatTarget(block), slot, value),
                expected_report=frame,
                expected_identity=identity,
                preview=False,
            )
        case SnowmeltTimerSetting() as timer:
            return await link.write_snowmelt_timer(timer, int(value), preview=False)
        case SnowmeltApplication() as app:
            return await link.write_snowmelt_setpoint(
                path.port,
                path.address,
                SnowmeltBlock(block),
                None if value == _OFF else fahrenheit_to_celsius(value),
                expected_application=app,
                expected_report=frame,
                expected_identity=identity,
                preview=False,
            )
        case (SetpointApplication() as application, SetpointSlot() as target_slot):
            celsius = (
                None
                if application is SetpointApplication.HOT_TUB and value == _OFF
                else fahrenheit_to_celsius(value)
            )
            return await link.write_setpoint_target(
                path.port,
                path.address,
                SetpointTargetChange(application, target_slot, celsius),
                expected_report=frame,
                expected_identity=identity,
                preview=False,
            )
        case (ScheduleConfiguration() as cfg, ScheduleEvent() as event, Day() as day):
            at = None if value == _OFF else time(*divmod(int(value), 60))
            return await link.write_schedule_time(
                path.port,
                cfg.target,
                ScheduleChange(event, day, at),
                expected_config=cfg,
                expected_report=frame,
                expected_identity=identity,
                preview=False,
            )
        case (ScheduleConfiguration() as cfg, NativeField() as field):
            if field is NativeField.SCHEDULE_CYCLING_RATE:
                change = ScheduleSetupChange(cycle=ScheduleCycle(int(value)))
            elif field is NativeField.NUM_DAILY_EVENTS:
                change = ScheduleSetupChange(daily_events=DailyEvents(int(value)))
            else:
                change = ScheduleSetupChange(binding=ScheduleBinding(int(value)))
            return await link.configure_schedule(
                path.port,
                cfg.target,
                change,
                expected_config=cfg,
                expected_identity=identity,
                preview=False,
            )
        case NativeScene() as scene:
            fields = scene_response_fields(scene, SceneResponse(int(value)))
        case NativeField.SCENES_ENABLED:
            (application_report,) = review.dependencies
            return await link.write_snowmelt_scene_participation(
                path.port,
                path.address,
                enabled=bool(value),
                expected_identity=identity,
                expected_report=frame,
                expected_application_report=application_report,
                preview=False,
            )
        case NativeField.TEMPERATURE_UNITS:
            fields = {NativeField.TEMPERATURE_UNITS: int(value)}
        case _:
            raise ValueError("No setting writer")
    return await link.write_block(
        path.port,
        Tn4BlockQuery(path.address, block, selector),
        fields,
        expected_report=frame,
        expected_identity=identity,
        preview=False,
    )


def _record_step(feed: Feed, peer: Tn4Peer, step: NativeWriteResult) -> None:
    before = step.before
    slots = before.message.block_slots
    if (
        slots is None
        or not slots.header.identifiable
        or not before.usable_for_state
        or before.port != peer.path.port
    ):
        raise RuntimeError("Unusable setting report; no automatic retry")
    query = Tn4BlockQuery(peer.path.address, *slots.header.key)
    if not query.matches(before.message):
        raise RuntimeError(
            "Setting report belongs to a different device; no automatic retry"
        )
    batch = step.readback
    if batch and (
        batch.port != peer.path.port
        or any(
            not f.usable_for_state
            or f.port != peer.path.port
            or not query.matches(f.message)
            for f in batch.reports
        )
    ):
        raise RuntimeError(
            "Setting readback does not match the selected route or block; no automatic retry"
        )
    if step.status is NativeWriteStatus.CONFIRMED and (
        not batch
        or batch.capture_lost
        or not batch.tx_result
        or not batch.tx_result.completed_frame
        or len(batch.reports) != 1
    ):
        raise RuntimeError("No verified setting readback; no automatic retry")
    _remember_result(feed, peer, step)


async def apply_setting(
    feed: Feed, link: BridgeManagement, peer: Tn4Peer, setting: Setting, value: Number
) -> str:
    """Apply one original server-reviewed offer once; never operate from posted metadata."""
    review = setting._review
    if feed.frame_log is not None and feed.frame_log.read_only:
        raise ValueError("Cannot edit settings in a read-only capture")
    if (
        feed.control_peer(peer.key) is not peer
        or review is None
        or peer.owner != review.owner
    ):
        raise ValueError("Device route changed or setting was not reviewed")
    current = next((s for s in inspect_settings(peer) if s.id == setting.id), None)
    if (
        current is None
        or current._review is None
        or not review.still_matches(current._review)
        or setting.baseline != current.baseline
        or not current.accepts(value)
        or not setting.accepts(value)
    ):
        raise ValueError(
            "Setting changed or value is unavailable; review the current settings"
        )
    result = await _write(link, review, value)
    if (
        feed.control_peer(peer.key) is not peer
        or peer.owner != review.owner
        or peer.identity != review.identity
    ):
        raise RuntimeError("Device route changed during the edit; no automatic retry")
    if isinstance(result, ScheduleSetupResult):
        before = result.before.setup
        if not before.usable_for_state or Tn4Path.from_frame(before) != peer.path:
            raise RuntimeError(
                "Schedule response belongs to a different device; no automatic retry"
            )
        feed.remember_block(peer, before)
        steps = result.steps
    else:
        if not result.before.same_block_report(review.frame):
            raise RuntimeError(
                "Setting response differs from the reviewed report; no automatic retry"
            )
        steps = (result,)
    for step in steps:
        _record_step(feed, peer, step)
    if result.status not in (NativeWriteStatus.CONFIRMED, NativeWriteStatus.UNCHANGED):
        raise RuntimeError(
            f"Change not verified: {result.status.value.replace('_', ' ')}; no automatic retry"
        )
    return result.status.value
