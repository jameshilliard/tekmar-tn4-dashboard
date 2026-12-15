"""Observed tN4 routes and gateway tRPC addresses are different identities."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict
from uuid import UUID, uuid4

from tekmar_tn4 import (
    DeviceIdentity,
    LoopKind,
    Tn4Frame,
    Tn4Message,
    Tn4Path,
    Tn4State,
    TrpcPacket,
    WaterSource,
)
from tekmar_tn4.protocol.tn4 import BlockKey

from .presentation import data

type DisplayUnit = Literal["F", "C"]
_DEVICE_PREFERENCES = 0x14


class PeerReading(TypedDict):
    key: str
    address: int | None
    count: int
    last: float | None
    message: str | None
    temperature_f: float | None


class PeerSummary(PeerReading):
    display_unit: DisplayUnit | None
    port: int | None
    subnet: int | None
    node: int | None
    model: str | None
    family: str | None
    software_version: str | None
    calling: bool | None
    block_version: int | None


def block_label(key: BlockKey) -> str:
    block, selector = key
    return f"{block:#04x}" + (f" / {selector}" if selector is not None else "")


@dataclass(frozen=True, slots=True)
class BlockSample:
    frame: Tn4Frame
    received_at: float

    def elapsed_ms_since(self, previous: BlockSample) -> int:
        # Unwrap the 32-bit gateway clock to the epoch nearest host elapsed time.
        period = 1 << 32
        expected_ms = round((self.received_at - previous.received_at) * 1000)
        delta = self.frame.timestamp_ms - previous.frame.timestamp_ms
        return delta + ((expected_ms - delta + period // 2) // period) * period

    def supersedes(self, previous: BlockSample) -> bool:
        delta = self.elapsed_ms_since(previous)
        return delta > 0 or (delta == 0 and self.frame.body != previous.frame.body)


@dataclass(slots=True, kw_only=True)
class SeenPeer:
    key: str
    count: int = 0
    updated_seq: int = 0
    last: float | None = None
    message: str | None = None
    temperature_f: float | None = None

    def seen(self, name: str | None, at: float, seq: int) -> None:
        self.message, self.last, self.updated_seq = name, at, seq
        self.count += 1


@dataclass(slots=True, kw_only=True)
class Tn4Peer(SeenPeer):
    path: Tn4Path
    owner: UUID = field(default_factory=uuid4)
    identity: DeviceIdentity | None = None
    family: str | None = None
    water: WaterSource | None = None
    calling: bool | None = None
    block_version: int | None = None
    reports: dict[int, Tn4Message] = field(default_factory=dict)
    blocks: dict[BlockKey, BlockSample] = field(default_factory=dict)
    cached_blocks: dict[BlockKey, Tn4Message] = field(default_factory=dict)
    unanswered: dict[BlockKey, bool] = field(default_factory=dict)
    invalidated: dict[BlockKey, tuple[int, BlockSample]] = field(default_factory=dict)

    def block_message(self, key: BlockKey) -> Tn4Message | None:
        if cached := self.cached_blocks.get(key):
            return cached
        return observed.frame.message if (observed := self.blocks.get(key)) else None

    @property
    def block_keys(self) -> set[BlockKey]:
        return self.blocks.keys() | self.cached_blocks.keys()

    @property
    def model(self) -> str | None:
        product = self.identity.product if self.identity else None
        return product.model if product else None

    @property
    def address(self) -> int | None:
        return self.path.address.tha_address(self.path.port)

    @property
    def display_unit(self) -> DisplayUnit | None:
        message = self.block_message((_DEVICE_PREFERENCES, None))
        if not message:
            return None
        match message.decoded.get("units"):
            case 0:
                return "F"
            case 1:
                return "C"
        return None

    @property
    def master_loop(self) -> str | None:
        water = self.water
        if (
            water
            and water.announces_own_subnet
            and (loop := water.assignment)
            and loop.subnet == self.path.subnet
        ):
            if loop.kind is LoopKind.BOILER:
                return "Boiler"
            if loop.mix_number is not None:
                return f"Mix {loop.mix_number}"
        return None

    def update_state(self, state: Tn4State, seq: int) -> None:
        self.updated_seq = seq
        self.identity = state.identity(self.path)
        self.water = state.water_source(self.path)
        product = self.identity.product if self.identity else None
        self.family = (
            product.family
            if product
            else "snowmelt"
            if state.snowmelt(self.path)
            else "plant"
            if state.plant_registers(self.path)
            else None
        )
        air = state.air_channels(self.path)
        channels = [ch for ch in (air.heat, air.cool) if ch] if air else []
        latest = state.air_frame(self.path)
        channels.sort(key=lambda ch: ch.frame is not latest)
        self.temperature_f = next(
            (t for ch in channels if (t := ch.reading.temperature_f) is not None), None
        )
        if self.temperature_f is None and (climate := state.climate(self.path)):
            self.temperature_f = climate.room_temperature_f
        self.calling = any(ch.reading.calling for ch in channels) if channels else None

    def summary(self) -> PeerSummary:
        return {
            "key": self.key,
            "port": self.path.port,
            "subnet": self.path.subnet,
            "node": self.path.node,
            "count": self.count,
            "last": self.last,
            "model": self.model,
            "family": self.family,
            "address": self.address,
            "software_version": self.identity.software_version
            if self.identity
            else None,
            "message": self.message,
            "temperature_f": self.temperature_f,
            "display_unit": self.display_unit,
            "calling": self.calling,
            "block_version": self.block_version,
        }

    def details(self, state: Tn4State) -> dict[str, Any]:
        path = self.path
        row: dict[str, Any] = dict(self.summary())
        climate = state.climate(path)
        if climate is not None:
            row["heat_stage1_active"] = climate.heat_stage1_active
        if self.block_version is None:
            del row["block_version"]
        if self.block_keys:
            row["blocks"] = {
                block_label(k): m.decoded
                for k in self.block_keys
                if (m := self.block_message(k))
            }
        if self.unanswered:
            row["unanswered_blocks"] = {
                block_label(k): v for k, v in self.unanswered.items()
            }
        return {
            **row,
            "updated_seq": self.updated_seq,
            "values": {f"0x{k:03X}": m.decoded for k, m in self.reports.items()},
            "identity": data(self.identity),
            "climate": data(climate),
            "group_reports": [
                {"message_id": frame.message_id, "fields": frame.decoded}
                for frame in state.group_reports_for(path)
            ],
            "snowmelt": data(state.snowmelt(path)),
            "fault": data(state.fault_report(path)),
            "line": data(state.line_reports_for(path)),
            "water": data(state.water_source(path)),
            "setpoint": data(state.setpoint_control(path)),
            "io": data(state.io_for(path)),
            "plant": data(state.plant_registers(path)),
            "schedule": data(state.schedule(path)),
        }


@dataclass(slots=True, kw_only=True)
class TrpcPeer(SeenPeer):
    address: int
    reports: dict[int, TrpcPacket] = field(default_factory=dict)

    def reading(self) -> PeerReading:
        return {
            "key": self.key,
            "address": self.address,
            "count": self.count,
            "last": self.last,
            "message": self.message,
            "temperature_f": self.temperature_f,
        }

    def summary(self) -> PeerSummary:
        return {
            **self.reading(),
            "display_unit": None,
            "port": None,
            "subnet": None,
            "node": None,
            "model": None,
            "family": None,
            "software_version": None,
            "calling": None,
            "block_version": None,
        }

    def details(self) -> dict[str, Any]:
        row: dict[str, Any] = dict(self.reading())
        if self.temperature_f is None:
            del row["temperature_f"]
        return {
            **row,
            "updated_seq": self.updated_seq,
            "values": {
                p.method_name or str(k): dict(p.body) for k, p in self.reports.items()
            },
        }


type Peer = Tn4Peer | TrpcPeer
