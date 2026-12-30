"""Curated answers, provenance-preserving graph import and reproducible USD math."""

import json
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

DEFAULT_PACK = Path(__file__).resolve().parents[1] / "domain/subscription.json"
STOP = {
    "a",
    "an",
    "the",
    "and",
    "is",
    "are",
    "to",
    "in",
    "your",
    "we",
    "can",
    "what",
    "does",
    "how",
    "do",
    "i",
    "it",
    "of",
    "for",
}


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


class Knowledge:
    def __init__(self, path=DEFAULT_PACK):
        self.pack = json.loads(Path(path).read_text())
        from jsonschema import Draft202012Validator

        schema = json.loads(DEFAULT_PACK.with_name("schema.json").read_text())
        Draft202012Validator(schema).validate(self.pack)
        policy = self.pack["pricing"]
        if Decimal(policy["monthly_seat"]) <= 0 or any(
            t["discount_bps"] + policy["annual_prepay_bps"] >= 10000
            for t in policy["terms"]
        ):
            raise ValueError("Every permitted trade must have a positive unit price")
        months = [t["months"] for t in policy["terms"]]
        if len(months) != len(set(months)):
            raise ValueError("Term lengths must be unique")
        self.chunks = self.pack["chunks"]
        ids = {chunk["id"] for chunk in self.chunks}
        nodes = {e["id"] for e in self.pack["entities"]}
        if len(ids) != len(self.chunks) or self.pack["pricing"]["source"] not in ids:
            raise ValueError("Invalid source IDs in domain pack")
        for chunk in self.chunks:
            if {chunk["subject"], chunk["object"]} - nodes or not 0 <= chunk[
                "review"
            ] <= 1:
                raise ValueError("Invalid graph reference or review score")

    def search(self, query):
        query_words = words(query)
        tokens = set(query_words) - STOP
        ranked = []
        for c in self.chunks:
            exact = any(query_words == words(q) for q in c["questions"])
            overlap = len(
                tokens & set(words(" ".join([c["text"], c["title"], *c["questions"]])))
            )
            if exact or overlap:
                ranked.append((exact, overlap, c))
        ranked.sort(key=lambda r: r[:2], reverse=True)
        candidates = [r[2] for r in ranked[:3]]
        ok = bool(ranked and ranked[0][0] and ranked[0][2]["review"] >= 0.92)
        return {
            "status": "CITED" if ok else "VERIFY",
            "answer": candidates[0]["text"] if ok else None,
            "sources": candidates,
            "pack": self.pack["id"],
        }

    def kg(self):
        links = self.chunks
        return {
            "chunks": [
                {"content": c["text"], "source_id": c["id"], "file_path": c["locator"]}
                for c in links
            ],
            "entities": [
                {
                    "entity_name": e["id"],
                    "entity_type": e["type"],
                    "description": e["description"],
                    "source_id": next(
                        c["id"] for c in links if e["id"] in (c["subject"], c["object"])
                    ),
                }
                for e in self.pack["entities"]
            ],
            "relationships": [
                {
                    "src_id": c["subject"],
                    "tgt_id": c["object"],
                    "description": c["text"],
                    "keywords": c["relation"],
                    "source_id": c["id"],
                    "weight": 1.0,
                }
                for c in links
            ],
        }

    def terms(self, seats, monthly_benefit=None):
        policy = self.pack["pricing"]
        if type(seats) is not int or not policy["min_seats"] <= seats <= 100000:
            raise ValueError(f"Seat count must be {policy['min_seats']}–100000")

        def money(x):
            return x.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)

        benefit = Decimal(str(monthly_benefit)) if monthly_benefit is not None else None
        if benefit is not None and (
            not benefit.is_finite() or not 0 <= benefit <= 10**12
        ):
            raise ValueError("Monthly benefit must be finite and non-negative")
        rows = []
        for term in policy["terms"]:
            for prepaid in (False, True):
                bps = term["discount_bps"] + (
                    policy["annual_prepay_bps"] if prepaid else 0
                )
                unit = money(Decimal(policy["monthly_seat"]) * (10000 - bps) / 10000)
                annual = money(unit * seats * 12)
                rows.append(
                    {
                        "months": term["months"],
                        "prepaid": prepaid,
                        "discount_bps": bps,
                        "unit": str(unit),
                        "annual": str(annual),
                        "total": str(money(annual * term["months"] / 12)),
                        "roi_pct": None
                        if benefit is None
                        else str(money((benefit * 12 - annual) * 100 / annual)),
                    }
                )
        return {
            "rows": rows,
            "seats": seats,
            "currency": self.pack["currency"],
            "source": policy["source"],
            "pack": self.pack["id"],
            "assumed_monthly_benefit": None if benefit is None else str(benefit),
        }
