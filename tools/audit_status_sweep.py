"""Find status differences first observed in a read window in a fixed archive interval."""

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from collections.abc import AsyncIterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from tekmar_tn4 import (
    NativeStatusQuery,
    SnowmeltReport,
    StatusRequest,
    Tn4Message,
    TrpcPacket,
    TrpcService,
)
from tekmar_tn4.management import BridgeMethod
from tekmar_tn4.protocol.tn4.payloads.io import IO_CHANGE, IoReport
from tekmar_tn4.protocol.tn4.payloads.line import (
    ClockReport,
    GatewayAccess,
    OutdoorTemperature,
    WarmWeatherShutdown,
    ZoneSyncReport,
)
from tekmar_tn4.protocol.tn4.payloads.observations import TruncatedPayload
from tekmar_tn4.protocol.tn4.payloads.thermostat import HumidityStatus

from tekmar_tn4_dashboard.frame_log import FrameLog, FrameRange, Row
from tools.audit_announcements import records

WINDOW_MS = 5000
TICK_MASK = (1 << 32) - 1
REPLIES = {k.reply_id: k for k in StatusRequest} | {IO_CHANGE: StatusRequest.IO_CHANNEL}
REQUESTS = frozenset(StatusRequest)
type Value = int | str
type Key = tuple[int, int, int, str]


def readings(m: Tn4Message) -> Iterator[tuple[str, Value, int | None]]:
    """Comparable fields only: omit padding, extensions and alternate renderings."""
    match m.report_value:
        case SnowmeltReport() as snow if snow.address is not None:
            for key, word in {p.key: p.raw for p in snow.pairs}.items():
                yield f"snow.{snow.source_raw:02x}.{key:02x}", word, key
        case IoReport() as io:
            prefix = f"io.{io.endpoint.subnet}.{io.endpoint.node}.{io.channel}"
            yield f"{prefix}.{io.type_id}.value", io.value, None
            if io.count is not None and io.label is not None:
                yield (
                    f"{prefix}.description",
                    f"{io.type_id}:{io.count}:{io.label.hex()}",
                    None,
                )
        case HumidityStatus() as rh:
            for name, value in (
                ("control", rh.control_raw),
                ("dewpoint", rh.dewpoint_raw),
                ("internal", rh.internal_raw),
                ("humidify_target", rh.humidify_target_raw),
                ("dehumidify_target", rh.dehumidify_target_raw),
            ):
                if value is not None:
                    yield f"rh.{name}", value, None
            for i, raw in enumerate(rh.sensor_bytes):
                yield f"rh.sensor.{i}", raw, None
        case ZoneSyncReport() as z:
            for name, value in (
                ("cycle", z.cycle),
                ("purge", z.purging),
                ("target", z.target_raw),
            ):
                yield f"zone.{name}", value, None
        case WarmWeatherShutdown() as w:
            yield "wwsd", sum(1 << s for s in w.active_slots), None
        case GatewayAccess(request=False) as a:
            yield "access.open", int(a.access_open), None
        case ClockReport() as c:
            yield "clock", c.payload[:5].hex(), None
        case OutdoorTemperature() as t:
            yield "outdoor.temperature", t.raw, None
        case _ if m.message_id == StatusRequest.MASTER.reply_id and len(m.payload) <= 8:
            # An empty heartbeat is not a replacement for a prior topology map.
            yield "master.map" if m.payload else "master.present", m.payload.hex(), None


@dataclass
class Window:
    request: NativeStatusQuery
    archive_id: int
    ms: int
    ours: bool
    seen: set[Key] = field(default_factory=set)

    def matches(self, m: Tn4Message, snow_key: int | None) -> bool:
        q = self.request
        if q.kind is StatusRequest.HUMIDITY:
            node = m.source.node & 31
            if not 1 <= node <= 24:
                return False
            reverse = int.from_bytes(q.payload[1:5], "little")
            direct = int.from_bytes(q.payload[5:], "little")
            if not (reverse & (1 << (24 - node)) or direct & (1 << node)):
                return False
        part = q.match(m)
        return part is not None and (snow_key is None or snow_key in part.items)


async def compare_sweep(source: AsyncIterable[Row]) -> Row:
    """A reply window is observational evidence, never proof of causality."""
    baseline: dict[Key, tuple[int, Value]] = {}
    windows: dict[int, list[Window]] = defaultdict(list)
    times: dict[int, int] = {}
    quiet: dict[int, int] = {}
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    examples: list[Row] = []
    gaps = rows = 0
    previous_id = 0
    run = None

    def reset(port: int | None) -> None:
        nonlocal gaps
        gaps += 1
        if port is None:
            baseline.clear()
            windows.clear()
            times.clear()
            quiet.clear()
        else:
            for key in [k for k in baseline if k[0] == port]:
                del baseline[key]
            windows.pop(port, None)
            quiet.pop(port, None)

    async for row in source:
        rows += 1
        rid = row["id"]
        if previous_id and (rid != previous_id + 1 or run != row["run_id"]):
            reset(None)
        previous_id, run = rid, row["run_id"]
        direction = row.get("direction")
        if (
            row["layer"] == "system"
            or direction == "gap"
            or row["layer"] == "tpck"
            and row.get("protocol") == "tn4"
            and row.get("quality") in ("error", "invalid", "partial")
        ):
            reset(None)
            continue
        if row["layer"] == "trpc" and direction == "host_tx":
            packet = TrpcPacket.from_bytes(bytes.fromhex(row["hex"]))
            if packet.service_id == TrpcService.UPDATE and packet.method_id in (
                BridgeMethod.MODE,
                BridgeMethod.NORMAL_TRACE,
            ):
                reset(None)
        if row["layer"] != "tn4":
            continue
        port = row.get("port")
        if not isinstance(port, int):
            reset(None)
            continue
        ms = row.get("gateway_ms")
        if (
            not isinstance(ms, int)
            or row.get("quality") in ("error", "invalid")
            or row.get("early_start")
            or direction == "rx_invalid"
            or row.get("wire_format") != "tpck"
        ):
            reset(port)
            if isinstance(ms, int):
                quiet[port] = ms
            continue
        if port in times and (ms - times[port]) & TICK_MASK > TICK_MASK // 2:
            reset(port)
        times[port] = ms
        if row.get("local_echo"):
            continue
        windows[port] = [
            w for w in windows[port] if (ms - w.ms) & TICK_MASK <= WINDOW_MS
        ]
        mid = row.get("message_id")
        if mid == 0x3E7:  # an address changed owner
            reset(port)
            continue
        if mid not in REQUESTS and mid not in REPLIES:
            continue
        m = Tn4Message.from_bytes(bytes.fromhex(row["hex"]))
        if mid in REQUESTS and not (
            mid == StatusRequest.GATEWAY_ACCESS
            and m.payload
            and not GatewayAccess(m.payload[0]).request
        ):
            try:
                q = NativeStatusQuery(StatusRequest(mid), m.payload)
            except ValueError:
                reset(port)
                quiet[port] = ms  # cannot attribute replies to this unknown selector
                continue
            ours = (
                direction == "tx"
                and row.get("origin") in ("probe", "sweep")
                and row.get("outcome") == "ack"
            )
            if ours:
                counts[q.kind.name]["reads"] += 1
            windows[port].append(Window(q, rid, ms, ours))
            continue
        if (
            direction != "rx"
            or mid not in REPLIES
            or isinstance(m.observation, TruncatedPayload)
        ):
            continue
        uncertain = port in quiet and (ms - quiet[port]) & TICK_MASK <= WINDOW_MS
        family = REPLIES[mid]
        tally = counts[family.name]
        for name, value, snow_key in readings(m):
            key = (port, m.source.subnet, m.source.node & 31, name)
            matches = [w for w in windows[port] if w.matches(m, snow_key)]
            last = baseline.get(key)
            baseline[key] = (rid, value)
            if uncertain:
                # Attribution may be ambiguous, but the peer did report this
                # value. It is a valid baseline for a later, independent read.
                continue
            if not matches:
                if snow_key is not None and any(
                    w.matches(m, None) for w in windows[port]
                ):
                    continue  # a reply burst can include keys outside the requested list
                if last is not None and last[1] != value:
                    tally["unprompted_changes"] += 1
                continue
            if len(matches) != 1 or not matches[0].ours:
                continue
            w = matches[0]
            if key in w.seen:
                continue
            w.seen.add(key)
            if not last or last[0] >= w.archive_id:
                tally["initial_fields"] += 1
                continue
            tally["compared_fields"] += 1
            if last[1] == value:
                continue
            if family is StatusRequest.CLOCK:
                tally["clock_advances_or_adjustments"] += 1
                continue
            tally["read_window_changes"] += 1
            if len(examples) < 30:
                examples.append(
                    dict(
                        port=port,
                        subnet=m.source.subnet,
                        node=key[2],
                        field=name,
                        previous_id=last[0],
                        request_id=w.archive_id,
                        reply_id=rid,
                        before=last[1],
                        after=value,
                    )
                )
    return {
        "records": rows,
        "resets": gaps,
        "services": dict(sorted(counts.items())),
        "examples": examples,
    }


async def audit(path: Path, first: int | None, last: int | None) -> Row:
    async with FrameLog(path, read_only=True) as log:
        page = await log.page(FrameRange(), 1)
        if not page["oldest_id"]:
            raise ValueError("empty frame log")
        first = page["oldest_id"] if first is None else first
        last = page["latest_id"] if last is None else last
        if (
            first is None
            or last is None
            or not page["oldest_id"] <= first <= last <= page["latest_id"]
        ):
            raise ValueError("interval must be retained and ordered")
        source = records(path, first, last, archive_id=log.archive_id)
        try:
            return {
                "archive_id": log.archive_id,
                "first": first,
                "last": last,
                **await compare_sweep(source),
            }
        finally:
            await source.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--first", type=int)
    parser.add_argument("--last", type=int)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(audit(args.archive, args.first, args.last)), indent=2))
