import os

from .engine import Room
from .knowledge import DEFAULT_PACK, Knowledge
from .store import Vault


def open_room():
    return Room(
        Vault(os.getenv("TWIN_DATA", "var")),
        Knowledge(os.getenv("TWIN_DOMAIN", DEFAULT_PACK)),
    )


def spoken_reply(room, turn):
    evidence = turn["evidence"]
    if evidence["status"] == "CITED":
        qualifier = (
            "In the example handbook, "
            if room.knowledge.pack.get("sample")
            and evidence.get("origin") != "campaign quote"
            else ""
        )
        return qualifier + evidence["answer"]
    champion = room.vault.job("champion")
    return "I need to verify that. " + (
        champion["directive"]
        if champion
        else turn.get("question", "Which outcome matters most to you?")
    )
