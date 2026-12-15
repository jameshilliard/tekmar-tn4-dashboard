"""Byte and bit spans for displaying tN4 messages."""

from dataclasses import dataclass

from tekmar_tn4 import (
    SnowmeltKey,
    SnowmeltReport,
    SnowmeltSensorFlag,
    StageCommand,
    Tn4Frame,
    Tn4Message,
    fahrenheit_to_celsius,
)
from tekmar_tn4.protocol.tn4 import (
    HumidityObservation,
    TruncatedPayload,
    unmapped_fields,
)
from tekmar_tn4.protocol.tn4.payloads import block_fields
from tekmar_tn4.protocol.tn4.payloads.codec import SETBACK
from tekmar_tn4.protocol.tn4.payloads.layouts import (
    BLOCK_SELECTORS,
    SETPOINT_FIELDS,
    block_word_layout,
)
from tekmar_tn4.protocol.tn4.payloads.observations import IDENTITY_FIELDS
from tekmar_tn4.protocol.tn4.payloads.snowmelt import SNOW_SCAN_ROLE, snowmelt_key_name
from tekmar_tn4.protocol.tn4.payloads.thermostat import HUMIDITY_STATUS

from .wire_layout import Bit, Span, Values, group, span

type BitField = tuple[str, int] | tuple[str, int, str]


@dataclass(frozen=True)
class Packed:
    label: str
    # Least significant field first; the display orders bit 7 on the left.
    groups: tuple[BitField, ...]
    raw_key: str | None = None


def flags(label: str, *groups: BitField) -> Packed:
    return Packed(label, groups)


@dataclass(frozen=True, slots=True)
class Annotation:
    label: str
    width: int
    keys: tuple[str, ...]
    unresolved: bool = False


type Field = str | tuple[str, int] | Packed | Annotation
STATUS = flags(
    "Status", ("Enabled", 1), ("Setback", 3), ("Optimum start", 2), ("Priority", 2)
)


def air_status(side: str = "") -> Packed:
    prefix = side + "_" if side else ""
    return flags(
        (side.title() + " status") if side else "Air status",
        ("Enabled", 1, prefix + "enabled" if side else "heat_cool_enabled"),
        ("Demand", 1, prefix + "demand" if side else "heat_cool_demand"),
        ("Schedule", 3, prefix + "schedule" if side else "schedule_status"),
        ("Optimum start", 2, prefix + "optimum_start"),
        ("Weather shutdown", 1, prefix + "weather_shutdown"),
    )


WATER = flags("Water subnet", ("Bus", 3), ("Control", 5))
NODE = flags("Destination", ("Node", 5), ("Flags", 3))
SUPPORT = flags("Supported slots", *((f"Slot {i + 1}", 1) for i in range(8)))
WWSD = flags(
    "Warm-weather shutdown",
    *((name.capitalize(), 1) for name in SETPOINT_FIELDS),
    ("Reserved", 3),
)
STAGE_OUTPUT = flags("Stage output", ("Output level", 7), ("Stage", 1))

_STATES = {
    "Enabled": ("Disabled", "Enabled"),
    "Demand": ("Idle", "Active"),
    "Output on": ("Off", "On"),
    "Weather shutdown": ("Inactive", "Active"),
    "Inhibit heat": ("Not inhibited", "Inhibited"),
    "Inhibit cool": ("Not inhibited", "Inhibited"),
    "Freeze protect": ("Inactive", "Active"),
    "Access lock": ("Unlocked", "Locked"),
    "Address lock": ("Unlocked", "Locked"),
    "Locked": ("Unlocked", "Locked"),
    "Request master": ("Not requested", "Requested"),
    "Master": ("No", "Yes"),
    "New cycle": ("No", "Yes"),
}


def bit_meaning(name: str, field: Packed, value: int, width: int) -> str | None:
    if field is SUPPORT:
        return "Supported" if value else "Not reported"
    if field is WWSD and width == 1:
        return "Active" if value else "Inactive"
    if (field is STATUS and name == "Setback") or (
        field.label in {"Air status", "Heat status", "Cool status"}
        and name == "Schedule"
    ):
        return SETBACK[value]
    if width == 1 and name in _STATES:
        return _STATES[name][value]
    return None


def describe(code: str) -> str:
    if code in {"occupied_4", "occupied_2", "unoccupied_4", "unoccupied_2"}:
        state, events = code.split("_")
        return f"{state.capitalize()} ({events}-event)"
    return code.replace("_", " ")


SIMPLE: dict[str, tuple[Field, ...]] = {
    "NetworkError": (
        "code",
        flags("Fault descriptor", ("Instance", 6), ("Priority", 2)),
    ),
    "WaterCycleStart": (flags("Water cycle", ("Length", 7), ("Hold override", 1)),),
    "MaximumBoilerPercent": ("max_value",),
    "RelayStatusHeartbeat": (WATER,),
    "GeneralDemand": (
        WATER,
        flags("Demand", ("Reserved", 6), ("Cooling", 1), ("Demand", 1)),
    ),
    "StageHeatDemand": (
        WATER,
        flags(
            "Demand",
            ("Stage", 1),
            ("Override", 2, "override_status"),
            ("First report", 1),
            ("Setpoint", 1),
            ("DHW", 1),
            ("Priority", 2, "priority_level"),
        ),
        flags("Output", ("Pump delay", 6), ("Pump not required", 1), ("Output on", 1)),
    ),
    "DHWStatus": (
        STATUS,
        flags(
            "Operation", ("Actuator", 2), ("Demand", 1), ("Heat/cool", 2), ("Mode", 3)
        ),
        "target_temp",
        "tank_temp",
    ),
    "TankStatus": ("tank_id", "pump_output_pct", "tank_temp_raw", "target_temp_raw"),
    "SetpointStatus": (
        STATUS,
        flags(
            "Operation",
            ("Actuator", 2),
            ("Demand", 1),
            ("Cooling", 1),
            ("Mode", 2),
            ("Priority", 2, "stat_priority"),
        ),
        ("target_temp_raw", 2),
        ("temp1_raw", 2),
        ("temp2_raw", 2),
        flags(
            "Enable", ("Aux relay", 2), ("Requested", 2), ("Actual", 2), ("Reserved", 2)
        ),
        "status_excuse1",
        "status_excuse2",
        "variable_percent",
    ),
    "BlockRequest": (
        ("block_id", 2),
        "target_subnet",
        ("target_nodes_mask", 4),
    ),
    "FanDuctStatus": (
        flags(
            "Fan status",
            ("Fan 1", 2, "fan1"),
            ("Fan 2", 2, "fan2"),
            ("Optimum start", 2),
            ("Freeze protect", 1),
            ("Reserved", 1),
        ),
        ("duct_temp", 2),
        ("coil_temp", 2),
    ),
    "SlabStatus": (
        flags("Slab", ("Status", 3, "slab_status"), ("Reserved", 5)),
        "target",
        ("current", 2),
    ),
    "ScheduleStatus": (
        flags(
            "Owner",
            ("Schedule", 2),
            ("Master", 1),
            ("Previous ID", 2),
            ("Previous master", 1),
            ("Events", 2),
        ),
        flags(
            "Schedule", ("Current", 2), ("Next", 2), ("Duplicate", 1), ("Reserved", 3)
        ),
        "time_to_next_edge",
    ),
    "RealTimeClockReport": (
        "minute",
        flags("Clock", ("Weekday", 3), ("Hour", 5)),
        flags(
            "Date",
            ("Month index", 4, "month_raw"),
            ("DST", 1, "dst_bit_raw"),
            ("Padding", 3, "month_padding"),
        ),
        "day_raw",
        "year_from_2000",
        "dst_mode",
    ),
    "OutdoorTemperatureReport": (("outdoor_temp", 2), ("second_word_raw", 2)),
    "AirGroupMasterConfig": (
        flags("Group", ("Group", 5), ("Reserved", 1), ("No reply", 1), ("Master", 1)),
        flags("Previous group", ("Group", 5), ("Reserved", 2), ("Master", 1)),
    ),
    "CycleLengthRequest": ("air_group_id", "requested_length"),
    "WWSDStatus": (WWSD,),
    "NetworkLock": (
        flags("Locks", ("Access lock", 1), ("Address lock", 1), ("Reserved", 6)),
    ),
    "SecureGatewayAccess": (
        flags("Access", ("Request", 1), ("Access open", 1), ("Reserved", 6)),
    ),
    "SetpointRemoteEnable": ("group_id", "enable"),
    "SceneReport": ("scene", ("duration_minutes", 2)),
    "SetpointEnableReport": (
        "group_id",
        flags(
            "Enable",
            ("Requested", 1, "requested_enable"),
            ("Padding", 3, "requested_padding"),
            ("Actual", 1, "actual_enable"),
            ("Padding", 3, "actual_padding"),
        ),
    ),
    "ZoneSynchAdjustment": ("synch_cycle", "purging", "target_mode"),
    "TakingAddress": (
        "previous_subnet",
        flags("Address", ("Previous node", 5), ("Locked", 1), ("Unmapped", 2)),
    ),
    "RHQuery": ("target_subnet", ("node_selector", 4)),
    "SnowSeqType": ("hydronic", "electric"),
    "ModeSyncReport": ("group_id", "previous_mode", "current_mode"),
    "ModeSyncEnable": (flags("Enable", ("Enabled", 1), ("Reserved", 7)), "group_id"),
    "FCMemberRequest": (
        "target_subnet",
        Annotation("Selection (raw)", 1, ("selection_raw",), unresolved=True),
        ("target_nodes_mask", 3),
    ),
    "FCMemberStatus": (
        "subnet",
        flags(
            "Member status",
            ("User disable", 1),
            ("Control disable", 1),
            ("Remote disable", 1),
            ("Override", 2, "override_status"),
            ("Master state", 2),
            ("Reserved", 1),
        ),
        "actuator_delay_raw",
    ),
    "FCMasterStatus": ("subnet", "state"),
    "CalibrationMode": ("mode",),
    "NetworkTestTime": (("additional_time", 2),),
    "NetworkTestMode": ("test_mode", ("expected_duration", 2)),
    "IORequest": ("subnet_id", "node_id", "channel_id"),
    "IODiscoverRequest": ("subnet_id", "node_id"),
    "IORequestResponse": (
        "subnet_id",
        "node_id",
        "channel_id",
        "type_id",
        ("io_value", 2),
    ),
    "IOChangeReport": (
        "subnet_id",
        "node_id",
        "channel_id",
        "type_id",
        ("io_value", 2),
    ),
    "IODiscoverReport": (
        "subnet_id",
        "node_id",
        "channel_id",
        "channel_count",
        ("label_hex", 6),
        "type_id",
        ("io_value", 2),
    ),
}


def block_slots(
    block: int, mask: int, *, positional: bool = False, update: bool = False
) -> list[Field]:
    n = mask.bit_length()
    layout = block_word_layout(block, update=update)
    if block == 0:
        layout = tuple((f.name, f.width) for f in IDENTITY_FIELDS)
    slots = [(name, width, byte) for name, width in layout for byte in range(width)]
    result: list[Field] = []
    i = 0
    while i < n:
        if mask & (1 << i):
            if i < len(slots):
                name, width, byte = slots[i]
                bits = (1 << width) - 1
                if byte == 0 and ((mask >> i) & bits) == bits:
                    result.append((name, width))
                    i += width
                    continue
                label = f"{name} byte {byte + 1}/{width}"
                result.append(Annotation(label, 1, (), unresolved=True))
            else:
                result.append(next(iter(block_fields(block, i, 0))))
        elif positional:
            result.append(f"Slot {i + 1} unsupported")
        i += 1
    return result


def humidity_layout(observation: HumidityObservation) -> list[Field]:
    status = observation.status

    def percent(label: str, key: str, raw: int, value: int | None) -> Annotation:
        value_key = key + "_percent"
        if value is not None:
            label += f": {value}% RH"
        else:
            label += f": raw {raw}"
        return Annotation(label, 1, (key, value_key), unresolved=value is None)

    count = len(status.sensor_bytes)
    dewpoint = "Dew point"
    if (value := status.dewpoint_f) is not None:
        dewpoint += f": {value:g} °F / {round(fahrenheit_to_celsius(value), 1):g} °C"
    else:
        dewpoint += ": unavailable"
    parts: list[Field] = [
        Annotation(f"External sensor byte count: {count}", 1, ("count",)),
        flags("RH flags", ("Unmapped", 8, "flags")),
        percent("Control RH", "control", status.control_raw, status.relative_percent),
        Annotation(dewpoint + " (LE)", 2, ("dewpoint", "dewpoint_raw", "dewpoint_f")),
        "internal_sensor_raw",
    ]
    if count:
        parts.append(
            Annotation(
                "External RH sensor data (raw)",
                count,
                ("sensor_bytes_hex",),
                unresolved=True,
            )
        )
    if status.humidify_target_raw is not None:
        parts.append(
            percent(
                "Humidify target",
                "humidity_current_target",
                status.humidify_target_raw,
                status.humidify_target_percent,
            )
        )
    if status.dehumidify_target_raw is not None:
        parts.append(
            percent(
                "Dehumidify target",
                "dehumidity_current_target",
                status.dehumidify_target_raw,
                status.dehumidify_target_percent,
            )
        )
    if observation.extension:
        parts.append(
            Annotation(
                "RH extension",
                len(observation.extension),
                ("extension_hex",),
                unresolved=True,
            )
        )
    return parts


def snowmelt_layout(message: Tn4Message, fields: Values) -> list[Field]:
    report = message.report_as(SnowmeltReport)
    parts: list[Field] = [
        flags("Snowmelt address", ("Role", 3), ("ID", 5)),
        "pairs" if report else "count",
    ]
    if report is None:
        count = fields.get("count")
        if not isinstance(count, int):
            return parts
        scan = fields.get("destination_type") == SNOW_SCAN_ROLE and count == 1
        for i, key in enumerate(message.payload[2 : 2 + count]):
            name = snowmelt_key_name(key, scan=scan)
            label = f"0x{key:02X} " + (describe(name) if name else "Unknown key")
            parts.append(Annotation(label, 1, (f"key{i}",)))
        return parts
    for i, pair in enumerate(report.pairs):
        prefix = f"pair{i}_"
        parts.append(Annotation(f"Key 0x{pair.key:02X}", 1, (prefix + "key",)))
        if pair.key == SnowmeltKey.SENSOR_FLAGS:
            groups: list[BitField] = [
                (describe(name.lower()), 1, prefix + "sensor_" + name.lower())
                for name in SnowmeltSensorFlag.__members__
            ]
            parts.extend(
                (
                    Packed("Sensor flags", tuple(groups[:8]), prefix + "sensor_flags"),
                    flags(
                        "Water sensor",
                        *groups[8:],
                        ("Reserved", 6, prefix + "sensor_reserved"),
                    ),
                )
            )
        elif pair.key == SnowmeltKey.OPERATING_STATE:
            # A stale running substate is seen even while the zone reports Off.
            substate = prefix + "operating_substate"
            if fields.get(prefix + "operating_state_name") in ("off", "unavailable"):
                parts.append(
                    Annotation("Substate (inactive)", 1, (substate, substate + "_name"))
                )
            else:
                parts.append(substate)
            parts.append(prefix + "operating_state")
        else:
            value = next(
                (k for k in fields if k.startswith(prefix) and k != prefix + "key"),
                "Unmapped value",
            )
            parts.append((value, 2))
    return parts


def payload_layout(message: Tn4Message, fields: Values) -> list[Field]:
    msg, raw = message.name, message.payload
    if msg == "RealTimeClockReport" and fields.get("date_supported") == 0:
        return [
            *SIMPLE[msg][:2],
            Annotation(
                "Calendar date not supplied (0xFF)",
                1,
                ("date_supported", "month_raw", "dst_bit_raw", "month_padding"),
            ),
            "day_raw",
            "year_from_2000",
            "dst_mode",
        ]
    if isinstance(message.observation, HumidityObservation):
        return humidity_layout(message.observation)
    if message.message_id == HUMIDITY_STATUS and isinstance(
        message.observation, TruncatedPayload
    ):
        missing = message.observation
        received: list[Field] = (
            [Annotation("Received RH prefix", missing.offset, ())]
            if missing.offset
            else []
        )
        return [
            *received,
            Annotation("Incomplete RH field", missing.required - missing.offset, ()),
        ]
    if msg == "RHQuery" and "direct_node_selector" in fields:
        return [*SIMPLE[msg], ("direct_node_selector", 4)]
    if msg == "BlockRequest":
        request = list(SIMPLE[msg])
        if "arguments" in fields:
            request.append(("arguments", 4))
        elif (
            selector := BLOCK_SELECTORS.get(int.from_bytes(raw[:2], "little"))
        ) and selector.field in fields:
            request.append(selector.field)
        if "request_reserved_raw" in fields:
            request.append(flags("Reserved", ("Reserved", 8, "request_reserved_raw")))
        return request
    if message.message_id in StageCommand:
        return ["target_subnet", STAGE_OUTPUT, ("target_nodes_mask", 3)]
    if msg in ("BlockReport", "BlockUpdate"):
        if msg == "BlockReport" and (header := message.block_report) is not None:
            slots = message.block_slots
            block_fields: list[Field] = [("block_id", 2), SUPPORT]
            if slots is not None:
                block_fields.extend(
                    block_slots(
                        header.block_id,
                        header.support_mask,
                        positional=slots.positional,
                    )
                )
            elif isinstance(message.observation, TruncatedPayload):
                block_fields.append(
                    Annotation(
                        "Incomplete block slots", header.support_mask.bit_count(), ()
                    )
                )
            return block_fields
        if msg == "BlockUpdate" and len(raw) >= 4:
            return [
                "target_subnet",
                NODE,
                ("block_id", 2),
                *block_slots(
                    int.from_bytes(raw[2:4], "little"),
                    (1 << min(8, len(raw) - 4)) - 1,
                    update=True,
                ),
            ]
    if msg == "AirGroupMemberStatus":
        return [
            flags(
                "Air group",
                ("Group", 5, "air_group_id"),
                ("Mode", 1, "mode"),
                ("Request master", 1, "request_for_master_report"),
                ("Reserved", 1, "reserved0"),
            ),
            air_status(),
            "target",
            ("temperature", 2),
            flags(
                "Outputs",
                ("Output 1", 2, "output_1_status"),
                ("Output 2", 2, "output_2_status"),
                ("Reserved", 4, "reserved5"),
            ),
            ("remote_temperature", 2),
        ]
    if msg == "AirGroupMasterStatus":
        return [
            flags(
                "Air group",
                ("Group", 5, "air_group_id"),
                ("Inhibit heat", 1),
                ("Inhibit cool", 1),
                ("Unmapped", 1),
            ),
            flags("Cycle", ("Length", 7, "cycle_length"), ("New cycle", 1)),
            air_status("heat"),
            "heat_target",
            ("heat_temperature", 2),
            air_status("cool"),
            "cool_target",
            ("cool_temperature", 2),
            flags(
                "Outputs",
                ("Heat 1", 2, "heat1_status"),
                ("Heat 2", 2, "heat2_status"),
                ("Cool 1", 2, "cool1_status"),
                ("Cool 2", 2, "cool2_status"),
            ),
            ("remote_temperature", 2),
        ]
    if msg in ("SnowmeltZoneStatus", "SnowmeltZoneStatusRequest") and len(raw) >= 2:
        return snowmelt_layout(message, fields)
    if msg in ("MasterStatus", "PlantLoopStatus"):
        parts: list[Field] = [
            ("supply_temp", 2),
            ("return_temp", 2),
            "Target low",
            flags("Target / mode", ("Target [12:8]", 5), ("Heat/cool", 3)),
            "loop_output_pct",
            "pump_output_pct",
            flags(
                "Operating flags",
                ("Setback", 3),
                ("Weather shutdown", 1),
                ("At max", 1),
                ("At min", 1),
                ("Limited", 1),
                ("Reserved", 1),
            ),
        ]
        if msg == "MasterStatus":
            parts.append(("dhw_supply_temp", 2))
        return parts
    if msg == "PlantOutputStatus" and len(raw) >= 2:
        parts = [
            flags("Plant address", ("Device total", 4), ("Device ID", 4)),
            "device_type",
        ]
        t = raw[1]
        if t in (0, 1):
            parts.append("heat_enabled" if t == 0 else "cool_enabled")
        if t in (2, 3):
            parts.extend(["signal_type", ("output_level", 2)])
        if t in (4, 5, 6):
            parts.append(
                flags("Plant state", ("State", 4), ("Reserved", 2), ("Pump", 2))
            )
            if t == 6:
                parts.extend(
                    [
                        "current_modulation_level",
                        "minimum_modulation_level",
                        "maximum_modulation_level",
                    ]
                )
            else:
                parts.append(flags("Stages", ("Available", 4), ("Operating", 4)))
            parts.extend(["input_temp_raw", "outlet_temp_raw"])
            if t != 5:
                parts.append(flags("Output", ("Level", 5), ("Return protection", 3)))
        return parts
    if msg == "MasterPresent":
        return ["boiler_subnet", *(f"mix{i}_subnet" for i in range(1, 8))]
    if msg == "StageHeatDemand":
        return [
            *SIMPLE[msg],
            *((("target_temp", 2),) if len(raw) > 2 and raw[2] & 128 else ()),
        ]
    return list(SIMPLE.get(msg or "", ()))


def tn4_spans(
    frame: Tn4Frame | Tn4Message, fields: Values, *, expand_slot_mask: bool = True
) -> tuple[Span, Span]:
    message = frame.message if isinstance(frame, Tn4Frame) else frame
    unmapped = unmapped_fields(message, fields)
    raw = frame.body if isinstance(frame, Tn4Frame) else message.to_bytes()
    used: set[str] = set()
    header = [
        flags("Priority / message", ("Message ID [9:4]", 6), ("Priority", 2)),
        flags(
            f"ID 0x{message.message_id:03X}",
            ("Subnet [7:4]", 4),
            ("Message ID [3:0]", 4),
        ),
        flags(
            f"Subnet 0x{message.source.subnet:02X}",
            ("Node [5:2]", 4),
            ("Subnet [3:0]", 4),
        ),
        flags(f"Node {message.source.node} / length", ("Length", 6), ("Node [1:0]", 2)),
    ]
    result: list[Span] = []
    index = 0
    for field in [*header, *payload_layout(message, fields)]:
        if index >= len(raw):
            break
        if isinstance(field, Packed):
            if field.raw_key:
                used.add(field.raw_key)
            part = span(
                raw[index : index + 1], field.label, "header" if index < 4 else "field"
            )
            if field is SUPPORT:
                used.add("support_mask")
                slots = [
                    str(i + 1)
                    for i in range(len(field.groups))
                    if raw[index] & (1 << i)
                ]
                supported = (
                    f"all {len(slots)}"
                    if len(slots) == len(field.groups)
                    else ", ".join(slots)
                )
                part["label"] += ": " + (supported or "none")
                if not expand_slot_mask:
                    result.append(part)
                    index += 1
                    continue
            pos = 0
            bits: list[Bit] = []
            for spec in field.groups:
                name, width = spec[:2]
                key = spec[2] if len(spec) == 3 else name.lower().replace(" ", "_")
                value = (raw[index] >> pos) & ((1 << width) - 1)
                bit: Bit = {"hi": pos + width - 1, "lo": pos, "label": name}
                if (
                    name == "Unmapped"
                    or (name.startswith("Message ID") and message.name is None)
                    or (name == "Reserved" and value)
                ):
                    bit["coverage"] = "unknown"
                elif name in {"Reserved", "Padding"}:
                    bit["coverage"] = "unused"
                meaning = bit_meaning(name, field, value, width) if index >= 4 else None
                if index >= 4 and key in fields:
                    val = fields[key]
                    if isinstance(val, str):
                        meaning = val
                        if val in {"unknown", "ambiguous", "unsupported"}:
                            bit["coverage"] = "unknown"
                    if len(spec) == 3 or val == value:
                        used.add(key)
                    named = (
                        "schedule_name" if key == "schedule_status" else key + "_name"
                    )
                    if named in fields:
                        used.add(named)
                        meaning = str(fields[named])
                    elif key in unmapped:
                        bit["coverage"] = "unknown"
                if meaning is not None:
                    if meaning in {"unknown", "ambiguous", "unsupported"}:
                        bit["coverage"] = "unknown"
                    bit["meaning"] = describe(meaning)
                elif index >= 4 and "coverage" not in bit:
                    bit["meaning"] = str(value)
                bits.append(bit)
                pos += width
            part["bits"] = bits[::-1]
            if all(b.get("coverage") == "unknown" for b in bits):
                part["coverage"] = "unknown"
            result.append(part)
            index += 1
        elif isinstance(field, Annotation):
            chunk = raw[index : index + field.width]
            unknown = field.unresolved or not unmapped.isdisjoint(field.keys)
            out = span(chunk, field.label, "unknown" if unknown else "field")
            if len(chunk) < field.width:
                out["coverage"] = "invalid"
                out["label"] += f" (only {len(chunk)}/{field.width} bytes)"
            used.update(field.keys)
            result.append(out)
            index += len(chunk)
        else:
            name, width = field if isinstance(field, tuple) else (field, 1)
            chunk = raw[index : index + width]
            val = fields.get(
                name + "_f", fields.get(name, int.from_bytes(chunk, "little"))
            )
            used.update((name, name + "_f", name + "_raw"))
            if name.endswith("_raw") and name[:-4] + "_f" in fields:
                name = name[:-4]
                val = fields[name + "_f"]
                used.add(name + "_f")
            elif (
                message.name in ("BlockReport", "BlockUpdate")
                and name.endswith("_raw")
                and name[:-4] in fields
            ):
                name = name[:-4]
                val = fields[name]
                used.add(name)
            unit = " °F" if name + "_f" in fields else ""
            display_name = (
                name.split("_", 1)[1]
                if name.startswith("pair") and "_" in name
                else name
            )
            label = (
                display_name.replace("_", " ")
                + f": {val}{unit}"
                + (" (LE)" if width > 1 and not name.endswith("_hex") else "")
            )
            if name + "_name" in fields:
                label += " · " + str(fields[name + "_name"]).replace("_", " ")
                used.add(name + "_name")
            if name == "type_id" and "io_type" in fields:
                label += " · " + describe(str(fields["io_type"]))
                used.add("io_type")
            out = span(chunk, label, "field")
            if name == "code" and fields.get("description") == "Unknown Error":
                out["coverage"] = "unknown"
            if name in unmapped:
                out["coverage"] = "unknown"
            if name == "variable_percent" and chunk[0] > 100:
                out["coverage"] = "unknown"
            if len(chunk) != width:
                out["coverage"] = "invalid"
                out["label"] += f" (only {len(chunk)}/{width} bytes)"
            elif (
                name.startswith("Unmapped")
                or (name.startswith("byte") and name.endswith("_raw"))
                or val in {"unknown", "ambiguous", "unsupported"}
            ):
                out["coverage"] = "unknown"
            elif name.endswith("unsupported"):
                out["coverage"] = "unused"
            result.append(out)
            index += len(chunk)
    if raw[index:]:
        result.append(span(raw[index:], "Unmapped payload bytes", "unknown"))
    # Keep derived interpretations without repeating the scalar fields or captured bytes.
    extra = {
        k: v
        for k, v in fields.items()
        if k not in used
        and not k.endswith("_hex")
        and not (k.startswith("byte") and k.endswith("_raw"))
    }
    payload = group("tN4 payload", result[4:], extra, column="payload")
    uncertain = [
        k
        for k, v in extra.items()
        if any(tag in k for tag in ("unknown", "opaque", "unresolved"))
        or ("reserved" in k and v not in (0, "0", "0x00"))
        or v in {"unknown", "ambiguous", "unsupported"}
    ]
    if uncertain:
        payload["unknown_notes"] = uncertain
    header_bytes = result[:4]
    for byte, caption in zip(
        header_bytes,
        (
            f"P{message.priority}",
            f"0x{message.message_id:03X}",
            f"S{message.source.subnet:02X}",
            f"N{message.source.node:02X}·{len(message.payload)}B",
        ),
        strict=True,
    ):
        byte["compact_label"] = caption
    return group("tN4 header", header_bytes, column="header"), payload
