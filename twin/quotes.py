"""Narrow, explicit spoken quotations and like-for-like comparison."""

import re
from decimal import Decimal

AMOUNT = r"(?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*|0)(?:\.\d{1,2})?"
OFFER = re.compile(
    rf"(?:we (?:can )?quote|our quote is|i (?:can )?quote) (USD|CAD|EUR|GBP) ({AMOUNT}) for ([^?!\n]{{1,140}}?)[.]?",
    re.IGNORECASE,
)
REQUEST = re.compile(
    r"what is the lowest (USD|CAD|EUR|GBP) quote for ([^?!\n]{1,140}?)[?]?",
    re.IGNORECASE,
)


def quoted(text):
    match = OFFER.fullmatch(text.strip())
    if not match:
        return None
    currency, value, scope = match.groups()
    amount = Decimal(value.replace(",", ""))
    if not 0 < amount <= 10**12:
        return None
    return {
        "amount": str(amount),
        "currency": currency.upper(),
        "scope": scope,
        "basis": "explicit transcript quote",
    }


def comparison(vault, call, text, pack):
    query = REQUEST.fullmatch(text.strip())
    if not query:
        return None
    currency, scope = query.groups()
    events = vault.detail(call)["offers"]
    latest = {}
    for e in events:
        d = e["data"]
        if (d["currency"], d["scope"].strip().casefold()) == (
            currency.upper(),
            scope.strip().casefold(),
        ):
            latest.setdefault(e["call"], e)
    if not latest:
        return None
    best = min(latest.values(), key=lambda e: Decimal(e["data"]["amount"]))
    d = best["data"]
    answer = f"The lowest recorded comparable quote is {d['currency']} {d['amount']} for {d['scope']}."
    source = {
        "id": f"event-{best['seq']}",
        "title": "Recorded campaign quote",
        "locator": f"{best['call']} / {best['at']}",
        "text": answer,
    }
    return {
        "status": "CITED",
        "answer": answer,
        "sources": [source],
        "pack": pack,
        "origin": "campaign quote",
    }
