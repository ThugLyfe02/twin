import hmac
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from integrations.continuous import health, lease, scheduled
from twin.api import make_app
from twin.effectiveness import evaluate, interval, unique
from twin.engine import Room
from twin.knowledge import Knowledge
from twin.store import Vault


def history():
    return [
        {
            "when": f"2025-01-{day:02d}",
            "outcome": "won" if a == "hold" else "lost",
            "channel": "email",
            "action": a,
        }
        for day in range(1, 21)
        for a in ["hold", "clarify"]
    ]


class Evidence(unittest.TestCase):
    def test_dominance(self):
        self.assertEqual(evaluate(history(), 5)["leader"], "hold")
        self.assertEqual(interval(0, 0), [0.0, 1.0])
        self.assertAlmostEqual(interval(5, 10)[0], 0.236593, places=5)

    def test_date_holdout(self):
        rows = history()
        for d in rows[-10:]:
            d["outcome"] = "lost" if d["action"] == "hold" else "won"
        result = evaluate(rows, 5)
        self.assertIsNone(result["leader"])
        self.assertIn("did not persist", str(result["blocks"]))

    def test_missing_outcomes(self):
        rows = history()
        rows.extend([{**d, "outcome": "unknown"} for d in rows])
        self.assertIn("Unresolved", str(evaluate(rows, 5)["blocks"]))

    def test_mixed_channels(self):
        rows = history()
        for d in rows:
            if d["action"] == "hold":
                d["channel"] = "call"
        self.assertIsNone(evaluate(rows, 5)["leader"])
        for d in rows[:10]:
            d["channel"] = "operator"
            d["outcome"] = "won" if d["action"] == "clarify" else "lost"
        self.assertIn("reverses", str(evaluate(rows, 5)["blocks"]))

    def test_duplicate(self):
        row = {"topic": "price", "case": "a", "version": 1}
        new = {**row, "version": 2}
        self.assertEqual(unique([new, row], "price"), [new])
        self.assertFalse(unique([new, row], "price", "a"))


class Connectors(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.v = Vault(folder.name)
        self.call = self.v.create("Private", "owner", "work")
        self.v.event(self.call, "ok", "consent", {"basis": "test"})
        self.key = "x" * 40
        env = patch.dict(
            os.environ,
            {
                "TWIN_IMPORT_DIR": folder.name,
                "TWIN_SYNC_CALL": self.call,
                "TWIN_HISTORY_SECRET": self.key,
                "TWIN_OPERATOR_TOKEN": "operator",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(make_app(Room(self.v, Knowledge()), demo=False))
        self.addCleanup(self.client.close)
        self.row = {
            "kind": "call",
            "id": "c1",
            "speaker": "owner",
            "consented": True,
            "date": "2025-01-01",
            "deal": "D",
            "text": "Can we clarify the budget?",
        }
        self.url = f"/api/personal/{self.call}/effectiveness"

    def post(self, rows, offset=0, key=None):
        b = json.dumps({"rows": rows}).encode()
        t = str(int(time.time()) + offset)
        sig = hmac.digest(
            (key or self.key).encode(), t.encode() + b"." + b, "sha256"
        ).hex()
        return self.client.post(
            "/hooks/history",
            content=b,
            headers={"X-Twin-Time": t, "X-Twin-Signature": sig},
        )

    def test_access(self):
        self.assertEqual(self.post([self.row], -360).status_code, 401)
        self.assertEqual(self.post([self.row], key="operator").status_code, 401)
        self.assertEqual(self.post([{**self.row, "consented": False}]).status_code, 422)
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_timeline(self):
        close = {"kind": "outcome", "deal": "D", "outcome": "won", "date": "2025-01-03"}
        rows = [
            close,
            self.row,
            {
                **self.row,
                "id": "next",
                "date": "2025-01-03",
                "text": "We cannot reduce the price.",
            },
            {**self.row, "id": "later", "date": "2025-01-04"},
        ]
        self.assertEqual(self.post(rows).json()["added"], 4)
        self.assertEqual(self.post(rows).json()["added"], 0)
        headers = {"Authorization": "Bearer operator"}
        report = self.client.get(self.url, headers=headers).json()
        self.assertEqual(report["quality"], {"same_day": 1, "after_close": 1})
        self.assertEqual(report["closed"], 1)
        self.assertEqual(report["ranks"][0]["action"], "clarify")
        for query in ("source=email", "days=30", "topic=scope"):
            self.assertEqual(
                self.client.get(self.url + "?" + query, headers=headers).json()[
                    "cases"
                ],
                0,
            )
        self.assertEqual(
            self.client.get(self.url + "?days=-1", headers=headers).status_code, 422
        )

    def test_worker(self):
        self.assertEqual(health(self.v, self.call)["status"], "unseen")
        with lease(self.v), self.assertRaises(BlockingIOError):
            scheduled(self.v, self.call)
        self.v.job("scan:" + self.call, {"running": 1})
        self.assertEqual(health(self.v, self.call)["status"], "stalled")
        run = scheduled(self.v, self.call)
        self.assertEqual(health(self.v, self.call)["failures"], 1)
        self.assertEqual(
            health(self.v, self.call, run["start"] + 2000)["status"], "overdue"
        )
