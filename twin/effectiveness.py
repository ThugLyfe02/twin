"""Deal-level observational comparisons. No source text or deal identifiers in reports."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from math import sqrt

ACTIONS = ("clarify", "trade", "hold", "escalate")
CHANNELS = ("email", "call", "operator", "review")


def interval(wins, n):
    """Two-sided Wilson score interval (nominal 95%)."""
    if not n:
        return [0.0, 1.0]
    z = 1.959963984540054
    p = wins / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    radius = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return [max(0.0, center - radius), min(1.0, center + radius)]


def unique(samples, topic, exclude=None):
    cases = {}
    for d in samples:
        if d["topic"] != topic or d.get("excluded") or d["case"] == exclude:
            continue
        previous = cases.get(d["case"])
        if previous is None or d["version"] > previous["version"]:
            cases[d["case"]] = d
    return list(cases.values())


def rankings(cases, minimum):
    counts = {a: Counter() for a in ACTIONS}
    for d in cases:
        counts[d["action"]][d["outcome"]] += 1
    rows = []
    for action, c in counts.items():
        w, l, u = c["won"], c["lost"], c["unknown"]
        n = w + l
        rows.append(
            {
                "action": action,
                "won": w,
                "lost": l,
                "unknown": u,
                "score": round((w + 2) / (n + 4), 4),
                "eligible": n >= minimum,
                "interval": interval(w, n),
                "rate": w / n if n else None,
                "needed": max(0, minimum - n),
                "range": [w / (n + u), (w + u) / (n + u)] if n + u else None,
            }
        )
    return sorted(rows, key=lambda r: r["score"], reverse=True)


def channel(row):
    return row.get("channel", "review")


def evaluate(cases, minimum):
    ranks = rankings(cases, minimum)
    eligible = [r for r in ranks if r["eligible"]]
    blocks = []
    validation = None
    if len(eligible) < 2:
        blocks.append("Need two tactics with enough closed deals.")
    else:
        a, b = eligible[:2]
        others = eligible[1:]
        if a["score"] - b["score"] < 0.10:
            blocks.append("Smoothed lead below ten percentage points.")
        if any(a["interval"][0] <= r["interval"][1] for r in others):
            blocks.append("Win-rate intervals overlap.")
        if any(a["range"][0] <= r["range"][1] for r in others):
            blocks.append("Unresolved results could reverse the lead.")
        # Hold out whole dates. Choose the candidate using earlier outcomes only.
        known = sorted(
            (x for x in cases if x["outcome"] in ("won", "lost")),
            key=lambda x: x["when"],
        )
        cutoff = known[len(known) * 3 // 4]["when"]
        train = [x for x in known if x["when"] < cutoff]
        test = [x for x in known if x["when"] >= cutoff]
        prior = [r for r in rankings(train, minimum) if r["eligible"]]
        future = {r["action"]: r for r in rankings(test, 2)}
        validation = {
            "from": cutoff,
            "earlier": len(train),
            "later": len(test),
            "candidate": prior[0]["action"] if len(prior) >= 2 else None,
        }
        if (
            len(prior) < 2
            or prior[0]["action"] != a["action"]
            or prior[0]["score"] == prior[1]["score"]
            or any(not future[r["action"]]["eligible"] for r in eligible)
        ):
            blocks.append(
                "Insufficient evidence for a stable earlier and later comparison."
            )
        elif any(
            future[a["action"]]["rate"] <= future[r["action"]]["rate"] for r in others
        ):
            blocks.append("The earlier lead did not persist on later deals.")
        for name in CHANNELS:
            cohort = {
                r["action"]: r
                for r in rankings([x for x in cases if channel(x) == name], minimum)
            }
            top = cohort[a["action"]]
            if top["eligible"] and any(
                cohort[r["action"]]["eligible"]
                and cohort[r["action"]]["rate"] > top["rate"]
                for r in others
            ):
                blocks.append(f"Lead reverses within {name}.")
        if not all(
            len(
                {channel(x) for x in known if x["action"] == a["action"]}
                & {channel(x) for x in known if x["action"] == r["action"]}
            )
            for r in others
        ):
            blocks.append("Tactics were observed in different channels.")
    return {
        "ranks": ranks,
        "blocks": blocks,
        "validation": validation,
        "leader": None if blocks else eligible[0]["action"],
    }


def report(mem, topic, source="all", days=0):
    today = datetime.now(UTC).date()
    cases = [
        x
        for x in unique(mem["samples"], topic)
        if (source == "all" or channel(x) == source)
        and (
            not days
            or today - timedelta(days=days - 1)
            <= date.fromisoformat(x["when"])
            <= today
        )
    ]
    minimum = mem["policy"]["minimum"]
    return {
        **evaluate(cases, minimum),
        "minimum": minimum,
        "topic": topic,
        "channel": source,
        "days": days,
        "cases": len(cases),
        "closed": sum(x["outcome"] in ("won", "lost") for x in cases),
        "channels": Counter(channel(x) for x in cases),
        "quality": mem["learning"].get("quality", {}),
    }
