"""Inspect the last native reports and refresh one observed path in Normal mode."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from enum import IntEnum
from functools import lru_cache

from tekmar_tn4 import (
    DeviceIdentity,
    DeviceValue,
    FloorLimit,
    NativeBlockBatch,
    NativeReader,
    OperatingPolicyBlock,
    RoomLimit,
    SnowmeltBlock,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Message,
    WritableBlock,
)
from tekmar_tn4.constants import DEFAULT_BLOCK_TIMEOUT
from tekmar_tn4.devices.identity import check_identity
from tekmar_tn4.protocol.tn4 import BlockKey
from tekmar_tn4.protocol.tn4.payloads import sensors
from tekmar_tn4.protocol.tn4.payloads.layouts import (
    BLOCK_SELECTORS,
    FILTER_DATA,
    LOCAL_SCHEDULE_OVERRIDE,
    ONBOARD_HUMIDITY_SETUP,
    RELAY_STATUS,
    SNOW_SLAB_TARGETS,
    LinkCounterBlock,
)
from tekmar_tn4.protocol.tn4.payloads.products import (
    AVAILABILITY_FIELDS,
    NativeProduct,
    block_selectors,
    identify_product,
)

from .feed import MAX_BLOCK_SAMPLES, Feed, Row
from .peers import Tn4Peer, block_label
from .tn4_layout import tn4_spans
from .trace_view import tn4_quality
from .wire_layout import byte_diagram
from .wiring import wiring_map

_654_PRIORITY_BLOCKS = frozenset(
    (
        *SNOW_SLAB_TARGETS,
        SnowmeltBlock.MELT_RUN_TIME,
        SnowmeltBlock.ADDITIONAL_MELT_TIME,
        SnowmeltBlock.STORM_TIME,
    )
)

BLOCK_TITLES = {
    0: "Identification",
    0x01: "Heating terminals and pumps",
    0x02: "Heating reset",
    0x4D: "Mix pump runtime",
    0x50: "Mix pump availability",
    0x04: "Cooling setup",
    0x08: "Fan setup",
    FILTER_DATA: "Filter service",
    sensors.SETUP: "Sensor setup",
    0x14: "Device preferences",
    sensors.ROOM_STATS: "Room temperature statistics",
    **{
        slot.block: slot.name.replace("_", " ").capitalize() + " sensor"
        for slot in sensors.SensorSlot
    },
    RELAY_STATUS: "Relay outputs",
    LOCAL_SCHEDULE_OVERRIDE: "Local schedule override",
    0x58: "Floor cooling",
    0x97: "Heat pump availability",
    0xA3: "Humidity setup",
    ONBOARD_HUMIDITY_SETUP: "Onboard humidity setup",
    **{
        block.value: block.name.replace("_", " ").capitalize()
        for block in (
            *WritableBlock,
            *LinkCounterBlock,
            *FloorLimit,
            *RoomLimit,
            *OperatingPolicyBlock,
            *SnowmeltBlock,
        )
    },
}

# Gateway readings are related to these blocks, not additional payload bytes.
THERMOSTAT_SETTINGS = {
    key.value: {"block": block.value, "control": control}
    for key, block, control in (
        (DeviceValue.MODE_SETTING, WritableBlock.HEATING_SETUP, "mode"),
        (DeviceValue.HEAT_SETPOINTS, WritableBlock.HEATING_SETPOINTS, "heat"),
        (DeviceValue.COOL_SETPOINTS, WritableBlock.COOLING_SETPOINTS, "cool"),
        (DeviceValue.SLAB_SETPOINTS, WritableBlock.FLOOR_SETPOINTS, "floor"),
        (DeviceValue.FAN_PERCENT, WritableBlock.VENTILATION, "fan"),
        (
            DeviceValue.HUMIDITY_SETPOINT_MIN,
            WritableBlock.HUMIDITY_SETPOINTS,
            "humidity_min",
        ),
        (
            DeviceValue.HUMIDITY_SETPOINT_MAX,
            WritableBlock.DEHUMIDITY_SETPOINTS,
            "humidity_max",
        ),
    )
}


def ordered(keys: Iterable[BlockKey]) -> list[BlockKey]:
    return sorted(keys, key=lambda k: (k[0], -1 if k[1] is None else k[1]))


@lru_cache(maxsize=MAX_BLOCK_SAMPLES)
def describe_report(message: Tn4Message) -> Row:
    """Reuse unchanged payload diagrams when one field in the device list changes."""
    fields = message.decoded
    _, payload = tn4_spans(message, fields, expand_slot_mask=False)
    assessment = tn4_quality(message, fields, payload)
    diagram = byte_diagram(message.payload, [payload])
    return {
        "payload_hex": diagram["wire_hex"],
        "layout": diagram["layout"],
        "quality": assessment.quality.value,
        "reason": assessment.reason,
    }


def _entry(block: int, selector: int | None) -> Row:
    return {"block": block, "selector": selector, "title": BLOCK_TITLES.get(block)}


def thermostat_model_blocks(model: str) -> list[Row]:
    """Route-less preview: no read destination or assumed instance selector."""
    return [
        _entry(b, None)
        for b in sorted(NativeProduct(model, "thermostat").candidate_blocks)
        if b not in BLOCK_SELECTORS
    ]


def report_index(feed: Feed, key: str) -> list[Row]:
    peer = feed.tn4_peer(key)
    if peer is None:
        return []
    keys = peer.block_keys
    if peer.path.node:
        keys.update(_plan(feed, peer, peer.identity))
    unanswered = peer.unanswered
    other = None
    if peer.model == "402" and peer.master_loop:
        for pair in wiring_map(feed)["inferred_controllers"]:
            if key in pair:
                other = feed.control_peer(next(path for path in pair if path != key))
                break
    rows = []
    for k in ordered(keys):
        row = _entry(*k)
        if message := peer.block_message(k):
            row.update(describe_report(message))
            if other is not None:
                sibling = other.block_message(k)
                row["comparison"] = {
                    "key": other.key,
                    "loop": other.master_loop,
                    "same_payload": None
                    if sibling is None
                    else sibling.payload == message.payload,
                }
        if k in unanswered:
            row["no_reply"] = True
        rows.append(row)
    return rows


def _plan(feed: Feed, peer: Tn4Peer, identity: DeviceIdentity | None) -> list[BlockKey]:
    keys: set[BlockKey] = {(0, None)}
    for k in peer.block_keys:
        message = peer.block_message(k)
        slots = message.block_slots if message else None
        if slots is not None and slots.header.identifiable:
            keys.add(k)
    identified = identity.product if identity else None
    product = identified
    if identity and not product:
        # A newer J may be absent from the native catalog. Use read hints only
        # when an unambiguous product number agrees with the tHA inventory.
        hint = identify_product(identity.product_number)
        address = peer.address
        inventory = feed.inventory.get(address) if isinstance(address, int) else None
        if (
            hint
            and inventory
            and inventory["port"] == peer.path.port
            and inventory["model"] == hint.model
        ):
            product = hint
    if product:
        available: dict[int, int] = {}
        for block, field in AVAILABILITY_FIELDS.items():
            if observation := peer.block_message((block, None)):
                value = observation.decoded.get(field)
                if isinstance(value, int):
                    available[block] = value
        for b in product.candidate_blocks:
            keys.update(
                (b, s) for s in block_selectors(b, product, peer.path.subnet, available)
            )

    def priority(key: BlockKey) -> int:
        b = key[0]
        if b == 0:
            return 0
        if b in AVAILABILITY_FIELDS or (
            identified
            and identified.family == "snowmelt_control"
            and b == SnowmeltBlock.APPLICATION_MODE
        ):
            return 1
        if identified and identified.model == "654" and b in _654_PRIORITY_BLOCKS:
            return 2
        return 3

    return sorted(ordered(keys), key=priority)


def _tx_failure(batch: NativeBlockBatch) -> str | None:
    tx = batch.tx_result
    if tx is None:
        return (
            "TX expired before transmission"
            if batch.expired_unsent
            else "No TX completion before deadline"
        )
    if tx.completed_frame:
        return None
    if isinstance(tx.reason, IntEnum):
        reason = tx.reason.name.replace("_", " ").lower()
    elif tx.reason is not None:
        reason = f"unknown reason {tx.reason:#x}"
    else:
        reason = "no reason reported"
    return f"TX {tx.status.name.lower()}: {reason}"


async def refresh_blocks(feed: Feed, reader: NativeReader, key: str) -> Row:
    peer = feed.control_peer(key)
    if peer is None or not peer.path.node:
        raise ValueError("Select an observed, addressable tN4 device")
    path = peer.path
    expected = peer.identity
    plan = _plan(feed, peer, expected)
    progress: Row = {
        "key": key,
        "phase": "reading",
        "completed": 0,
        "total": len(plan),
        "empty": 0,
        "missing": [],
        "failed": {},
    }
    feed.block_refresh = progress
    done: set[BlockKey] = set()
    try:
        while plan:
            b, s = plan.pop(0)
            progress.update(block=b, selector=s)
            feed.wake()
            if feed.control_peer(key) is not peer:
                raise RuntimeError("Device path changed during refresh")
            if feed.status["connection"] == "offline":
                raise ConnectionError("Gateway disconnected during refresh")
            query = Tn4BlockQuery(path.address, b, s)
            batch = await reader.read_block_group(
                path.port,
                query,
                source=Tn4Address(0, 0),
                timeout=DEFAULT_BLOCK_TIMEOUT,
            )
            if feed.control_peer(key) is not peer:
                raise RuntimeError("Device path changed during refresh")
            if feed.status["connection"] == "offline":
                raise ConnectionError("Gateway disconnected during refresh")
            if batch.capture_lost:
                raise RuntimeError("Gateway lost capture during the block read")
            if (
                batch.port != path.port
                or batch.query != query
                or (batch.tx_result is not None and batch.tx_result.port != path.port)
            ):
                raise RuntimeError(
                    "Gateway returned a result for a different block request"
                )
            failure = _tx_failure(batch)
            if failure:
                if batch.reports:
                    raise RuntimeError(
                        "Gateway returned a report without a completed block request"
                    )
                progress["failed"][block_label((b, s))] = failure
            elif batch.reports:
                frame = batch.require_report()
                slots = frame.message.block_slots
                if slots is None:
                    raise RuntimeError("Gateway returned an incomplete block report")
                if (
                    len(batch.reports) != 1
                    or frame.port != path.port
                    or not frame.usable_for_state
                    or not query.matches(frame.message)
                ):
                    raise RuntimeError(
                        "Gateway returned a report that does not match the block request"
                    )
                if b == 0:
                    identity = frame.message.identity_block
                    check_identity(expected, identity)
                    expected = DeviceIdentity.from_report(identity)
                    if expected is None:
                        raise RuntimeError("Device identity not confirmed")
                feed.remember_block(peer, frame)
                if not slots.header.support_mask:
                    progress["empty"] += 1
            else:
                label = block_label((b, s))
                progress["missing"].append(label)
                feed.block_unanswered(peer, (b, s))
            done.add((b, s))
            progress["completed"] = len(done)
            if b == 0 and not batch.reports:
                if failure:
                    raise RuntimeError(
                        f"Gateway did not complete the identity block request: {failure}"
                    )
                raise RuntimeError("Device did not answer its identity read")
            if b == 0 or b in AVAILABILITY_FIELDS:
                plan = [k for k in _plan(feed, peer, expected) if k not in done]
                progress["total"] = len(done) + len(plan)
        progress["phase"] = "partial" if progress["failed"] else "complete"
        return progress
    except (Exception, asyncio.CancelledError) as err:
        progress.update(phase="stopped", error=str(err) or type(err).__name__)
        raise
    finally:
        # A reconnect or address move retires the old peer and its progress.
        if feed.peers.get(key) is not peer and feed.block_refresh is progress:
            feed.block_refresh = None
        feed.wake()
