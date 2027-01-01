"""Read a bounded Gmail Sent query using an operator-supplied Gmail read-only OAuth grant."""

import argparse
import base64
import json
import os
import time

import httpx

from twin.learning import ingest, parse_mail
from twin.runtime import open_room

BASE = "https://gmail.googleapis.com/gmail/v1/users/me"


def gmail_rows(client, query, limit, known=None):
    profile = client.get(BASE + "/profile").raise_for_status().json()
    params = {"labelIds": "SENT", "q": query, "maxResults": min(100, limit)}
    seen = set()
    while len(seen) < limit:
        page = client.get(BASE + "/messages", params=params).raise_for_status().json()
        for ref in page.get("messages", []):
            if ref["id"] in seen:
                continue
            seen.add(ref["id"])
            if known and known(ref["id"]):
                if len(seen) >= limit:
                    return
                continue
            msg = (
                client.get(BASE + "/messages/" + ref["id"], params={"format": "raw"})
                .raise_for_status()
                .json()
            )
            if "SENT" in msg["labelIds"] and "DRAFT" not in msg["labelIds"]:
                row = parse_mail(
                    base64.urlsafe_b64decode(msg["raw"] + "==="),
                    profile["emailAddress"],
                )
                if row:
                    row.update(id=msg["id"], deal=msg["threadId"])
                    yield row
            if len(seen) >= limit:
                return
        if not page.get("nextPageToken"):
            return
        params["pageToken"] = page["nextPageToken"]


def token():
    if os.getenv("TWIN_GMAIL_REFRESH_TOKEN"):
        response = httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": os.environ["TWIN_GMAIL_REFRESH_TOKEN"],
                "client_id": os.environ["TWIN_GMAIL_CLIENT_ID"],
                "client_secret": os.environ["TWIN_GMAIL_CLIENT_SECRET"],
            },
            timeout=20,
        )
        return response.raise_for_status().json()["access_token"]
    return os.environ["TWIN_GMAIL_ACCESS_TOKEN"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("call")
    parser.add_argument(
        "--query",
        default="-to:me -subject:fwd {proposal discount quote pricing agreement contract}",
    )
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("Select 1–1000 messages")
    vault = open_room().vault
    while True:
        try:
            with httpx.Client(
                timeout=20, headers={"Authorization": "Bearer " + token()}
            ) as client:
                result = ingest(
                    vault,
                    args.call,
                    gmail_rows(client, args.query, args.limit),
                    args.preview,
                )
            print(json.dumps(result), flush=True)
        except httpx.HTTPError as error:
            if not args.watch:
                raise SystemExit(
                    "Gmail request failed: " + type(error).__name__
                ) from None
            print("Gmail sync unavailable. Retrying next interval.", flush=True)
        if not args.watch:
            break
        time.sleep(900)


if __name__ == "__main__":
    main()
