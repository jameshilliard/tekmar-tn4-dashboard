from __future__ import annotations

import argparse
import os
import secrets
from pathlib import Path

import uvicorn
from tekmar_tn4 import GatewayEndpoint

from .app import create_app
from .frame_log import DEFAULT_LOG_MIB, FrameLog
from .gateway import Gateway

_CUSTOM_SERIAL_BAUDRATE = 187500
_DEFAULT_BAUDRATE = 9600


def default_baudrate(*, vendor: bool, serial: bool) -> int:
    return _CUSTOM_SERIAL_BAUDRATE if serial and not vendor else _DEFAULT_BAUDRATE


def operator_key(path: Path, label: str = "operator") -> str:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.stat().st_mode & 0o077:
            raise ValueError(
                f"The {label} key file must be private (chmod 600)"
            ) from None
        key = path.read_text().strip()
        if len(key) < 32:
            raise ValueError(
                f"The {label} key must contain at least 32 characters"
            ) from None
        return key
    key = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w") as handle:
        handle.write(key + "\n")
    return key


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local tN4 dashboard")
    link = parser.add_mutually_exclusive_group()
    link.add_argument("--serial", metavar="DEVICE")
    link.add_argument("--tcp", metavar="HOST:PORT")
    parser.add_argument(
        "--frame-log",
        type=Path,
        metavar="FILE",
        help="browse this archive in Viewfinder and MCP; append frames when a gateway is connected",
    )
    parser.add_argument(
        "--frame-log-mib",
        type=int,
        metavar="MIB",
        help=f"maximum SQLite database size including indexes (default {DEFAULT_LOG_MIB} MiB)",
    )
    parser.add_argument(
        "--frame-log-records",
        type=int,
        metavar="COUNT",
        help="optional additional record count limit (default: no count limit)",
    )
    parser.add_argument("--baudrate", type=int)
    parser.add_argument("--vendor", action="store_true")
    parser.add_argument("--mode", choices=("normal", "raw"), default="normal")
    parser.add_argument(
        "--errors",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="enable error reporting (default on for custom firmware)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8482)
    parser.add_argument(
        "--operator-host",
        default=os.environ.get("TEKMAR_OPERATOR_HOST"),
        help="additional exact DNS name for the operator UI (also TEKMAR_OPERATOR_HOST)",
    )
    parser.add_argument(
        "--compat-port",
        type=int,
        metavar="PORT",
        help="enable the trusted-LAN stock tRPC TCP listener (usually 3000)",
    )
    parser.add_argument(
        "--compat-host",
        metavar="ADDRESS",
        help="compatibility listener bind address (defaults to --host)",
    )
    parser.add_argument(
        "--key-file",
        type=Path,
        help="optionally require an operator key for commands (default unlocked)",
    )
    parser.add_argument(
        "--mcp",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="serve passive gateway diagnostics and Viewfinder annotations at /mcp (default on)",
    )
    parser.add_argument(
        "--mcp-key-file",
        type=Path,
        help="optionally require a separate diagnostics bearer key on /mcp",
    )
    parser.add_argument(
        "--operator-mcp-key-file",
        type=Path,
        default=os.environ.get("TEKMAR_OPERATOR_MCP_KEY_FILE"),
        help="enable end-device configuration at /mcp/operator using its own private bearer key file (or TEKMAR_OPERATOR_MCP_KEY_FILE)",
    )
    args = parser.parse_args()
    live = args.serial is not None or args.tcp is not None
    for flag, value in (
        ("--frame-log-mib", args.frame_log_mib),
        ("--frame-log-records", args.frame_log_records),
    ):
        if value is not None and (not live or args.frame_log is None or value < 1):
            parser.error(
                f"{flag} requires live recording, --frame-log and a positive integer"
            )
    if args.compat_port and not live:
        parser.error("--compat-port requires a live gateway")
    if args.compat_host and args.compat_port is None:
        parser.error("--compat-host requires --compat-port")
    if args.mcp_key_file and not args.mcp:
        parser.error("--mcp-key-file requires MCP to be enabled")
    if args.operator_mcp_key_file and (not args.mcp or not live or args.vendor):
        parser.error("--operator-mcp-key-file requires MCP and a live custom gateway")
    if args.compat_port is not None and not 1 <= args.compat_port <= 65535:
        parser.error("--compat-port must be between 1 and 65535")
    if args.vendor and (args.errors or args.mode != "normal"):
        parser.error(
            "Stock firmware cannot provide native capture or gateway error reports"
        )
    baudrate = (
        args.baudrate
        if args.baudrate is not None
        else default_baudrate(vendor=args.vendor, serial=args.serial is not None)
    )
    gateway = None
    endpoint = None
    if args.tcp:
        address, sep, port = args.tcp.rpartition(":")
        if not sep or not address or not port.isdecimal():
            parser.error("expected HOST:PORT")
        endpoint = GatewayEndpoint.tcp(
            address.strip("[]"), int(port), baudrate=baudrate
        )
    elif args.serial:
        endpoint = GatewayEndpoint.serial(args.serial, baudrate=baudrate)
    if endpoint is not None:
        gateway = Gateway(
            endpoint,
            vendor=args.vendor,
            mode=args.mode,
            errors=args.errors if args.errors is not None else True,
            compat_host=args.compat_host or args.host,
            compat_port=args.compat_port,
        )
    frame_log = (
        FrameLog(
            args.frame_log,
            args.frame_log_records,
            max_mib=args.frame_log_mib or DEFAULT_LOG_MIB,
            read_only=not live,
        )
        if args.frame_log
        else None
    )
    uvicorn.run(
        create_app(
            gateway,
            operator_key(args.key_file) if args.key_file else None,
            operator_host=args.operator_host,
            mcp_enabled=args.mcp,
            frame_log=frame_log,
            mcp_token=operator_key(args.mcp_key_file, "MCP")
            if args.mcp_key_file
            else None,
            operator_mcp_token=operator_key(args.operator_mcp_key_file, "operator MCP")
            if args.operator_mcp_key_file
            else None,
        ),
        host=args.host,
        port=args.port,
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
