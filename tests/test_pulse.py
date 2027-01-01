import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from integrations import pulse, selftest
from integrations.history_sync import gmail_rows
from twin.overview import overview
from twin.store import Conflict, Vault


class Pulse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.v = Vault(tmp.name)
        self.call = self.v.create("Owner", "owner", "test")
        self.v.event(self.call, "consent", "consent", {"basis": "test"})
        env = patch.dict(os.environ, {"TWIN_IMPORT_DIR": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_continuous_folder(self):
        (self.dir / "a.json").write_text("{")
        (self.dir / "b.json").write_text(
            json.dumps(
                {
                    "owner_speaker": "A",
                    "deal": "d",
                    "date": "2025-01-01",
                    "recording_id": "r",
                    "segments": [
                        {
                            "speaker": "A",
                            "text": "Could you clarify the budget before we discuss scope?",
                        },
                        {
                            "speaker": "B",
                            "text": "Please provide your best pricing for this deal",
                        },
                    ],
                }
            )
        )
        self.assertEqual(pulse.cycle(self.v, self.call, True)["Exports"]["added"], 1)
        self.assertFalse(overview(self.v)["channels"])
        self.assertEqual(pulse.cycle(self.v, self.call)["Exports"]["failed"], 1)
        (self.dir / "deals.csv").write_text(
            "kind,deal,date,outcome\noutcome,d,2025-01-02,won\n"
        )
        self.assertEqual(pulse.cycle(self.v, self.call)["Exports"]["added"], 1)
        self.assertEqual(pulse.cycle(self.v, self.call)["Exports"]["added"], 0)
        view = overview(self.v)
        self.assertEqual(view["results"], {"won": 1})
        self.assertEqual(view["channels"], {"call": 1, "outcome": 1})
        self.assertNotIn("budget", json.dumps(view))
        self.assertEqual(view["sync"]["Exports"]["last"]["failed"], 1)

    def test_no_consent(self):
        other = self.v.create("Other", "other", "private")
        with self.assertRaises(Conflict):
            pulse.cycle(self.v, other)

    def test_provider_failure(self):
        os.environ["TWIN_HUBSPOT_TOKEN"] = "private-test-token"
        with patch.object(
            pulse, "deals", side_effect=httpx.ConnectError("private-test-token")
        ):
            report = pulse.cycle(self.v, self.call)
        self.assertEqual(report["HubSpot"]["failed"], 1)
        self.assertEqual(report["Exports"]["failed"], 0)
        self.assertNotIn("private-test-token", json.dumps(overview(self.v)))

    def test_crm_paging(self):
        def crm(req):
            next_page = "after" in req.url.params
            p = {
                "hs_is_closed": "true",
                "hs_is_closed_won": "false" if next_page else "true",
                "closedate": "2025-01-02T05:00:00Z",
            }
            data = {
                "results": [
                    {"id": "2" if next_page else "1", "properties": p},
                    {"properties": {}},
                ]
            }
            if not next_page:
                p["twin_deal_id"] = "abc"
                data["paging"] = {"next": {"after": "2"}}
            return httpx.Response(200, json=data)

        with httpx.Client(transport=httpx.MockTransport(crm)) as c:
            rows = list(pulse.deals(c))
        self.assertEqual(
            [(r["deal"], r["outcome"]) for r in rows],
            [("abc", "won"), ("hubspot:2", "lost")],
        )

    def test_gmail_skip(self):
        def gmail(req):
            self.assertIn(req.url.path.split("/")[-1], ["profile", "messages"])
            return httpx.Response(200, json={"messages": [{"id": "known"}]})

        with httpx.Client(transport=httpx.MockTransport(gmail)) as c:
            self.assertEqual(list(gmail_rows(c, "", 5, lambda mid: mid == "known")), [])

    def test_testcall(self):
        with self.assertRaises(SystemExit):
            asyncio.run(selftest.launch(True))
        os.environ.update({k: k for k in selftest.SETTINGS})
        os.environ["TWIN_TEST_NUMBER"] = "+12025550123"
        with (
            patch.object(selftest, "open_room"),
            patch.object(selftest, "check", new=AsyncMock(return_value=False)),
            patch.object(selftest, "batch", new=AsyncMock()) as dial,
        ):
            with self.assertRaises(SystemExit):
                asyncio.run(selftest.launch(True))
            self.assertFalse(dial.call_args.args[2])
            selftest.check.return_value = True
            dial.return_value = [{"state": "submitted"}]
            self.assertEqual(asyncio.run(selftest.launch(True)), "submitted")
            self.assertEqual(len(dial.call_args.args[1]["participants"]), 1)
            self.assertTrue(dial.call_args.args[2])

    def test_worker_start_and_stop(self):
        async def test():
            stop = asyncio.Event()
            task = asyncio.create_task(pulse.supervise(self.v, self.call, stop))
            try:
                for _ in range(100):
                    if self.v.job("pulse:" + self.call + ":Exports"):
                        break
                    await asyncio.sleep(0.01)
                self.assertIsNotNone(self.v.job("pulse:" + self.call + ":Exports"))
            finally:
                stop.set()
                await asyncio.wait_for(task, 2)

        asyncio.run(test())
