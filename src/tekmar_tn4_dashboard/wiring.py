"""Passive gateway terminal and routing diagram shared by the browser and MCP."""

from typing import TypedDict

from tekmar_tn4 import Tn4Path

from .endpoints import tn4_key
from .feed import Feed, Row
from .peers import Tn4Peer


class Source(TypedDict):
    key: str
    port: int
    subnet: int | None
    node: int | None
    address: int | None
    model: str | None
    family: str | None
    master_loop: str | None
    software_version: str | None
    also_received_on: list[int]


def _source(feed: Feed, path: Tn4Path, other_ports: list[int]) -> Source:
    key = tn4_key(path.port, path.subnet, path.node)
    peer = feed.tn4_peer(key)
    return Source(
        key=key,
        port=path.port,
        subnet=path.subnet,
        node=path.node,
        address=path.address.tha_address(path.port),
        model=peer.model if peer else None,
        family=peer.family if peer else None,
        master_loop=peer.master_loop if peer else None,
        software_version=peer.identity.software_version
        if peer and peer.identity
        else None,
        also_received_on=other_ports,
    )


def _sources(feed: Feed, ports: set[int]) -> tuple[str, list[Source]]:
    if feed.status.get("mode") == "normal" and "presence" in feed.status:
        # Only the MCU knows which copies belong to a shared route. Never
        # infer an alias from equal models, tHA addresses or frame contents.
        return "presence", [
            _source(feed, d.path, sorted((d.ports & ports) - {d.path.port}))
            for row in feed.presence.rows.values()
            if (d := row.device).path.port in ports and d.path.node
        ]
    paths = [
        _source(feed, p.path, [])
        for p in feed.peers.values()
        if isinstance(p, Tn4Peer) and p.count and p.path.node and p.path.port in ports
    ]
    if paths or feed.status.get("mode") == "raw" or not feed.inventory:
        return "trace", paths
    return "inventory", [
        Source(
            key=d["key"],
            port=d["port"],
            subnet=None,
            node=None,
            address=d["address"],
            model=d.get("model"),
            family=d.get("family"),
            master_loop=None,
            software_version=d.get("software_version"),
            also_received_on=[],
        )
        for d in feed.inventory.values()
        if d.get("port") in ports
    ]


# Gateway terminal strips: IOM-T-482 p. 4 and 485_D p. 8. Never derive
# hardware from a port count or assign an end-device screw from a frame.
_COMMON = {482: (3, 5, 7, 9, 11), 485: (1, 3, 5, 7)}


def wiring_map(feed: Feed) -> Row:
    status = feed.status
    online = status["connection"] == "online"
    model = status.get("model")
    if model is None and online and status.get("firmware") == "Stock":
        model = 482
    terminals = _COMMON.get(model, ()) if model is not None else ()
    ports = {
        row["port"]
        for row in feed.ports
        if row["port"] < len(terminals) or (not terminals and online)
    }
    basis, sources = _sources(feed, ports)
    sources.sort(
        key=lambda s: (
            s["port"],
            s["subnet"] or 0,
            s["address"] is not None,
            s["address"] or 0,
            s["key"],
        )
    )
    alerts = (
        status.get("alert_inputs")
        if online and status.get("mode") == "normal"
        else None
    )
    return {
        "model": model,
        "connection": status["connection"],
        "basis": basis,
        "buses": [
            {
                "port": port,
                "label": "Boiler (0)" if model == 485 and not port else f"Bus {port}",
                "common_terminal": terminals[port] if terminals else None,
                "tn4_terminal": terminals[port] + 1 if terminals else None,
            }
            for port in sorted(ports)
        ],
        "sources": sources,
        "alerts": [
            {
                "input": i + 1,
                "terminals": [a, b],
                "active": alerts[i] if alerts and i < len(alerts) else None,
            }
            for i, (a, b) in enumerate(((9, 10), (11, 12), (13, 14)))
        ]
        if model == 485
        else [],
    }
