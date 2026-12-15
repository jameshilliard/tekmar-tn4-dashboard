"""Byte-aligned display spans. Unknown layouts stay opaque."""

from __future__ import annotations

from tekmar_tn4 import (
    ALERT_INPUT_METHOD,
    AlertInput,
    AlertInputReading,
    ErrorReason,
    ErrorSource,
    FailureReason,
    FirmwareInfo,
    GatewayErrorCounter,
    Packet,
    ProtocolError,
    Subscriptions,
    Tn4Address,
    Tn4Frame,
    Tn4Message,
    TrpcMethod,
    TrpcPacket,
    TrpcService,
)
from tekmar_tn4.management import BridgeMethod
from tekmar_tn4.protocol.bridge import (
    ADD_SUBSCRIPTION,
    Announcement,
    UpdatePhase,
    UpdateSession,
    decode_port_mask,
)
from tekmar_tn4.protocol.tn4 import DecodeAssessment, DecodeQuality, assess_observation
from tekmar_tn4.protocol.trpc import method_spec

from .presentation import client_role
from .tn4_layout import tn4_spans
from .wire_layout import Span, Values, group, span

_BLOCK_SELECTOR = [
    (2, "Block"),
    (1, "Selector mask"),
    (1, "Selector"),
]
_BLOCK_RESULTS = {
    0: "complete",
    1: "expired",
    2: "pin unavailable",
    3: "link fault",
    4: "more peers",
    5: "control queue full",
}


def transfer_fields(message: TrpcPacket) -> list[tuple[int, str]] | None:
    method, service, body = message.method_id, message.service, message.extra
    if service in {TrpcService.REQUEST, TrpcService.RESPONSE_REQUEST}:
        if method == BridgeMethod.NORMAL_BLOCK_READ and len(body) == 10:
            return [(1, "Bus"), (1, "Subnet"), (4, "Node mask"), *_BLOCK_SELECTOR]
        if method == BridgeMethod.NORMAL_STATUS_READ and len(body) >= 6:
            return [
                (1, "Bus"),
                (1, "Peer filter"),
                (1, "Subnet"),
                (1, "Node"),
                (2, "Native request ID"),
            ]
    if method == BridgeMethod.NORMAL_BLOCK_EDIT:
        if (
            service in {TrpcService.UPDATE, TrpcService.RESPONSE_UPDATE}
            and len(body) > 9
        ):
            n = body[8]
            if 0 < n < len(body) - 9:
                return [
                    (1, "Bus"),
                    (1, "Subnet"),
                    (1, "Node"),
                    *_BLOCK_SELECTOR,
                    (1, "Support mask"),
                    (1, "Baseline length"),
                    (n, "Baseline fields"),
                    (len(body) - 9 - n, "Proposed fields"),
                ]
        if service is TrpcService.REPORT and len(body) == 4:
            return [(1, "Bus"), (1, "Edit result"), (1, "Guard TX"), (1, "Update TX")]
    if service is TrpcService.REPORT and len(body) >= 3:
        prefix = [(1, "Bus"), (1, "Read result")]
        if method == BridgeMethod.NORMAL_BLOCK_READ:
            prefix.append((1, "Request TX"))
        if method in {BridgeMethod.NORMAL_BLOCK_READ, BridgeMethod.NORMAL_STATUS_READ}:
            frame_result = body[1] == 0 or (
                method == BridgeMethod.NORMAL_BLOCK_READ and body[1] == 4
            )
            if not frame_result and len(body) == 3:
                return [*prefix[:2], (1, "Request TX")]
            size = len(body) - len(prefix) - 4
            if frame_result and size > 0:
                return [*prefix, (4, "Gateway ms"), (size, "Native frame")]
    return None


def _keyed_rejection(body: bytes) -> bool:
    method = int.from_bytes(body[:4], "little")
    return method in BridgeMethod and BridgeMethod(method).echoes_port_key


def management_fields(message: TrpcPacket) -> list[tuple[int, str]] | None:
    method, service, body = message.method_id, message.service, message.extra
    if method not in BridgeMethod or service is None:
        return None
    if method in {
        BridgeMethod.NORMAL_BLOCK_READ,
        BridgeMethod.NORMAL_BLOCK_EDIT,
        BridgeMethod.NORMAL_STATUS_READ,
    }:
        return transfer_fields(message)
    if method == BridgeMethod.TRAFFIC_COUNTS:
        path = [(1, "Bus"), (1, "Subnet"), (1, "Node")]
        totals = [(4, k) for k in ("RX valid", "TX ACK", "TX no ACK", "TX failed")]
        if service is TrpcService.REQUEST:
            return {0: [], 1: path[:1], 2: [(2, "Index")], 3: path}.get(len(body))
        if service is TrpcService.RESPONSE_REQUEST:
            return {
                2: [(2, "Index")],
                8: [(2, "Capacity"), (2, "Used"), (4, "Generation")],
                20: [*path, (1, "Present"), *totals],
                21: [(2, "Index"), *path, *totals],
                29: [
                    *path[:1],
                    *totals,
                    (4, "RX invalid"),
                    (4, "RX untracked"),
                    (4, "TX unattributed"),
                ],
            }.get(len(body))
    if method == BridgeMethod.ERROR_REPORTING:
        if service is TrpcService.REQUEST and len(body) == 2:
            return [(1, "Source"), (1, "Reason")]
        if (
            service in {TrpcService.REPORT, TrpcService.RESPONSE_REQUEST}
            and len(body) == 10
        ):
            return [(1, "Source"), (1, "Reason"), (4, "Last ms"), (4, "Count")]
        if service in {
            TrpcService.RESPONSE_REQUEST,
            TrpcService.UPDATE,
            TrpcService.RESPONSE_UPDATE,
        }:
            return [(1, "Source mask")]
    if method == BridgeMethod.NORMAL_IDENTITY and service in {
        TrpcService.REQUEST,
        TrpcService.RESPONSE_REQUEST,
    }:
        return [(1, "Bus"), (1, "Subnet"), (1, "Node")]
    if method == BridgeMethod.STATS:
        if service == TrpcService.REQUEST:
            return [(1, "Bus")]
        if service == TrpcService.RESPONSE_REQUEST:
            return [(1, "Bus"), (4, "Dropped valid"), (4, "Dropped invalid")]
    if method == BridgeMethod.LINK_TIMING:
        if service == TrpcService.REQUEST and len(body) == 1:
            return [(1, "Bus")]
        if service == TrpcService.RESPONSE_REQUEST:
            if len(body) == 16:
                return [
                    (4, "Max service pass (us)"),
                    (4, "Max RX and housekeeping (us)"),
                    (4, "Max line service (us)"),
                    (4, "Max host processing (us)"),
                ]
            if len(body) == 17:
                return [
                    (1, "Bus"),
                    (4, "Max half-bit interval (us)"),
                    (4, "Interval at last miss (us)"),
                    (4, "Last miss lateness (us)"),
                    (4, "Last miss uptime (ms)"),
                ]
    if service == TrpcService.RESPONSE_REQUEST:
        if method == BridgeMethod.CAPABILITIES and len(body) >= 4:
            return [
                (1, "Wire version"),
                (1, "Mode"),
                (1, "Port count"),
                (len(body) - 3, "Feature flags"),
            ]
        if method == BridgeMethod.NORMAL_TRACE:
            return [(1, "Trace mask"), *((4, f"Bus {p} drops") for p in range(5))]
        if method == BridgeMethod.PANEL:
            return [
                (4, "Boot inputs"),
                (4, "Inputs"),
                (4, "Test presses"),
                (4, "DIP changes"),
                (4, "LED mask"),
                (4, "Pin mask"),
                (4, "Testing"),
            ]
        if method == BridgeMethod.COUNTERS and len(body) == 48:
            return [
                (4, "Timer 0 (us)"),
                (4, "Timer 1 (us)"),
                *((4, f"Channel {p} edges") for p in range(5)),
                *((4, f"Channel {p} last capture") for p in range(5)),
            ]
    if service in {TrpcService.UPDATE, TrpcService.RESPONSE_UPDATE}:
        if method == BridgeMethod.MODE and body in (b"\0\0", b"\x01\0", b"\x01\x01"):
            return [
                (1, "Mode: Raw" if body[0] else "Mode: Normal"),
                (1, "Raw extensions: On" if body[1] else "Raw extensions: Off"),
            ]
        if method in {BridgeMethod.NORMAL_TRACE, BridgeMethod.ACK_MASK}:
            return [(1, BridgeMethod(method).name.replace("_", " ").title())]
    if method == BridgeMethod.ERROR:
        fields = [(4, "Rejected method"), (1, "Reason")]
        if _keyed_rejection(body) and len(body) > 5:
            fields.append((1, "Bus"))
            if len(body) > 6:
                fields.append((len(body) - 6, "Request key"))
        return fields
    return [] if not body else None


def tn4_quality(
    frame: Tn4Frame | Tn4Message, meaning: Values, payload: Span
) -> DecodeAssessment:
    message = frame.message if isinstance(frame, Tn4Frame) else frame
    assessment = assess_observation(message.observation)
    if assessment is not None:
        return assessment
    if any(
        ("reserved" in k and v not in (0, "0", "0x00"))
        or any(tag in k for tag in ("extension_hex", "unknown", "opaque", "unresolved"))
        or (isinstance(v, str) and v.lower() in {"unknown", "ambiguous", "unsupported"})
        for k, v in meaning.items()
    ):
        return DecodeAssessment(
            DecodeQuality.PARTIAL,
            "Frame valid; contains extension, reserved or unresolved data",
        )
    if payload.get("unknown_notes") or any(
        p.get("coverage") == "unknown"
        or any(b.get("coverage") == "unknown" for b in p.get("bits", []))
        for p in payload.get("children", [])
    ):
        return DecodeAssessment(
            DecodeQuality.PARTIAL,
            "Frame valid; some payload bytes do not have a verified field mapping",
        )
    return DecodeAssessment(
        DecodeQuality.COMPLETE, "Valid frame and recognized payload"
    )


def trpc_quality(
    packet: Packet, message: TrpcPacket, parts: list[Span]
) -> tuple[str, str, str | None]:
    notice = None
    if (
        message.method_id == BridgeMethod.BUILD
        and message.service is TrpcService.RESPONSE_REQUEST
        and not message.extra
    ):
        return "error", "Missing firmware identity record", None
    if message.method_id == BridgeMethod.ERROR:
        body = message.extra
        # Invalid requests can have an empty or oversized, unreturnable key.
        keyed = _keyed_rejection(body)
        if (
            len(body) < 5
            or (len(body) == 5 and keyed and body[4] != 2)
            or (len(body) > 5 and not keyed)
        ):
            return "error", "Invalid gateway rejection length", None
        reason = body[4]
        notice = {
            1: "Gateway busy",
            2: "Gateway rejected service or payload",
            3: "Wrong gateway mode",
        }.get(reason)
        if notice is None:
            parts[3]["coverage"] = "unknown"
            return (
                "partial",
                "Unrecognized gateway rejection reason",
                f"Gateway rejection: {reason:#04x}",
            )
    if (
        message.method_id == BridgeMethod.ERROR_REPORTING
        and message.service_name == "Report"
    ):
        try:
            v = GatewayErrorCounter.decode(message.extra)
        except ProtocolError as err:
            if len(message.extra) == 10:
                source, reason = message.extra[:2]
                if source not in ErrorSource:
                    parts[2]["coverage"] = "unknown"
                if reason not in ErrorReason or source in ErrorSource:
                    parts[3]["coverage"] = "unknown"
                return (
                    "partial",
                    "Unrecognized diagnostic source or reason",
                    "Gateway diagnostic report",
                )
            return "error", str(err), None
        notice = f"{v.source.name}: {v.reason.name.replace('_', ' ').lower()} (count {v.count})"
    if (
        message.method is TrpcMethod.NETWORK_ERROR
        and message.service is not TrpcService.REQUEST
        and (code := message.get("error"))
        and code & 0xFF
    ):
        notice = f"Device-reported network fault {code:#06x}"
    spec = method_spec(message.method_id)
    if message.service is None:
        return "partial", f"Unknown tRPC service 0x{message.service_id:02X}", notice
    if spec is not None and len(packet.data) == 5 + spec.size:
        return "good", "Valid tRPC frame; all fields decoded", notice
    if any(p.get("coverage") == "invalid" for p in parts):
        return "error", "Invalid embedded native frame", notice
    if message.method_id in BridgeMethod and all(
        p["kind"] != "unknown" and p.get("coverage") != "unknown" for p in parts
    ):
        return "good", "Recognized management fields", notice
    return "partial", "Valid tRPC frame; payload not fully interpreted", notice


def _annotate_assessment(item: Span, assessment: DecodeAssessment) -> None:
    if assessment.quality is not DecodeQuality.COMPLETE:
        item["coverage"] = (
            "invalid" if assessment.quality is DecodeQuality.INVALID else "unknown"
        )
    if assessment.notice:
        item.setdefault("notes", {})["notice"] = assessment.notice


def embedded_frame(port: int, part: bytes) -> Span:
    try:
        frame = Tn4Frame(port, 0, part)
    except ValueError:
        return {**span(part, "Invalid native frame", "field"), "coverage": "invalid"}
    meaning = frame.decoded
    header, payload = tn4_spans(frame, meaning)
    item = group("Native frame", [header, payload])
    _annotate_assessment(item, tn4_quality(frame, meaning, payload))
    return item


def announcement_spans(message: TrpcPacket) -> list[Span] | None:
    data = message.extra
    if not data:
        return None
    port = span(data[:1], f"Bus: {data[0]}", "field")
    if message.service is TrpcService.REPORT and len(data) == 2:
        code = data[1]
        name = {
            0: "Link ACK",
            0xFE: "TX pin unavailable",
            0xFF: "Expired before send",
        }.get(code)
        if code in FailureReason:
            name = (
                FailureReason(code).name.replace("_", " ").title().replace("Ack", "ACK")
            )
        return [
            port,
            span(data[1:], f"TX: {name or hex(code)}", "field" if name else "unknown"),
        ]
    if (
        message.service not in {TrpcService.UPDATE, TrpcService.RESPONSE_UPDATE}
        or len(data) < 3
    ):
        return None
    native_id = int.from_bytes(data[1:3], "little")
    try:
        msg = Tn4Message(native_id, Tn4Address(0, 0), data[3:])
        frame = Tn4Frame(data[0], 0, msg.to_bytes())
    except ValueError:
        return None
    result = [
        port,
        span(
            data[1:3],
            f"{msg.name or 'Native ID'}: 0x{native_id:03X}",
            "field" if msg.name else "unknown",
        ),
    ]
    # The UART carries the announcement data, not a native frame header.
    meaning = frame.decoded
    _, payload = tn4_spans(frame, meaning)
    _annotate_assessment(
        payload if msg.payload else result[-1], tn4_quality(frame, meaning, payload)
    )
    if msg.payload:
        result.append(payload)
    return result


def _stream_spans(streams: Subscriptions, label: str) -> list[Span]:
    flags = ", ".join(
        name
        for name, selected in (
            ("Reports", streams.reporting),
            ("Blocks", streams.block_cache),
            ("Status", streams.status_cache),
            ("Devices", streams.presence),
            ("Setbacks", streams.setbacks),
        )
        if selected
    )
    raw = streams.encode()
    parts = [span(raw[:1], f"{label}: {flags or 'None'}", "field")]
    for index, kind in enumerate(("Trace", "Errors"), start=1):
        sources = [f"Bus {i}" for i in range(5) if raw[index] & (1 << i)]
        if raw[index] & 32:
            sources.append("Gateway")
        parts.append(
            span(
                raw[index : index + 1],
                f"{label} {kind}: {', '.join(sources) or 'None'}",
                "field",
            )
        )
    return parts


def trpc_spans(packet: Packet, message: TrpcPacket) -> list[Span]:
    raw = packet.data
    name = message.method_name or (
        BridgeMethod(message.method_id).name
        if message.method_id in BridgeMethod
        else f"0x{message.method_id:08X}"
    )
    result = [
        span(raw[:1], message.service_name or "Service", "service"),
        span(raw[1:5], name, "header"),
    ]
    if message.service is None:
        result[0]["coverage"] = "unknown"
    if message.method_name is None and message.method_id not in BridgeMethod:
        result[1]["coverage"] = "unknown"
    if (
        message.method_id in (BridgeMethod.NORMAL_TRACE, BridgeMethod.ERROR_REPORTING)
        and message.service in (TrpcService.UPDATE, TrpcService.RESPONSE_UPDATE)
        and len(message.extra) == 1
    ):
        command = message.extra[0]
        mask = command & ~ADD_SUBSCRIPTION
        adding = bool(command & ADD_SUBSCRIPTION)
        errors = message.method_id == BridgeMethod.ERROR_REPORTING
        names = [f"Bus {port}" for port in range(5)]
        if errors:
            names.append("Gateway")
        if mask >> len(names) or (adding and not mask):
            result.append(span(message.extra, "Invalid selection", "unknown"))
        else:
            selected = ", ".join(
                name for i, name in enumerate(names) if mask & (1 << i)
            )
            result.append(
                span(
                    message.extra,
                    f"{'Add' if adding else 'Set'}: {selected or 'Off'}",
                    "field",
                )
            )
        return result
    if message.method_id == BridgeMethod.UPDATE_SESSION:
        body = message.extra
        notice = UpdateSession.decode(body)
        response = message.service is TrpcService.RESPONSE_UPDATE
        if notice is None or not (
            response
            or (
                message.service is TrpcService.UPDATE
                and notice.phase is not UpdatePhase.BUSY
            )
        ):
            result[1]["coverage"] = "unknown"
            if body:
                result.append(span(body, "Unrecognized update notice", "unknown"))
        else:
            phase = notice.phase.name.title()
            if response and notice.phase is UpdatePhase.ACQUIRE:
                phase = "Granted"
            result.append(span(body[:1], phase, "field"))
            result.append(span(body[1:], f"Update ID: {notice.owner:016x}", "field"))
        return result
    if message.method_id in (
        BridgeMethod.NORMAL_SUBSCRIPTIONS,
        BridgeMethod.NORMAL_OPERATIONS,
    ):
        if message.service is TrpcService.REQUEST and not message.extra:
            return result
        if message.service is TrpcService.RESPONSE_REQUEST:
            if message.method_id == BridgeMethod.NORMAL_OPERATIONS:
                ports = decode_port_mask(message.extra)
                if ports is not None:
                    buses = ", ".join(f"Bus {port}" for port in sorted(ports))
                    label = f"Occupied: {buses}" if ports else "All ports idle"
                    result.append(span(message.extra, label, "field"))
                    return result
            elif snapshot := Subscriptions.decode(message.extra):
                result.extend(_stream_spans(snapshot, "Enabled"))
                return result
        result[1]["coverage"] = "unknown"
        if message.extra:
            result.append(span(message.extra, "Unrecognized Normal state", "unknown"))
        return result
    if message.method_id == BridgeMethod.CLIENT_PRESENCE:
        body = message.extra
        client = Announcement.decode(body)
        if client is None or message.service not in (
            TrpcService.UPDATE,
            TrpcService.REPORT,
        ):
            result[1]["coverage"] = "unknown"
            if body:
                result.append(span(body, "Unrecognized client announcement", "unknown"))
        else:
            result.extend(
                (
                    span(body[:1], client.kind.name.title(), "field"),
                    span(body[1:2], client_role(client.role), "field"),
                    span(body[2:10], f"Session: {client.session_id:016x}", "field"),
                    *_stream_spans(client.wants, "Requested"),
                    span(body[13:], f"tekmar-tn4: {client.version}", "field"),
                )
            )
        return result
    if (
        message.method_id == BridgeMethod.BUILD
        and message.service is TrpcService.RESPONSE_REQUEST
    ):
        body = message.extra
        try:
            info = FirmwareInfo.decode(body)
        except ValueError:
            if body:
                result.append(
                    span(body, "Unrecognized firmware identity record", "unknown")
                )
        else:
            result.extend(
                (
                    span(body[:8], "Signature: TEKMARFW", "field"),
                    span(body[8:10], f"Model: {info.model}", "field"),
                    span(body[10:12], f"Hardware profile: {info.profile}", "field"),
                    span(
                        body[12:],
                        f"Revision: {info.revision or 'unversioned'}",
                        "field",
                    ),
                )
            )
        return result
    if message.method_id == BridgeMethod.NORMAL_ANNOUNCE and (
        parts := announcement_spans(message)
    ):
        return [*result, *parts]
    offset = 5
    spec = method_spec(message.method_id)
    if spec:
        for field in spec.fields:
            part = raw[offset : offset + field.size]
            if len(part) != field.size:
                break
            result.append(
                span(part, f"{field.name}: {int.from_bytes(part, 'little')}", "field")
            )
            offset += field.size
    elif layout := management_fields(message):
        for width, label in layout:
            part = raw[offset : offset + width]
            if len(part) != width:
                break
            if label == "Native frame":
                result.append(embedded_frame(message.extra[0], part))
            elif label == "Node mask":
                mask = int.from_bytes(part, "little")
                nodes = ", ".join(str(i + 1) for i in range(31) if mask & (1 << i))
                result.append(span(part, f"Node mask: {mask:#010x} ({nodes})", "field"))
            elif (
                label == "Read result"
                and message.method_id == BridgeMethod.NORMAL_BLOCK_READ
            ):
                result.append(
                    span(
                        part,
                        f"Read result: {_BLOCK_RESULTS.get(part[0], part[0])}",
                        "field" if part[0] in _BLOCK_RESULTS else "unknown",
                    )
                )
            elif label == "Rejected method":
                rejected = int.from_bytes(part, "little")
                name = (
                    BridgeMethod(rejected).name
                    if rejected in BridgeMethod
                    else f"0x{rejected:08X}"
                )
                result.append(span(part, f"{label}: {name}", "field"))
            elif label == "Request key":
                result.append(span(part, f"{label}: {part.hex(' ')}", "field"))
            elif label in {"Baseline fields", "Proposed fields"}:
                result.append(span(part, f"{label}: {part.hex(' ')}", "unknown"))
            else:
                value = int.from_bytes(part, "little")
                result.append(span(part, f"{label}: {value}", "field"))
            offset += width
    if raw[offset:]:
        result.append(
            span(
                raw[offset:],
                "Extension payload" if not spec else "Extra or partial field",
                "unknown",
            )
        )
    return result


def _alert_fields(message: TrpcPacket) -> list[Span] | None:
    body = message.extra
    if not body or body[0] not in AlertInput:
        return None
    channel = span(body[:1], f"Input {body[0] + 1}", "field")
    if message.service is TrpcService.REQUEST and len(body) == 1:
        return [channel]
    if (reading := AlertInputReading.from_message(message)) is None:
        return None
    label = {True: "Alert", False: "Clear", None: "Unknown"}[reading.active]
    return [channel, span(body[1:], label, "field")]


def trpc_view(
    packet: Packet, message: TrpcPacket, *, local_alerts: bool = False
) -> tuple[str, Span, str, str, str | None]:
    """Decode tRPC once, independent of its serial or TCP envelope."""
    if local_alerts and message.method_id == ALERT_INPUT_METHOD:
        parts = [
            span(packet.data[:1], message.service_name or "Service", "service"),
            span(packet.data[1:5], "AlertInput", "header"),
        ]
        if fields := _alert_fields(message):
            parts.extend(fields)
            quality, reason = "good", "Recognized 485 alert input fields"
        else:
            if message.extra:
                parts.append(
                    span(message.extra, "Unrecognized alert fields", "unknown")
                )
            quality, reason = (
                "partial",
                "Unrecognized 485 alert input service or payload",
            )
        notice = None
    else:
        parts = trpc_spans(packet, message)
        quality, reason, notice = trpc_quality(packet, message, parts)
    children = parts[:2]
    children[0]["column"] = "service"
    children[1]["column"] = "method"
    if parts[2:]:
        children.append(group("Parameters", parts[2:], column="payload"))
    return parts[1]["label"], group("Payload · tRPC", children), quality, reason, notice
