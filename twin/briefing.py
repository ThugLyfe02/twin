"""Role-specific handoffs assembled only from recorded commitments and reviewed sources."""

from decimal import Decimal


def stakeholder(room, call, role):
    c = room.vault.detail(call)
    if not c["consent"] or c["outcome"] == "revoked":
        raise ValueError(
            "This session needs active consent or a completed consented call"
        )
    facts = []
    if role == "finance":
        latest = {}
        for e in reversed(c["offers"]):
            d = e["data"]
            latest[(e["call"], d["currency"], d["scope"].strip().casefold())] = e
        for e in sorted(latest.values(), key=lambda e: Decimal(e["data"]["amount"]))[
            :5
        ]:
            d = e["data"]
            facts.append(
                {
                    "text": f"{e['name']} quoted {d['currency']} {d['amount']} for {d['scope']}.",
                    "source": f"{e['call']} / event {e['seq']} / {e['at']}",
                }
            )
        if not facts:
            policy = room.knowledge.pack["pricing"]["source"]
            c0 = next(x for x in room.knowledge.chunks if x["id"] == policy)
            facts.append({"text": c0["text"], "source": c0["id"]})
    elif role == "implementation":
        for e in c["events"]:
            if e["kind"] == "commitment":
                facts.append(
                    {
                        "text": e["data"]["text"],
                        "source": f"event {e['seq']} / {e['at']}",
                    }
                )
    elif role == "review":
        for e in c["events"]:
            if (
                e["kind"] == "turn"
                and e["data"]["evidence"]["status"] == "VERIFY"
                and e["data"]["speaker"] == "counterparty"
            ):
                facts.append(
                    {
                        "text": "Open question: " + e["data"]["text"],
                        "source": f"event {e['seq']} / {e['at']}",
                    }
                )
    else:
        raise ValueError("Choose finance, implementation or review")
    return {
        "role": role,
        "session": c["name"],
        "facts": facts[-8:],
        "sample": room.knowledge.pack.get("sample", False),
    }
