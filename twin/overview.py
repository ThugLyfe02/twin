"""Aggregate the selected learning scope without returning message bodies or keys."""

from collections import Counter

from integrations.continuous import health
from integrations.pulse import sources
from integrations.selftest import missing

from .personal import memory, scope


def overview(vault, call=None):
    with vault.db() as db:
        db.execute("BEGIN")
        scopes = [
            dict(r)
            for r in db.execute("""SELECT id,campaign,transport FROM calls
          WHERE consent IS NOT NULL AND coalesce(outcome,'')!='revoked'
          ORDER BY transport='rehearsal', started DESC LIMIT 200""")
        ]
        call = call or (scopes[0]["id"] if scopes else None)
        data = memory(db, scope(vault, db, call)) if call else {}
    learning = data.get("learning", {})
    records = [r for r in learning.get("records", []) if not r["excluded"]]
    examples = [s for s in data.get("samples", []) if not s.get("excluded")]
    cases = {}
    for s in sorted(examples, key=lambda x: (x["when"], x["version"])):
        cases[s["case"]] = s["outcome"]
    return {
        "call": call,
        "scopes": scopes,
        "channels": Counter(r["channel"] for r in records),
        "topics": Counter(r["topic"] for r in records if r["topic"]),
        "actions": Counter(s["action"] for s in examples),
        "results": Counter(cases.values()),
        "unmatched": learning.get("unmatched", 0),
        "missing": missing(),
        "scheduler": health(vault, call) if call else None,
        "intake": vault.job("intake:" + call) if call else None,
        "recent": sorted(records, key=lambda r: (r["when"], r["seq"]), reverse=True)[
            :30
        ],
        "sync": {
            k: {"configured": enabled, "last": vault.job(f"pulse:{call}:{k}")}
            for k, enabled in sources().items()
        },
    }
