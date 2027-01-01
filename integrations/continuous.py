"""One bounded, mutually exclusive scan for a persistent service timer."""

import argparse
import fcntl
import json
import os
import time
from contextlib import contextmanager

from integrations.pulse import cycle, sources
from twin.runtime import open_room


@contextmanager
def lease(vault):
    with vault.path.with_suffix(".sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def scheduled(vault, call):
    if not any(sources().values()):
        raise ValueError("No configured sources")
    with lease(vault):
        key = "scan:" + call
        previous = vault.job(key) or {}
        start = int(time.time())
        audit = previous.get("runs", [])
        if previous.get("running"):
            audit.append({"start": previous["running"], "interrupted": True})
        vault.job(key, {"running": start, "runs": audit[-95:]})
        report = cycle(vault, call)
        summary = {
            "start": start,
            "duration": int(time.time()) - start,
            "added": sum(x["added"] for x in report.values()),
            "failed": sum(x["failed"] for x in report.values()),
        }
        audit.append(summary)
        vault.job(key, {"running": None, "runs": audit[-96:]})
        return summary


def health(vault, call, now=None):
    state = vault.job("scan:" + call) or {}
    runs = state.get("runs", [])
    latest = runs[-1] if runs else {}
    current = int(time.time()) if now is None else now
    if state.get("running"):
        status = "running" if current - state["running"] < 900 else "stalled"
    elif not latest:
        status = "unseen"
    elif current - latest["start"] > 1800:
        status = "overdue"
    elif latest.get("interrupted") or latest.get("failed"):
        status = "degraded"
    else:
        status = "healthy"
    return {
        "status": status,
        "runs": len(runs),
        "failures": sum(bool(r.get("failed") or r.get("interrupted")) for r in runs),
        "added": sum(r.get("added", 0) for r in runs),
        "last": latest.get("start"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--health", action="store_true")
    args = parser.parse_args()
    call = os.environ["TWIN_SYNC_CALL"]
    vault = open_room().vault
    if args.health:
        result = health(vault, call)
        print(json.dumps(result))
        raise SystemExit(0 if result["status"] in ("healthy", "running") else 1)
    try:
        result = scheduled(vault, call)
    except BlockingIOError:
        raise SystemExit("Another scheduled scan holds the lease") from None
    print(json.dumps(result))
    raise SystemExit(1 if result["failed"] else 0)
