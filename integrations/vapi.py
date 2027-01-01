"""Parallel outbound adapter for explicitly enrolled internal test lines."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx

from integrations.routes import E164
from twin.runtime import open_room
from twin.store import canonical


def payload(call, number, base, token, phone_id, voice_id):
    if not base.startswith("https://") or not all((token, phone_id, voice_id)):
        raise ValueError(
            "Configure an HTTPS callback origin, hook secret, phone ID and authorized voice ID"
        )
    uri = f"{base.rstrip('/')}/hooks/vapi/{call}"
    headers = {"X-Twin-Token": token}
    return {
        "phoneNumberId": phone_id,
        "customer": {"number": number},
        "assistant": {
            "name": "Twin internal",
            "firstMessage": "Hello, this is an AI assistant on your enrolled internal test line. You can ask me to stop at any time.",
            "transcriber": {
                "provider": "deepgram",
                "model": "nova-3",
                "language": "en",
            },
            "voice": {
                "provider": "11labs",
                "voiceId": voice_id,
                "model": "eleven_flash_v2_5",
            },
            "model": {
                "provider": "custom-llm",
                "url": uri,
                "model": "twin",
                "headers": headers,
            },
            "server": {"url": uri + "/events", "headers": headers},
            "serverMessages": ["end-of-call-report", "status-update"],
            "artifactPlan": {
                "recordingEnabled": False,
                "transcriptPlan": {"enabled": False},
            },
            "endCallPhrases": ["please end the call", "stop calling me"],
            "maxDurationSeconds": 1800,
        },
    }


async def batch(room, manifest, send, client=None):
    entries = manifest["participants"]
    if not 1 <= len(entries) <= 30 or len({p["number"] for p in entries}) != len(
        entries
    ):
        raise ValueError("Supply 1–30 distinct enrolled test lines")
    for p in entries:
        if not E164.fullmatch(p["number"]) or not all(
            p.get(k) for k in ("name", "written_opt_in", "transcription_opt_in")
        ):
            raise ValueError("Each line needs E.164, name and both consent references")
    campaign = manifest["campaign"].strip()
    if not campaign:
        raise ValueError("Supply a campaign ID")
    if not send:
        return [
            {"name": p["name"], "action": "preview", "last_four": p["number"][-4:]}
            for p in entries
        ]
    base, token, phone, voice, key = [
        os.environ[k]
        for k in (
            "TWIN_PUBLIC_URL",
            "TWIN_VAPI_SECRET",
            "VAPI_PHONE_ID",
            "ELEVEN_VOICE_ID",
            "VAPI_API_KEY",
        )
    ]
    own = client is None
    client = client or httpx.AsyncClient(timeout=30)

    async def dial(p):
        id = hashlib.sha256(canonical([campaign, p["number"]]).encode()).hexdigest()[
            :32
        ]
        body = payload(id, p["number"], base, token, phone, voice)
        if campaign == "owner-voice-check-v1":
            body["assistant"]["maxDurationSeconds"] = 90
        room.vault.create(p["name"], p["number"], campaign, "vapi", id=id)
        room.vault.event(
            id,
            "consent",
            "consent",
            {"basis": p["written_opt_in"] + " / " + p["transcription_opt_in"]},
        )
        room.vault.event(id, "auto", "mode", {"mode": "autonomous"})
        # Reserve once before the remote side effect, including across processes.
        with room.vault.db(True) as db:
            if not db.execute(
                "INSERT OR IGNORE INTO jobs VALUES(?,?)",
                ("dial:" + id, '{"state":"reserved"}'),
            ).rowcount:
                return {"call": id, "state": "previously reserved"}
        try:
            r = await client.post(
                "https://api.vapi.ai/call",
                json=body,
                headers={"Authorization": "Bearer " + key},
            )
            r.raise_for_status()
            result = {"state": "submitted", "provider_id": r.json()["id"]}
        except (httpx.HTTPError, KeyError, ValueError) as e:
            result = {"state": "reconcile", "error": type(e).__name__}
        room.vault.job("dial:" + id, result)
        return {"call": id, **result}

    try:
        return await asyncio.gather(*(dial(p) for p in entries))
    finally:
        if own:
            await client.aclose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("manifest", type=Path)
    p.add_argument("--send", action="store_true")
    a = p.parse_args()
    print(
        json.dumps(
            asyncio.run(batch(open_room(), json.loads(a.manifest.read_text()), a.send)),
            indent=2,
        )
    )
