"""Compare two recorded read-only snowmelt queries; never connect to a gateway."""

import argparse
import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterable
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

from tekmar_tn4_dashboard.frame_log import FrameLog, FrameRange, Row


async def compare(
    records: AsyncIterable[Row], first: int, second: int, peer: str
) -> Row:
    """Fail closed on a discontinuity, ambiguous request, or incomplete reply."""
    rows = aiter(records)
    start: Row = await anext(rows, {})
    if start.get("id") != first or not start.get("run_id") or second <= first:
        raise ValueError("two ordered, retained request IDs are needed")

    def query_at(row: Row) -> NativeStatusQuery:
        if (
            row.get("layer") != "tn4"
            or row.get("direction") != "tx"
            or row.get("origin") not in ("probe", "sweep")
            or row.get("outcome") not in ("ack", "no_ack")
        ):
            raise ValueError("expected a completed Normal status read transmission")
        message = Tn4Message.from_bytes(bytes.fromhex(row["hex"]))
        query = NativeStatusQuery(StatusRequest(message.message_id), message.payload)
        if not query.keys:
            raise ValueError("an explicit snowmelt key list is required")
        return query

    query = query_at(start)
    port = start["port"]
    archive_id = first
    last_ms = start["gateway_ms"]
    baseline: dict[int, int] = {}
    heard: dict[int, int] = {}
    changes: dict[int, list[int]] = {k: [] for k in query.keys}
    endpoint: dict[int, int] = {}
    final = False
    request_ms = start["gateway_ms"]
    async for row in rows:
        # Live sequence numbers also count UI events not written to the archive.
        archive_id += 1
        if (
            row.get("id") != archive_id
            or row.get("run_id") != start.get("run_id")
            or row["layer"] == "system"
        ):
            raise ValueError(
                "inconclusive: archive gap, session change or system event"
            )
        if row["layer"] == "trpc" and row.get("direction") == "host_tx":
            packet = TrpcPacket.from_bytes(bytes.fromhex(row["hex"]))
            if (
                packet.method_id in (BridgeMethod.NORMAL_TRACE, BridgeMethod.MODE)
                and packet.service_id == TrpcService.UPDATE
            ):
                raise ValueError("inconclusive: gateway mode or trace settings changed")
        if row["layer"] != "tn4" or row.get("port") != port:
            continue
        if (row["gateway_ms"] - last_ms) % (1 << 32) >= (1 << 31):
            raise ValueError("inconclusive: gateway time moved backwards")
        last_ms = row["gateway_ms"]
        if (
            row.get("quality") == "invalid"
            or row.get("early_start")
            or row.get("direction") == "rx_invalid"
        ):
            raise ValueError("inconclusive: damaged or ambiguous capture on this port")
        if row.get("local_echo"):
            continue
        if row["id"] == second:
            if query_at(row) != query or baseline.keys() != changes.keys():
                raise ValueError("the reads differ or the initial reply was incomplete")
            final = True
            request_ms = row["gateway_ms"]
            continue
        if row.get("message_id") == StatusRequest.SNOWMELT:
            raise ValueError("inconclusive: intervening snowmelt query on this port")
        if row.get("direction") != "rx" or row.get("peer") != peer:
            continue
        if row.get("message_id") != query.kind.reply_id:
            continue
        message = Tn4Message.from_bytes(bytes.fromhex(row["hex"]))
        part = query.match(message)
        report = message.report_as(SnowmeltReport)
        if report is None:
            raise ValueError("inconclusive: malformed status report from this peer")
        if part is None:
            continue
        values = {p.key: p.raw for p in report.pairs if p.key in part.items}
        if final or baseline.keys() != changes.keys():
            if (row["gateway_ms"] - request_ms) % (1 << 32) > 5000:
                raise ValueError("inconclusive: reply outside five-second read window")
            if final:
                for key, value in values.items():
                    endpoint.setdefault(key, value)
                if endpoint.keys() == changes.keys():
                    return {
                        f"0x{k:02x}": {
                            "initial": baseline[k],
                            "last_before_read": heard[k],
                            "readback": endpoint[k],
                            "unprompted_change_records": changes[k],
                            "result": (
                                "read-discovered difference"
                                if endpoint[k] != heard[k]
                                else "announced change observed"
                                if changes[k]
                                else "no change observed"
                            ),
                        }
                        for k in changes
                    }
            else:
                baseline.update(values)
                heard.update(values)
        else:
            for key, value in values.items():
                if heard[key] != value:
                    changes[key].append(row["id"])
                    heard[key] = value
    raise ValueError("inconclusive: no complete second reply in the retained interval")


async def records(
    path: Path, first: int, through: int, *, archive_id: str | None = None
) -> AsyncGenerator[Row, None]:
    after = first - 1
    async with FrameLog(path, read_only=True) as log:
        if archive_id is not None and log.archive_id != archive_id:
            raise ValueError("the frame archive changed")
        while after < through:
            page = await log.page(FrameRange(after_id=after, through_id=through), 512)
            if page["retention_truncated"] or page["archive_id"] != log.archive_id:
                raise ValueError("the capture changed or the interval expired")
            for row in page["records"]:
                yield row
            if (cursor := page["next_after_id"]) is None:
                break
            after = cursor


async def audit(path: Path, first: int, second: int, through: int, peer: str) -> Row:
    source = records(path, first, through)
    try:
        return await compare(source, first, second, peer)
    finally:
        await source.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("first_request", type=int)
    parser.add_argument("second_request", type=int)
    parser.add_argument("through_reply", type=int)
    parser.add_argument("peer", help="source key from the received trace record")
    args = parser.parse_args()
    try:
        result = asyncio.run(
            audit(
                args.archive,
                args.first_request,
                args.second_request,
                args.through_reply,
                args.peer,
            )
        )
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
