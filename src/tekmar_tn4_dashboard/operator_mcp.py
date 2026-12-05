"""Explicitly authorized device configuration over a separate MCP endpoint."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from tekmar_tn4 import TekmarError

from .feed import Row
from .mcp_schema import PageSize
from .peers import Tn4Peer
from .settings_service import (
    ApplyRequest,
    Baseline,
    ChangeRequest,
    ChangeResult,
    Confirm,
    Owner,
    Review,
    Route,
    SettingId,
    SettingsService,
    Ticket,
    Value,
)

OPERATOR_MCP_PATH = "/mcp/operator"


@contextmanager
def _tool_errors() -> Iterator[None]:
    try:
        yield
    except TimeoutError as exc:
        raise ToolError(
            "Change not verified before timeout; read the current setting. Do not retry automatically."
        ) from exc
    except (ValueError, KeyError, OSError, RuntimeError, TekmarError) as exc:
        raise ToolError(str(exc) or type(exc).__name__) from exc


def operator_server(service: SettingsService) -> MCPServer:
    mcp = MCPServer(
        "tekmarshark-operator",
        log_level="WARNING",
        instructions=(
            "End-device configuration only. Locate the exact physical route with configuration_devices. "
            "Use device_settings to inspect the latest observed settings, then preview_setting. "
            "Show the operator the device, route, old and proposed values with units or choice labels. "
            "Only call apply_setting for a specific change explicitly authorized by the operator. "
            "Never test a write or retry an unverified write. For traces and historical data use the passive /mcp server."
        ),
    )
    readonly = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )

    @mcp.tool(title="List observed configuration routes", annotations=readonly)
    async def configuration_devices(
        after: Route | None = None, limit: PageSize = 32
    ) -> Row:
        """Find an identified physical device by model, port, subnet and node. No bus I/O.

        Routes are not unique product serial numbers. Continue with next_after if present.
        A route can be visible with no confirmed writable settings. Use device_settings
        on the intended route, not another route with the same model.
        """
        rows = sorted(
            (
                p
                for p in service.feed.peers.values()
                if isinstance(p, Tn4Peer)
                and p.identity
                and p.key > (after or "").upper()
            ),
            key=lambda p: p.key,
        )
        return {
            "available": service.available,
            "devices": [
                {
                    "peer": p.key,
                    "port": p.path.port,
                    "subnet": p.path.subnet,
                    "node": p.path.node,
                    "model": p.model,
                    "family": p.family,
                    "software_version": p.identity.software_version
                    if p.identity
                    else None,
                }
                for p in rows[:limit]
            ],
            "next_after": rows[limit - 1].key if len(rows) > limit else None,
        }

    @mcp.tool(title="Inspect current editable device settings", annotations=readonly)
    async def device_settings(
        peer: Route,
        group: Annotated[
            str | None,
            Field(
                max_length=100,
                description="Optional exact group from an earlier result. Omit to see all groups.",
            ),
        ] = None,
        setting: SettingId | None = None,
        after: SettingId | None = None,
        limit: PageSize = 16,
    ) -> Row:
        """Read this route's cached configuration, units, allowed choices and comparison baselines.

        No gateway or device requests. Use next_after to page with the same filters;
        select one exact setting to get its full list of choices if the summary omits
        them. Some models or incomplete reports have no verified editors. Do not
        invent a missing setting or substitute another route's baseline.
        """
        with _tool_errors():
            listing = service.list(peer)
        rows = sorted(
            (
                s
                for s in listing.settings
                if (group is None or s.group == group)
                and (setting is None or s.id == setting)
                and s.id > (after or "")
            ),
            key=lambda s: s.id,
        )
        page = []
        for entry in rows[:limit]:
            row = entry.model_dump()
            if len(entry.choices) > 16 and setting is None:
                del row["choices"]
                row["choice_count"] = len(entry.choices)
            page.append(row)
        return {
            "peer": listing.peer,
            "owner": listing.owner,
            "editable": listing.editable,
            "groups": sorted({s.group for s in listing.settings}),
            "settings": page,
            "next_after": rows[limit - 1].id if len(rows) > limit else None,
        }

    @mcp.tool(
        title="Refresh this device's configuration from the bus",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def refresh_device_settings(peer: Route, owner: Owner) -> Row:
        """Explicitly request the identified device's known configuration blocks.

        Sends read requests in Normal mode; never sends a setting update. Use if
        settings are missing or a write had an uncertain outcome, not on a timer.
        This can take several minutes and occupies the operator connection. A
        missing reply is not proof the feature is unsupported. `completed` counts
        processed requests; `failed` lists incomplete transmissions separately from
        `missing` replies. A partial refresh can still yield usable settings. Call
        device_settings again for the available values and new baselines.
        """
        try:
            return await service.refresh(peer, owner)
        except TimeoutError as exc:
            raise ToolError(
                "Refresh timed out; inspect the reports already received."
            ) from exc
        except (ValueError, KeyError, OSError, RuntimeError, TekmarError) as exc:
            raise ToolError(str(exc) or type(exc).__name__) from exc

    @mcp.tool(
        title="Preview one device setting",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    )
    async def preview_setting(
        peer: Route, owner: Owner, setting: SettingId, baseline: Baseline, value: Value
    ) -> Review:
        """Validate one proposed change and reserve a short-lived review in dashboard memory.

        Copies the identity and current report; does not send a gateway or bus frame.
        Return the old and new labels and route to the operator. The ticket is private;
        do not put it in a trace, note or URL. A later change or reconnect can invalidate it.
        """
        with _tool_errors():
            return service.preview(
                ChangeRequest(
                    peer=peer,
                    owner=owner,
                    setting=setting,
                    baseline=baseline,
                    value=value,
                )
            )

    @mcp.tool(
        title="Apply an explicitly approved device change",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    async def apply_setting(ticket: Ticket, confirmed: Confirm) -> ChangeResult:
        """Consume one reviewed ticket and conditionally write to the actual end device.

        Only after specific operator approval. Rechecks identity, allowed values and
        current configuration. Requires device readback, not merely a link ACK. A stale
        or used ticket is rejected. On transport failure or timeout the outcome may
        be unknown; inspect the device and do not automatically preview and retry.
        """
        with _tool_errors():
            return await service.apply(ApplyRequest(ticket=ticket, confirmed=confirmed))

    return mcp
