import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from integrations.routes import render
from integrations.vapi import batch
from twin.analysis import arena
from twin.api import make_app
from twin.engine import Room
from twin.knowledge import Knowledge
from twin.store import Vault
from twin.workflows import deliver, enqueue


class System(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.v = Vault(self.tmp.name)
        self.room = Room(self.v, Knowledge())
        self.env = patch.dict(
            os.environ, {"TWIN_OPERATOR_TOKEN": "operator", "TWIN_VAPI_SECRET": "hook"}
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(
            make_app(self.room, demo=False),
            headers={"Authorization": "Bearer operator"},
        )
        self.addCleanup(self.client.close)
        self.call = self.v.create("Acme", "account:a", "round")
        self.base = "/api/calls/" + self.call

    def consent(self):
        self.client.post(
            self.base + "/consent", json={"basis": "written agreement"}
        ).raise_for_status()

    def test_capture_lifecycle(self):
        turn = {
            "nonce": "first",
            "speaker": "counterparty",
            "text": "What is the price?",
        }
        self.assertEqual(
            self.client.post(self.base + "/turn", json=turn).status_code, 409
        )
        self.consent()
        self.assertEqual(
            self.client.post(self.base + "/turn", json=turn).json()["evidence"][
                "status"
            ],
            "CITED",
        )
        self.client.post(self.base + "/turn", json=turn).raise_for_status()
        self.assertEqual(
            len([e for e in self.v.detail(self.call)["events"] if e["kind"] == "turn"]),
            1,
        )
        self.assertEqual(
            self.client.post(
                self.base + "/turn", json={**turn, "text": "Different"}
            ).status_code,
            409,
        )
        self.client.post(
            self.base + "/end", json={"outcome": "revoked"}
        ).raise_for_status()
        self.assertEqual(
            self.client.post(
                self.base + "/turn", json={**turn, "nonce": "different"}
            ).status_code,
            409,
        )
        self.assertTrue(self.v.verify()["verified"])

    def test_isolation_and_recall(self):
        self.consent()
        self.v.event(self.call, "n", "commitment", {"text": "Schedule kickoff"})
        other = self.v.create("Return", "account:a", "round")
        self.assertFalse(self.v.detail(other)["recall"])
        self.v.event(other, "c", "consent", {"basis": "written"})
        self.assertEqual(self.v.detail(other)["recall"][0]["call"], self.call)
        outsider = self.v.create("Other", "account:b", "round")
        self.v.event(outsider, "c", "consent", {"basis": "written"})
        self.assertFalse(self.v.detail(outsider)["recall"])
        self.v.event(self.call, "r", "revoke", {"outcome": "revoked"})
        self.assertFalse(self.v.detail(other)["recall"])

    def test_evidence_and_decimal_pricing(self):
        self.assertEqual(
            self.room.knowledge.search(
                "What is the price for a lifetime unlimited license?"
            )["status"],
            "VERIFY",
        )
        self.assertEqual(
            self.room.knowledge.search("What is the price?")["sources"][0]["id"],
            "RATE-01",
        )
        p = self.client.post(
            "/api/terms", json={"seats": 10, "monthly_benefit": 1000}
        ).json()["rows"][-1]
        self.assertEqual(
            (p["annual"], p["total"], p["roi_pct"]), ("6624.00", "13248.00", "81.16")
        )
        self.assertEqual(
            self.client.post("/api/terms", json={"seats": 2}).status_code, 422
        )
        self.consent()
        pdf = self.client.post(
            self.base + "/proposal", json={"seats": 10, "months": 24, "prepaid": True}
        )
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        sim = self.client.post(
            "/api/scenarios", json={"seats": 10, "low": 7000, "high": 7000}
        ).json()["rows"]
        self.assertEqual([s["within_budget"] for s in sim], [0, 0, 500, 500])

    def test_parallel_lines_and_vault_restart(self):
        ids = asyncio.run(self.room.rehearse(30))
        self.assertEqual(len(set(ids)), 30)
        for c in ids:
            detail = self.v.detail(c)
            self.assertEqual(detail["status"], "ended")
            self.assertEqual(len(detail["offers"]), 30)
            self.assertTrue(any(e["kind"] == "benchmark" for e in detail["events"]))
        self.assertTrue(Vault(self.tmp.name).verify()["verified"])
        self.assertEqual(arena(self.v)["evaluated"], 30)
        with self.v.db(True) as db:
            db.execute("UPDATE events SET data='{}' WHERE seq=1")
        with self.assertRaisesRegex(ValueError, "Signature mismatch"):
            self.v.verify()

    def test_scoped_auth(self):
        self.assertEqual(
            self.client.get(
                "/api/state", headers={"Authorization": "invalid"}
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/arena", json={}, headers={"Origin": "https://untrusted.example"}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/hooks/vapi/x/events", json={}).status_code, 401
        )

    def test_provider_callbacks(self):
        manifest = {
            "campaign": "test",
            "participants": [
                {
                    "number": "+12025550101",
                    "name": "test",
                    "written_opt_in": "w",
                    "transcription_opt_in": "t",
                }
            ],
        }
        hit = []

        def responder(req):
            hit.append(json.loads(req.content))
            return httpx.Response(201, json={"id": "provider-1"})

        async def go():
            with patch.dict(
                os.environ,
                {
                    "TWIN_PUBLIC_URL": "https://test.invalid",
                    "VAPI_PHONE_ID": "ph",
                    "ELEVEN_VOICE_ID": "v",
                    "VAPI_API_KEY": "k",
                },
            ):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(responder)
                ) as client:
                    a = await batch(self.room, manifest, True, client)
                    await batch(self.room, manifest, True, client)
                    return a[0]["call"]

        cid = asyncio.run(go())
        self.assertEqual(len(hit), 1)
        path = f"/hooks/vapi/{cid}"
        hdr = {"X-Twin-Token": "hook"}
        self.assertTrue(hit[0]["assistant"]["model"]["url"].endswith(path))
        result = self.client.post(
            path + "/chat/completions",
            headers=hdr,
            json={
                "messages": [{"role": "user", "content": "What is the price?"}],
                "stream": True,
            },
        )
        self.assertIn("60 per seat", result.text)
        self.assertIn("[DONE]", result.text)
        self.client.post(
            path + "/events",
            headers=hdr,
            json={"message": {"type": "end-of-call-report"}},
        ).raise_for_status()
        self.assertEqual(self.v.detail(cid)["status"], "ended")

    def test_outbox(self):
        self.consent()
        for _ in range(2):
            enqueue(self.v, self.call, "crm", "Test note", "same")

        def callback(req):
            self.assertEqual(
                req.headers["X-Twin-Signature"],
                hmac.new(b"secret", req.content, hashlib.sha256).hexdigest(),
            )
            return httpx.Response(200)

        async def go():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(callback)
            ) as client:
                return [
                    await deliver(self.v, "https://test.invalid", "secret", client)
                    for _ in range(2)
                ]

        a, b = asyncio.run(go())
        self.assertEqual(a["state"], "delivered")
        self.assertIsNone(b)

    def test_render(self):
        directory = Path(self.tmp.name) / "render"
        render(
            directory, "test", "a" * 40, "+12025550100", ["192.0.2.1/32"], "ST_Test123"
        )
        rule = json.loads((directory / "dispatch.json").read_text())["dispatch_rule"]
        self.assertEqual(rule["trunk_ids"], ["ST_Test123"])
        self.assertEqual((directory / "keys.yaml").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            render(directory, "test", "a" * 40, "+12025550100", ["0.0.0.0/0"], None)

    def test_campaign_audit_and_conflicts(self):
        self.consent()
        url = "/api/desk/" + self.call
        data = {
            "kind": "task",
            "key": "first",
            "owner": "Sam",
            "text": "Follow up",
            "due": "2030-01-01",
        }
        self.client.post(url + "/decision", json=data).raise_for_status()
        self.assertEqual(
            self.client.post(
                url + "/decision", json={**data, "owner": "Alex"}
            ).status_code,
            409,
        )
        task = self.client.get(url).json()["decisions"][0]
        self.client.post(
            url + "/decision", json={**data, "done": True, "version": task["version"]}
        ).raise_for_status()
        self.assertTrue(self.client.get(url).json()["decisions"][0]["done"])
        self.v.event(self.call, "end", "end", {"outcome": "won"})
        job = self.client.get(url).json()["jobs"][0]
        action = {"action": "queue", "id": job["id"], "revision": job["revision"]}
        self.client.post(url + "/dispatch", json=action).raise_for_status()
        self.assertEqual(
            self.client.post(
                url + "/dispatch", json={**action, "action": "cancel"}
            ).status_code,
            409,
        )
        self.assertTrue(self.v.verify()["verified"])

    def test_campaign_isolation_and_practice(self):
        self.consent()
        url = "/api/desk/" + self.call
        other = self.v.create("hidden", "other", "round", "rehearsal")
        self.v.event(other, "ok", "consent", {"basis": "test"})
        data = {
            "nonce": "02074950-e266-4cdb-a4de-acd572fa69c4",
            "text": "What is the price?",
        }
        for _ in range(2):
            result = self.client.post(url + "/practice", json=data).json()
            self.assertIn("60 per seat", result["answer"])
        view = self.client.get(url).json()
        self.assertEqual(len(view["turns"]), 2)
        self.assertEqual(len(view["calls"]), 1)
        self.v.event(self.call, "end", "revoke", {"outcome": "revoked"})
        self.assertEqual(self.client.get(url).status_code, 409)
