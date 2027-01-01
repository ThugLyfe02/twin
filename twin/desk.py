"""Campaign workbench. Read one consistent snapshot and append audited operator decisions."""

import hashlib
import json
import os
import re
import uuid
from collections import Counter
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from integrations.preflight import REQUIRED

from .advisor import consult, delivered, reply
from .store import Conflict, canonical


class Decision(BaseModel):
    kind: Literal["plan", "stakeholder", "task", "resolution", "bookmark", "offer_plan"]
    key: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=3000)
    owner: str = Field(default="", max_length=120)
    due: date | None = None
    done: bool = False
    source: int | None = None
    version: int = 0


class Dispatch(BaseModel):
    id: str
    revision: str
    action: Literal["queue", "cancel", "edit", "retry"]
    body: str = Field(default="", max_length=4000)


class Practice(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    nonce: uuid.UUID


def revision(job):
    return hashlib.sha256(canonical(job).encode()).hexdigest()


def authorized(vault, db, call):
    c = vault._get(db, call)
    if not c["consent"] or c["outcome"] == "revoked":
        raise Conflict("Choose a consented session")
    return c


def snapshot(vault, call):
    with vault.db() as db:
        db.execute("BEGIN")
        c = authorized(vault, db, call)
        scope = (c["campaign"], c["transport"])
        calls = [
            dict(r)
            for r in db.execute(
                """SELECT id,name,status,outcome,started FROM calls
            WHERE campaign=? AND transport=? AND consent IS NOT NULL AND COALESCE(outcome,'')!='revoked'
            ORDER BY started DESC""",
                scope,
            )
        ]
        events = [
            dict(r)
            for r in db.execute(
                """SELECT e.seq,e.at,e.call,e.kind,e.data,c.name FROM events e JOIN calls c ON c.id=e.call
            WHERE c.campaign=? AND c.transport=? AND c.consent IS NOT NULL AND COALESCE(c.outcome,'')!='revoked'
            AND e.kind IN ('turn','advice','offer','commitment','decision') ORDER BY e.seq""",
                scope,
            )
        ]
        jobs = [
            json.loads(r[0])
            for r in db.execute(
                """SELECT j.data FROM jobs j JOIN calls c ON c.id=json_extract(j.data,'$.call')
            WHERE j.id LIKE 'dispatch:%' AND c.campaign=? AND c.transport=? AND COALESCE(c.outcome,'')!='revoked'
            ORDER BY j.rowid DESC""",
                scope,
            )
        ]
    decisions = {}
    turns = []
    quotes = {}
    counts = Counter()
    risks = []
    issues = []
    notes = []
    for e in events:
        data = json.loads(e.pop("data"))
        if e["kind"] == "decision":
            decisions[e["call"], data["kind"], data["key"]] = {
                **e,
                **data,
                "version": e["seq"],
            }
        elif e["kind"] == "turn":
            turn = {
                **e,
                "text": data["text"],
                "speaker": data["speaker"],
                "status": data["evidence"]["status"],
                "source_ids": [s["id"] for s in data["evidence"]["sources"]],
            }
            turns.append(turn)
            counts[data["speaker"]] += len(data["text"].split())
            if data["speaker"] == "counterparty":
                if turn["status"] == "VERIFY":
                    issues.append(turn)
                for topic, pattern in {
                    "Budget": "budget|expensive|afford",
                    "Timing": "deadline|delay|quarter",
                    "Approval": "finance|legal|approval|board",
                    "Exit": "cancel|terminate|refund",
                }.items():
                    if re.search(
                        r"\b(" + pattern + r")\b", data["text"], re.IGNORECASE
                    ):
                        risks.append({**turn, "topic": topic})
        elif e["kind"] == "offer":
            key = (data["scope"].strip().casefold(), data["currency"])
            quotes.setdefault(key, {}).setdefault(e["call"], []).append({**e, **data})
        elif e["kind"] == "commitment":
            notes.append({**e, "text": data["text"]})
        elif data.get("audio") and data["audio"]["clipped_samples"]:
            risks.append(
                {
                    **e,
                    "topic": "Audio",
                    "text": f"{data['audio']['clipped_samples']} clipped samples",
                }
            )
    comparisons = []
    for (scope_name, currency), vendors in quotes.items():
        latest = []
        for history in vendors.values():
            last = history[-1]
            latest.append(
                {
                    **last,
                    "delta": str(
                        Decimal(last["amount"]) - Decimal(history[0]["amount"])
                    ),
                    "history": history,
                }
            )
        latest.sort(key=lambda x: Decimal(x["amount"]))
        comparisons.append(
            {
                "scope": scope_name,
                "currency": currency,
                "offers": latest,
                "spread": str(
                    Decimal(latest[-1]["amount"]) - Decimal(latest[0]["amount"])
                ),
            }
        )
    return {
        "calls": calls,
        "turns": turns,
        "issues": issues,
        "risks": risks,
        "notes": notes,
        "words": counts,
        "decisions": list(decisions.values()),
        "quotes": comparisons,
        "jobs": [{**j, "revision": revision(j)} for j in jobs],
        "outcomes": Counter(r["outcome"] or r["status"] for r in calls),
    }


def install(app, room):
    vault = room.vault

    @app.get("/api/readiness")
    def readiness():
        return {
            k: bool(os.getenv(k))
            for k in (
                *REQUIRED,
                "TWIN_OPERATOR_TOKEN",
                "TWIN_SQLCIPHER_KEY",
                "TWIN_REASONER_URL",
                "TWIN_WORKFLOW_URL",
            )
        }

    @app.get("/api/desk/{call}")
    def desk(call: str):
        return snapshot(vault, call)

    @app.post("/api/desk/{call}/decision")
    def decide(call: str, d: Decision):
        if d.kind == "task" and (not d.due or not d.owner.strip()):
            raise ValueError("Provide an owner and due date")
        data = d.model_dump(mode="json")
        with vault.db(True) as db:
            authorized(vault, db, call)
            if not d.text.strip():
                raise ValueError("Enter a description")
            if (
                d.source is not None
                and not db.execute(
                    "SELECT 1 FROM events WHERE call=? AND seq=? AND kind IN ('turn','commitment','offer')",
                    (call, d.source),
                ).fetchone()
            ):
                raise ValueError("The source must belong to this session")
            prior = db.execute(
                """SELECT seq,data FROM events WHERE call=? AND kind='decision'
                AND json_extract(data,'$.kind')=? AND json_extract(data,'$.key')=? ORDER BY seq DESC LIMIT 1""",
                (call, d.kind, d.key),
            ).fetchone()
            if (prior[0] if prior else 0) != d.version:
                if prior and json.loads(prior[1]) == data:
                    return {"saved": True}
                raise Conflict(
                    "This record changed. Refresh the campaign before saving."
                )
            vault._append(db, call, "decision:" + uuid.uuid4().hex, "decision", data)
        return {"saved": True}

    @app.post("/api/desk/{call}/dispatch")
    def dispatch(call: str, d: Dispatch):
        with vault.db(True) as db:
            authorized(vault, db, call)
            row = db.execute(
                "SELECT data FROM jobs WHERE id=? AND id LIKE 'dispatch:%'", (d.id,)
            ).fetchone()
            if not row or (job := json.loads(row[0]))["call"] != call:
                raise HTTPException(404, "Unknown draft")
            valid = {
                "draft": {"edit", "queue", "cancel"},
                "queued": {"cancel"},
                "failed": {"retry", "cancel"},
            }
            if revision(job) != d.revision or d.action not in valid.get(
                job["state"], set()
            ):
                raise Conflict("Delivery status changed. Refresh before continuing.")
            if d.action == "edit":
                if not d.body.strip():
                    raise ValueError("Draft cannot be blank")
                job["body"] = d.body.strip()
            else:
                job["state"] = "cancelled" if d.action == "cancel" else "queued"
                job.pop("retry_at", None)
            db.execute("UPDATE jobs SET data=? WHERE id=?", (canonical(job), d.id))
            vault._append(
                db,
                call,
                "dispatch:" + uuid.uuid4().hex,
                "dispatch",
                {"job": d.id, "action": d.action, "revision": revision(job)},
            )
        return {"state": job["state"]}

    @app.post("/api/desk/{call}/practice")
    async def practice(call: str, d: Practice):
        with vault.db() as db:
            c = authorized(vault, db, call)
            if (
                c["transport"] not in ("internal", "rehearsal")
                or c["status"] != "active"
            ):
                raise Conflict("Select an open internal session")
        turn = await consult(room, call, str(d.nonce), "counterparty", d.text)
        answer = reply(room, turn)
        room.turn(call, "reply:" + str(d.nonce), "assistant", answer)
        delivered(room, call, turn)
        return {"answer": answer, "evidence": turn["evidence"]}
