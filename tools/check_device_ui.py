"""Exercise the thermostat dialog on desktop and mobile without hardware I/O."""

import argparse
import asyncio
import re
import threading
import time
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from check_trace_ui import check_trace_layout
from check_viewfinder_ui import serve
from playwright.sync_api import expect, sync_playwright
from tekmar_tn4 import (
    DevicePresence,
    DeviceTraffic,
    FrameCounts,
    GatewayEndpoint,
    NativeBlockBatch,
    NativeWriteResult,
    NativeWriteStatus,
    Packet,
    PresenceSnapshot,
    PresenceStats,
    TargetSlot,
    TekmarTn4Client,
    ThermostatTarget,
    ThermostatTargetChange,
    Tn4Address,
    Tn4BlockQuery,
    Tn4Frame,
    Tn4Message,
    Tn4Path,
    TrafficCounters,
    TrpcMethod,
    TrpcPacket,
    TrpcService,
    TxResult,
    TxStatus,
)

from tekmar_tn4_dashboard.feed import Feed
from tekmar_tn4_dashboard.frame_renderer import FrameRenderer
from tekmar_tn4_dashboard.gateway import Gateway


async def read(
    feed: Feed,
    address: int,
    identity: Tn4Frame,
    calls: list[tuple[int, int | None]],
    release: threading.Event,
    incomplete: bool,
    port: int,
    query: Tn4BlockQuery,
    **kwargs: object,
) -> NativeBlockBatch:
    calls.append((query.block_id, query.selector))
    if query.block_id:
        await asyncio.to_thread(release.wait, 12)
    if incomplete and query.block_id == 82:
        return NativeBlockBatch(port, query, None, (), expired_unsent=True)
    answers = ()
    if query.block_id == 0:
        answers = (identity,)
    elif query.block_id == 4:
        msg = Tn4Message(0x2E7, query.target, bytes.fromhex("040000"))
        answers = (Tn4Frame(port, 2, msg.to_bytes()),)
        row = feed.inventory[address]
        row["settings"] = {
            **row["settings"],
            "heat_setpoints": {"current": {"celsius": 21, "fahrenheit": 69.8}},
            "current_temperature": {"celsius": 20.5, "fahrenheit": 68.9},
            "active_demand": {"name": "heat", "raw": 1},
            "setback_state": {"name": "away", "raw": 6},
        }
        row["raw_settings"] = {
            **row["raw_settings"],
            "current_temperature": 1539,
            "heat_setpoints": {"current": 42},
            "active_demand": 1,
            "setback_state": 6,
        }
        row["updated_seq"] = feed.seq + 1
        feed.publish("system", "info", "Fixture reading")
    return NativeBlockBatch(port, query, TxResult(port, TxStatus.ACK), answers)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright, TemporaryDirectory() as temp:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            gateway = Gateway(GatewayEndpoint.tcp("192.0.2.1", 3001))
            feed = gateway.feed
            trace = FrameRenderer(feed, observe_devices=False)
            trace._wire(
                Packet(0xD0, bytes.fromhex("00 00 2a000000 ca352f00 01")), False
            )
            rx_seq = feed.seq
            trace._wire(
                Packet(1, bytes.fromhex("04 02 00000000 02 0800 aa")),
                False,
                literal_header=True,
            )
            invalid_seq = feed.seq
            trace._wire(
                Packet(
                    0xD0,
                    bytes.fromhex("01 01 2b000000 76f00608 00032b0a06000000 06 00"),
                ),
                False,
            )
            feed.status.update(
                connection="online", mode="normal", features=["block_transfers"]
            )
            gateway.client = AsyncMock(spec=TekmarTn4Client)
            path = Tn4Address(0x13, 3)
            native_path = Tn4Path(1, path.subnet, path.node)
            presence = PresenceStats(124, 1, 1, 10, 0, 2, 7, True)
            feed.status["presence"] = {
                "used": 1,
                "capacity": 124,
                "cache_evictions": 2,
                "evicted_rows": 7,
                "untracked_rx": 0,
            }
            feed.presence.apply(
                PresenceSnapshot(
                    presence, (DevicePresence(native_path, frozenset((1, 2)), 4),)
                ),
                time.time(),
            )
            counts = DeviceTraffic(native_path, FrameCounts(2**64 - 1, 0, 0, 0))
            counters = AsyncMock(spec=TrafficCounters)
            counters.device.side_effect = [counts, None, TimeoutError(), counts]
            gateway.traffic = counters
            address = path.tha_address(1)
            assert address is not None
            serial_only = address + 12
            for addr in (address, serial_only):
                report = TrpcPacket.create(
                    service=TrpcService.REPORT,
                    method=TrpcMethod.CURRENT_TEMPERATURE,
                    fields={"address": addr, "temp": 1500},
                )
                feed.stock_report(report)
                trace._wire(report.to_packet(), False)
            # Known 530 with catalog candidates, extra observations and indexed reports.
            reports = [
                Tn4Frame(1, 1, Tn4Message(0x2E7, path, bytes.fromhex(data)).to_bytes())
                for data in (
                    "00003f a08f01 9e0400",
                    "050003 2f25 353638",
                    "100001 2f",
                    "380007 022f30",
                    "380007 043031",
                    "520000",
                    "6200ff 34120000 ff000000",
                )
            ]
            for frame in reports:
                feed.observe(frame)
            peer_only = Tn4Address(0x33, 9)
            for payload in (reports[0].message.payload, bytes.fromhex("030007 010401")):
                peer_key = feed.observe(
                    Tn4Frame(0, 1, Tn4Message(0x2E7, peer_only, payload).to_bytes())
                )
            feed.inventory[address] = {
                "key": f"tha:{address}",
                "address": address,
                "port": 1,
                "model": "530",
                "family": "thermostat",
                "settings": {
                    "mode_setting": {"name": "heat"},
                    "heat_setpoints": {"current": {"celsius": 20, "fahrenheit": 68}},
                    "current_temperature": {"celsius": 19.5, "fahrenheit": 67.1},
                    "current_floor_temperature": {"celsius": 20, "fahrenheit": 68},
                    "relative_humidity": 0,
                    "active_demand": {"name": "idle", "raw": 0},
                    "setback_state": {"name": "unocc_2", "raw": 5},
                    "fan_percent": {"current": 40},
                },
                "controls": ["heat", "fan", "mode"],
                "fan_step": 10,
                "owner": "sample-owner",
                "metadata": {"type_code": 1},
                "capabilities": {
                    "heat_setpoint": True,
                    "fan_percent": True,
                    "cool_setpoint": False,
                },
                "raw_settings": {
                    "mode_setting": 1,
                    "current_temperature": 1521,
                    "heat_setpoints": {"current": 40},
                    "relative_humidity": 0,
                    "active_demand": 0,
                    "setback_state": 5,
                },
                "software_version": "J1000A",
                "temperature_f": 68,
                "setback_events": 2,
            }
            gateway_only = address + 1
            feed.inventory[gateway_only] = {
                **feed.inventory[address],
                "key": f"tha:{gateway_only}",
                "address": gateway_only,
                "controls": [],
                "owner": "second-owner",
                "capabilities": {"cool_setpoint": False},
                "raw_settings": {
                    "current_temperature": 65535,
                    "relative_humidity": 255,
                    "active_demand": 18,
                },
                "setback_events": 0,
                "settings": {
                    **feed.inventory[address]["settings"],
                    "current_temperature": None,
                    "relative_humidity": None,
                    "active_demand": {"name": "unknown", "raw": 18},
                },
            }
            for subnet in (0x13, 0x23):
                alias = Tn4Address(subnet, 6)
                sample = Tn4Frame(
                    1,
                    1,
                    Tn4Message(0x2E7, alias, reports[0].message.payload).to_bytes(),
                )
                feed.observe(sample)
            ambiguous = alias.tha_address(1)
            assert ambiguous is not None
            feed.inventory[ambiguous] = {
                **feed.inventory[address],
                "key": f"tha:{ambiguous}",
                "address": ambiguous,
                "owner": "ambiguous-owner",
            }
            other = Tn4Address(path.subnet, path.node + 1)
            other_address = other.tha_address(1)
            assert other_address is not None
            other_report = Tn4Frame(
                1,
                1,
                Tn4Message(0x2E7, other, bytes.fromhex("000007 563412")).to_bytes(),
            )
            feed.observe(other_report)
            feed.inventory[other_address] = {
                "key": f"tha:{other_address}",
                "address": other_address,
                "port": 1,
                "model": "161",
                "family": "setpoint",
                "controls": [],
                "settings": {},
            }
            release = threading.Event()
            calls = []

            with (
                patch.object(gateway, "start"),
                patch.object(
                    gateway.inventory, "refresh", new_callable=AsyncMock
                ) as inventory,
                patch.object(gateway.inventory, "set", new_callable=AsyncMock) as write,
                patch(
                    "tekmar_tn4_dashboard.gateway.BridgeManagement", autospec=True
                ) as manager,
                patch(
                    "tekmar_tn4_dashboard.settings_service.BridgeManagement", manager
                ),
                serve(Path(temp) / f"{width}.sqlite3", gateway) as url,
            ):
                manager.return_value.read_block_group.side_effect = partial(
                    read, feed, address, reports[0], calls, release, width == 1024
                )
                before = reports[1]
                after = Tn4Frame(
                    1,
                    8,
                    Tn4Message(
                        0x2E7, path, bytes.fromhex("050003 2f26 353638")
                    ).to_bytes(),
                )
                writer = manager.return_value.write_thermostat_target
                writer.return_value = NativeWriteResult(
                    NativeWriteStatus.CONFIRMED,
                    before,
                    after.message,
                    readback=NativeBlockBatch(
                        1, Tn4BlockQuery(path, 5), TxResult(1, TxStatus.ACK), (after,)
                    ),
                )
                page = browser.new_page(viewport={"width": width, "height": height})
                errors = []
                page.on(
                    "pageerror", lambda err, failures=errors: failures.append(str(err))
                )
                loads = []
                page.on(
                    "request",
                    lambda req, seen=loads: (
                        seen.append(req.url) if "/blocks" in req.url else None
                    ),
                )
                try:
                    page.goto(url)
                    page.locator('[data-page="diagnostics"]').click()
                    presence_row = page.locator("#presence-rows tr")
                    expect(page.locator("#presence-total")).to_have_text("1 source")
                    expect(presence_row).to_have_count(1)
                    expect(presence_row).to_contain_text("1:13:03")
                    expect(presence_row).to_contain_text("1, 2")
                    expect(presence_row).to_contain_text("ago")
                    expect(page.locator("#facts")).to_contain_text(
                        "7 rows in 2 reclamations"
                    )
                    if args.screenshots:
                        page.locator("#device-presence").screenshot(
                            path=args.screenshots / f"presence-{width}.png"
                        )
                    page.locator('[data-page="monitor"]').click()
                    check_trace_layout(page)
                    rx = page.locator(f'#trace-tn4 tr[data-seq="{rx_seq}"]')
                    expect(rx.locator(".endpoint-links")).to_contain_text("from 52:1C")
                    expect(rx.locator("td[data-col=record]")).not_to_contain_text("Bus")
                    expect(rx.get_by_text("Bus 0", exact=True)).to_have_count(1)
                    header = rx.locator("td[data-col=endpoint] [data-part=header]")
                    expect(header.locator(".field-label")).to_have_text(
                        ["P3", "0x0A3", "S52", "N3C·0B"]
                    )
                    expect(header.locator(".wire-byte code")).to_have_text(
                        ["2F", "CA", "2F", "35", "2F", "2F", "00"]
                    )
                    expect(header.locator(".bit-group")).to_have_count(0)
                    bad = page.locator(f'#trace-tn4 tr[data-seq="{invalid_seq}"]')
                    expect(
                        bad.locator(".endpoint-link, [data-part=header]")
                    ).to_have_count(0)
                    expect(bad.get_by_text("Bus 2", exact=True)).to_have_count(1)
                    expect(
                        bad.locator("td[data-col=payload] .wire-byte code")
                    ).to_have_text("AA")
                    if args.screenshots:
                        page.locator(".trace-pane").screenshot(
                            path=args.screenshots / f"trace-layout-{width}.png"
                        )
                    page.locator(f'[data-device="tha:{address}"] button').first.click()
                    modal = page.locator("#detail")
                    expect(modal.locator(".device-switch button")).to_have_text(
                        ["Configuration", "Device pages", "Device info", "Traffic"]
                    )
                    config = modal.locator(".thermostat-config")
                    settings = config.locator(".thermostat-gateway")
                    controls = modal.get_by_role("region", name="Thermostat controls")
                    target = controls.get_by_role("form", name="Thermostat target")
                    mode_editor = controls.get_by_role("form", name="Thermostat mode")
                    instruments = config.get_by_role("region", name="Gateway readings")
                    expect(
                        target.get_by_role("button", name="Increase")
                    ).to_be_in_viewport()
                    expect(mode_editor.get_by_label("Mode", exact=True)).to_have_value(
                        "HEAT"
                    )
                    expect(
                        target.get_by_role("button", name="Review target change")
                    ).to_be_disabled()
                    assert controls.evaluate("""e => {
                        const art = e.parentElement.querySelector('.instrument').getBoundingClientRect();
                        return e.getBoundingClientRect().left >= art.right && e.scrollWidth <= e.clientWidth + 1;
                    }""")
                    room = instruments.get_by_role("region", name="Room temperature")
                    expect(room.locator(".metric-value")).to_have_text("67.1")
                    expect(room.locator(".target-caption")).to_have_text(
                        "Heat target 68.0 °F"
                    )
                    expect(instruments.get_by_role("meter")).to_have_attribute(
                        "value", "0"
                    )
                    expect(
                        instruments.get_by_text("Relative humidity", exact=True)
                    ).to_be_visible()
                    expect(
                        instruments.get_by_role(
                            "region", name="Setback period"
                        ).locator("[aria-current]")
                    ).to_have_text("Unoccupied")
                    expect(
                        instruments.get_by_role("region", name="Active demand").locator(
                            "[aria-current]"
                        )
                    ).to_have_text("Idle")
                    expect(config.locator(".parameters")).to_have_count(0)
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / f"controls-{width}.png")
                    modal.get_by_role("button", name="Device pages", exact=True).click()
                    guide = modal.get_by_role(
                        "region", name="Device pages for tekmar 530"
                    )
                    heat = guide.get_by_role(
                        "article", name="Set heat room", exact=True
                    )
                    expect(heat).to_contain_text("74.3 °F / 23.5 °C")
                    expect(heat).to_contain_text("Unoccupied")
                    expect(heat).not_to_contain_text("68.0")  # Not gateway telemetry.
                    expect(
                        guide.get_by_role("link", name="Manual p. 3")
                    ).to_have_attribute("href", re.compile(r"/530-ul-06\.pdf#page=3$"))
                    guide.get_by_role("button", name="Adjust", exact=True).click()
                    expect(
                        guide.get_by_role("heading", name="Adjust", exact=True)
                    ).to_be_focused()
                    assert guide.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    form = modal.get_by_role("region", name="Device settings")
                    heat.get_by_role("button", name="Room heating: Unoccupied").click()
                    expect(form.locator("output")).to_have_text("18.5 °C / 65.3 °F")
                    expect(
                        form.get_by_role("button", name="Review change")
                    ).to_be_disabled()
                    form.get_by_role(
                        "button", name="Increase Room heating: Unoccupied"
                    ).click()
                    expect(form.locator("output")).to_have_text("19 °C / 66.2 °F")
                    form.get_by_role("button", name="Review change").click()
                    native_review = form.get_by_role(
                        "region", name="Review setting change"
                    )
                    expect(native_review).to_contain_text("18.5 °C / 65.3 °F")
                    expect(native_review).to_contain_text("19 °C / 66.2 °F")
                    expect(native_review).to_contain_text("Port 1 · Subnet 19 · Node 3")
                    native_review.get_by_role("button", name="Back").click()
                    expect(form).to_be_visible()
                    writer.assert_not_awaited()
                    assert not calls and len(loads) == 1
                    if args.screenshots:
                        form.scroll_into_view_if_needed()
                        page.screenshot(
                            path=args.screenshots / f"device-pages-{width}.png"
                        )
                    form.get_by_role("button", name="Review change").click()
                    native_review.get_by_role("button", name="Apply change").click()
                    expect(form.locator(".rs-feedback")).to_contain_text(
                        "Device confirmed"
                    )
                    modal.get_by_role("button", name="Device pages", exact=True).click()
                    expect(
                        heat.locator("dd").filter(has_text="66.2 °F / 19.0 °C")
                    ).to_be_visible()
                    writer.assert_awaited_once()
                    assert writer.await_args.args == (
                        1,
                        path,
                        ThermostatTargetChange(
                            ThermostatTarget.HEAT, TargetSlot.UNOCCUPIED, 19
                        ),
                    )
                    assert (
                        writer.await_args.kwargs["expected_report"] is before
                        and not writer.await_args.kwargs["preview"]
                    )
                    reports[1] = after
                    heat.get_by_role(
                        "button", name="View tN4 block 0x05 for Set heat room"
                    ).click()
                    expect(
                        config.get_by_role("heading", name="0x05", exact=True)
                    ).to_be_focused()
                    expect(
                        modal.get_by_role("button", name="Configuration", exact=True)
                    ).to_have_attribute("aria-pressed", "true")
                    modal.get_by_role("button", name="Device info", exact=True).click()
                    caps = modal.get_by_role("region", name="Capabilities")
                    expect(caps.get_by_role("listitem")).to_have_text(
                        ["Heat setpoint", "Fan percent"]
                    )
                    expect(
                        modal.locator(".thermostat-details .tech-field").first
                    ).to_be_visible()
                    expect(modal.locator(".thermostat-details")).not_to_contain_text(
                        "Cool setpoint"
                    )
                    expect(modal.locator(".thermostat-details")).to_contain_text("0x28")
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / f"identity-{width}.png")
                    modal.get_by_role(
                        "button", name="Configuration", exact=True
                    ).click()
                    rows = config.locator(".block-entry")
                    reported = config.locator('.block-entry[data-state="reported"]')
                    expect(reported.locator("h4")).to_have_text(
                        ["0x00", "0x05", "0x10", "0x38 / 2", "0x38 / 4", "0x52", "0x62"]
                    )
                    for row, report in zip(reported.all(), reports, strict=True):
                        expect(row.locator(".wire-byte code")).to_have_text(
                            report.message.payload[2:].hex(" ").upper().split()
                        )
                        expect(row.locator(".wire-byte").first).to_have_attribute(
                            "data-offset", "02"
                        )
                        expect(row.locator("h4")).to_have_attribute(
                            "title",
                            "ID bytes (little-endian): "
                            + report.message.payload[:2].hex(" ").upper(),
                        )
                    expect(
                        rows.locator('.wire-field[data-label^="block id:"]')
                    ).to_have_count(0)
                    expect(
                        reported.nth(1)
                        .locator(".wire-field")
                        .filter(has_text="74.3 °F")
                        .locator("code")
                    ).to_have_text("2F")
                    expect(reported.nth(2).locator(".derived-fields")).to_contain_text(
                        "event: wake"
                    )
                    expect(reported.nth(5)).to_contain_text("Supported slots: none")
                    heat = config.get_by_role("region", name="Block 0x05", exact=True)
                    mode = config.get_by_role("region", name="Block 0x03", exact=True)
                    cooling = config.get_by_role(
                        "region", name="Block 0x04", exact=True
                    )
                    expect(heat.locator(".block-setting")).to_contain_text(
                        "68.0 °F / 20.0 °C"
                    )
                    expect(heat.locator(".block-setting")).not_to_contain_text("74.3")
                    expect(mode.locator(".block-setting")).to_contain_text("Heat")
                    expect(mode.locator(".block-payload")).to_have_text(
                        "Not yet queried"
                    )
                    expect(mode.locator(".wire-byte")).to_have_count(0)
                    expect(config.locator(".block-setting")).to_have_count(3)
                    expect(settings.locator(".block-setting")).to_have_count(0)
                    expect(instruments).to_contain_text("Active demand")
                    expect(settings).not_to_contain_text("Mode setting")
                    expect(config.locator(".block-heading")).to_contain_text(
                        "7 reported"
                    )
                    entry = rows.last
                    expect(
                        entry.locator('.wire-field[data-coverage="unknown"]')
                    ).to_have_count(4)
                    expect(entry).to_contain_text("Partial decode")
                    expect(
                        rows.locator(
                            ".boundary,.length,.checksum,[data-part=header],details"
                        )
                    ).to_have_count(0)
                    entry.scroll_into_view_if_needed()
                    expect(entry).to_be_in_viewport()
                    assert rows.evaluate_all(
                        "els => els.every(e => e.scrollWidth <= e.clientWidth + 1)"
                    )
                    assert len(loads) == 2 and not calls
                    config.get_by_role("button", name="Adjust fan percentage").click()
                    expect(target.get_by_label("Setting", exact=True)).to_have_value(
                        "fan"
                    )
                    expect(target.locator("output")).to_have_text("40 %")
                    target.get_by_role("button", name="Increase").click()
                    expect(target.locator("output")).to_have_text("50 %")
                    heat.get_by_role("button", name="Adjust heat setpoints").click()
                    expect(
                        target.get_by_role("button", name="Increase")
                    ).to_be_focused()
                    target.get_by_role("button", name="Increase").click()
                    expect(target.locator("output")).to_have_text("20.5 °C")
                    counters.device.assert_not_awaited()
                    show_traffic = modal.get_by_role(
                        "button", name="Traffic", exact=True
                    )
                    show_config = modal.get_by_role(
                        "button", name="Configuration", exact=True
                    )
                    for outcome in (
                        "18,446,744,073,709,551,615",
                        "Path not tracked",
                        "Could not read gateway counters",
                        "18,446,744,073,709,551,615",
                    ):
                        show_traffic.click()
                        expect(config).to_be_hidden()
                        expect(modal.locator(".traffic-panel")).to_contain_text(outcome)
                        if outcome.startswith("18,"):
                            expect(modal.locator(".traffic-bar")).to_have_count(2)
                            if args.screenshots:
                                page.screenshot(
                                    path=args.screenshots / f"traffic-{width}.png"
                                )
                        show_config.click()
                    assert counters.device.await_count == 4
                    counters.device.assert_awaited_with(native_path)
                    refresh = modal.get_by_role("button", name="Refresh blocks")
                    refresh.click()
                    expect(page.locator("#confirm")).to_be_hidden()
                    expect(refresh).to_be_disabled()
                    expect(modal.get_by_role("progressbar")).to_have_attribute(
                        "value", "1"
                    )
                    expect(modal.locator(".block-status")).to_contain_text("1 / 19")
                    if args.screenshots:
                        page.screenshot(path=args.screenshots / f"device-{width}.png")
                    assert modal.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    release.set()
                    status = modal.locator(".block-status")
                    expect(status).to_contain_text(
                        "Partially refreshed" if width == 1024 else "Finished"
                    )
                    if width == 1024:
                        expect(status).to_contain_text("Request incomplete:")
                        expect(status).to_contain_text("19 / 19 requests processed")
                    expect(entry).to_contain_text("No reply")
                    expect(mode.locator(".block-payload")).to_have_text("No reply")
                    expect(cooling).to_have_attribute("data-state", "reported")
                    assert (
                        cooling.locator(".block-payload").get_attribute("title") is None
                    )
                    expect(cooling).to_contain_text("Supported slots: none")
                    expect(heat.locator(".block-setting")).to_contain_text(
                        "69.8 °F / 21.0 °C"
                    )
                    expect(refresh).to_be_enabled()
                    expect(target.locator("output")).to_have_text("20.5 °C")
                    expect(room.locator(".metric-value")).to_have_text("68.9")
                    expect(modal.locator(".device-intro .lcd")).to_have_text("68.9°F")
                    expect(
                        instruments.get_by_role("region", name="Active demand").locator(
                            "[aria-current]"
                        )
                    ).to_have_text("Heat")
                    assert calls == [
                        (0, None),
                        (1, None),
                        (3, None),
                        (4, None),
                        (5, None),
                        (6, None),
                        (8, None),
                        (9, None),
                        (14, None),
                        (15, None),
                        (16, None),
                        (20, None),
                        (21, None),
                        (27, None),
                        (55, None),
                        (56, 2),
                        (56, 4),
                        (82, None),
                        (98, None),
                    ]
                    target.get_by_role("button", name="Review target change").click()
                    confirm = page.locator("#confirm")
                    expect(confirm).to_be_visible()
                    expect(confirm.locator(".setting-review")).to_contain_text(
                        "20.5 °C / 68.9 °F"
                    )
                    confirm.get_by_role(
                        "button", name="Cancel", exact=True
                    ).last.click()
                    expect(modal).to_be_visible()
                    expect(target.locator("output")).to_have_text("20.5 °C")
                    # The fixture changed the reported target while this draft was open.
                    target.get_by_role("button", name="Review target change").click()
                    confirm.get_by_role("button", name="Confirm and run").click()
                    expect(target.locator(".setting-result")).to_contain_text(
                        "no longer current"
                    )
                    expect(target.locator("output")).to_have_text("21 °C")
                    for stamp, setting_unit, lcd, target_text in (
                        (701, 1, "20.5°C", "21.0 °C"),
                        (702, 0, "68.9°F", "69.8 °F"),
                        (703, 255, "68.9°F", "21 °C"),
                    ):
                        prefs = Tn4Message(
                            0x2E7, path, bytes([0x14, 0, 2, setting_unit])
                        )
                        feed.observe(Tn4Frame(1, stamp, prefs.to_bytes()))
                        feed.publish("system", "info", "Fixture display preference")
                        expect(modal.locator(".device-intro .lcd")).to_have_text(lcd)
                        expect(target.locator("output")).to_have_text(target_text)
                    mode_editor.get_by_label("Mode", exact=True).select_option("OFF")
                    mode_editor.get_by_role("button", name="Review mode change").click()
                    expect(confirm.locator(".setting-review")).to_contain_text("OFF")
                    confirm.get_by_role(
                        "button", name="Cancel", exact=True
                    ).last.click()
                    write.assert_not_awaited()
                    expect(mode_editor.get_by_label("Mode", exact=True)).to_have_value(
                        "OFF"
                    )
                    modal.get_by_role("button", name="Close details").click()

                    page.locator(
                        f'[data-device="tha:{gateway_only}"] button'
                    ).first.click()
                    expect(modal.locator(".device-switch button")).to_have_text(
                        ["Configuration", "Device pages", "Device info"]
                    )
                    expect(
                        modal.get_by_role(
                            "heading", name="tN4 blocks · model candidates"
                        )
                    ).to_be_visible()
                    expect(modal.locator(".block-entry .wire-byte")).to_have_count(0)
                    expect(
                        modal.get_by_role("region", name="Block 0x05", exact=True)
                    ).to_contain_text("68.0 °F")
                    expect(modal).to_contain_text("No tN4 route observed")
                    modal.get_by_role("button", name="Device pages", exact=True).click()
                    expect(guide).to_contain_text("No confirmed tN4 source")
                    expect(guide.locator('[data-observed="true"]')).to_have_count(0)
                    expect(guide.locator(".rs-links button")).to_have_count(0)
                    modal.get_by_role(
                        "button", name="Configuration", exact=True
                    ).click()
                    expect(controls.locator("form")).to_have_count(0)
                    expect(instruments.get_by_role("meter")).to_have_count(0)
                    expect(room).to_contain_text("Not reported")
                    expect(modal.locator(".device-intro .lcd")).to_have_text("—")
                    expect(room.locator(".temperature-scale")).to_have_count(0)
                    expect(
                        instruments.get_by_role("region", name="Active demand")
                    ).to_contain_text("Unknown (18)")
                    expect(
                        instruments.locator(".reading-states [aria-current]")
                    ).to_have_count(0)
                    expect(instruments).to_contain_text("No scheduled events reported")
                    expect(
                        modal.get_by_role("button", name="Refresh blocks")
                    ).to_have_count(0)
                    modal.get_by_role("button", name="Device info", exact=True).click()
                    expect(
                        modal.get_by_role("region", name="Capabilities")
                    ).to_have_count(0)
                    modal.get_by_role("button", name="Close details").click()

                    page.locator(
                        f'[data-device="tha:{ambiguous}"] button'
                    ).first.click()
                    expect(modal.locator(".block-inspector")).to_have_count(2)
                    expect(modal.locator(".screen-guide")).to_have_count(2)
                    expect(
                        modal.locator(".block-list .block-entry").first
                    ).to_be_visible()
                    expect(modal.locator(".block-entry .block-setting")).to_have_count(
                        0
                    )
                    expect(
                        modal.locator(".unassigned-settings .block-setting")
                    ).to_have_count(3)
                    modal.get_by_role("button", name="Close details").click()

                    page.locator(
                        f'[data-device="tha:{other_address}"] button'
                    ).first.click()
                    expect(modal.locator(".device-switch button")).to_have_text(
                        ["Configuration", "Traffic"]
                    )
                    expect(
                        modal.get_by_role("region", name="Device settings")
                    ).to_contain_text("No confirmed tN4 route")
                    modal.get_by_role("button", name="Close details").click()
                    page.get_by_role(
                        "button", name="Read inventory and configuration"
                    ).click()
                    expect(page.locator("#confirm")).to_be_hidden()
                    expect(page.locator("#result")).to_contain_text(
                        "count", ignore_case=True
                    )
                    inventory.assert_awaited_once()
                    page.locator(f'[data-device="{peer_key}"] button').first.click()
                    modal.get_by_role("button", name="Device pages", exact=True).click()
                    guide.get_by_role(
                        "button", name="Operating mode", exact=True
                    ).click()
                    mode_select = form.get_by_role(
                        "combobox", name="Proposed Operating mode"
                    )
                    expect(mode_select).to_have_value("1")
                    expect(mode_select.locator("option")).to_have_text(
                        ["Off", "Heat", "Vent"]
                    )
                    mode_select.select_option("0")
                    form.get_by_role("button", name="Review change").click()
                    expect(native_review).to_contain_text("Heat")
                    expect(native_review).to_contain_text("Off")
                    native_review.get_by_role("button", name="Back").click()
                    manager.return_value.write_thermostat_mode.assert_not_awaited()
                    modal.get_by_role("button", name="Show in trace").click()
                    expect(page.locator("#endpoint-filter")).to_have_value(peer_key)
                    expect(page.locator("#tab-tn4")).to_have_attribute(
                        "aria-selected", "true"
                    )
                    page.locator("#quality-filter").select_option("error")
                    page.locator("#search").fill("conflicting filter")
                    page.locator('[data-page="operations"]').click()
                    page.locator("#climate-device").select_option(f"tha:{address}")
                    page.get_by_role("button", name="Open device controls").click()
                    expect(target.locator("output")).to_have_text("21 °C")
                    modal.get_by_role("button", name="Show in trace").click()
                    expect(page.locator("#endpoint-filter")).to_have_value(
                        f"tha:{address}"
                    )
                    expect(page.locator("#tab-trpc")).to_have_attribute(
                        "aria-selected", "true"
                    )
                    expect(page.locator('[data-page="monitor"]')).to_have_attribute(
                        "aria-current", "page"
                    )
                    expect(page.locator("#search")).to_have_value("")
                    expect(page.locator("#quality-filter")).to_have_value("")
                    matches = page.locator("#trace-trpc tbody tr[data-seq]")
                    expect(matches).to_have_count(1)
                    expect(matches).to_contain_text(f"tHA {address}")
                    page.get_by_role("button", name="Clear filters").click()
                    expect(page.locator("#endpoint-filter")).to_have_value("")
                    expect(matches).to_have_count(2)
                    page.locator('button[data-view="devices"]').click()
                    page.locator("#peers tr").filter(
                        has_text=f"tHA {serial_only} · RS-232"
                    ).click()
                    expect(
                        modal.get_by_role("button", name="Open device controls")
                    ).to_have_count(0)
                    modal.get_by_role("button", name="Show in trace").click()
                    expect(matches).to_have_count(1)
                    expect(matches).to_contain_text(f"tHA {serial_only}")
                    write.assert_not_awaited()
                    page.locator('[data-page="operations"]').click()
                    page.get_by_role("button", name="Open device controls").click()
                    mode_editor.get_by_label("Mode", exact=True).select_option("OFF")
                    mode_editor.get_by_role("button", name="Review mode change").click()
                    write.assert_not_awaited()
                    write.return_value = {
                        "service": "ResponseUpdate",
                        "method": "ModeSetting",
                    }
                    confirm.get_by_role("button", name="Confirm and run").click()
                    expect(mode_editor.locator(".setting-result")).to_contain_text(
                        "ResponseUpdate · ModeSetting"
                    )
                    write.assert_awaited_once()
                    values = write.await_args.args[1]
                    assert (
                        values["address"],
                        values["owner"],
                        values["setting"],
                        values["value"],
                    ) == (address, "sample-owner", "mode", "OFF")
                    assert not errors, errors
                    print(
                        f"{width}x{height}: inline settings, candidate rows, live updates, write review and route fallbacks passed"
                    )
                finally:
                    release.set()
                    page.close()
        browser.close()


if __name__ == "__main__":
    main()
