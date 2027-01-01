"""Extract owner-only behavior from historical records and signed session turns."""

import csv
import hashlib
import hmac
import json
import re
import uuid
from collections import Counter
from datetime import UTC, date, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from statistics import median

from pydantic import BaseModel, Field

from .store import Conflict

MARKERS = {
    "acknowledge": r"\b(?:thank you|thanks|appreciate|understand)\b",
    "boundary": r"\b(?:not comfortable|outside (?:the|my)|cannot|can't|won't|doesn't (?:quite )?work|can't agree|too high|unable to)\b",
    "alternative": r"\b(?:instead|alternative|another option|more realistic option|open to|could we|how about|cleanest fix)\b",
    "soft close": r"\b(?:no worries|feel free|let me know|no pressure)\b",
    "conditional": r"\b(?:if|provided|in exchange|as long as|assuming)\b",
    "review": r"\b(?:before signing|legal review|need approval|check with|run this by|review with)\b",
}
ACTIONS = [
    ("escalate", r"need approval|legal review|run this by|check with|review with"),
    ("hold", MARKERS["boundary"]),
    (
        "trade",
        r"in exchange|provided that|as long as|if .{0,80}(?:prepay|upfront|discount|commit|longer term)",
    ),
    ("clarify", r"\?|confirm|clarify|let me know|my (?:main )?concern|please explain"),
]
TOPICS = {
    "approval": r"nda|agreement|signing|intellectual property|ownership|legal|approval|contract",
    "price": r"budget|price|pricing|quote|discount|cost|rate|expensive",
    "timing": r"schedule|tomorrow|deadline|timing|meeting|calendar|reschedule",
    "scope": r"scope|migration|features|onboarding|implementation",
}


def clean(text):
    text = text.replace("’", "'").replace("\r", "")
    text = re.split(
        r"(?im)^\s*(?:>|on [^\n]{1,400}wrote:|from:|-- $|-+\s*(?:original message|forwarded message)|sent from my |best regards,|sincerely,)",
        text,
    )[0]
    return " ".join(text.split())


def extract(text, context=""):
    text = clean(text)
    if len(text.split()) < 4 or len(text) > 12000:
        return None
    lower = text.lower()
    topic = next(
        (
            k
            for k, v in TOPICS.items()
            if re.search(r"\b(?:" + v + r")\b", lower + " " + context.lower())
        ),
        "other",
    )
    action = next((a for a, p in ACTIONS if re.search(p, lower)), None)
    markers = sorted(k for k, p in MARKERS.items() if re.search(p, lower))
    sentences = [s for s in re.split(r"[.!?]+\s*", text) if s.strip()]
    return {
        "topic": topic,
        "action": action,
        "markers": markers,
        "words": len(text.split()),
        "sentence_words": round(len(text.split()) / max(1, len(sentences)), 1),
        "question": "?" in text,
        "contraction": bool(re.search(r"\w'(?:m|re|ve|d|ll|t)\b", lower)),
    }


def digest(vault, value):
    return hmac.new(vault.key, value.encode(), hashlib.sha256).hexdigest()[:32]


def parse_mail(raw, owner):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    if parseaddr(str(msg["From"]))[1].casefold() != owner.casefold() or re.match(
        r"(?i)^fw(?:d)?:", str(msg["Subject"])
    ):
        return None
    body = msg.get_body(preferencelist=("plain",))
    if not body or not msg["Date"]:
        return None
    return {
        "kind": "email",
        "id": str(msg["Message-ID"] or hashlib.sha256(raw).hexdigest()),
        "deal": str(
            msg["X-Deal-ID"]
            or msg["X-GM-THRID"]
            or (
                str(msg["References"] or "").split()
                or [msg["Message-ID"] or hashlib.sha256(raw).hexdigest()]
            )[0]
        ),
        "date": parsedate_to_datetime(str(msg["Date"])).date().isoformat(),
        "text": body.get_content(),
        "speaker": "owner",
    }


def normalize(vault, rows):
    records = []
    skipped = Counter()
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or r.get("kind") not in ("call", "email", "outcome"):
            raise ValueError(f"Row {i} needs kind call, email or outcome")
        kind = r["kind"]
        deal = str(r.get("deal") or "").strip()
        if not deal:
            raise ValueError(f"Missing deal ID on row {i}")
        when = date.fromisoformat(str(r.get("date", "")))
        if when > datetime.now(UTC).date():
            raise ValueError("Future history date")
        data = {"deal": digest(vault, deal), "when": when.isoformat(), "channel": kind}
        if kind == "outcome":
            status = (
                str(r.get("outcome", ""))
                .lower()
                .replace("closed ", "")
                .replace("closed-", "")
            )
            if status not in ("won", "lost", "unknown"):
                skipped["unresolved status"] += 1
                continue
            data["outcome"] = status
            key = "outcome:" + deal + ":" + data["when"]
        else:
            if r.get("speaker") != "owner":
                skipped["other speaker"] += 1
                continue
            if not r.get("id") or not isinstance(r.get("text"), str):
                raise ValueError(f"Missing source ID or text on row {i}")
            features = extract(r["text"])
            if not features:
                skipped["insufficient text"] += 1
                continue
            data.update(features)
            key = kind + ":" + str(r["id"])
        data["key"] = digest(vault, key)
        records.append(data)
    return records, skipped


def ingest(vault, call, rows, preview=False):
    from .personal import scope

    records, skipped = normalize(vault, rows)
    added = []
    with vault.db(True) as db:
        c = scope(vault, db, call)
        existing = {x["key"]: x for x in history(db, c)[0]}
        for record in records:
            key = record["key"]
            if key in existing:
                if any(existing[key].get(k) != v for k, v in record.items()):
                    raise Conflict(
                        "Source ID changed. Use a new ID or a later outcome date."
                    )
                skipped["duplicate"] += 1
                continue
            existing[key] = record
            added.append(record)
        if not preview:
            for record in added:
                vault._append(db, call, uuid.uuid4().hex, "learned_source", record)
    return {
        "added": len(added),
        "skipped": dict(skipped),
        "channels": dict(Counter(x["channel"] for x in added)),
        "actions": dict(Counter(x["action"] for x in added if x.get("action"))),
    }


def history(db, c):
    records = []
    flags = {}
    context = {}
    for r in db.execute(
        """SELECT e.seq,e.at,e.call,e.kind,e.data,c.outcome FROM events e JOIN calls c ON c.id=e.call
        WHERE c.campaign=? AND c.transport=? AND c.consent IS NOT NULL AND COALESCE(c.outcome,'')!='revoked'
        AND e.kind IN ('learned_source','source_flag','turn') ORDER BY e.seq""",
        (c["campaign"], c["transport"]),
    ):
        d = json.loads(r["data"])
        if r["kind"] == "source_flag":
            flags[d["source"]] = d["excluded"]
        elif r["kind"] == "turn":
            if d["speaker"] == "counterparty":
                context[r["call"]] = d["text"]
            if d["speaker"] != "operator" or c["transport"] == "rehearsal":
                continue
            features = extract(d["text"], context.pop(r["call"], ""))
            if features:
                records.append(
                    {
                        **features,
                        "key": "turn-" + str(r["seq"]),
                        "deal": r["call"],
                        "when": r["at"][:10],
                        "channel": "operator",
                        "outcome": r["outcome"],
                        "seq": r["seq"],
                        "call": r["call"],
                    }
                )
        else:
            records.append({**d, "seq": r["seq"], "call": r["call"]})
    return records, flags


def learn(db, c, labels, explicit):
    rows, flags = history(db, c)
    valid = [x for x in rows if not flags.get(x["seq"])]
    results = {}
    first_close = {}
    quality = Counter()
    for x in sorted(valid, key=lambda x: x["when"]):
        if x["channel"] == "outcome":
            if x["deal"] in results:
                quality["revisions"] += 1
            if x["outcome"] in ("won", "lost"):
                first_close.setdefault(x["deal"], x["when"])
            results[x["deal"]] = x
    latest = {}
    channels = {}
    for x in sorted(valid, key=lambda x: (x["when"], x["seq"])):
        if x["channel"] == "outcome":
            continue
        channels.setdefault(x["channel"], []).append(x)
        if x["action"] and x["topic"] != "other":
            close = first_close.get(x["deal"])
            if close and x["when"] >= close:
                quality["same_day" if x["when"] == close else "after_close"] += 1
                continue
            key = x["deal"], x["topic"]
            if key in latest:
                quality["superseded"] += 1
            latest[key] = x
    examples = []
    for (deal, topic), x in latest.items():
        native = x["channel"] == "operator"
        if native and (deal, topic) in explicit:
            continue
        result = labels.get(deal) if native else results.get(deal)
        outcome = (result or {}).get("outcome", x.get("outcome"))
        if result and result.get("when", x["when"]) < x["when"]:
            outcome = "unknown"
        examples.append(
            {
                "version": x["seq"],
                "case": deal if native else "history:" + deal,
                "topic": topic,
                "action": x["action"],
                "call": x["call"],
                "same_contact": False,
                "imported": False,
                "inferred": True,
                "channel": x["channel"],
                "outcome": outcome if outcome in ("won", "lost") else "unknown",
                "when": max(
                    x["when"],
                    (result or {}).get("when", (result or {}).get("at", "")[:10]),
                ),
                "reason": x["channel"]
                + " · "
                + ", ".join(x["markers"] or ["question or review"]),
            }
        )
    profiles = {}
    for channel, items in channels.items():
        profiles[channel] = {
            "count": len(items),
            "sentence_words": median(x["sentence_words"] for x in items),
            "questions": sum(x["question"] for x in items),
            "contractions": sum(x["contraction"] for x in items),
            "markers": dict(Counter(m for x in items for m in x["markers"])),
        }
    return examples, {
        "profiles": profiles,
        "quality": dict(quality),
        "records": [
            {
                "seq": x["seq"],
                "channel": x["channel"],
                "when": x["when"],
                "topic": x.get("topic"),
                "action": x.get("action"),
                "outcome": x.get("outcome"),
                "excluded": flags.get(x["seq"], False),
            }
            for x in rows
        ],
        "unmatched": len(
            set(results) - {x["deal"] for x in valid if x["channel"] != "outcome"}
        ),
    }


class Batch(BaseModel):
    rows: list[dict] = Field(min_length=1, max_length=5000)
    preview: bool = False


class Flag(BaseModel):
    source: int
    excluded: bool


def routes(app, room):
    from .personal import scope

    vault = room.vault

    @app.post("/api/personal/{call}/history")
    def import_records(call: str, d: Batch):
        return ingest(vault, call, d.rows, d.preview)

    @app.post("/api/personal/{call}/flag")
    def flag(call: str, d: Flag):
        with vault.db(True) as db:
            c = scope(vault, db, call)
            rows, flags = history(db, c)
            source = next((x for x in rows if x["seq"] == d.source), None)
            if not source:
                raise ValueError("Unknown historical record")
            if flags.get(d.source, False) != d.excluded:
                vault._append(
                    db, source["call"], uuid.uuid4().hex, "source_flag", d.model_dump()
                )
        return {"saved": True}


def read_export(path, owner):
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as f:
            yield from csv.DictReader(f)
    elif path.suffix.lower() == ".json":
        data = json.loads(path.read_text())
        if isinstance(data, list):
            yield from data
        elif isinstance(data, dict) and "segments" in data:
            if not data.get("owner_speaker") or not data.get("recording_id"):
                raise ValueError(
                    "Identify owner_speaker and recording_id for aligned audio"
                )
            for index, segment in enumerate(data["segments"]):
                yield {
                    "kind": "call",
                    "id": str(data["recording_id"]) + ":" + str(index),
                    "deal": data["deal"],
                    "date": data["date"],
                    "speaker": "owner"
                    if segment.get("speaker") == data["owner_speaker"]
                    else "other",
                    "text": segment["text"],
                }
        else:
            raise ValueError("Expected history rows or aligned recording segments")
    elif path.suffix.lower() in (".eml", ".mbox"):
        import mailbox

        if not owner or "@" not in owner:
            raise ValueError("Supply --owner for sent email")
        if path.suffix.lower() == ".eml":
            messages = [path.read_bytes()]
        else:
            box = mailbox.mbox(path, create=False)
            messages = (box.get_bytes(k) for k in box.iterkeys())
        try:
            for raw in messages:
                if row := parse_mail(raw, owner):
                    yield row
        finally:
            if path.suffix.lower() == ".mbox":
                box.close()
    else:
        raise ValueError("Use CSV, JSON, EML or MBOX")


def sync(vault, call, folder, owner, preview):
    paths = (
        [folder]
        if folder.is_file()
        else sorted(
            p
            for p in folder.iterdir()
            if p.suffix.lower() in {".csv", ".json", ".eml", ".mbox"}
            and p.is_file()
            and not p.is_symlink()
        )
    )
    return ingest(
        vault, call, (row for p in paths for row in read_export(p, owner)), preview
    )


if __name__ == "__main__":
    import argparse
    import time
    from pathlib import Path

    from .runtime import open_room

    parser = argparse.ArgumentParser()
    parser.add_argument("call")
    parser.add_argument("path", type=Path)
    parser.add_argument("--owner")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    vault = open_room().vault
    while True:
        print(
            json.dumps(sync(vault, args.call, args.path, args.owner, args.preview)),
            flush=True,
        )
        if not args.watch:
            break
        time.sleep(60)
