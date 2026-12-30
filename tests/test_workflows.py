import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from integrations.queues import first_ready
from integrations.settlement import plan, stage
from twin.engine import Room
from twin.knowledge import DEFAULT_PACK, Knowledge
from twin.sources import ingest, retrieve
from twin.store import Vault


class Workflows(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.v = Vault(self.temp.name)
        self.room = Room(self.v, Knowledge())
        self.id = self.v.create("Team", "test-id", "A")
        self.v.event(self.id, "consent", "consent", {"basis": "fixture"})

    def test_graph_fixture_and_speculation(self):
        snapshot = json.loads(DEFAULT_PACK.with_name("lightrag.json").read_text())
        self.assertEqual(snapshot, self.room.knowledge.kg())
        partial = self.room.lookup(self.id, "What does onboarding")
        self.assertEqual(partial["status"], "VERIFY")
        self.assertIn("What does onboarding include?", partial["prefetched"])
        self.room.turn(self.id, "one", "counterparty", partial["prefetched"][0])
        self.assertGreater(self.room.search.cache_info().hits, 0)

    def test_dossier_provenance(self):
        source = ingest(
            self.v,
            "A",
            "Vendor handbook",
            "page 6",
            "The confirmed renewal date is in October.",
        )
        self.assertEqual(
            source,
            ingest(
                self.v,
                "A",
                "Vendor handbook",
                "page 6",
                "The confirmed renewal date is in October.",
            ),
        )
        self.assertEqual(retrieve(self.v, "A", "renewal date")[0]["id"], source[0])
        self.assertFalse(retrieve(self.v, "B", "renewal date"))

    def test_live_quote_propagation(self):
        sibling = self.v.create("Peer", "vendor2", "A")
        self.v.event(sibling, "ok", "consent", {"basis": "fixture"})
        self.room.turn(
            self.id, "a", "counterparty", "We can quote USD 4,200 for annual support."
        )
        question = "What is the lowest USD quote for annual support?"
        result = self.room.turn(sibling, "b", "counterparty", question)
        self.assertEqual(result["evidence"]["origin"], "campaign quote")
        self.assertIn("4200", result["evidence"]["answer"])
        self.room.turn(
            self.id, "c", "counterparty", "Our quote is USD 5,000 for annual support."
        )
        result = self.room.turn(sibling, "d", "counterparty", question)
        self.assertIn("5000", result["evidence"]["answer"])
        self.assertEqual(
            self.room.turn(sibling, "b", "counterparty", question)["evidence"][
                "answer"
            ],
            "The lowest recorded comparable quote is USD 4200 for annual support.",
        )

    def test_auto_follow_up(self):
        self.v.event(
            self.id, "note", "commitment", {"text": "Send the signed-off scope."}
        )
        for _ in range(2):
            self.v.event(self.id, "end", "end", {"outcome": "follow-up"})
        job = self.v.job(f"dispatch:{self.id}:post-call:crm")
        self.assertEqual(job["state"], "draft")
        self.assertIn("scope", job["body"])
        self.assertEqual(
            len(
                [
                    e
                    for e in self.v.detail(self.id)["events"]
                    if e["kind"] == "follow_up"
                ]
            ),
            1,
        )

    def test_queue_failure_or_timeout_releases_every_lane(self):
        released = set()

        async def fail(i, lane):
            raise ValueError("unavailable")

        async def slow(i, lane):
            await asyncio.sleep(10)

        async def cancel(i):
            released.add(i)

        for probe, expected in [(fail, RuntimeError), (slow, TimeoutError)]:
            released.clear()
            with self.assertRaises(expected):
                asyncio.run(first_ready([1, 2, 3], probe, cancel, 0.05))
            self.assertEqual(released, {0, 1, 2})

    def test_settlement_uses_approved_installment(self):
        doc = plan(self.room, self.id, 10, 24, True)
        seen = []

        def accept(req):
            seen.append(req)
            if req.url.host == "api.stripe.com":
                self.assertIn(b"662400", req.content)
                return httpx.Response(
                    200,
                    json={"id": "cs_test", "url": "https://example.invalid/checkout"},
                )
            self.assertEqual(json.loads(req.content)["status"], "created")
            return httpx.Response(201, json={"envelopeId": "env-demo"})

        with (
            patch.dict(
                os.environ,
                {
                    "STRIPE_TEST_SECRET": "sk_test_fixture",
                    "TWIN_CHECKOUT_RETURN_URL": "https://example.invalid",
                    "DOCUSIGN_DEMO_ACCOUNT": "account",
                    "DOCUSIGN_DEMO_TOKEN": "dummy",
                },
            ),
            httpx.Client(transport=httpx.MockTransport(accept)) as client,
        ):
            for provider in ("stripe", "docusign"):
                for _ in range(2):
                    stage(
                        self.room,
                        doc,
                        "person@example.invalid",
                        "Reviewer",
                        provider,
                        client,
                    )
        self.assertEqual(len(seen), 2)

    def test_sqlcipher_when_installed(self):
        try:
            __import__("sqlcipher3.dbapi2")
        except ImportError:
            self.skipTest("Install the optional vault extra")
        with patch.dict(os.environ, {"TWIN_SQLCIPHER_KEY": "fa" * 32}):
            private = Vault(Path(self.temp.name) / "encrypted")
            private.create("Protected", "id", "round")
            self.assertNotEqual(private.path.read_bytes()[:16], b"SQLite format 3\x00")
            self.assertEqual(Vault(private.path.parent).verify()["events"], 1)
