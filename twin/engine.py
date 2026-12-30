"""Turn processing and independent in-process rehearsal lines."""

import asyncio
import re
import uuid
from decimal import Decimal
from functools import lru_cache

from .quotes import comparison, quoted
from .store import Conflict


class Room:
    def __init__(self, vault, knowledge):
        self.vault = vault
        self.knowledge = knowledge
        self.aliases = {q for c in knowledge.chunks for q in c["questions"]}
        self.search = lru_cache(maxsize=512)(knowledge.search)

    def lookup(self, call, text):
        with self.vault.db() as db:
            if self.vault._get(db, call)["status"] != "active":
                raise Conflict("Capture requires an active, consented call")
        # Only public curated questions are cached; unfamiliar/private turns stay ephemeral.
        if text in self.aliases:
            return self.search(text)
        prefix = text.casefold().strip()
        candidates = sorted(
            q
            for q in self.aliases
            if len(prefix.split()) >= 3 and q.casefold().startswith(prefix)
        )[:8]
        for question in candidates:
            self.search(question)
        return {**self.knowledge.search(text), "prefetched": candidates}

    def turn(self, call, nonce, speaker, text):
        with self.vault.db() as db:
            c = self.vault._get(db, call)
            if c["status"] != "active":
                raise Conflict("Capture requires an active, consented call")
            previous = db.execute(
                "SELECT kind,data FROM events WHERE call=? AND nonce=?", (call, nonce)
            ).fetchone()
            if previous:
                import json

                payload = json.loads(previous["data"])
                if previous["kind"] != "turn" or (
                    payload["speaker"],
                    payload["text"],
                ) != (speaker, text):
                    raise Conflict("Event ID already used for different content")
                return payload
        found = (
            self.search(text) if text in self.aliases else self.knowledge.search(text)
        )
        found = comparison(self.vault, call, text, self.knowledge.pack["id"]) or found
        lower = text.casefold()
        if any(w in lower for w in ("rushed", "in a hurry", "only a minute")):
            question = "Which question should we answer first?"
            move = "Ask which single question they want answered first."
        elif any(w in lower for w in ("finance", "legal", "cfo", "stakeholder")):
            question = "Who reviews the terms, and what evidence do they need?"
            move = "Ask who reviews the terms and what evidence they need."
        elif any(w in lower for w in ("price", "cost", "quote", "budget", "term")):
            question = "Which scope, currency and billing period should we compare?"
            move = "Confirm scope, currency and billing period before comparing offers."
        elif any(w in lower for w in ("onboarding", "implementation", "migration")):
            move = "Confirm which migration tasks belong in the onboarding scope."
            question = "Which parts of the migration would you like included?"
        else:
            question = "Which outcome matters most to you?"
            move = "Ask which outcome would make this conversation worthwhile."
        result = {
            "speaker": speaker,
            "text": text,
            "evidence": found,
            "move": move,
            "question": question,
            "pause_seconds": 4
            if speaker in ("operator", "assistant")
            and re.search(r"\b(price|quote)\b", lower)
            else 0,
        }
        if speaker == "counterparty" and (offer := quoted(text)):
            result["offer"] = offer
        self.vault.event(call, nonce, "turn", result)
        return result

    def brief(self, call):
        c = self.vault.detail(call)
        turns = [e for e in c["events"] if e["kind"] == "turn"]
        notes = [e for e in c["events"] if e["kind"] == "commitment"]
        lines = [
            f"# {c['name']} — call brief",
            "",
            f"Session: {call}",
            f"Campaign: {c['campaign']}",
            f"Outcome: {c['outcome'] or c['status']}",
            "",
            "## Commitments",
        ]
        lines += [
            f"- {e['data']['text']} ({e['at']}, event {e['seq']})" for e in notes
        ] or ["No confirmed commitments."]
        lines += ["", "## Knowledge cards"]
        seen = set()
        for e in turns:
            evidence = e["data"]["evidence"]
            if evidence["status"] == "CITED":
                source = evidence["sources"][0]
                if source["id"] not in seen:
                    lines += [
                        f"- {e['data']['text']} → {source['text']} [{source['id']}, {source['locator']}]"
                    ]
                    seen.add(source["id"])
            else:
                lines += [f"- Verify: {e['data']['text']} (event {e['seq']})"]
        return "\n".join(lines) + "\n"

    async def rehearse(self, count, on_open=None, interval=0.3):
        campaign = "Studio sourcing · " + uuid.uuid4().hex[:6]

        async def actor(index):
            names = [
                "Meridian Studio",
                "Atlas Supply",
                "Fieldwork Co.",
                "Cedar Works",
                "North Pier",
                "Forma Group",
            ]
            name = names[index % len(names)] + (
                f" {index + 1}" if index >= len(names) else ""
            )
            create = self.vault.create
            call = await asyncio.to_thread(
                create, name, "fixture:" + str(index), campaign, "rehearsal"
            )

            async def emit(n, k, d):
                await asyncio.to_thread(self.vault.event, call, n, k, d)

            try:
                await emit("consent", "consent", {"basis": "synthetic scenario"})
                await emit("auto", "mode", {"mode": "autonomous"})
                if on_open:
                    on_open(call)
                for j, phrase in enumerate(
                    [
                        "What does onboarding include?",
                        "What is the price?",
                        "Finance needs the revised annual terms.",
                    ]
                ):
                    await asyncio.sleep(interval + index * 0.015)
                    await asyncio.to_thread(
                        self.turn, call, str(j), "counterparty", phrase
                    )
                    if j == 1:
                        await emit(
                            "quote",
                            "offer",
                            {
                                "amount": str(4200 + index * 75),
                                "currency": "USD",
                                "scope": "annual support / 10 seats",
                                "basis": "fixture quotation",
                            },
                        )
                snapshot = await asyncio.to_thread(self.vault.detail, call)
                matching = [
                    e
                    for e in snapshot["offers"]
                    if e["data"]["scope"] == "annual support / 10 seats"
                    and e["data"]["currency"] == "USD"
                ]
                if matching:
                    best = min(matching, key=lambda e: Decimal(e["data"]["amount"]))
                    await emit(
                        "benchmark",
                        "benchmark",
                        {
                            "amount": best["data"]["amount"],
                            "source_call": best["call"],
                            "source_event": best["seq"],
                            "scope": best["data"]["scope"],
                            "currency": "USD",
                        },
                    )
                await emit(
                    "next",
                    "commitment",
                    {"text": "Send finance a like-for-like annual comparison."},
                )
                await emit("end", "end", {"outcome": "follow-up"})
            except Conflict:
                return call
            return call

        return await asyncio.gather(*(actor(i) for i in range(count)))
