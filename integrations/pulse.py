"""Supervised history imports. One worker per vault, scoped to a consented call."""

import argparse
import asyncio
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from integrations.history_sync import gmail_rows, token
from twin.learning import digest, history, ingest, sync
from twin.runtime import open_room


def deals(client):
    # Populate this custom property with the same identifier used on the transcript
    # or the Gmail thread. Never join on contact names or inferred subject lines.
    params = {
        "limit": 100,
        "properties": "hs_is_closed,hs_is_closed_won,closedate,twin_deal_id",
    }
    seen = set()
    while True:
        page = (
            client.get("https://api.hubapi.com/crm/v3/objects/deals", params=params)
            .raise_for_status()
            .json()
        )
        for row in page["results"]:
            p = row["properties"]
            won = p.get("hs_is_closed_won")
            if (
                p.get("hs_is_closed") != "true"
                or won not in ("true", "false")
                or not p.get("closedate")
            ):
                continue
            yield {
                "kind": "outcome",
                "date": p["closedate"][:10],
                "deal": p.get("twin_deal_id") or "hubspot:" + row["id"],
                "outcome": "won" if won == "true" else "lost",
            }
        after = page.get("paging", {}).get("next", {}).get("after")
        if not after:
            return
        if after in seen:
            raise ValueError("Repeated CRM page")
        seen.add(after)
        params["after"] = after


def sources():
    return {
        "Gmail": bool(
            os.getenv("TWIN_GMAIL_ACCESS_TOKEN")
            or all(
                os.getenv("TWIN_GMAIL_" + key)
                for key in ("REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET")
            )
        ),
        "HubSpot": bool(os.getenv("TWIN_HUBSPOT_TOKEN")),
        "Exports": bool(os.getenv("TWIN_IMPORT_DIR")),
    }


def batches(name, known):
    if name == "Exports":
        for path in sorted(Path(os.environ["TWIN_IMPORT_DIR"]).iterdir()):
            if (
                path.is_file()
                and not path.is_symlink()
                and path.suffix.lower() in (".json", ".csv", ".eml", ".mbox")
            ):
                yield path
    else:
        key = token() if name == "Gmail" else os.environ["TWIN_HUBSPOT_TOKEN"]
        with httpx.Client(
            headers={"Authorization": "Bearer " + key}, timeout=25
        ) as client:
            yield list(
                gmail_rows(
                    client,
                    os.getenv(
                        "TWIN_GMAIL_QUERY",
                        "newer_than:30d -subject:fwd {proposal discount quote pricing agreement contract}",
                    ),
                    1000,
                    known,
                )
                if name == "Gmail"
                else deals(client)
            )


def cycle(vault, call, preview=False):
    from twin.personal import scope

    with vault.db() as db:
        c = scope(vault, db, call)
        keys = {x["key"] for x in history(db, c)[0]}
    report = {}
    for name, enabled in sources().items():
        if not enabled:
            continue
        status = {"added": 0, "failed": 0, "checked": 0}
        try:
            for batch in batches(
                name, lambda mid: digest(vault, "email:" + mid) in keys
            ):
                status["checked"] += 1
                try:
                    result = (
                        sync(vault, call, batch, os.getenv("TWIN_OWNER_EMAIL"), preview)
                        if isinstance(batch, Path)
                        else ingest(vault, call, batch, preview)
                    )
                    status["added"] += result["added"]
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    httpx.HTTPError,
                ) as exc:
                    status["failed"] += 1
                    status["error"] = type(exc).__name__
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            httpx.HTTPError,
        ) as exc:
            status["failed"] += 1
            status["error"] = type(exc).__name__
        status["at"] = int(time.time())
        report[name] = status
        if not preview:
            vault.job("pulse:" + call + ":" + name, status)
    return report


async def supervise(vault, call, stop):
    from .continuous import scheduled

    while not stop.is_set():
        try:
            await asyncio.to_thread(scheduled, vault, call)
        except (KeyError, ValueError, OSError) as error:
            logging.getLogger(__name__).warning(
                "History scan unavailable (%s). Check consent and TWIN_SYNC_CALL.",
                type(error).__name__,
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=900)
        except TimeoutError:
            continue


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("call")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    if not any(sources().values()):
        parser.error("Configure Gmail, TWIN_IMPORT_DIR or TWIN_HUBSPOT_TOKEN")
    vault = open_room().vault
    while True:
        print(
            datetime.now(UTC).isoformat(),
            cycle(vault, args.call, args.preview),
            flush=True,
        )
        if not args.watch:
            break
        time.sleep(900)
