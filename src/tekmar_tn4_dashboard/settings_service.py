"""Shared, one-shot device change reviews for the browser and operator MCP."""

from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt
from tekmar_tn4 import BridgeManagement, DeviceIdentity

from .feed import Feed, Row
from .gateway import Gateway
from .peers import Tn4Peer
from .setting_catalog import Setting, apply_setting, inspect_settings

Route = Annotated[
    str,
    Field(
        pattern=r"^[0-4]:[0-9A-Fa-f]{2}:[01][0-9A-Fa-f]$",
        description="Physical port:SS:NN key returned by configuration_devices; subnet and node are hexadecimal.",
    ),
]
Owner = Annotated[
    str,
    Field(
        pattern=r"^[0-9a-f]{32}$",
        description="Opaque route incarnation from device_settings. Discard after a reconnect or change of owner.",
    ),
]
SettingId = Annotated[
    str,
    Field(
        min_length=1,
        max_length=100,
        description="Exact setting ID from device_settings on this route, including its period or instance if present.",
    ),
]
Baseline = Annotated[
    str,
    Field(
        pattern=r"^(?:[0-9a-f]{2}){1,64}$",
        description="Opaque comparison value from the listed setting. Copy unchanged; never construct a payload.",
    ),
]
Value = Annotated[
    StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)],
    Field(
        description="One offered numeric choice, or a value in the offered range and step, in the listed unit."
    ),
]
Ticket = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9_-]{32}$",
        description="Short-lived, single-use ticket returned by preview_setting on this dashboard.",
    ),
]
Confirm = Annotated[
    bool,
    Field(
        strict=True,
        description="True only after the operator explicitly approves the displayed device, setting, old value and new value.",
    ),
]

REVIEW_SECONDS = 180
_MAX_REVIEWS = 64
APPLY_SECONDS = 300


class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class ChangeRequest(_Input):
    peer: Route
    owner: Owner
    setting: SettingId
    baseline: Baseline
    value: Value


class ApplyRequest(_Input):
    ticket: Ticket
    confirmed: Confirm


class DeviceSettings(BaseModel):
    peer: str
    owner: str
    editable: bool
    settings: list[Setting]


class Review(BaseModel):
    ticket: str
    peer: str
    model: str | None
    setting: str
    label: str
    previous: int | float
    value: int | float
    unit: str
    previous_label: str
    value_label: str
    expires_in: int


class ChangeResult(BaseModel):
    status: str


class SettingConflict(ValueError):
    """A review or its underlying observations are no longer applicable."""


@dataclass(frozen=True, slots=True)
class _Pending:
    expires: float
    identity: DeviceIdentity
    request: ChangeRequest
    setting: Setting


class SettingsService:
    def __init__(self, feed: Feed, gateway: Gateway | None) -> None:
        self.feed = feed
        self.gateway = gateway
        self._pending: dict[str, _Pending] = {}

    @property
    def available(self) -> bool:
        g = self.gateway
        return bool(
            g
            and g.client
            and not g.vendor
            and g.mode == "normal"
            and self.feed.status.get("connection") == "online"
            and "block_transfers" in self.feed.status.get("features", ())
        )

    def _peer(self, key: str) -> Tn4Peer:
        peer = self.feed.tn4_peer(key.upper())
        if peer is None:
            raise KeyError("No tN4 device observed on this route")
        if self.feed.primary_key(peer.key) != peer.key:
            raise SettingConflict("Receive-only path; select the primary device route")
        return peer

    def list(self, key: str) -> DeviceSettings:
        peer = self._peer(key)
        return DeviceSettings(
            peer=peer.key,
            owner=peer.owner.hex,
            editable=self.available,
            settings=inspect_settings(peer),
        )

    async def refresh(self, key: str, owner: str) -> Row:
        """Explicit read-only refresh, shared with the browser's block inspector."""
        peer = self._peer(key)
        if not self.available or self.gateway is None or peer.owner.hex != owner:
            raise SettingConflict(
                "Route changed or gateway unavailable; reopen its settings"
            )
        async with asyncio.timeout(APPLY_SECONDS):
            result = await self.gateway.action(
                "refresh-blocks", {"peer": peer.key}, False
            )
        return {
            "peer": peer.key,
            "phase": result["phase"],
            "total": result["total"],
            "completed": result["completed"],
            "empty": result["empty"],
            "missing": len(result["missing"]),
            "failed": result["failed"],
        }

    def _resolve(self, change: ChangeRequest) -> tuple[Tn4Peer, Setting]:
        if not self.available:
            raise SettingConflict(
                "Settings require a connected custom gateway in Normal mode"
            )
        peer = self._peer(change.peer)
        if peer.owner.hex != change.owner or peer.identity is None:
            raise SettingConflict(
                "The device on this route changed; reopen its settings"
            )
        setting = next(
            (s for s in inspect_settings(peer) if s.id == change.setting), None
        )
        if setting is None or change.baseline != setting.baseline:
            raise SettingConflict(
                "The reported setting changed or is unavailable; review it again"
            )
        if not setting.accepts(change.value) or setting.current == change.value:
            raise ValueError(
                "Select a different value from the offered choices or range"
            )
        return peer, setting

    def preview(self, change: ChangeRequest) -> Review:
        peer, setting = self._resolve(change)
        if peer.identity is None:
            raise SettingConflict("Device identity is unavailable")
        now = time.monotonic()
        while self._pending:
            oldest = next(iter(self._pending))
            if (
                len(self._pending) < _MAX_REVIEWS
                and self._pending[oldest].expires > now
            ):
                break
            del self._pending[oldest]
        ticket = secrets.token_urlsafe(24)
        self._pending[ticket] = _Pending(
            now + REVIEW_SECONDS, peer.identity, change, setting
        )

        def label(value: int | float) -> str:
            return next(
                (
                    c.label
                    for c in (*setting.choices, *setting.specials)
                    if c.value == value
                ),
                f"{value:g} {setting.unit}".strip(),
            )

        return Review(
            ticket=ticket,
            peer=peer.key,
            model=peer.model,
            setting=setting.id,
            label=setting.label,
            previous=setting.current,
            value=change.value,
            unit=setting.unit,
            previous_label=label(setting.current),
            value_label=label(change.value),
            expires_in=REVIEW_SECONDS,
        )

    async def apply(self, request: ApplyRequest) -> ChangeResult:
        if not request.confirmed:
            raise ValueError("Explicit operator confirmation is required")
        # Consume before the first await. A timeout or disconnected caller must
        # never replay a write that may already have reached the device.
        pending = self._pending.pop(request.ticket, None)
        if pending is None or pending.expires <= time.monotonic():
            raise SettingConflict(
                "Unknown, expired or already used review; read the current setting"
            )
        g = self.gateway
        peer, setting = self._resolve(pending.request)
        if peer.identity != pending.identity:
            raise SettingConflict(
                "The device or its configuration changed after preview"
            )
        if g is None or g.client is None or g.lock.locked():
            raise SettingConflict(
                "Gateway unavailable or busy; review again before applying"
            )
        async with g.lock, asyncio.timeout(APPLY_SECONDS):
            try:
                status = await apply_setting(
                    self.feed,
                    BridgeManagement(g.client),
                    peer,
                    pending.setting,
                    pending.request.value,
                )
            except ValueError as exc:
                # This input already passed review. A fresh observation or a
                # device-specific guard can still invalidate the offered change.
                raise SettingConflict(str(exc)) from exc
        self.feed.publish(
            "operator",
            "result",
            "Device setting",
            fields={"device": peer.key, "setting": setting.id, "status": status},
        )
        return ChangeResult(status=status)
