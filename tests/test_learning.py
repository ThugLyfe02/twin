import base64
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from integrations.history_sync import gmail_rows
from twin.learning import ingest, read_export
from twin.personal import memory, recommend
from twin.store import Conflict, Vault


class Learning(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.v = Vault(self.temp.name)
        self.call = self.v.create("Example", "me", "project")
        self.v.event(self.call, "ok", "consent", {"basis": "test"})

    def read(self):
        with self.v.db() as db:
            return memory(db, self.v._get(db, self.call))

    def records(self):
        return [
            {
                "kind": "email",
                "speaker": "owner",
                "id": str(i),
                "date": "2025-01-01",
                "deal": str(i),
                "text": "Thank you. Could you clarify the price for our team? Feel free to let me know.",
            }
            for i in range(3)
        ]

    def test_inference_exclusion_and_draft(self):
        rows = self.records()
        self.assertEqual(ingest(self.v, self.call, rows, True)["added"], 3)
        self.assertFalse(self.read()["samples"])
        ingest(self.v, self.call, rows)
        self.assertEqual(ingest(self.v, self.call, rows)["added"], 0)
        choice = recommend(self.read(), "Can we discuss pricing?")
        self.assertEqual(choice["action"], "clarify")
        self.assertIn("appreciate", choice["line"])
        self.v.event(self.call, "n", "commitment", {"text": "Review Monday"})
        self.v.event(self.call, "e", "end", {"outcome": "lost"})
        draft = self.v.job("dispatch:" + self.call + ":post-call:email")
        self.assertIn("Review Monday", draft["body"])
        self.assertIn("Thanks", draft["body"])
        self.assertTrue(all(s["outcome"] == "unknown" for s in self.read()["samples"]))
        with self.v.db(True) as db:
            self.v._append(
                db,
                self.call,
                "hide",
                "source_flag",
                {
                    "source": self.read()["learning"]["records"][0]["seq"],
                    "excluded": True,
                },
            )
        self.assertEqual(recommend(self.read(), "pricing")["action"], "hold")

    def test_join_and_correction(self):
        rows = self.records()
        result = {
            "kind": "outcome",
            "deal": "1",
            "outcome": "Closed Won",
            "date": "2025-01-02",
        }
        ingest(self.v, self.call, [result, *rows])
        self.assertEqual(sum(x["outcome"] == "won" for x in self.read()["samples"]), 1)
        ingest(self.v, self.call, [{**result, "date": "2025-02-01", "outcome": "lost"}])
        self.assertEqual(sum(x["outcome"] == "lost" for x in self.read()["samples"]), 1)
        with self.assertRaises(Conflict):
            ingest(
                self.v,
                self.call,
                [{**result, "deal": "another"}, {**result, "outcome": "lost"}],
            )
        self.assertEqual(self.read()["learning"]["unmatched"], 0)

    def test_recording(self):
        path = Path(self.temp.name) / "audio.json"
        path.write_text(
            json.dumps(
                {
                    "recording_id": "rec",
                    "deal": "D",
                    "date": "2025-02-01",
                    "owner_speaker": "A",
                    "segments": [
                        {"speaker": "B", "text": "I need legal review of the NDA."},
                        {
                            "speaker": "A",
                            "text": "Could you clarify the budget for this?",
                        },
                    ],
                }
            )
        )
        result = ingest(self.v, self.call, read_export(path, None))
        self.assertEqual(result["added"], 1)
        self.assertEqual(self.read()["samples"][0]["topic"], "price")

    def test_owner_only_gmail(self):
        def handler(req):
            if req.url.path.endswith("profile"):
                body = {"emailAddress": "me@example.com"}
            elif req.url.path.endswith("messages"):
                body = {"messages": [{"id": "abc"}]}
            else:
                raw = b"From: me@example.com\nDate: Fri, 3 Jan 2025 12:00:00 +0000\nSubject: Quote\n\nCan you clarify pricing for my team?\n> I need legal review of a contract."
                body = {
                    "id": "abc",
                    "threadId": "test",
                    "labelIds": ["SENT"],
                    "raw": base64.urlsafe_b64encode(raw).decode(),
                }
            return httpx.Response(200, json=body)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            ingest(self.v, self.call, gmail_rows(client, "quote", 10))
        self.assertEqual(self.read()["samples"][0]["action"], "clarify")
        self.assertNotIn("pricing for my team", str(self.v.detail(self.call)))

    def test_live_operator_and_revocation(self):
        for i, (speaker, text) in enumerate(
            [
                ("counterparty", "What is the price?"),
                ("operator", "I cannot agree to those terms."),
                ("assistant", "Can we clarify the contract?"),
            ]
        ):
            self.v.event(self.call, str(i), "turn", {"speaker": speaker, "text": text})
        self.assertEqual([x["action"] for x in self.read()["samples"]], ["hold"])
        self.v.event(self.call, "bye", "revoke", {"outcome": "revoked"})
        self.assertFalse(self.read()["samples"])
