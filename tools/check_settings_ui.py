"""Exercise route settings with intercepted HTTP and WebSockets. No gateway or server."""

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import (
    Browser,
    Page,
    Route,
    WebSocketRoute,
    expect,
    sync_playwright,
)

STATIC = Path(__file__).resolve().parents[1] / "src/tekmar_tn4_dashboard/static"
ORIGIN = "http://dashboard.test"
KEY, OTHER, ALIAS = "1:13:03", "2:13:03", "1:23:03"
OWNER = "a" * 32
INVENTORY = {
    "key": "tha:41",
    "address": 41,
    "port": 1,
    "model": "654",
    "family": "snowmelt",
    "controls": ["target"],
    "settings": {},
    "owner": "inventory-only",
}
CATALOG = {
    "live": True,
    "commands": [],
    "methods": [],
    "method_fields": {},
    "native_methods": {},
    "reasons": [],
    "setbacks": {"CURRENT": 0},
    "modes": [],
    "thermostat_settings": {},
}


def peer(key: str) -> dict:
    port, subnet, node = key.split(":")
    return {
        "key": key,
        "port": int(port),
        "subnet": int(subnet, 16),
        "node": int(node, 16),
        "address": 41,
        "model": "654",
        "family": "snowmelt",
        "block_version": 2,
        "count": 8,
        "last": 100,
        "display_unit": "C",
    }


def setting(name, group, block, current, unit, bounds=(None, None, None), choices=()):
    return {
        "id": f"setting.{block}",
        "label": name,
        "group": group,
        "block": block,
        "description": "Reported fixture: " + name,
        "current": current,
        "unit": unit,
        "min": bounds[0],
        "max": bounds[1],
        "step": bounds[2],
        "choices": [{"value": v, "label": label} for v, label in choices],
        "baseline": f"{block:02x}0000",
    }


def fields():
    items = [
        setting("Melting target", "Temperature", 0x71, 50, "°F", (45, 55, 1)),
        setting("Idling target", "Temperature", 0x72, -1, "°F", (32, 180, 0.1)),
        setting("Manual melt run time", "Run time", 0x74, 15, "min", (0, 60, 5)),
        setting("Additional melt time", "Run time", 0x75, 60, "min", (0, 120, 5)),
        setting("Storm run time", "Run time", 0x79, 1, "h", (0, 6, 1)),
        setting(
            "Scene 1 response",
            "Scenes",
            0x0E,
            1,
            "",
            choices=[(1, "Occupied"), (4, "Schedule")],
        ),
    ]
    items[1]["specials"] = [{"value": -1, "label": "Off"}]
    del items[1]["choices"]  # Also accept an omitted optional empty list.
    return items


def pages(items, owner=None):
    rows = [
        {
            "label": s["label"],
            "meaning": s["description"],
            "block": s["block"],
            "state": "Reported" if owner else "Not reported",
            "values": {"": str(s["current"])} if owner else {},
            "control": None,
        }
        for s in items
    ]
    rows.append(
        {
            "label": "Slab reading",
            "meaning": "Measured surface temperature.",
            "block": 0x61,
            "state": "Reported",
            "values": {"": "11 °C"},
            "control": None,
        }
    )
    return {
        "model": "654",
        "owner": owner,
        "manual": "/manual.pdf",
        "display_unit": "C",
        "menus": [{"name": "Set Temp", "page": 14, "items": rows}],
    }


class Dashboard:
    def __init__(self, page: Page, locked: bool):
        self.page = page
        self.locked = locked
        self.peers = {k: peer(k) for k in (KEY, OTHER)}
        self.peers["tha:41"] = {
            **self.peers[KEY],
            "key": "tha:41",
            "node": None,
            "port": None,
            "subnet": None,
            "model": None,
            "family": None,
        }
        self.items = fields()
        self.listing = {
            "peer": KEY,
            "owner": OWNER,
            "editable": True,
            "settings": self.items,
        }
        self.seq = 0
        self.posts = []
        self.loads = Counter()
        self.ticket = 0
        self.tickets = {}
        self.expires = 180
        self.status = "confirmed"
        self.preview_error = self.apply_error = self.read_error = ""
        self.hold = self.held = None
        self.unexpected = []
        page.route("**/*", self.http)
        page.route_web_socket("**/*", self.socket)

    def socket(self, ws: WebSocketRoute):
        assert ws.url == ORIGIN.replace("http:", "ws:") + "/ws"
        self.ws = ws
        self.frame(snapshot=True)

    def frame(self, *, snapshot=False, connection="online"):
        self.seq += 1
        self.ws.send(
            json.dumps(
                {
                    "type": "snapshot" if snapshot else "update",
                    "seq": self.seq,
                    "ports": [],
                    "status": {
                        "mode": "normal",
                        "connection": connection,
                        "features": ["block_transfers"],
                    },
                    "peers": list(self.peers.values()),
                    "devices": [INVENTORY],
                    "events": [],
                    "device_details": {
                        "tha:41": {
                            key: INVENTORY[key]
                            for key in (
                                "key",
                                "address",
                                "owner",
                                "controls",
                                "settings",
                            )
                        }
                    }
                    if snapshot
                    else {},
                }
            )
        )

    def bump(self):
        self.peers[KEY]["block_version"] += 1
        self.frame()

    def http(self, route: Route):
        req = route.request
        path = unquote(urlsplit(req.url).path)
        if req.url.startswith(ORIGIN + "/"):
            if path == "/" or path.startswith("/static/"):
                asset = STATIC / (
                    "index.html" if path == "/" else path.removeprefix("/static/")
                )
                assert asset.resolve().is_relative_to(STATIC) and asset.is_file(), path
                route.fulfill(path=asset)
                return
            if req.method == "GET":
                self.loads[path] += 1
                if path == "/api/catalog":
                    route.fulfill(json={**CATALOG, "locked": self.locked})
                    return
                if path == "/api/devices/41":
                    route.fulfill(
                        json={
                            **INVENTORY,
                            "display_pages": pages(self.items),
                            "native_sources": [
                                p for p in self.peers.values() if p["port"] == 1
                            ],
                        }
                    )
                    return
                if path.startswith("/api/peers/"):
                    key, _, part = path.removeprefix("/api/peers/").partition("/")
                    if key in self.peers and not part:
                        route.fulfill(
                            json={
                                **self.peers[key],
                                "display_pages": pages(self.items),
                                "values": {},
                            }
                        )
                        return
                    if (
                        key in self.peers
                        and self.peers[key]["node"]
                        and part == "blocks"
                    ):
                        blocks = [
                            {
                                "block": s["block"],
                                "title": s["label"],
                                "payload_hex": "000001",
                                "quality": "decoded",
                                "layout": [],
                            }
                            for s in self.items
                        ]
                        route.fulfill(
                            json={
                                "blocks": blocks,
                                "display_pages": pages(
                                    self.items, self.listing["owner"]
                                ),
                            }
                        )
                        return
                    if (
                        key in self.peers
                        and self.peers[key]["node"]
                        and part == "settings"
                    ):
                        if self.hold == "settings":
                            self.held, self.hold = route, None
                        elif self.read_error:
                            route.fulfill(status=503, json={"detail": self.read_error})
                        else:
                            route.fulfill(
                                json=self.listing
                                if key == KEY
                                else {
                                    "peer": key,
                                    "owner": "b" * 32,
                                    "editable": False,
                                    "settings": [],
                                }
                            )
                        return
            if req.method == "POST" and path in {
                "/api/operator",
                "/api/settings/preview",
                "/api/settings/apply",
            }:
                body = req.post_data_json
                self.posts.append((path, body, req.headers.get("authorization")))
                assert req.headers["content-type"] == "application/json"
                if path == "/api/operator":
                    route.fulfill(json={"operator": True})
                elif path.endswith("/preview"):
                    s = next(s for s in self.items if s["id"] == body["setting"])
                    assert body == {
                        "peer": KEY,
                        "owner": self.listing["owner"],
                        "setting": s["id"],
                        "baseline": s["baseline"],
                        "value": body["value"],
                    }
                    self.ticket += 1
                    key = f"ticket-{self.ticket}"
                    self.tickets[key] = (s, body["value"])
                    if self.preview_error:
                        route.fulfill(status=409, json={"detail": self.preview_error})
                    else:
                        route.fulfill(
                            json={
                                "ticket": key,
                                "peer": KEY,
                                "setting": s["id"],
                                "label": s["label"],
                                "previous": s["current"],
                                "value": body["value"],
                                "unit": s["unit"],
                                "expires_in": self.expires,
                            }
                        )
                else:
                    assert body == {"ticket": body["ticket"], "confirmed": True}
                    s, value = self.tickets.pop(body["ticket"])
                    if self.apply_error:
                        route.fulfill(status=504, json={"detail": self.apply_error})
                    else:
                        s.update(current=value, baseline=s["baseline"] + "01")
                        if self.hold == "apply":
                            self.held, self.hold = route, None
                        else:
                            route.fulfill(json={"status": self.status})
                return
        self.unexpected.append((req.method, req.url))
        route.abort()


def exercise(browser: Browser, width: int, height: int, screenshots: Path | None):
    with browser.new_context(viewport={"width": width, "height": height}) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        d = Dashboard(page, locked=width == 1440)
        page.goto(ORIGIN)
        page.locator('[data-device="tha:41"] button').first.click()
        modal = page.locator("#detail")
        config = modal.get_by_role("button", name="Configuration", exact=True)
        expect(modal.locator(".device-switch button").first).to_have_text(
            "Configuration"
        )
        expect(config).to_have_attribute("aria-pressed", "true")
        editor = modal.get_by_role("region", name="Device settings")
        row = editor.get_by_role("combobox", name="Setting", exact=True)
        group = editor.get_by_role("combobox", name="Group")
        review = editor.get_by_role("button", name="Review change")
        apply = editor.get_by_role("button", name="Apply change")
        result = editor.get_by_role("status").last
        primary = "/api/peers/" + KEY + "/settings"
        expect(editor).to_contain_text("Port 1 · Subnet 19 · Node 3")
        expect(editor.locator(".rs-current")).to_have_text("10.0 °C")
        assert d.loads[primary] == 1 and not d.posts
        assert not d.loads["/api/peers/" + OTHER + "/settings"]
        expect(row.locator("option")).to_have_count(6)
        group.select_option("Run time")
        expect(row.locator("option")).to_have_count(3)
        expect(editor.locator('input:not([type="range"]), textarea')).to_have_count(0)
        group.select_option("")
        for name in ("Manual melt run time", "Additional melt time", "Storm run time"):
            modal.get_by_role("button", name="Device pages", exact=True).click()
            manual = modal.get_by_role("article", name=name, exact=True)
            expect(manual.locator("form,select,input")).to_have_count(0)
            expect(
                modal.get_by_role("article", name="Slab reading").locator(
                    ".rs-links button"
                )
            ).to_have_count(0)
            manual.get_by_role("button", name=name, exact=True).click()
            expect(row.locator("option:checked")).to_have_text(name)
            if name == "Additional melt time":
                expect(editor.locator(".rs-current")).to_have_text("1 h (60 min)")
        modal.get_by_role("region", name="Block 0x71", exact=True).get_by_role(
            "button", name="Melting target"
        ).click()
        up = editor.get_by_role("button", name="Increase Melting target")
        down = editor.get_by_role("button", name="Decrease Melting target")
        slider = editor.get_by_role("slider")
        slider.press("Home")
        expect(down).to_be_disabled()
        slider.press("End")
        expect(up).to_be_disabled()
        slider.press("Home")
        for _ in range(6):
            slider.press("ArrowRight")
        expect(slider).to_have_attribute("aria-valuetext", "10.6 °C")
        expect(review).to_be_enabled()
        if screenshots:
            modal.screenshot(path=screenshots / f"settings-{width}.png")
        assert editor.evaluate("""e => [e,...e.querySelectorAll('select,button,output')].every(
            n => n.clientWidth === 0 || n.scrollWidth <= n.clientWidth + 1) && e.scrollWidth <= e.clientWidth""")
        scroll = modal.evaluate("e => e.scrollTop")
        for _ in range(4):
            d.frame()
        expect(page.locator("#sequence")).to_have_text(f"Sequence {d.seq}")
        assert d.loads[primary] == 1 and not d.posts
        d.items[2]["current"] = 25
        d.bump()
        expect(slider).to_be_focused()
        expect(slider).to_have_attribute("aria-valuetext", "10.6 °C")
        expect(review).to_be_enabled()
        assert modal.evaluate("e => e.scrollTop") == scroll
        review.click()
        if d.locked:
            expect(page.locator("#auth")).to_be_visible()
            assert not d.posts
            page.get_by_label("Operator key").fill("synthetic-key")
            page.locator("#auth-form button").click()
            expect(page.locator("#auth")).to_be_hidden()
            review.click()
        expect(apply).to_be_enabled()
        assert d.posts[-1][1]["value"] == 51
        expect(editor.locator(".rs-difference")).to_contain_text("10.0 °C")
        expect(editor.locator(".rs-difference")).to_contain_text("10.6 °C")
        if screenshots:
            modal.screenshot(path=screenshots / f"settings-review-{width}.png")
        editor.get_by_role("button", name="Back").click()
        expect(slider).to_have_attribute("aria-valuetext", "10.6 °C")
        assert not any(path.endswith("/apply") for path, *_ in d.posts)
        review.click()
        expect(apply).to_be_enabled()
        # An unrelated block refresh makes Apply wait, without consuming its ticket.
        d.hold = "settings"
        d.bump()
        expect(apply).to_be_disabled()
        d.held.fulfill(json=d.listing)
        expect(apply).to_be_enabled()
        d.hold = "apply"
        apply.click()
        expect(editor.get_by_role("button", name="Applying…")).to_be_disabled()
        # Device readback can arrive before the apply HTTP response.
        d.bump()
        expect(editor.locator(".rs-current")).to_have_text("10.6 °C")
        d.held.fulfill(json={"status": "confirmed"})
        expect(result).to_contain_text("Device confirmed: Melting target · 10.6 °C")
        expect(review).to_be_disabled()
        group.select_option("Scenes")
        mode = editor.get_by_role("combobox", name="Proposed Scene 1 response")
        mode.select_option("4")
        d.preview_error = "Observation changed before preview"
        review.click()
        expect(result).to_have_text(d.preview_error)
        expect(apply).to_have_count(0)
        d.preview_error = ""
        d.expires = 1
        review.click()
        expect(apply).to_be_visible()
        expect(result).to_contain_text("expired")
        expect(apply).to_have_count(0)
        d.expires = 180
        review.click()
        expect(apply).to_be_visible()
        d.apply_error = "Readback uncertain; no automatic retry."
        apply.click()
        expect(result).to_have_text(d.apply_error)
        expect(apply).to_have_count(0)
        d.apply_error = ""
        d.status = "unchanged"
        review.click()
        apply.click()
        expect(result).to_have_text("Already set: Scene 1 response · Schedule")
        assert len([p for p, *_ in d.posts if p.endswith("/apply")]) == 3
        group.select_option("Temperature")
        up.click()
        review.click()
        expect(apply).to_be_visible()
        d.items[0].update(current=48, baseline="710005")
        d.bump()
        expect(result).to_contain_text("no longer editable")
        expect(review).to_be_disabled()
        expect(editor.locator(".rs-current")).to_have_text("8.9 °C")
        # Opposite canonical unit, same visible preference logic, no conversion in POST.
        d.peers[KEY]["display_unit"] = "F"
        d.items[0].update(
            unit="°C", current=20, min=18, max=22, step=0.5, baseline="710006"
        )
        d.bump()
        expect(editor.locator(".rs-current")).to_have_text("68.0 °F")
        up.click()
        review.click()
        expect(apply).to_be_enabled()
        assert d.posts[-1][1]["value"] == 20.5
        expect(editor.locator(".rs-difference")).to_contain_text("68.9 °F")
        before = deepcopy(d.posts)
        gets = d.loads[primary]
        d.listing.update(owner="c" * 32, editable=False)
        d.hold = "settings"
        d.ws.close()
        expect(editor).to_contain_text("Disconnected")
        expect(apply).to_have_count(0)
        expect(editor).to_contain_text("Checking reported settings")
        expect(up).to_have_count(0)
        d.held.fulfill(json=d.listing)
        expect(editor).to_contain_text("Reported settings are read-only")
        assert d.loads[primary] == gets + 1
        expect(up).to_have_count(0)
        d.listing["editable"] = True
        d.frame(connection="offline")
        expect(editor).to_contain_text("Disconnected")
        d.frame()
        expect(up).to_be_visible()
        d.read_error = "Cache unavailable"
        d.bump()
        expect(editor).to_contain_text("Could not load settings")
        expect(up).to_have_count(0)
        d.read_error = ""
        editor.get_by_role("button", name="Retry settings").click()
        expect(up).to_be_visible()
        # Compact Off + 1,481 numeric positions. Neither DOM nor POST expands the range.
        d.peers[KEY]["display_unit"] = "C"
        d.frame()
        row.select_option(d.items[1]["id"])
        expect(editor.locator(".rs-current")).to_have_text("Off")
        expect(slider).to_have_attribute("aria-valuetext", "Off")
        assert editor.locator("option").count() < 25
        slider.press("ArrowRight")
        expect(slider).to_have_attribute("aria-valuetext", "0.00 °C")
        slider.press("ArrowRight")
        expect(slider).to_have_attribute("aria-valuetext", "0.06 °C")
        review.click()
        expect(apply).to_be_visible()
        assert d.posts[-1][1]["value"] == 32.1 and len(d.posts[-1][1]) == 5
        # Same baseline and range, different offered sentinel: invalidate the ticket.
        d.items[1]["specials"] = [
            {"value": -2, "label": "Standby"},
            {"value": -1, "label": "Off"},
        ]
        d.bump()
        expect(apply).to_have_count(0)
        slider.press("Home")
        expect(slider).to_have_attribute("aria-valuetext", "Standby")
        review.click()
        expect(apply).to_be_enabled()
        assert d.posts[-1][1]["value"] == -2
        editor.get_by_role("button", name="Back").click()
        slider.press("End")
        expect(slider).to_have_attribute("aria-valuetext", "82.22 °C")
        assert before == d.posts[:-2]
        before = deepcopy(d.posts)
        # A second same-port candidate invalidates the inventory association immediately.
        d.peers[ALIAS] = peer(ALIAS)
        d.frame()
        expect(editor).to_contain_text("Multiple tN4 routes")
        expect(editor.get_by_role("button", name="Review change")).to_have_count(0)
        editor.get_by_role("button", name="Port 1 · Subnet 35 · Node 3").click()
        expect(editor).to_contain_text("No verified settings on this route")
        expect(config).to_have_attribute("aria-pressed", "true")
        expect(editor).to_contain_text("Monitored only")
        expect(row).to_be_hidden()
        modal.get_by_role("button", name="Close details").click()
        del d.peers[ALIAS]
        del d.peers[KEY]
        d.frame()
        page.locator('[data-device="tha:41"] button').first.click()
        expect(editor).to_contain_text("No confirmed tN4 route")
        expect(config).to_have_attribute("aria-pressed", "true")
        modal.get_by_role("button", name="Gateway settings", exact=True).click()
        expect(modal.get_by_role("heading", name="Gateway settings")).to_be_visible()
        modal.get_by_role("button", name="Close details").click()
        d.peers[KEY] = peer(KEY)
        d.frame()
        page.locator("#peers tr").filter(has_text="tHA 41 · RS-232").click()
        expect(editor).to_contain_text("Port 1 · Subnet 19 · Node 3")
        expect(editor.locator(".rs-current")).to_have_text("20.0 °C")
        expect(config).to_have_attribute("aria-pressed", "true")
        modal.get_by_role("button", name="Close details").click()
        page.locator('[data-device="gateway"] button').first.click()
        expect(config).to_have_attribute("aria-pressed", "true")
        expect(
            modal.get_by_role("heading", name="Gateway configuration")
        ).to_be_visible()
        assert not d.loads["/api/peers/" + OTHER + "/settings"]
        assert before == d.posts
        expected_auth = "Bearer synthetic-key" if d.locked else "Bearer"
        assert all(auth.strip() == expected_auth for _, _, auth in d.posts)
        assert not errors and not d.unexpected, (errors, d.unexpected)
        print(
            f"{width}x{height}: route settings, units, shortcuts, review, updates and reconnect passed"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for size in ((1440, 900), (820, 1180), (390, 844)):
            exercise(browser, *size, args.screenshots)
        browser.close()


if __name__ == "__main__":
    main()
