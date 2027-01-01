"""Dedicated signed connector for a single configured history destination."""

import hmac
import json
import os
import time
from datetime import date

from fastapi.responses import JSONResponse

from .learning import ingest


async def authenticate(request):
    key = os.getenv("TWIN_HISTORY_SECRET", "")
    stamp = request.headers.get("x-twin-time", "")
    signature = request.headers.get("x-twin-signature", "")
    denied = JSONResponse({"detail": "History authentication failed"}, 401)
    if (
        len(key) < 32
        or key in (os.getenv("TWIN_OPERATOR_TOKEN"), os.getenv("TWIN_VAPI_SECRET"))
        or not stamp.isascii()
        or not stamp.isdecimal()
        or len(stamp) != 10
        or abs(time.time() - int(stamp)) > 300
    ):
        return denied
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1048576:
            return JSONResponse({"detail": "Split the history batch"}, 413)
        body.extend(chunk)
    expected = hmac.digest(key.encode(), stamp.encode() + b"." + body, "sha256").hex()
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return denied
    request.state.history = body
    return None


def receive(vault, body):
    target = os.getenv("TWIN_HISTORY_CALL") or os.getenv("TWIN_SYNC_CALL")
    if not target:
        raise ValueError("History destination unavailable")
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError("Invalid JSON") from None
    if not isinstance(payload, dict) or set(payload) != {"rows"}:
        raise ValueError("Expected a rows array")
    rows = payload["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError("Expected 1–500 records")
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k].strip()
            for k in ("deal", "date", "kind")
        ):
            raise ValueError("Missing deal, date or kind")
        try:
            date.fromisoformat(row["date"])
        except ValueError:
            raise ValueError("Invalid history date") from None
        if row["kind"] == "call" and (
            row.get("consented") is not True or row.get("speaker") != "owner"
        ):
            raise ValueError("Only consented owner excerpts are accepted")
        if row["kind"] not in ("call", "outcome"):
            raise ValueError("Use call or outcome")
    result = ingest(vault, target, rows)
    vault.job("intake:" + target, {"at": int(time.time()), "added": result["added"]})
    return result
