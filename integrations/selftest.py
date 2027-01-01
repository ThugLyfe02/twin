"""One enrolled owner test per vault and destination. No arbitrary number argument."""

import argparse
import asyncio
import os

from integrations.preflight import REQUIRED, check
from integrations.routes import E164
from integrations.vapi import batch
from twin.runtime import open_room

SETTINGS = (*REQUIRED, "TWIN_OPERATOR_TOKEN", "TWIN_TEST_NUMBER", "TWIN_TEST_CONSENT")


def missing():
    absent = [k for k in SETTINGS if not os.getenv(k, "").strip()]
    if "TWIN_TEST_NUMBER" not in absent and not E164.fullmatch(
        os.environ["TWIN_TEST_NUMBER"]
    ):
        absent.append("TWIN_TEST_NUMBER (E.164)")
    if os.getenv("TWIN_OPERATOR_TOKEN") and os.getenv("TWIN_VAPI_SECRET") == os.getenv(
        "TWIN_OPERATOR_TOKEN"
    ):
        absent.append("Distinct operator and callback secrets")
    return absent


async def launch(send=False):
    if absent := missing():
        raise SystemExit("Required: " + ", ".join(absent))
    consent = os.environ["TWIN_TEST_CONSENT"]
    manifest = {
        "campaign": "owner-voice-check-v1",
        "participants": [
            {
                "number": os.environ["TWIN_TEST_NUMBER"],
                "name": "Owner voice test",
                "written_opt_in": consent,
                "transcription_opt_in": consent,
            }
        ],
    }
    room = open_room()
    await batch(room, manifest, False)
    if not await check():
        raise SystemExit("Preflight failed")
    result = (await batch(room, manifest, send))[0]
    return result.get("state", "preview")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--send", action="store_true")
    state = asyncio.run(launch(parser.parse_args().send))
    print(state)
    if state not in ("submitted", "preview"):
        raise SystemExit(1)
