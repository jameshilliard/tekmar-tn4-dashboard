"""Passive MCP access to archived wire evidence and the currently installed decoder."""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .archive_view import decode, detail, summary
from .feed import Feed, Row
from .frame_log import FrameLog, FrameRange
from .frame_renderer import ReplayDecoder
from .mcp_schema import (
    AfterId,
    EndTime,
    FrameId,
    IncludeHex,
    IncludeLayout,
    Layer,
    MessageId,
    PageSize,
    Port,
    Quality,
    StartTime,
    ThroughId,
    tool_input,
)


def archive_tools(mcp: MCPServer, feed: Feed, readonly: ToolAnnotations) -> None:
    def archive() -> FrameLog:
        if feed.frame_log is None:
            raise ToolError(
                "No frame log configured; start the dashboard with --frame-log FILE"
            )
        return feed.frame_log

    async def read_page(query: FrameRange, limit: int) -> Row:
        with tool_input():
            return await archive().page(query, limit)

    @mcp.tool(title="Check retained archive span and storage", annotations=readonly)
    async def archive_summary() -> Row:
        """Read one committed archive snapshot. No arguments, changes or gateway traffic.

        Check this before historical analysis. records includes gap markers;
        captured_quality counts original verdicts, not current decoder coverage.
        earliest_at and latest_at are Unix seconds, not proof of continuous capture.
        gap_markers counts reported interruptions, not lost frames. Inspect
        first_gap_id or last_gap_id with archive_frame for the recorded details.
        For a nonempty log, use after_id=oldest_id-1 and the returned through_id
        with archive_search or archive_coverage. These are durable IDs, not live
        sequence numbers. Check archive_id and oldest_id again after paging:
        retention_truncated means earlier IDs are gone, and reads do not pin data.
        database_bytes includes indexes but not temporary WAL or shared memory.
        retention_bytes and optional retention_records are null for read-only logs.
        """
        with tool_input():
            return await archive().summary()

    @mcp.tool(title="Search the persistent frame archive", annotations=readonly)
    async def archive_search(
        after_id: AfterId = 0,
        through_id: ThroughId | None = None,
        layer: Layer | None = None,
        port: Port | None = None,
        message_id: MessageId | None = None,
        captured_quality: Quality | None = None,
        start_at: StartTime | None = None,
        end_at: EndTime | None = None,
        limit: PageSize = 20,
        include_hex: IncludeHex = False,
    ) -> Row:
        """Search the persistent log in capture order. Quality and names are as captured.

        Save the returned through_id and page forward with next_after_id. IDs survive
        service restarts; after_id is exclusive, through_id inclusive. Time ranges are
        [start_at, end_at). retention_truncated means earlier IDs have been evicted.
        Use archive_frame or archive_coverage to run the current parser on these bytes.
        To pin a live observation, narrow the time/layer, match run_id from
        network_status.frame_log and the live seq, then pass this archive_id
        and the matching record's id (not seq) to viewfinder_pin.
        """
        result = await read_page(
            FrameRange(
                after_id,
                through_id,
                layer,
                port,
                message_id,
                captured_quality,
                start_at,
                end_at,
            ),
            limit,
        )
        result["records"] = [
            summary(row, include_hex=include_hex) for row in result["records"]
        ]
        return result

    @mcp.tool(title="Inspect and re-decode an archive frame", annotations=readonly)
    async def archive_frame(
        frame_id: FrameId,
        include_layout: IncludeLayout = False,
    ) -> Row:
        """Compare captured fields and original wire bytes with the current decoder.

        Use include_layout to locate a byte, then viewfinder_pin with the archive
        identity, record ID and an optional wire offset to show it to the user.
        found=false means the ID is missing or no longer retained.
        """
        page = await read_page(FrameRange(after_id=frame_id - 1), 1)
        if not page["records"] or (row := page["records"][0])["id"] != frame_id:
            return {
                "found": False,
                "oldest_id": page["oldest_id"],
                "latest_id": page["latest_id"],
            }
        return await detail(row, layout=include_layout)

    @mcp.tool(title="Measure decoder coverage on a fixed corpus", annotations=readonly)
    async def archive_coverage(
        after_id: AfterId = 0,
        through_id: ThroughId | None = None,
        layer: Layer | None = None,
        port: Port | None = None,
        message_id: MessageId | None = None,
        captured_quality: Quality | None = None,
        start_at: StartTime | None = None,
        end_at: EndTime | None = None,
        limit: Annotated[
            int,
            Field(
                ge=1,
                le=256,
                description="Maximum records to re-decode this call; sum current and transitions across pages.",
            ),
        ] = 128,
    ) -> Row:
        """Replay one page from original packet bytes with the installed parser, never on the bus.

        Freeze through_id across pages AND across parser builds. Sum per-page counts;
        transitions compare the stored verdict (left) to today's (right). Examples
        are durable IDs for archive_frame. Unfiltered replay also catches regressions
        from previously good frames. An archive/capture gap isn't an invalid frame.
        """
        page = await read_page(
            FrameRange(
                after_id,
                through_id,
                layer,
                port,
                message_id,
                captured_quality,
                start_at,
                end_at,
            ),
            limit,
        )

        def coverage() -> Row:
            renderer = ReplayDecoder()
            current: Counter[str] = Counter()
            transitions: Counter[str] = Counter()
            examples: dict[str, int] = {}
            unresolved: Counter[tuple[str, str, int | None]] = Counter()
            first: dict[tuple[str, str, int | None], int] = {}
            for row in page.pop("records"):
                decoded = decode(renderer, row)
                verdict = decoded["quality"]
                current[verdict] += 1
                change = f"{row['quality']} -> {verdict}"
                transitions[change] += 1
                examples.setdefault(change, row["id"])
                if verdict in {"partial", "error", "decoder_error"}:
                    key = (
                        verdict,
                        decoded.get("name", row["name"]),
                        decoded.get("message_id", row.get("message_id")),
                    )
                    unresolved[key] += 1
                    first.setdefault(key, row["id"])
            return {
                **page,
                "analyzed": current.total(),
                "current": dict(current),
                "transitions": dict(transitions),
                "example_ids": examples,
                "top_unresolved": [
                    {
                        "quality": k[0],
                        "name": k[1],
                        "message_id": k[2],
                        "count": n,
                        "example_id": first[k],
                    }
                    for k, n in unresolved.most_common(12)
                ],
            }

        return await asyncio.to_thread(coverage)
