"""One logical MCU presence row; confirmed aliases only affect receive evidence."""

from collections.abc import Callable
from dataclasses import dataclass

from tekmar_tn4 import (
    DeviceIdentity,
    DevicePresence,
    PresenceEvent,
    PresenceSnapshot,
    Tn4Path,
)

from .endpoints import tn4_key


@dataclass(slots=True)
class Heard:
    device: DevicePresence
    at: float
    change: str


class PresenceView:
    def __init__(self) -> None:
        self.rows: dict[str, Heard] = {}
        self.routes: dict[str, str] = {}
        self.prior: dict[str, float] = {}

    def clear(self) -> None:
        self.rows.clear()
        self.routes.clear()

    def apply(self, update: PresenceSnapshot | PresenceEvent, now: float) -> None:
        if isinstance(update, PresenceSnapshot):
            self.clear()
            devices = update.devices
            seconds = update.stats.uptime_seconds
            change = "observed"
        else:
            devices = (update.device,)
            seconds = update.uptime_seconds
            change = update.change.name.lower()
        rebuild = False
        for device in devices:
            path = device.path
            home = tn4_key(path.port, path.subnet, path.node)
            previous = self.rows.get(home)
            rebuild |= previous is None or previous.device.ports != device.ports
            self.rows[home] = Heard(device, now - device.age_at(seconds), change)
        if rebuild:
            # A delta can withdraw an alternate port or promote it to a new
            # primary. Do not leave a stale alias or let a copy hide a primary.
            self.routes = {key: key for key in self.rows}
            for home, row in self.rows.items():
                path = row.device.path
                for port in row.device.ports:
                    self.routes.setdefault(tn4_key(port, path.subnet, path.node), home)

    def heard(self, key: str, now: float) -> None:
        if home := self.routes.get(key):
            self.rows[home].at = max(now, self.rows[home].at)

    def records(
        self, identify: Callable[[Tn4Path], DeviceIdentity | None] | None = None
    ) -> list[dict[str, object]]:
        result = []
        for key, row in sorted(self.rows.items()):
            path = row.device.path
            ports = sorted(row.device.ports)
            identity = identify(path) if identify else None
            product = identity.product if identity else None
            prior = [
                t
                for p in ports
                if (t := self.prior.get(tn4_key(p, path.subnet, path.node))) is not None
            ]
            result.append(
                dict(
                    key=key,
                    port=path.port,
                    ports=ports,
                    subnet=path.subnet,
                    node=path.node,
                    model=product.model if product else None,
                    software_version=identity.software_version if identity else None,
                    last_heard_at=row.at,
                    change=row.change,
                    prior_address_at=min(prior, default=None),
                )
            )
        return result
