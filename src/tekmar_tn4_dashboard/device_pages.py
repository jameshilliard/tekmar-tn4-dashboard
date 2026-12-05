"""Cross-reference physical menu items with the client's decoded block reports."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TypedDict

from tekmar_tn4.protocol.tn4.payloads.layouts import SnowmeltBlock
from tekmar_tn4.protocol.tn4.payloads.sensors import ROOM_STATS, SETUP, SensorRole
from tekmar_tn4.protocol.tn4.payloads.thermostat import (
    TargetSlot,
    TargetTable,
    ThermostatTarget,
)

from .peers import DisplayUnit, Tn4Peer

_MANUAL = "https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/"


@dataclass(frozen=True, slots=True)
class Item:
    label: str
    meaning: str
    block: int
    field: str | None = None  # No field selects the client's model-aware target table.


@dataclass(frozen=True, slots=True)
class Menu:
    name: str
    page: int
    items: tuple[Item, ...]


class ScreenItem(TypedDict):
    label: str
    meaning: str
    block: int
    values: dict[str, str]
    state: str


class ScreenMenu(TypedDict):
    name: str
    page: int
    items: list[ScreenItem]


class ScreenGuide(TypedDict):
    model: str
    display_unit: DisplayUnit | None
    owner: str | None
    manual: str
    menus: list[ScreenMenu]


_MODE = Item(
    "Mode",
    "Which heating or cooling operation the thermostat allows.",
    3,
    "mode_setting_name",
)
_HEAT = Item(
    "Set heat room", "Room temperature to maintain when heating.", ThermostatTarget.HEAT
)
_COOL = Item(
    "Set cool room", "Room temperature to maintain when cooling.", ThermostatTarget.COOL
)
_FLOOR = Item(
    "Set floor",
    "Floor temperature target when a floor sensor is configured.",
    ThermostatTarget.FLOOR,
)
_FAN = Item(
    "Fan",
    "Minimum fan run time per hour for each period, not current fan speed.",
    ThermostatTarget.FAN,
)
_SENSORS = tuple(
    Item(
        f"Sensor {i}",
        f"What the thermostat uses auxiliary input {i} to measure.",
        SETUP,
        f"sensor{i}",
    )
    for i in (1, 2)
)
_ROOM_HISTORY = (
    Item(
        "Room high",
        "Highest recorded room temperature.",
        ROOM_STATS,
        "maximum_room_temp_f",
    ),
    Item(
        "Room low",
        "Lowest recorded room temperature.",
        ROOM_STATS,
        "minimum_room_temp_f",
    ),
)
_GUIDES = {
    "532": (
        "42950-source/532-dl-01.pdf",
        (
            Menu(
                "Programmable settings",
                15,
                (
                    replace(_MODE, meaning="Whether room or floor heating is enabled."),
                    replace(_HEAT, label="Set room"),
                    _FLOOR,
                ),
            ),
            Menu("Unlocked settings", 16, _SENSORS),
        ),
    ),
    "553": (
        "42964-source/553-dl-01.pdf",
        (
            Menu("Home", 8, (_MODE,)),
            Menu(
                "Set Temp",
                10,
                (
                    _HEAT,
                    _COOL,
                    _FLOOR,
                    _FAN,
                    Item(
                        "Humidity minimum",
                        "Lower humidity target when humidification is configured.",
                        ThermostatTarget.HUMIDIFY,
                    ),
                    Item(
                        "Humidity maximum",
                        "Upper humidity target when dehumidification is configured.",
                        ThermostatTarget.DEHUMIDIFY,
                    ),
                ),
            ),
            Menu(
                "Schedule",
                16,
                (
                    Item(
                        "Schedule",
                        "Whether this zone runs a local schedule, shares one, or follows one.",
                        0x0F,
                        "heating_schedule_id_name",
                    ),
                    Item(
                        "Event per day",
                        "Number of scheduled temperature periods in a day.",
                        0x0F,
                        "daily_event_count",
                    ),
                    Item(
                        "24 hour / 7 day",
                        "Whether the same times repeat daily or change by day.",
                        0x0F,
                        "schedule_cycling_rate_name",
                    ),
                ),
            ),
            Menu("Monitor", 19, _ROOM_HISTORY),
            Menu("Setup", 24, _SENSORS),
        ),
    ),
    "530": (
        "81647-source/530-ul-06.pdf",
        (
            Menu("Home", 2, (_MODE,)),
            Menu("Adjust", 3, (_HEAT, _COOL, _FAN)),
        ),
    ),
    "545": (
        "81708-source/545-d-06.pdf",
        (
            Menu(
                "Adjust",
                6,
                (
                    _MODE,
                    replace(_HEAT, label="Set heat"),
                    replace(_COOL, label="Set cool"),
                ),
            ),
        ),
    ),
    "402": (
        "81499-source/402-d-07.pdf",
        (
            Menu(
                "Monitor",
                19,
                (
                    Item(
                        "Outdoor low",
                        "Lowest outdoor air temperature since the record was cleared.",
                        0x4E,
                        "outdoor_low_f",
                    ),
                    Item(
                        "Outdoor high",
                        "Highest outdoor air temperature since the record was cleared.",
                        0x4F,
                        "outdoor_high_f",
                    ),
                ),
            ),
        ),
    ),
    "654": (
        "81803-source/654-d-03.pdf",
        (
            Menu(
                "Set Temp",
                14,
                (
                    Item(
                        "Melting",
                        "Slab surface target during a melt.",
                        SnowmeltBlock.MELT_SETPOINT,
                        "melt_setpoint_f",
                    ),
                    Item(
                        "Idling",
                        "Slab target between melts.",
                        SnowmeltBlock.IDLE_SETPOINT,
                        "idle_setpoint_f",
                    ),
                    Item(
                        "Storm",
                        "Slab preheat target before a storm.",
                        SnowmeltBlock.STORM_SETPOINT,
                        "storm_setpoint_f",
                    ),
                    Item(
                        "Manual melt run time",
                        "Duration of a manually started melt.",
                        SnowmeltBlock.MELT_RUN_TIME,
                        "melt_run_time_minutes",
                    ),
                    Item(
                        "Additional melt time",
                        "How long melting continues after the snow/ice sensor dries.",
                        SnowmeltBlock.ADDITIONAL_MELT_TIME,
                        "additional_melt_time_minutes",
                    ),
                    Item(
                        "Storm run time",
                        "How long the control maintains the storm preheat target.",
                        SnowmeltBlock.STORM_TIME,
                        "storm_time_minutes",
                    ),
                ),
            ),
            Menu(
                "System",
                21,
                (
                    Item(
                        "Application mode",
                        "How the control supplies heat, or whether it operates as a sensor.",
                        SnowmeltBlock.APPLICATION_MODE,
                        "application_mode_name",
                    ),
                ),
            ),
        ),
    ),
}


def _temperature(f: float, unit: DisplayUnit | None) -> str:
    fahrenheit, celsius = f"{f:g} °F", f"{(f - 32) / 1.8:.1f} °C"
    return (
        celsius
        if unit == "C"
        else fahrenheit
        if unit == "F"
        else f"{fahrenheit} / {celsius}"
    )


def _values(
    item: Item,
    model: str,
    fields: dict[str, str | int | float],
    unit: DisplayUnit | None,
) -> dict[str, str]:
    if item.field is None:
        target = ThermostatTarget(item.block)
        table = TargetTable.from_report(model, target, fields)
        values = {}
        for slot in TargetSlot:
            if table.raw(slot) is None:
                continue  # A missing slot is not an Off setting.
            value = table.value(slot)
            if value is None:
                text = "Unavailable"
            elif target.temperature:
                text = _temperature(round(float(value) * 1.8 + 32, 1), unit)
            elif target is ThermostatTarget.FAN and value == 0:
                text = "Auto"
            elif target is not ThermostatTarget.FAN and value == 0:
                text = "Off"
            else:
                text = f"{value:g}%"
            values[slot.name.capitalize()] = text
        return values
    reported = fields.get(item.field)
    if item.field.endswith("_minutes") and isinstance(reported, int):
        hours, minutes = divmod(reported, 60)
        duration = " ".join(
            part
            for part in (
                f"{hours} h" if hours else "",
                f"{minutes} min" if minutes or not hours else "",
            )
            if part
        )
        return {"": duration}
    if item.field == "daily_event_count" and isinstance(reported, int):
        return {"": str(reported)}
    if item.field == "schedule_cycling_rate_name" and reported in (
        "daily",
        "seven_day",
    ):
        return {"": "24 hour" if reported == "daily" else "7 day"}
    if item.block == SETUP and isinstance(reported, int):
        return {
            "": SensorRole(reported).name.title()
            if reported in SensorRole
            else f"Unknown ({reported})"
        }
    if item.field.endswith("_f"):
        if isinstance(reported, (float, int)):
            return {"": _temperature(reported, unit)}
        base = item.field.removesuffix("_f")
        reported = fields.get(base)
        if reported is None and base + "_raw" in fields:
            return {"": "Unavailable"}
    if isinstance(reported, str):
        return {"": reported.replace("_", " ").capitalize()}
    if (
        item.field.endswith("_name")
        and (code := fields.get(item.field[:-5])) is not None
    ):
        return {"": f"Unknown ({code})"}
    return {}


def display_pages(model: str | None, peer: Tn4Peer | None = None) -> ScreenGuide | None:
    """Project only an exact model's own last reports, never defaults or another route."""
    if not model or (guide := _GUIDES.get(model)) is None:
        return None
    source = peer if peer and peer.model == model else None
    unit = source.display_unit if source else None
    manual, menus = guide
    pages: list[ScreenMenu] = []
    decoded: dict[int, dict[str, str | int | float]] = {}
    for menu in menus:
        items: list[ScreenItem] = []
        for item in menu.items:
            key = (item.block, None)
            msg = source.block_message(key) if source else None
            missed = bool(source and key in source.unanswered)
            values = {}
            if msg:
                if item.block not in decoded:
                    decoded[item.block] = (
                        msg.decoded if msg.block_slots is not None else {}
                    )
                values = _values(item, model, decoded[item.block], unit)
            if missed:
                state = "Last report · no reply" if values else "No reply"
            elif msg and msg.block_slots is None:
                state = "Incomplete report"
            elif msg:
                state = "Reported" if values else "Field not reported"
            else:
                state = "Not reported"
            items.append(
                {
                    "label": item.label,
                    "meaning": item.meaning,
                    "block": int(item.block),
                    "values": values,
                    "state": state,
                }
            )
        pages.append({"name": menu.name, "page": menu.page, "items": items})
    return {
        "model": model,
        "display_unit": unit,
        "owner": source.owner.hex if source else None,
        "manual": _MANUAL + manual,
        "menus": pages,
    }
