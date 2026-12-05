import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from tekmar_tn4 import (
    GatewayEndpoint,
    TekmarTn4Client,
    Tn4Address,
    Tn4Frame,
    Tn4Message,
)

from tekmar_tn4_dashboard.app import create_app
from tekmar_tn4_dashboard.feed import Row
from tekmar_tn4_dashboard.gateway import Gateway

from .test_mcp import HEADERS

ROUTE = "3:11:05"
OPERATOR = {"Authorization": "Bearer operator-test-credential"}


class SettingsInterfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gateway = Gateway(GatewayEndpoint.tcp("192.0.2.1", 3001))
        self.enterContext(patch.object(self.gateway, "start"))
        self.enterContext(patch.object(self.gateway, "stop", new_callable=AsyncMock))
        self.gateway.client = TekmarTn4Client.tcp("192.0.2.1", 3001)  # Never opened.
        self.gateway.feed.status.update(
            connection="online", features=["block_transfers"]
        )
        self.client = self.enterContext(
            TestClient(
                create_app(
                    self.gateway,
                    operator_host="testserver",
                    operator_mcp_token="operator-test-credential",
                    mcp_token="diagnostics-test-credential",
                )
            )
        )
        self.write = self.enterContext(
            patch(
                "tekmar_tn4_dashboard.settings_service.apply_setting",
                new_callable=AsyncMock,
            )
        )
        self.write.return_value = "confirmed"
        self.tick = 0
        self.observe(
            bytes.fromhex("00003f")
            + (105801).to_bytes(3, "little")
            + (1226).to_bytes(2, "little")
            + bytes(1)
        )
        self.observe(bytes.fromhex("d00003 0100"))
        self.observe(bytes.fromhex("740003 5a00"))

    def observe(self, payload: bytes) -> None:
        self.tick += 1
        frame = Tn4Message(0x2E7, Tn4Address(0x11, 5), payload)
        self.gateway.feed.observe(Tn4Frame(3, self.tick, frame.to_bytes()))

    def change(self) -> Row:
        listing = self.client.get(f"/api/peers/{ROUTE}/settings").json()
        field = next(s for s in listing["settings"] if s["block"] == 0x74)
        return {
            "peer": ROUTE,
            "owner": listing["owner"],
            "setting": field["id"],
            "baseline": field["baseline"],
            "value": 30,
        }

    def preview(self) -> Row:
        response = self.client.post("/api/settings/preview", json=self.change())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def rpc(
        self,
        method: str,
        params: Row | None = None,
        *,
        path: str = "/mcp/operator",
        authorization: str = OPERATOR["Authorization"],
    ) -> Row:
        response = self.client.post(
            path,
            headers={**HEADERS, "Authorization": authorization},
            json={"jsonrpc": "2.0", "method": method, "id": 1, "params": params or {}},
        )
        response.raise_for_status()
        return response.json()["result"]

    def test_preview_is_passive_and_confirm_is_one_shot(self) -> None:
        change = self.change()
        for value in (True, "30", -1, 1441, 90):
            response = self.client.post(
                "/api/settings/preview", json={**change, "value": value}
            )
            self.assertEqual(response.status_code, 422, response.text)
        review = self.preview()
        self.assertEqual(
            (review["model"], review["previous"], review["value"]), ("654", 90, 30)
        )
        apply = {"ticket": review["ticket"], "confirmed": False}
        self.assertEqual(
            self.client.post("/api/settings/apply", json=apply).status_code, 422
        )
        self.write.assert_not_awaited()
        apply["confirmed"] = True
        result = self.client.post("/api/settings/apply", json=apply)
        self.assertEqual(result.json(), {"status": "confirmed"})
        self.assertEqual(
            self.client.post("/api/settings/apply", json=apply).status_code, 409
        )
        self.write.assert_awaited_once()

    def test_invalidated_or_uncertain_review_never_resends(self) -> None:
        def apply(ticket: str) -> int:
            return self.client.post(
                "/api/settings/apply", json={"ticket": ticket, "confirmed": True}
            ).status_code

        old = self.preview()
        self.observe(bytes.fromhex("740003 7800"))
        self.assertEqual(apply(old["ticket"]), 409)
        ticket = self.preview()["ticket"]
        self.gateway.mode = "raw"
        self.assertEqual(apply(ticket), 409)
        self.gateway.mode = "normal"
        self.write.assert_not_awaited()
        self.write.side_effect = TimeoutError()
        uncertain = self.preview()
        self.assertEqual(apply(uncertain["ticket"]), 504)
        self.assertEqual(apply(uncertain["ticket"]), 409)
        self.write.assert_awaited_once()

    def test_expiry_and_address_reuse_require_a_new_review(self) -> None:
        with patch("tekmar_tn4_dashboard.settings_service.REVIEW_SECONDS", 0):
            expired = self.preview()["ticket"]
        self.assertEqual(
            self.client.post(
                "/api/settings/apply", json={"ticket": expired, "confirmed": True}
            ).status_code,
            409,
        )
        previous = self.preview()["ticket"]
        self.gateway.feed.reset_sources()
        self.observe(
            bytes.fromhex("00003f")
            + (105801).to_bytes(3, "little")
            + (1226).to_bytes(2, "little")
            + bytes(1)
        )
        self.observe(bytes.fromhex("d00003 0100"))
        self.observe(bytes.fromhex("740003 5a00"))
        self.assertEqual(
            self.client.post(
                "/api/settings/apply", json={"ticket": previous, "confirmed": True}
            ).status_code,
            409,
        )
        self.write.assert_not_awaited()

    def test_operator_mcp_has_separate_auth_and_uses_same_reviews(self) -> None:
        request = {"jsonrpc": "2.0", "method": "tools/list", "id": 1}
        for credentials, status in (
            ({}, 401),
            ({"Authorization": "Bearer diagnostics-test-credential"}, 401),
            ({**OPERATOR, "Origin": "https://other.example"}, 403),
        ):
            self.assertEqual(
                self.client.post(
                    "/mcp/operator", headers={**HEADERS, **credentials}, json=request
                ).status_code,
                status,
            )
        tools = {t["name"]: t for t in self.rpc("tools/list")["tools"]}
        self.assertEqual(
            set(tools),
            {
                "configuration_devices",
                "device_settings",
                "refresh_device_settings",
                "preview_setting",
                "apply_setting",
            },
        )
        self.assertTrue(tools["apply_setting"]["annotations"]["destructiveHint"])
        passive = self.rpc(
            "tools/list",
            path="/mcp",
            authorization="Bearer diagnostics-test-credential",
        )
        self.assertNotIn("apply_setting", [t["name"] for t in passive["tools"]])

        def call(name: str, args: Row) -> Row:
            return self.rpc("tools/call", {"name": name, "arguments": args})

        listing = call("device_settings", {"peer": ROUTE})["structuredContent"]
        with patch.object(self.gateway, "action", new_callable=AsyncMock) as read:
            read.return_value = {
                "phase": "partial",
                "total": 4,
                "completed": 4,
                "empty": 1,
                "missing": ["0x0005"],
                "failed": {"0x0007": "Arbitration lost"},
            }
            scoped = {"peer": ROUTE, "owner": listing["owner"]}
            self.assertTrue(
                call("refresh_device_settings", {**scoped, "owner": "a" * 32})[
                    "isError"
                ]
            )
            refreshed = call("refresh_device_settings", scoped)["structuredContent"]
            self.assertEqual(refreshed["phase"], "partial")
            self.assertEqual(refreshed["completed"], refreshed["total"])
            self.assertEqual(refreshed["missing"], 1)
            self.assertEqual(refreshed["failed"], {"0x0007": "Arbitration lost"})
            read.assert_awaited_once_with("refresh-blocks", {"peer": ROUTE}, False)
        self.assertEqual(
            listing["settings"],
            self.client.get(f"/api/peers/{ROUTE}/settings").json()["settings"],
        )
        review = call("preview_setting", self.change())["structuredContent"]
        self.write.assert_not_awaited()
        args = {"ticket": review["ticket"], "confirmed": True}
        self.assertEqual(
            call("apply_setting", args)["structuredContent"], {"status": "confirmed"}
        )
        self.assertTrue(call("apply_setting", args)["isError"])
        self.write.assert_awaited_once()

    def test_disabled_archive_and_operator_origin(self) -> None:
        with TestClient(create_app(None)) as archive:
            self.assertEqual(archive.get("/mcp/operator").status_code, 404)
            self.assertEqual(
                archive.post("/api/settings/preview", json=self.change()).status_code,
                409,
            )
        with self.assertRaises(ValueError):
            create_app(self.gateway, operator_mcp_token="same", mcp_token="same")
        self.assertEqual(
            self.client.post(
                "/api/settings/preview",
                json=self.change(),
                headers={"Origin": "https://other.example"},
            ).status_code,
            403,
        )
        self.write.assert_not_awaited()
