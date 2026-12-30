"""Internal simulations. Budgets and scenario distributions are explicit operator assumptions."""

import random
from collections import Counter
from datetime import UTC, datetime

from .store import now


def scenarios(terms, low, high, seed=41, runs=500):
    if not 0 < low <= high <= 10**12:
        raise ValueError("Enter a positive annual budget range in ascending order")
    rng = random.Random(seed)
    ceilings = [rng.triangular(low, high, (low + high) / 2) for _ in range(runs)]
    results = []
    for row in terms["rows"]:
        annual = float(row["annual"])
        fits = sum(annual <= cap for cap in ceilings)
        results.append(
            {
                **row,
                "within_budget": fits,
                "scenarios": runs,
                "fit_pct": round(100 * fits / runs, 1),
            }
        )
    return {
        "seed": seed,
        "distribution": "Triangular assumed annual budget; midpoint mode",
        "range": [low, high],
        "rows": results,
    }


DIRECTIVES = {
    "general": "Which outcome matters most, and what should we verify?",
    "pricing": "Which seats, billing period and budget should we use for a like-for-like comparison?",
    "scope": "Which implementation requirements should we confirm with the project owner?",
    "stakeholders": "Who will review the proposal, and what evidence will they need?",
}
TOKENS = {
    "pricing": {"price", "cost", "budget", "quote", "annual"},
    "scope": {"implementation", "migration", "scope", "onboarding"},
    "stakeholders": {"finance", "legal", "stakeholder", "cfo", "review"},
}


def topic(text):
    tokens = set(text.casefold().strip("?.!").split())
    rank = sorted(TOKENS, key=lambda k: len(tokens & TOKENS[k]), reverse=True)
    return rank[0] if tokens & TOKENS[rank[0]] else "general"


def arena(vault, day=None):
    day = day or datetime.now(UTC).date().isoformat()
    with vault.db() as db:
        turns = db.execute(
            """SELECT json_extract(e.data,'$.text') AS text,c.outcome,c.transport
        FROM events e JOIN calls c ON c.id=e.call WHERE e.kind='turn' AND substr(e.at,1,10)=?
        AND c.status='ended' AND c.outcome!='revoked' AND json_extract(e.data,'$.speaker')='counterparty'
        AND json_extract(e.data,'$.evidence.status')='VERIFY'""",
            (day,),
        ).fetchall()
    live = [r for r in turns if r["transport"] != "rehearsal"]
    fixture = not bool(live)
    turns = live or turns
    topics = Counter(topic(row["text"]) for row in turns)
    # Select a default clarification prompt by deterministic replay of unresolved turns.
    scores = {k: topics[k] for k in DIRECTIVES}
    winner = max(scores, key=scores.get) if turns else "general"
    report = {
        "day": day,
        "dataset": "rehearsal" if fixture else "operational",
        "evaluated": len(turns),
        "scores": scores,
        "outcomes": dict(Counter(r["outcome"] for r in turns)),
        "winner": winner,
        "directive": DIRECTIVES[winner],
        "built_at": now(),
        "metric": "matching unresolved turn topics",
    }
    vault.job("arena:" + day, report)
    if turns:
        vault.job("champion:rehearsal" if fixture else "champion", report)
    return report
