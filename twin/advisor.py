"""Two optional model calls select from reviewed actions. Generated prose never becomes a claim."""

import asyncio
import json
import os

import httpx

from .personal import memory, proposal_cue, recommend
from .runtime import spoken_reply
from .store import Conflict

QUESTIONS = {
    "scope": "Which scope and delivery requirements should we compare?",
    "timing": "When do you need a decision, and who should be involved?",
    "evidence": "Which specification would you like me to verify?",
    "terms": "Which seat count, term and billing period should I use?",
}


async def consult(room, call, nonce, speaker, text, metrics=None):
    result = await asyncio.to_thread(room.turn, call, nonce, speaker, text)
    if speaker != "counterparty":
        return result
    existing = await asyncio.to_thread(room.vault.job, "advice:" + call + ":" + nonce)
    if existing:
        return {**result, "advice": existing}
    url = os.getenv("TWIN_REASONER_URL")
    choice = "evidence"
    review = "allow" if result["evidence"]["status"] == "CITED" else "verify"
    backend = "local rules"
    if url:
        headers = {"Authorization": "Bearer " + os.environ.get("TWIN_REASONER_KEY", "")}
        async with httpx.AsyncClient(
            timeout=float(os.getenv("TWIN_REASONER_TIMEOUT", "1.5")), headers=headers
        ) as client:

            async def vote(instruction, allowed):
                body = {
                    "model": os.environ["TWIN_REASONER_MODEL"],
                    "temperature": 0,
                    "max_tokens": 10,
                    "messages": [
                        {
                            "role": "system",
                            "content": instruction
                            + " Return exactly one token from "
                            + ", ".join(allowed),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "utterance": text,
                                    "source": result["evidence"]["answer"],
                                }
                            ),
                        },
                    ],
                }
                r = await client.post(url.rstrip("/") + "/chat/completions", json=body)
                r.raise_for_status()
                answer = r.json()["choices"][0]["message"]["content"].strip().casefold()
                if answer not in allowed:
                    raise ValueError("Unrecognized vote")
                return answer

            try:
                choice, review = await asyncio.gather(
                    vote("Choose the most relevant next question.", list(QUESTIONS)),
                    vote(
                        "Does the supplied source directly answer the entire question?",
                        ["allow", "verify"],
                    ),
                )
                backend = "strategist + critic"
            except (
                httpx.HTTPError,
                KeyError,
                IndexError,
                ValueError,
                TypeError,
                AttributeError,
            ):
                review = "verify"
                backend = "verification fallback"
    status = (
        "CITED"
        if review == "allow" and result["evidence"]["status"] == "CITED"
        else "VERIFY"
    )
    advice = {"status": status, "question": QUESTIONS[choice], "backend": backend}
    if metrics:
        advice["audio"] = metrics
    # Persist once, and use the winner when a provider retries concurrently.
    with room.vault.db(True) as db:
        if room.vault._get(db, call)["status"] != "active":
            raise Conflict("Call has ended")
        context = memory(db, room.vault._get(db, call))
        if context["policy"]["mode"] != "paused":
            advice["personal"] = recommend(context, text)
            if backend == "local rules":
                proposal_cue(room, context, text, advice["personal"])
        advice["turn_nonce"] = nonce
        key = "advice:" + call + ":" + nonce
        inserted = db.execute(
            "INSERT OR IGNORE INTO jobs VALUES(?,?)", (key, json.dumps(advice))
        ).rowcount
        if inserted:
            room.vault._append(db, call, "advice:" + nonce, "advice", advice)
        else:
            advice = json.loads(
                db.execute("SELECT data FROM jobs WHERE id=?", (key,)).fetchone()[0]
            )
    return {**result, "advice": advice}


def reply(room, turn):
    advice = turn.get("advice")
    if (
        advice
        and (choice := advice.get("personal"))
        and choice["mode"] == "active"
        and advice["status"] == "VERIFY"
    ):
        if choice.get("offer"):
            return choice["line"]
        return "I need to verify that. " + choice["line"]
    if advice and advice["status"] == "VERIFY" and advice["backend"] != "local rules":
        return "I need to verify that. " + advice["question"]
    return spoken_reply(room, turn)


def delivered(room, call, turn):
    advice = turn.get("advice", {})
    choice = advice.get("personal")
    if choice and choice["mode"] == "active" and advice["status"] == "VERIFY":
        room.vault.event(
            call,
            "used:" + advice["turn_nonce"],
            "strategy_used",
            {k: choice[k] for k in ("topic", "action", "version")},
        )
