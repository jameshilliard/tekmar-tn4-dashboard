"""Render accepted gateway packets without owning a transport."""

from __future__ import annotations

from time import monotonic_ns
from typing import Any

from tekmar_tn4 import (
    GatewayTraceGap,
    Packet,
    ProtocolError,
    RxFlag,
    Stock485Record,
    Tn4Frame,
    TraceRx,
    TraceTx,
    TrpcPacket,
    TrpcService,
)
from tekmar_tn4.normal_trace import TracePacket
from tekmar_tn4.protocol.packet import TYPE_NORMAL_TRACE, TYPE_TN4, TYPE_TRPC
from tekmar_tn4.protocol.tpck import TpckParser
from tekmar_tn4.raw import InvalidCapture, PortError, TxResult, decode_raw_packet

from .devices import Inventory
from .endpoints import tn4_endpoints, trpc_endpoints
from .feed import Feed, Row
from .presentation import data
from .tn4_layout import tn4_spans
from .trace_view import tn4_quality, trpc_view
from .wire_layout import Span, diagram, field, group, opaque


class FrameRenderer:
    def __init__(
        self, feed: Feed, *, vendor: bool = False, observe_devices: bool = True
    ) -> None:
        self.feed = feed
        self.vendor = vendor
        self.observe_devices = observe_devices
        self.inventory = Inventory(feed)
        self.field_ports = range(5)

    def _native(
        self,
        packet: Packet,
        frame: Tn4Frame,
        direction: str,
        *,
        observed: bool,
        prefix: list[Span],
        trailer: list[Span] | None = None,
        **meta: Any,
    ) -> None:
        decoded = frame.decoded
        key = (
            self.feed.observe(frame)
            if self.observe_devices and observed and frame.usable_for_state
            else None
        )
        if key and frame.message.name in {
            "AirGroupMemberStatus",
            "AirGroupMasterStatus",
            "SetpointStatus",
        }:
            self.inventory.observed_device(key)
        header, payload = tn4_spans(frame, decoded)
        assessment = tn4_quality(frame, decoded, payload)
        if frame.rx_flags is not None:
            extended = packet.type == TYPE_TN4
            if extended and frame.rx_flags & RxFlag.LOCAL_ECHO:
                direction = "tx"
                prefix[0] = field(1, "TX echo", "service")
                meta.update(
                    local_echo=True, notice="Gateway observed its own transmission"
                )
            meta.update(
                ack=bool(frame.rx_flags & RxFlag.ACK),
                early_start=bool(frame.rx_flags & RxFlag.EARLY_START),
            )
            flags = field(1, "RX flags", "envelope")
            flags["bits"] = [
                {"hi": 7, "lo": 3 if extended else 2, "label": "Reserved"},
                {"hi": 1, "lo": 1, "label": "Early start"},
                {"hi": 0, "lo": 0, "label": "ACK"},
            ]
            if extended:
                flags["bits"].insert(1, {"hi": 2, "lo": 2, "label": "Local TX echo"})
            trailer = [flags]
        parts = [group("Record", prefix, column="record"), header, payload]
        if trailer:
            parts.append(group("Metadata", trailer, column="record"))
        if meta.get("outcome") not in (None, "ack"):
            meta["notice"] = "Gateway transmit: " + str(meta["outcome"]).replace(
                "_", " "
            )
        elif meta.get("early_start"):
            meta["notice"] = "Frame started before the minimum interframe gap"
        elif (
            frame.message.name == "NetworkError"
            and not meta.get("local_echo")
            and frame.message.payload
            and frame.message.payload[0]
        ):
            meta["notice"] = (
                f"Device fault {frame.message.payload[0]:#04x}: {decoded.get('description', 'unidentified')}"
            )
        if assessment.notice:
            existing = meta.get("notice")
            meta["notice"] = (
                f"{existing}; {assessment.notice}" if existing else assessment.notice
            )
        kind = "Normal trace" if packet.type == TYPE_NORMAL_TRACE else "Raw"
        self.feed.publish(
            "host" if direction == "host_tx" else "tn4",
            direction,
            frame.message.name or f"0x{frame.message_id:03X}",
            message_id=frame.message_id,
            port=frame.port,
            subnet=frame.subnet,
            node=frame.node,
            peer=key,
            hex=frame.body.hex(),
            fields=decoded,
            endpoints=tn4_endpoints(frame, received=direction == "rx"),
            quality=assessment.quality.value,
            reason=assessment.reason,
            **diagram(
                packet,
                group("Payload · " + kind, parts),
                literal_header=packet.type == TYPE_TN4,
            ),
            **meta,
        )

    @staticmethod
    def _prefix(kind: str, port: int, ms: int | None = None) -> list[Span]:
        bus = field(1, f"Bus {port}", "envelope")
        bus["column"] = "bus"
        prefix = [field(1, kind, "service"), bus]
        if ms is not None:
            prefix.append(field(4, f"Gateway: {ms} ms", "envelope"))
        return prefix

    def _invalid(self, packet: Packet, record: InvalidCapture, **meta: Any) -> None:
        why = str(data(record.reason)).replace("_", " ")
        evidence = record.trailer_fields
        if evidence:
            ack = "dominant" if record.ack_sampled else "recessive"
            why += f" at {evidence['trailer_field']} (ACK sampled {ack})"
            meta["fields"] = evidence
        prefix = [
            *self._prefix("Invalid RX", record.port, record.timestamp_ms),
            field(1, f"Failure: {why}", "envelope"),
            field(2, f"Bit count: {record.bit_count}", "envelope"),
        ]
        parts = [group("Record", prefix, column="record")]
        if record.bits:
            captured = field(
                len(record.bits), "Captured tN4 bits (MSB first)", "unknown"
            )
            captured["column"] = "payload"
            captured["coverage"] = "invalid"
            parts.append(captured)
        self.feed.publish(
            "tn4",
            "rx_invalid",
            "Invalid tN4 frame",
            port=record.port,
            gateway_ms=record.timestamp_ms,
            bit_count=record.bit_count,
            hex=record.bits.hex(),
            quality="error",
            reason=f"Invalid tN4 frame: {why}",
            **diagram(
                packet,
                group("Payload · Invalid capture", parts),
                literal_header=packet.type == TYPE_TN4,
            ),
            **meta,
        )

    def _trpc(
        self,
        packet: Packet,
        sample: TrpcPacket,
        tx: bool,
        *,
        literal_header: bool = False,
    ) -> None:
        name, payload, quality, why, notice = trpc_view(
            packet,
            sample,
            local_alerts=self.feed.status.get("alert_inputs") is not None,
        )
        peer = None
        if (
            self.vendor
            and not tx
            and sample.service
            in (
                TrpcService.REPORT,
                TrpcService.RESPONSE_REQUEST,
                TrpcService.RESPONSE_UPDATE,
            )
        ):
            peer = self.feed.stock_report(sample)
        self.feed.publish(
            "trpc",
            "host_tx" if tx else "host_rx",
            name,
            service=sample.service_name,
            hex=packet.data.hex(),
            fields=dict(sample.body),
            endpoints=trpc_endpoints(sample),
            peer=peer,
            quality=quality,
            reason=why,
            notice=notice,
            **diagram(packet, payload, literal_header=literal_header),
        )

    def _wire(
        self,
        packet: Packet,
        tx: bool,
        literal_header: bool = False,
        *,
        stamp: int | None = None,
    ) -> None:
        direction = "host_tx" if tx else "host_rx"
        if not literal_header and packet.type == TYPE_NORMAL_TRACE:
            self._normal_trace(
                TracePacket(stamp if stamp is not None else monotonic_ns(), tx, packet)
            )
            return
        if not literal_header and packet.type == TYPE_TN4:
            # Stock 485 copies/submissions are not field observations. Raw uses
            # the same packet type; its actual captures must pass through below.
            if Stock485Record.decode(packet.data) is not None:
                return
            if not tx and packet.data == b"\x01":
                self.feed.publish(
                    "host",
                    "host_rx",
                    "485 native submission rejected",
                    hex="01",
                    quality="info",
                    notice="Stock 485 rejected a host submission",
                    **diagram(
                        packet,
                        field(1, "Submission rejected", "service"),
                        stock_485=True,
                    ),
                )
                return
        try:
            if packet.type == TYPE_TRPC:
                self._trpc(
                    packet,
                    TrpcPacket.from_packet(packet),
                    tx,
                    literal_header=literal_header,
                )
                return
            if literal_header and packet.type == TYPE_TN4 and len(packet.data) >= 2:
                raw, port = packet.data, packet.data[1]
                if tx and raw[0] == 0:
                    if raw[2:6] != bytes(4):
                        raise ValueError("Raw Send must include a zero timestamp")
                    self._native(
                        packet,
                        Tn4Frame(port, 0, raw[6:]),
                        direction,
                        observed=False,
                        prefix=[
                            *self._prefix("Send", port),
                            field(4, "TX timestamp: 0", "envelope"),
                        ],
                    )
                    return
                if not tx:
                    record = decode_raw_packet(packet)
                    if isinstance(record, Tn4Frame):
                        self._native(
                            packet,
                            record,
                            "rx",
                            observed=True,
                            prefix=self._prefix("RX", port, record.timestamp_ms),
                            gateway_ms=record.timestamp_ms,
                        )
                    elif isinstance(record, InvalidCapture):
                        self._invalid(packet, record)
                    elif isinstance(record, GatewayTraceGap):
                        self._capture_gap(packet, record)
                    else:
                        self._raw_result(packet, record)
                    return
        except (ProtocolError, ValueError) as err:
            self.feed.publish(
                "tpck",
                direction,
                "Malformed packet",
                hex=packet.data.hex(),
                protocol="trpc" if packet.type == TYPE_TRPC else "gateway",
                quality="error",
                reason=str(err),
                **opaque(packet, literal_header=literal_header),
            )
            return
        self.feed.publish(
            "tpck",
            direction,
            f"Type {packet.type:#04x}",
            hex=packet.data.hex(),
            quality="partial",
            reason="Unrecognized TPCK packet type or service",
            **opaque(packet, literal_header=literal_header),
        )

    def _capture_gap(
        self, packet: Packet, sample: GatewayTraceGap, stamp: int | None = None
    ) -> None:
        mask = field(1, "Affected ports", "envelope")
        mask["bits"] = [{"hi": 7, "lo": len(self.field_ports), "label": "Reserved"}]
        for p in reversed(self.field_ports):
            mask["bits"].append(
                {
                    "hi": p,
                    "lo": p,
                    "label": f"Port {p}",
                    "meaning": "Affected" if p in sample.ports else "Unaffected",
                }
            )
        self.feed.gap(
            sample,
            protocol="tn4",
            hex=packet.data.hex(),
            host_monotonic_ns=stamp,
            **diagram(
                packet,
                group(
                    "Raw capture" if packet.type == TYPE_TN4 else "Normal trace",
                    [
                        field(1, "Gap", "envelope"),
                        mask,
                        field(4, f"Dropped records: {sample.dropped}", "envelope"),
                    ],
                ),
                literal_header=packet.type == TYPE_TN4,
            ),
        )

    def _raw_result(self, packet: Packet, record: TxResult | PortError) -> None:
        name = "Port error" if isinstance(record, PortError) else "TX result"
        parts = self._prefix(name, record.port)
        if isinstance(record, TxResult):
            parts.append(field(1, f"Outcome: {record.status.name}", "field"))
        why = record.reason
        if why is not None:
            reason = field(1, f"Reason: {data(why)}")
            if type(why) is int:
                reason["coverage"] = "unknown"
            parts.append(reason)
        self.feed.publish(
            "host",
            "host_rx",
            name,
            port=record.port,
            hex=packet.data.hex(),
            fields=data(record),
            quality="partial" if type(why) is int else "good",
            reason="Unknown reason code" if type(why) is int else "Valid link result",
            notice=str(data(why)).replace("_", " ") if why is not None else None,
            **diagram(packet, group("Payload · Raw", parts), literal_header=True),
        )

    def _normal_trace(self, event: TracePacket) -> None:
        packet = event.packet
        stamp = event.host_monotonic_ns
        sample = event.decoded
        if isinstance(sample, TraceRx):
            frame = sample.frame
            self._native(
                packet,
                frame,
                "rx",
                observed=True,
                prefix=self._prefix("RX", frame.port, frame.timestamp_ms),
                gateway_ms=frame.timestamp_ms,
                host_monotonic_ns=stamp,
            )
        elif isinstance(sample, TraceTx):
            frame = sample.frame
            origin = data(sample.origin)
            outcome = data(sample.failure) if sample.failure is not None else "ack"
            self._native(
                packet,
                frame,
                "tx",
                observed=False,
                prefix=self._prefix("TX attempt", frame.port, frame.timestamp_ms),
                trailer=[
                    field(1, f"Origin: {origin}", "envelope"),
                    field(1, f"Outcome: {outcome}", "envelope"),
                ],
                origin=origin,
                outcome=outcome,
                gateway_ms=frame.timestamp_ms,
                host_monotonic_ns=stamp,
            )
        elif isinstance(sample, InvalidCapture):
            self._invalid(packet, sample, host_monotonic_ns=stamp)
        elif isinstance(sample, GatewayTraceGap):
            self._capture_gap(packet, sample, stamp)
        else:
            known = not packet.data or packet.data[0] in (0, 1, 4, 5)
            self.feed.publish(
                "tpck",
                "host_rx",
                "Normal trace record",
                hex=packet.data.hex(),
                protocol="tn4",
                quality="error" if known else "partial",
                reason="Invalid trace record length, port or native body"
                if known
                else "Unknown trace record kind",
                host_monotonic_ns=stamp,
                **opaque(packet),
            )


class ReplayDecoder(FrameRenderer):
    """Use a private feed with no archive, inventory discovery or transport."""

    def __init__(self) -> None:
        super().__init__(Feed(capacity=1), observe_devices=False)

    @staticmethod
    def _archived_485(row: Row, packet: Packet, record: Stock485Record) -> Row:
        """Decode previously recorded host envelopes without feeding them back into capture."""
        message = record.message
        fields = message.decoded
        header, payload = tn4_spans(message, fields)
        assessment = tn4_quality(message, fields, payload)
        prefix = group(
            "485 UART record",
            [
                field(1, "Native record", "service"),
                field(1, f"Bus mask: {record.bus_mask:#04x}", "envelope"),
                field(
                    4, f"Timestamp: {record.timestamp_ds} ticks (100 ms)", "envelope"
                ),
            ],
            column="record",
        )
        return {
            "layer": "host",
            "direction": row["direction"],
            "name": message.name or f"0x{message.message_id:03X}",
            "message_id": message.message_id,
            "bus_mask": record.bus_mask,
            "ports": record.ports,
            "timestamp_ds": record.timestamp_ds,
            "hex": packet.data.hex(),
            "fields": fields,
            "quality": assessment.quality.value,
            "reason": assessment.reason,
            "notice": assessment.notice,
            **diagram(
                packet,
                group("Payload · 485 UART", [prefix, header, payload]),
                stock_485=row["wire_format"] == "485",
            ),
        }

    def replay(self, row: Row) -> Row:
        """Decode one archived record in isolation. No gateway or device I/O."""
        dialect = row["wire_format"]
        packets = TpckParser(
            strict_checksum=True, literal_header=dialect != "tpck"
        ).feed_many(bytes.fromhex(row["wire_hex"]))
        if len(packets) != 1:
            raise ValueError("Expected one complete archived TPCK record")
        packet = packets[0]
        outbound = row["direction"] == "host_tx"
        self.field_ports = range(row["field_port_count"])
        self.feed.status["alert_inputs"] = [] if row["local_alerts"] else None
        if dialect != "raw" and packet.type == TYPE_TN4:
            if (stock := Stock485Record.decode(packet.data)) is not None:
                return self._archived_485(row, packet, stock)
        self._wire(
            packet,
            outbound,
            literal_header=dialect == "raw",
            stamp=row.get("host_monotonic_ns") or 0,
        )
        return self.feed.events[-1]
