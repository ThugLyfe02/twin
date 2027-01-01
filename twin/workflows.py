"""Durable outbox for the operator's configured n8n/Make workflow."""

import hashlib
import hmac
import json
import os
import time
import uuid
from urllib.parse import urlparse

import httpx

from .store import canonical, now


def enqueue(vault, call, channel, text, nonce):
    key = f"dispatch:{call}:{nonce}"
    with vault.db(True) as db:
        c = vault._get(db, call)
        if not c["consent"] or c["outcome"] == "revoked":
            raise ValueError("A consented session is required")
        existing = db.execute("SELECT data FROM jobs WHERE id=?", (key,)).fetchone()
        if existing:
            data = json.loads(existing[0])
            if (data["channel"], data["body"]) != (channel, text):
                raise ValueError("Different draft already has this ID")
            return data
        data = {
            "id": key,
            "call": call,
            "channel": channel,
            "body": text,
            "state": "queued",
            "at": now(),
            "attempts": 0,
        }
        db.execute("INSERT INTO jobs VALUES(?,?)", (key, canonical(data)))
        vault._append(
            db, call, "queued:" + nonce, "draft", {"channel": channel, "job": key}
        )
        return data


async def deliver(vault, url=None, secret=None, client=None):
    url = url or os.environ["TWIN_WORKFLOW_URL"]
    secret = secret or os.environ["TWIN_WORKFLOW_SECRET"]
    if urlparse(url).scheme != "https" or not secret:
        raise ValueError("Configure a signed HTTPS workflow endpoint")
    ts = time.time()
    with vault.db(True) as db:
        record = db.execute(
            """SELECT j.id,j.data FROM jobs j JOIN calls c ON c.id=json_extract(j.data,'$.call')
          WHERE j.id LIKE 'dispatch:%' AND COALESCE(c.outcome,'')!='revoked' AND
          (json_extract(j.data,'$.state')='queued' OR (json_extract(j.data,'$.state')='sending' AND json_extract(j.data,'$.lease_until')<?))
          AND COALESCE(json_extract(j.data,'$.retry_at'),0)<=? ORDER BY j.rowid LIMIT 1""",
            (ts, ts),
        ).fetchone()
        if not record:
            return None
        job = json.loads(record["data"])
        job.update(
            state="sending",
            lease_until=ts + 90,
            lease=uuid.uuid4().hex,
            attempts=job["attempts"] + 1,
        )
        db.execute("UPDATE jobs SET data=? WHERE id=?", (canonical(job), job["id"]))
    body = canonical(
        {k: job[k] for k in ("id", "call", "channel", "body", "at")}
    ).encode()
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": job["id"],
        "X-Twin-Signature": hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
    }
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        response = await client.post(url, content=body, headers=headers)
        response.raise_for_status()
        job.update(state="delivered")
    except httpx.HTTPError as error:
        job.update(
            state="failed" if job["attempts"] >= 8 else "queued",
            retry_at=time.time() + min(3600, 2 ** job["attempts"]),
            error=type(error).__name__,
        )
    finally:
        if own:
            await client.aclose()
    with vault.db(True) as db:
        db.execute(
            "UPDATE jobs SET data=? WHERE id=? AND json_extract(data,'$.lease')=?",
            (canonical(job), job["id"], job["lease"]),
        )
    return job


def close_drafts(vault, db, call, outcome):
    """Build grounded follow-ups in the same transaction as the terminal call event."""
    notes = db.execute(
        "SELECT seq,json_extract(data,'$.text') FROM events WHERE call=? AND kind='commitment' ORDER BY seq",
        (call["id"],),
    ).fetchall()
    items = [f"{text} [event {seq}]" for seq, text in notes]
    summary = f"{call['name']} / {outcome}." + (
        " Confirmed next steps: " + " ".join(items)
        if items
        else " No confirmed next steps."
    )
    from .personal import memory

    context = memory(db, call)
    profile = context["learning"]["profiles"].get("email", {})
    email = summary
    if (
        profile.get("count", 0) >= 3
        and context["policy"].get("adapt", True)
        and context["policy"]["mode"] != "paused"
    ):
        markers = profile["markers"]
        greeting = (
            "Thanks for your time."
            if markers.get("acknowledge", 0) * 2 >= profile["count"]
            else "Following up on our conversation."
        )
        steps = " ".join(text for _, text in notes)
        closing = (
            "Feel free to let me know if I missed anything."
            if markers.get("soft close", 0) >= 2
            else "Does that match your understanding?"
        )
        email = " ".join(x for x in (greeting, steps, closing) if x)
    channels = ["crm", "email"] + (["calendar"] if items else [])
    configured = {s.strip() for s in os.getenv("TWIN_AUTO_QUEUE", "").split(",")}
    for channel in channels:
        key = f"dispatch:{call['id']}:post-call:{channel}"
        submit = channel in configured and call["transport"] in ("vapi", "livekit")
        draft = {
            "id": key,
            "call": call["id"],
            "channel": channel,
            "body": email if channel == "email" and not submit else summary,
            "attempts": 0,
            "at": now(),
            "state": "queued" if submit else "draft",
        }
        db.execute("INSERT INTO jobs VALUES(?,?)", (key, canonical(draft)))
    vault._append(
        db,
        call["id"],
        "system:follow-up",
        "follow_up",
        {"text": summary, "channels": channels},
    )
