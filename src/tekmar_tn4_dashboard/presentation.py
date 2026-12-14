"""JSON projections at the dashboard boundary."""

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from enum import Enum
from typing import Any

from tekmar_tn4 import ClientRole


def client_role(role: int) -> str:
    names: dict[int, str] = {
        ClientRole.PYTHON: "Python client",
        ClientRole.DASHBOARD: "tekmarshark",
        ClientRole.CLI: "tekmar-tn4 CLI",
    }
    return names.get(role, f"Application {role}")


def data(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, Enum):
        return value.name.lower()
    if is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: data(getattr(value, f.name))
            for f in fields(value)
            if f.name not in {"frame", "message", "air_frame"}
        }
    if isinstance(value, Mapping):
        return {str(k): data(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [data(v) for v in value]
    return value
