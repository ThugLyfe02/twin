"""Personal negotiation policy and replayable, source-linked decision memory."""

import json
import re
import uuid
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .store import Conflict

Action = Literal["clarify", "trade", "hold", "escalate"]
Topic = Literal["price", "timing", "approval", "scope", "other"]
LINES = {
    "clarify": [
        "What outcome matters most?",
        "Could you walk me through the outcome that matters most to you?",
    ],
    "trade": [
        "Would a longer term or prepayment work?",
        "Could we explore a longer term or prepayment in exchange for a better rate?",
    ],
    "hold": [
        "Can we keep the current terms?",
        "Would keeping the current terms work if we revisit the scope together?",
    ],
    "escalate": [
        "This needs a human review.",
        "I’d like to bring this back for a human review before making a commitment.",
    ],
}
PATTERNS = {
    "approval": r"legal|board|approval|cfo|finance|signatory",
    "price": r"price|discount|cost|budget|expensive|quote|pricing|cheaper|rate",
    "timing": r"deadline|quarter|timing|delay|schedule|tomorrow",
    "scope": r"scope|migration|implementation|onboarding|features",
}
DEFAULT = {
    "price": "trade",
    "approval": "escalate",
    "timing": "clarify",
    "scope": "clarify",
    "other": "clarify",
}


def classify(text):
    return next(
        (
            k
            for k, p in PATTERNS.items()
            if re.search(r"\b(" + p + r")\b", text, re.IGNORECASE)
        ),
        "other",
    )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Policy(Strict):
    mode: Literal["shadow", "active", "paused"] = "shadow"
    style: Literal["direct", "warm"] = "direct"
    priority: Literal["annual revenue", "total value", "cash upfront"] = (
        "annual revenue"
    )
    adapt: bool = True
    floor: int = Field(0, ge=0, le=10**12)
    discount: int = Field(0, ge=0, le=100)
    months: int = Field(12, ge=1, le=240)
    minimum: int = Field(5, ge=2, le=100)
    rules: dict[Topic, Action] = Field(default_factory=dict)


class Revision(Strict):
    version: int
    policy: Policy


class Example(Strict):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    topic: Topic
    action: Action
    outcome: Literal["won", "lost", "unknown"] = "unknown"
    reason: str = Field(min_length=1, max_length=500)
    when: date


class Import(Strict):
    examples: list[Example] = Field(min_length=1, max_length=500)


class Feedback(Strict):
    source: int
    action: Action
    reason: str = Field(min_length=1, max_length=500)
    version: int = 0
    outcome: Literal["won", "lost", "unknown"] = "unknown"
    excluded: bool = False


class Result(Strict):
    outcome: Literal["won", "lost", "unknown"]
    version: int
    reason: str = Field(min_length=1, max_length=500)


class Scenario(Strict):
    text: str = Field(min_length=1, max_length=3000)


class Deal(Strict):
    seats: int = Field(ge=1, le=100000)
    budget: Decimal = Field(gt=0, le=10**12, decimal_places=2)


def scope(vault, db, call):
    c = vault._get(db, call)
    if not c["consent"] or c["outcome"] == "revoked":
        raise Conflict("Choose a consented session")
    return c


def memory(db, c):
    versions = []
    samples = {}
    observed = {}
    labels = {}
    for row in db.execute(
        """SELECT e.call,e.seq,e.data,e.at FROM events e JOIN calls c ON c.id=e.call
        WHERE e.kind='deal_result' AND c.campaign=? AND c.transport=? AND COALESCE(c.outcome,'')!='revoked' ORDER BY e.seq""",
        (c["campaign"], c["transport"]),
    ):
        labels[row["call"]] = {
            **json.loads(row["data"]),
            "version": row["seq"],
            "at": row["at"],
        }
    for r in db.execute(
        """SELECT e.seq,e.call,e.at,e.kind,e.data,c.outcome,c.contact FROM events e JOIN calls c ON c.id=e.call
        WHERE c.campaign=? AND c.transport=? AND c.consent IS NOT NULL AND COALESCE(c.outcome,'')!='revoked'
        AND e.kind IN ('personal_policy','lesson','imported_deal','strategy_used') ORDER BY e.seq""",
        (c["campaign"], c["transport"]),
    ):
        d = json.loads(r["data"])
        if r["kind"] == "personal_policy":
            versions.append({"version": r["seq"], "at": r["at"], "policy": d})
            continue
        label = labels.get(r["call"])
        outcome = label["outcome"] if label else r["outcome"]
        if r["kind"] == "strategy_used":
            if outcome in ("won", "lost"):
                observed[r["call"], d["topic"]] = {
                    **d,
                    "case": r["call"],
                    "call": r["call"],
                    "version": r["seq"],
                    "same_contact": False,
                    "imported": False,
                    "observed": True,
                    "outcome": outcome,
                    "when": r["at"][:10],
                    "reason": "Personal response delivered",
                }
            continue
        imported = r["kind"] == "imported_deal"
        key = ("import", d["key"]) if imported else (r["call"], d["source"])
        if not imported and (label or outcome in ("won", "lost")):
            d["outcome"] = outcome
        samples[key] = {
            **d,
            "version": r["seq"],
            "call": r["call"],
            "same_contact": not imported and r["contact"] == c["contact"],
            "case": ("import:" + d["key"]) if imported else r["call"],
            "imported": imported,
        }
    for d in samples.values():
        observed.pop((d["call"], d["topic"]), None)
    from .learning import learn

    inferred, learning = learn(
        db,
        c,
        labels,
        {(s["call"], s["topic"]) for s in samples.values() if not s["imported"]},
    )
    for s in inferred:
        observed.pop((s["case"], s["topic"]), None)
    samples.update(observed)
    for d in samples.values():
        if not d["imported"] and d["call"] in labels:
            d["when"] = labels[d["call"]]["at"][:10]
    current = (
        versions[-1] if versions else {"version": 0, "policy": Policy().model_dump()}
    )
    return {
        **current,
        "result": labels.get(c["id"]),
        "versions": versions,
        "samples": list(samples.values()) + inferred,
        "learning": learning,
    }


def recommend(mem, text, exclude=None, topic=None):
    topic = topic or classify(text)
    p = mem["policy"]
    # A deal gets at most one vote per topic, even after many corrections.
    cases = {}
    for d in sorted(mem["samples"], key=lambda x: x["version"]):
        if d["topic"] == topic and not d.get("excluded") and d["case"] != exclude:
            cases[d["case"]] = d
    stats = {a: Counter() for a in LINES}
    for d in cases.values():
        stats[d["action"]][d["outcome"]] += 1
    ranks = []
    for a, counts in stats.items():
        n = counts["won"] + counts["lost"]
        ranks.append(
            {
                "action": a,
                "won": counts["won"],
                "lost": counts["lost"],
                "unknown": counts["unknown"],
                "score": round((counts["won"] + 2) / (n + 4), 4),
                "eligible": n >= p["minimum"],
            }
        )
    ranks.sort(key=lambda x: x["score"], reverse=True)
    eligible = [r for r in ranks if r["eligible"]]
    specific = [
        d for d in cases.values() if d["same_contact"] and d["outcome"] != "lost"
    ]
    action = DEFAULT[topic]
    why = "Default question · limited outcome history"
    habits = Counter(
        d["action"]
        for d in cases.values()
        if d.get("inferred") and d["outcome"] != "lost"
    )
    if (
        habits
        and (favorite := habits.most_common(1)[0])[1] >= 3
        and favorite[1] / habits.total() >= 0.7
    ):
        action = favorite[0]
        why = "Repeated owner behavior across distinct deals"
    if len(eligible) >= 2 and eligible[0]["score"] - eligible[1]["score"] >= 0.1:
        action = eligible[0]["action"]
        why = "Outcome history · two or more qualifying strategies"
    if specific:
        action = max(specific, key=lambda d: d["version"])["action"]
        why = "Most recent operator choice for this contact"
    if topic in p["rules"]:
        action = p["rules"][topic]
        why = "Explicit preference for " + topic
    if re.search(
        r"\b(sign|binding|guarantee|indemnify|accept on my behalf)\b",
        text,
        re.IGNORECASE,
    ):
        action = "escalate"
        why = "Binding commitment requires review"
    if action == "trade" and p["discount"] == 0:
        action = "hold"
        why = "Discount ceiling is zero"
    profiles = mem.get("learning", {}).get("profiles", {})
    channel = next(
        (
            k
            for k in ("operator", "call", "email")
            if profiles.get(k, {}).get("count", 0) >= 3
        ),
        None,
    )
    line = LINES[action][int(p["style"] == "warm")]
    if channel and p.get("adapt", True):
        profile = profiles[channel]
        markers = profile["markers"]
        if topic == "price" and action == "hold" and markers.get("alternative", 0) >= 2:
            line = "Can we look at another option within the current budget?"
        if profile["sentence_words"] <= 10 and action == "clarify":
            line = "What matters most here?"
        if markers.get("acknowledge", 0) * 2 >= profile["count"]:
            line = "I appreciate that. " + line
    return {
        "style_source": channel if p.get("adapt", True) else None,
        "action": action,
        "why": why,
        "topic": topic,
        "line": line,
        "mode": p["mode"],
        "version": mem["version"],
        "ranks": ranks,
        "sources": [d["version"] for d in cases.values()],
    }


def evaluate(room, mem, deal):
    p = mem["policy"]
    terms = room.knowledge.terms(deal.seats)
    options = []
    for r in terms["rows"]:
        reasons = []
        if Decimal(r["annual"]) < p["floor"]:
            reasons.append("Below revenue floor")
        if Decimal(r["annual"]) > deal.budget:
            reasons.append("Over buyer budget")
        if r["months"] > p["months"]:
            reasons.append("Term too long")
        if r["discount_bps"] > p["discount"] * 100:
            reasons.append("Discount exceeds limit")
        initial = (
            Decimal(r["annual"]) if r["prepaid"] else Decimal(r["unit"]) * deal.seats
        )
        value = {
            "annual revenue": r["annual"],
            "total value": r["total"],
            "cash upfront": initial,
        }[p["priority"]]
        options.append(
            {**r, "blocked": reasons, "initial": str(initial), "value": str(value)}
        )
    options.sort(key=lambda r: (bool(r["blocked"]), -Decimal(r["value"]), r["months"]))
    return {
        "source": terms["source"],
        "options": options,
        "decision": "Review scope or walk away"
        if options[0]["blocked"]
        else "Propose first eligible option",
    }


def install_personal(app, room):
    vault = room.vault

    def read(call):
        with vault.db() as db:
            db.execute("BEGIN")
            return memory(db, scope(vault, db, call))

    @app.get("/api/personal/{call}")
    def get(call: str):
        m = read(call)
        held = [s for s in m["samples"] if not s.get("excluded")]
        # Chronological replay excludes the target case and later labels.
        ordered = sorted(held, key=lambda x: (x["when"], x["version"]))
        seen = ordered[:-100]
        replay = []
        for s in ordered[-100:]:
            prior = {**m, "samples": seen, "learning": {}}
            prediction = recommend(prior, "", s["case"], s["topic"])
            replay.append(
                {
                    "version": s["version"],
                    "predicted": prediction["action"],
                    "actual": s["action"],
                }
            )
            seen.append(s)
        return {**m, "replay": replay, "actions": list(LINES), "topics": list(DEFAULT)}

    @app.post("/api/personal/{call}/result")
    def result(call: str, d: Result):
        with vault.db(True) as db:
            c = scope(vault, db, call)
            if c["status"] != "ended":
                raise Conflict("Close the session before entering a result")
            m = memory(db, c)
            if (m["result"] or {}).get("version", 0) != d.version:
                raise Conflict("Result has changed")
            vault._append(db, call, uuid.uuid4().hex, "deal_result", d.model_dump())
        return {"saved": True}

    @app.post("/api/personal/{call}/policy")
    def policy(call: str, d: Revision):
        with vault.db(True) as db:
            m = memory(db, scope(vault, db, call))
            if d.version != m["version"]:
                raise Conflict("Policy changed. Refresh first.")
            vault._append(
                db, call, uuid.uuid4().hex, "personal_policy", d.policy.model_dump()
            )
        return {"saved": True}

    @app.post("/api/personal/{call}/import")
    def ingest(call: str, d: Import):
        with vault.db(True) as db:
            m = memory(db, scope(vault, db, call))
            existing = {x["key"]: x for x in m["samples"] if x["imported"]}
            added = 0
            for ex in d.examples:
                row = ex.model_dump(mode="json")
                if ex.when > datetime.now(UTC).date():
                    raise ValueError("Future outcomes cannot be training data")
                if ex.key in existing:
                    if any(existing[ex.key][k] != v for k, v in row.items()):
                        raise Conflict("Conflicting historical deal ID")
                    continue
                vault._append(db, call, uuid.uuid4().hex, "imported_deal", row)
                existing[ex.key] = row
                added += 1
        return {"added": added}

    @app.post("/api/personal/{call}/teach")
    def teach(call: str, d: Feedback):
        with vault.db(True) as db:
            m = memory(db, scope(vault, db, call))
            r = db.execute(
                "SELECT data FROM events WHERE seq=? AND call=? AND kind='turn'",
                (d.source, call),
            ).fetchone()
            if not r or (turn := json.loads(r[0]))["speaker"] != "counterparty":
                raise ValueError("Choose a counterparty turn")
            prior = next((s for s in m["samples"] if s.get("source") == d.source), None)
            if (prior["version"] if prior else 0) != d.version:
                raise Conflict("Feedback changed. Refresh first.")
            vault._append(
                db,
                call,
                uuid.uuid4().hex,
                "lesson",
                {
                    **d.model_dump(),
                    "topic": classify(turn["text"]),
                    "when": datetime.now(UTC).date().isoformat(),
                },
            )
        return {"saved": True}

    @app.post("/api/personal/{call}/simulate")
    def simulate(call: str, d: Scenario):
        m = read(call)
        choice = recommend(m, d.text)
        proposal_cue(room, m, d.text, choice)
        return choice

    @app.post("/api/personal/{call}/deal")
    def deal(call: str, d: Deal):
        return evaluate(room, read(call), d)


def proposal_cue(room, mem, text, choice):
    """Only a complete, unambiguous annual budget statement can produce a numeric offer."""
    match = re.fullmatch(
        r"(?:our|my) annual budget is (?:USD |\$)([1-9]\d{0,9}(?:\.\d{1,2})?) for ([1-9]\d{0,5}) seats[.]?",
        text.strip(),
        re.IGNORECASE,
    )
    if not match or choice["action"] != "trade":
        return
    budget, seats = match.groups()
    if not room.knowledge.pack["pricing"]["min_seats"] <= int(seats) <= 100000:
        choice.update(
            action="clarify",
            line="Could we confirm the seat count before quoting?",
            why="Seat count outside rate card",
        )
        return
    matrix = evaluate(room, mem, Deal(seats=int(seats), budget=budget))
    best = matrix["options"][0]
    source = next(s for s in room.knowledge.chunks if s["id"] == matrix["source"])
    if best["blocked"] or source["review"] < 0.92:
        choice.update(
            action="escalate",
            why="No verified option inside both limits",
            line="Could we revisit scope before quoting?",
        )
        return
    billing = "annual prepayment" if best["prepaid"] else "monthly billing"
    prefix = "For this example, " if room.knowledge.pack.get("sample") else ""
    choice.update(
        line=f"{prefix}would USD {best['annual']} per year for {seats} seats over {best['months']} months with {billing} work?",
        offer=best,
        rate_source=matrix["source"],
        why="Eligible terms ranked by " + mem["policy"]["priority"],
    )
