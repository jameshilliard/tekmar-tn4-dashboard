"""Bounded, single-event-loop history shared by every browser."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, TypedDict

from tekmar_tn4 import (
    BlockCacheSnapshot,
    CachedBlock,
    CachedStatus,
    CacheRemoval,
    CaptureGap,
    DeviceIdentity,
    GatewayTraceGap,
    PresenceEvent,
    PresenceSnapshot,
    StatusSnapshot,
    Tn4Cache,
    Tn4Frame,
    Tn4Message,
    Tn4Path,
    Tn4State,
    TrpcMethod,
    TrpcPacket,
)
from tekmar_tn4.devices.state import BLOCK_UPDATE, TAKING_ADDRESS
from tekmar_tn4.native_calendar import SCHEDULE_BLOCKS
from tekmar_tn4.native_setpoint import SETPOINT_BLOCKS
from tekmar_tn4.protocol.tn4 import BlockKey
from tekmar_tn4.protocol.tn4.payloads import BLOCK_SELECTORS
from tekmar_tn4.protocol.tn4.payloads.schedules import SCHEDULE_STATUS
from tekmar_tn4.units import degh_to_fahrenheit

from .endpoints import tn4_key
from .frame_log import FrameLog
from .history import History
from .peers import BlockSample, Peer, Tn4Peer, TrpcPeer
from .presence import PresenceView
from .presentation import data

Row = dict[str, Any]
HISTORY = 1200
WINDOW = 60
MAX_BLOCK_SAMPLES = 256
_CONFIGURED_BLOCKS = SCHEDULE_BLOCKS | SETPOINT_BLOCKS
_CONFIGURED_KEYS = tuple(
    (block, selector)
    for block in _CONFIGURED_BLOCKS
    for selector in (
        range(BLOCK_SELECTORS[block].mask + 1) if block in BLOCK_SELECTORS else (None,)
    )
)


class PortTraffic(TypedDict):
    port: int
    rx: int
    tx: int
    invalid: int
    last: float | None


class Feed:
    def __init__(self, capacity: int = HISTORY) -> None:
        self.events: deque[Row] = deque(maxlen=capacity)
        self.history = History()
        self.frame_log: FrameLog | None = None
        self.seq = 0
        self.block_version = 0
        self.operating_version = 0
        self.block_refresh: Row | None = None
        self.changed = asyncio.Event()
        self.status: Row = {
            "connection": "connecting",
            "mode": None,
            "trace": False,
            "errors": False,
            "features": [],
            "revision": None,
        }
        self.ports: list[PortTraffic] = []
        self.bins: list[deque[tuple[int, int]]] = []
        self.set_ports(range(5))
        self.counters: dict[str, Row] = {}
        self.presence = PresenceView()
        self.reset_sources()

    def set_ports(self, ports: range) -> None:
        if len(self.ports) == len(ports):
            return
        self.ports = [
            {"port": p, "rx": 0, "tx": 0, "invalid": 0, "last": None} for p in ports
        ]
        self.bins = [deque(maxlen=WINDOW) for _ in ports]

    def reset_sources(self) -> None:
        self.retained: dict[Tn4Path, dict[BlockKey, Tn4Message]] = {}
        self.cache = Tn4Cache()
        self.operating = self.cache.operating
        self.operating_version += 1
        self.status.pop("status_cache", None)
        self.status.pop("block_cache", None)
        self.status.pop("presence", None)
        self.presence.clear()
        self.block_refresh = None
        self.inventory: dict[int, Row] = {}
        self.peers: dict[str, Peer] = {}
        self.tn4_state = Tn4State(on_invalidate=self._discard_peer)
        self.counters.clear()

    def _discard_peer(self, path: Tn4Path) -> None:
        key = tn4_key(path.port, path.subnet, path.node)
        self.peers.pop(key, None)
        if self.block_refresh and self.block_refresh["key"] == key:
            self.block_refresh = None

    def _drop_cached_path(self, path: Tn4Path) -> None:
        self.retained.pop(path, None)
        for affected in self.cache.forget(path) - {path}:
            self._update_display(affected)
        self.operating_version += 1

    def publish(self, layer: str, direction: str, name: str, **detail: Any) -> Row:
        self.seq += 1
        now = time.time()
        event = {
            "seq": self.seq,
            "at": now,
            "layer": layer,
            "direction": direction,
            "name": name,
            **detail,
        }
        self.events.append(event)
        record = self.history.record(event)
        if self.frame_log is not None:
            self.frame_log.offer(
                record,
                len(self.ports),
                local_alerts=self.status.get("alert_inputs") is not None,
            )
        port = detail.get("port")
        if layer == "tn4" and isinstance(port, int) and 0 <= port < len(self.ports):
            entry = self.ports[port]
            entry["last"] = now
            if direction == "rx":
                entry["rx"] += 1
            elif direction == "tx":
                entry["tx"] += 1
            elif direction == "rx_invalid":
                entry["invalid"] += 1
            buckets = self.bins[port]
            tick = int(now)
            count = buckets.pop()[1] if buckets and buckets[-1][0] == tick else 0
            buckets.append((tick, count + 1))
        self.wake()
        return event

    def wake(self) -> None:
        """Notify dashboards of a state change without inventing a trace event."""
        self.changed.set()
        self.changed = asyncio.Event()

    def state(self, message: str, **values: Any) -> None:
        self.status.update(values)
        self.publish("system", "info", message, fields=values)

    def gap(self, gap: CaptureGap, **detail: Any) -> None:
        self.peers = {
            key: peer
            for key, peer in self.peers.items()
            if not isinstance(peer, Tn4Peer) or not gap.affects(peer.path.port)
        }
        self.tn4_state.observe(gap)
        # UART trace loss invalidates edit baselines, not the independent MCU
        # directories. Restore the display with a new owner and no RX history.
        for path in self.retained:
            if gap.affects(path.port):
                self._update_display(path)
        if self.block_refresh and self.block_refresh["key"] not in self.peers:
            self.block_refresh = None
        lost = gap.dropped
        fields: Row = {"dropped": str(lost)}
        if isinstance(gap, GatewayTraceGap):
            detail["ports"] = list(gap.ports)
            ports = ", ".join(map(str, gap.ports))
            reason = f"Gateway dropped {lost} trace records across ports {ports}"
        else:
            reason = f"Host capture buffer dropped {lost} records"
        self.publish(
            "system",
            "gap",
            "Capture gap",
            fields=fields,
            quality="info",
            notice=f"Capture gap: {lost} records lost",
            reason=reason,
            **detail,
        )

    def tn4_peer(self, key: str) -> Tn4Peer | None:
        peer = self.peers.get(key)
        return peer if isinstance(peer, Tn4Peer) else None

    def primary_key(self, key: str) -> str:
        """A confirmed alternate receive path is not a separate control target."""
        if self.status.get("mode") == "normal" and "presence" in self.status:
            return self.presence.routes.get(key, key)
        return key

    def control_peer(self, key: str) -> Tn4Peer | None:
        """Never redirect a read or write to a different route."""
        return self.tn4_peer(key) if self.primary_key(key) == key else None

    def peer_details(self, peer: Peer) -> Row:
        if not isinstance(peer, Tn4Peer):
            return peer.details()
        view = self._view(peer.path)
        record = peer.details(view)
        record["cached_state"] = view is self.cache.state
        record["operating_owner"] = peer.owner.hex
        record["operating_samples"] = self.status_samples(peer.key)
        return record

    def status_samples(self, key: str | None = None) -> list[Row]:
        result = []
        for slot, row in sorted(self.operating.items()):
            source = tn4_key(row.path.port, row.path.subnet, row.path.node)
            if key is None or source == key:
                result.append(
                    {
                        "slot": slot,
                        "key": source,
                        "name": row.message.name,
                        "message_id": row.message.message_id,
                        "observed_seconds": row.observed_seconds,
                        "capture_gap": row.capture_gap,
                        "predates_return": row.predates_return,
                        "fields": row.decoded,
                    }
                )
        return result

    def presence_update(self, event: PresenceSnapshot | PresenceEvent) -> None:
        """Retire only physical routes missing from a consistent MCU directory."""
        self.presence.apply(event, time.time())
        if isinstance(event, PresenceSnapshot):
            self.status["presence"] = data(event.stats)
            if event.retired_paths:
                for path in event.retired_paths:
                    self.tn4_state.forget(path)
                    self._drop_cached_path(path)
        self.wake()

    def status_update(
        self, event: StatusSnapshot | CachedStatus | CacheRemoval
    ) -> None:
        """Keep RAM observations separate from live frames and presence evidence."""
        for path in self.cache.apply_status(event):
            self._update_display(path)
        self.operating_version += 1
        self.wake()

    def _view(self, path: Tn4Path) -> Tn4State:
        # An identified MCU route owns its canonical observations. Alternate
        # paths, Raw sessions and older gateways still have the live reducer.
        if self.cache.state.identity(path) is not None:
            return self.cache.state
        return self.tn4_state

    def _update_display(self, path: Tn4Path) -> None:
        key = tn4_key(path.port, path.subnet, path.node)
        peer = self.tn4_peer(key)
        view = self._view(path)
        if peer is None:
            if view is self.tn4_state:
                return
            self.peers[key] = peer = Tn4Peer(
                key=key, path=path, cached_blocks=self.retained.get(path, {})
            )
            self._blocks_changed(peer)
        elif not peer.count and view is self.tn4_state:
            self._discard_peer(path)
            return
        peer.update_state(view, self.seq)

    def _presence_identity(self, path: Tn4Path) -> DeviceIdentity | None:
        block = self.retained.get(path, {}).get((0, None))
        return DeviceIdentity.from_report(
            block.identity_block if block else None, self.tn4_state.identity(path)
        )

    def presence_records(self) -> list[dict[str, object]]:
        return self.presence.records(self._presence_identity)

    def observe(self, frame: Tn4Frame) -> str:
        path = Tn4Path.from_frame(frame)
        key = tn4_key(path.port, path.subnet, path.node)
        self.presence.heard(key, time.time())
        report = frame.message.block_report
        # Both capture and directed replies must pass the same ordering check
        # before changing the client's calendar or setpoint state.
        changes = (
            ()
            if report and report.block_id in _CONFIGURED_BLOCKS
            else self.tn4_state.observe(frame)
        )
        if frame.message_id == TAKING_ADDRESS:
            for moved in changes:
                self._drop_cached_path(moved)
        if report is not None and not report.block_id:
            current = self.tn4_state.identity(path)
            cached = self.cache.state.identity(path)
            if current and cached and current.merge(cached) is None:
                self._discard_peer(path)
                self._drop_cached_path(path)
        peer = self.tn4_peer(key)
        if peer is None:
            self.peers[key] = peer = Tn4Peer(
                key=key, path=path, cached_blocks=self.retained.get(path, {})
            )
        peer.seen(f"0x{frame.message_id:03X}", time.time(), self.seq + 1)
        peer.reports[frame.message_id] = frame.message
        if report is not None:
            self.remember_block(peer, frame)
        if changes and frame.message_id in (BLOCK_UPDATE, SCHEDULE_STATUS):
            cause = BlockSample(frame, time.monotonic())
            for affected in changes:
                target = self.tn4_peer(
                    tn4_key(affected.port, affected.subnet, affected.node)
                )
                if target and self._retire_invalidated(target, cause):
                    self._blocks_changed(target)
        for changed in set((*changes, path)):
            row = self.tn4_peer(tn4_key(changed.port, changed.subnet, changed.node))
            if row is not None:
                row.update_state(self._view(changed), self.seq + 1)
        return key

    def _blocks_changed(self, peer: Tn4Peer) -> None:
        self.block_version += 1
        peer.block_version = self.block_version
        self.wake()

    def cache_update(
        self, event: BlockCacheSnapshot | CachedBlock | CacheRemoval
    ) -> None:
        """Restore display values, never received frames or edit baselines."""
        sample_count = len(self.operating)
        paths = self.cache.apply_blocks(event, live_identity=self.tn4_state.identity)
        if len(self.operating) != sample_count:
            self.operating_version += 1
        rows: dict[Tn4Path, dict[BlockKey, Tn4Message]] = {}
        for block in self.cache.blocks.values():
            if block.path in paths:
                rows.setdefault(block.path, {})[block.slots.header.key] = block.message
        for path in paths:
            previous = self.retained.pop(path, {})
            current = rows.get(path, {})
            if current:
                self.retained[path] = current
            peer = self.tn4_peer(tn4_key(path.port, path.subnet, path.node))
            identity = self.cache.state.identity(path)
            if (
                peer
                and peer.identity
                and identity
                and not identity.merge(peer.identity)
            ):
                # A replacement must not inherit a pending review or live reports.
                self.tn4_state.forget(path)
                peer = None
            if peer:
                for key in previous.keys() - current.keys():
                    peer.blocks.pop(key, None)
                peer.cached_blocks = current
                if previous != current:
                    self._blocks_changed(peer)
            self._update_display(path)
        self.wake()

    def block_unanswered(self, peer: Tn4Peer, slot: BlockKey) -> None:
        """Remember completed, unanswered dashboard reads for this route only."""
        misses = peer.unanswered
        if slot not in misses:
            if len(misses) >= MAX_BLOCK_SAMPLES:
                del misses[next(iter(misses))]
            misses[slot] = True
            self._blocks_changed(peer)

    def _retire_invalidated(self, peer: Tn4Peer, cause: BlockSample) -> bool:
        """Follow the client's per-route revisions without touching the display cache."""
        removed = False
        for key in _CONFIGURED_KEYS:
            revision = self.tn4_state.block_revision(peer.path, key)
            prior = peer.invalidated.get(key)
            if not revision or (prior and revision == prior[0]):
                continue
            if self.tn4_state.block(peer.path, *key) is not None:
                continue
            # Trace and directed replies can arrive in either order. A delayed
            # invalidation must not roll back the timestamp of the row it retires.
            cutoff = prior[1] if prior and prior[1].supersedes(cause) else cause
            if (retired := peer.blocks.pop(key, None)) is not None:
                if retired.elapsed_ms_since(cutoff) > 0:
                    cutoff = retired
                removed = True
            peer.invalidated[key] = revision, cutoff
        return removed

    def remember_block(self, peer: Tn4Peer, frame: Tn4Frame) -> None:
        """Keep one actual report per block/instance without synthesizing trace events."""
        report = frame.message.block_report
        if (
            report is None
            or self.tn4_peer(peer.key) is not peer
            or frame.port != peer.path.port
            or Tn4Path.from_frame(frame) != peer.path
        ):
            return
        slot = report.key
        samples = peer.blocks
        previous = samples.get(slot)
        current = BlockSample(frame, time.monotonic())
        # Trace and the addressed response can carry the same observation.
        if previous and not current.supersedes(previous):
            return
        invalidated = peer.invalidated.get(slot)
        if invalidated and current.elapsed_ms_since(invalidated[1]) <= 0:
            return
        retired = False
        if report.block_id in _CONFIGURED_BLOCKS and self.tn4_state.observe(frame):
            retired = self._retire_invalidated(peer, current)
        answered = peer.unanswered.pop(slot, False)
        if slot not in samples and len(samples) >= MAX_BLOCK_SAMPLES:
            oldest = next(iter(samples))
            del samples[oldest]
        samples[slot] = current
        if previous is None or previous.frame.body != frame.body or answered or retired:
            self._blocks_changed(peer)

    def stock_report(self, packet: TrpcPacket) -> str | None:
        addr = packet.get("address")
        if addr is None or addr == 0xFFFF:
            return None
        key = f"tha:{addr}"
        peer = self.peers.get(key)
        if not isinstance(peer, TrpcPeer):
            self.peers[key] = peer = TrpcPeer(key=key, address=addr)
        peer.seen(packet.method_name, time.time(), self.seq + 1)
        peer.reports[packet.method_id] = packet
        if (
            packet.method is TrpcMethod.CURRENT_TEMPERATURE
            and (temp := packet.get("temp")) is not None
        ):
            peer.temperature_f = degh_to_fahrenheit(temp)
        return key

    def snapshot(self, since: int | None = None) -> Row:
        head = self.events[0]["seq"] if self.events else self.seq + 1
        reset = since is None or since < head - 1 or since > self.seq
        events = (
            list(self.events)[-150:]
            if reset
            else [e for e in self.events if e["seq"] > since]
        )
        now = int(time.time())
        ports = []
        for port, bins in zip(self.ports, self.bins, strict=True):
            counts = dict(bins)
            ports.append(
                {
                    **port,
                    "activity": [
                        counts.get(t, 0) for t in range(now - WINDOW + 1, now + 1)
                    ],
                }
            )
        return {
            "type": "snapshot" if reset else "delta",
            "seq": self.seq,
            "block_refresh": self.block_refresh,
            "operating_version": self.operating_version,
            "events": events,
            "skipped": max(0, events[0]["seq"] - 1 - since)
            if reset and events and since is not None
            else 0,
            "status": {
                **self.status,
                "presence_devices": self.presence_records(),
                "frame_log": self.frame_log.status()
                if self.frame_log
                else {"enabled": False},
            },
            "ports": ports,
            "device_details": {
                r["key"]: {
                    k: r.get(k)
                    for k in (
                        "key",
                        "address",
                        "owner",
                        "controls",
                        "settings",
                        "raw_settings",
                        "fan_step",
                        "setback_events",
                    )
                }
                for r in self.inventory.values()
                if reset or r.get("updated_seq", 0) > (since or 0)
            },
            "devices": [
                {
                    k: d.get(k)
                    for k in (
                        "key",
                        "address",
                        "owner",
                        "model",
                        "family",
                        "software_version",
                        "port",
                        "temperature_f",
                        "controls",
                    )
                }
                for d in self.inventory.values()
            ],
            "peers": [peer.summary() for peer in self.peers.values()],
            "counters": list(self.counters.values()),
        }
