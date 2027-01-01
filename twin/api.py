import asyncio
import hashlib
import hmac
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .advisor import consult, reply
from .analysis import arena, scenarios
from .runtime import open_room
from .store import Conflict, canonical
from .workflows import enqueue

Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=140)
]
Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class New(Model):
    name: Short
    identity: Short
    campaign: Short


class Event(Model):
    nonce: Short = Field(default_factory=lambda: uuid.uuid4().hex)


class Turn(Event):
    speaker: Literal["operator", "counterparty", "assistant"]
    text: Text


class Consent(Event):
    basis: Short


class Mode(Event):
    mode: Literal["autonomous", "copilot"]


class Close(Event):
    outcome: Literal["won", "lost", "follow-up", "completed", "revoked"]


class Offer(Event):
    amount: Decimal = Field(gt=0, le=10**12, max_digits=15, decimal_places=2)
    currency: Literal["USD", "CAD", "EUR", "GBP"] = "USD"
    scope: Short
    basis: Short


class Note(Event):
    text: Text


class Draft(Note):
    channel: Literal["crm", "email", "sms", "calendar", "agreement", "payment", "brief"]


class Batch(Model):
    lines: int = Field(ge=1, le=30)


class Price(Model):
    seats: int = Field(ge=1, le=100000)
    monthly_benefit: Decimal | None = Field(default=None, ge=0, le=10**12)


class Proposal(Price):
    months: int
    prepaid: bool


class Sim(Price):
    low: int = Field(gt=0)
    high: int = Field(gt=0)


class Query(Model):
    text: Text


def seed(room):
    if room.vault.job("sample-seeded"):
        return
    c = room.vault.create(
        "Meridian Studio",
        "demo-meridian",
        "Studio evaluation",
        "rehearsal",
        id="studio-intro",
    )
    room.vault.event(c, "consent", "consent", {"basis": "synthetic scenario"})
    room.turn(c, "intro", "operator", "What would your team like to cover today?")
    room.turn(c, "scope", "counterparty", "What does onboarding include?")
    room.vault.event(
        c,
        "scope-note",
        "commitment",
        {"text": "Confirm migration scope with the implementation lead."},
    )
    room.vault.job("sample-seeded", True)


def make_app(room=None, demo=True):
    room = room or open_room()
    vault = room.vault
    static = Path(__file__).parent / "static"

    rehearsals = set()

    @asynccontextmanager
    async def lifespan(app):
        if demo and room.knowledge.pack.get("sample"):
            await asyncio.to_thread(seed, room)
        stop = asyncio.Event()
        worker = None
        if target := os.getenv("TWIN_SYNC_CALL"):
            from integrations.pulse import supervise

            worker = asyncio.create_task(supervise(vault, target, stop))
        try:
            yield
        finally:
            stop.set()
            if worker:
                await worker
            await asyncio.gather(*list(rehearsals), return_exceptions=True)

    app = FastAPI(title="Twin / session room", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=static), name="static")
    from .overview import overview

    @app.post("/hooks/history")
    def receive_history(request: Request):
        from .intake import receive

        return receive(vault, request.state.history)

    @app.get("/api/overview")
    def dashboard(call: str | None = None):
        return overview(vault, call)

    @app.middleware("http")
    async def authorize(request, call_next):
        path = request.url.path
        token = os.environ.get("TWIN_OPERATOR_TOKEN")
        if path == "/hooks/history":
            from .intake import authenticate

            failure = await authenticate(request)
            if failure is not None:
                return failure
        elif path.startswith("/hooks/"):
            secret = os.environ.get("TWIN_VAPI_SECRET")
            if not secret or not hmac.compare_digest(
                request.headers.get("x-twin-token", "").encode(), secret.encode()
            ):
                return JSONResponse({"detail": "Invalid provider credential"}, 401)
        elif path.startswith("/api/"):
            loop = ("localhost", "127.0.0.1", "::1")
            local = (
                request.client
                and request.client.host in loop
                and request.url.hostname in loop
            )
            if (
                request.method != "GET"
                and request.headers.get("origin")
                and urlsplit(request.headers["origin"]).netloc != request.url.netloc
            ):
                return JSONResponse({"detail": "Cross-origin operation rejected"}, 403)
            if token:
                if not hmac.compare_digest(
                    request.headers.get("authorization", "").encode(),
                    ("Bearer " + token).encode(),
                ):
                    return JSONResponse({"detail": "Enter the operator token"}, 401)
            elif not local:
                return JSONResponse(
                    {"detail": "Set TWIN_OPERATOR_TOKEN for remote access"}, 403
                )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(Conflict)
    async def conflict(req, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        return JSONResponse({"detail": str(exc)}, 422)

    @app.exception_handler(KeyError)
    async def missing(req, exc):
        return JSONResponse({"detail": str(exc)}, 404)

    @app.get("/")
    def home():
        return FileResponse(static / "index.html")

    @app.get("/api/state")
    def state():
        with vault.db() as db:
            total, active = db.execute(
                "SELECT COUNT(*), COUNT(*) FILTER (WHERE status='active') FROM calls"
            ).fetchone()
            revision = db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[
                0
            ]
        return {
            "calls": vault.list(),
            "revision": revision,
            "total": total,
            "active": active,
            "terms_months": [
                t["months"] for t in room.knowledge.pack["pricing"]["terms"]
            ],
            "domain": room.knowledge.pack["name"],
            "sample": room.knowledge.pack.get("sample", False),
            "champion": vault.job("champion"),
        }

    @app.get("/api/calls/{id}/stakeholder/{role}")
    def stakeholder_brief(id: str, role: str):
        from .briefing import stakeholder

        return stakeholder(room, id, role)

    @app.get("/api/calls/{id}/dossier")
    def citations(id: str, q: str = ""):
        from .sources import dossier, retrieve

        c = vault.detail(id)
        return retrieve(vault, c["campaign"], q) if q else dossier(vault, c["campaign"])

    @app.post("/api/queue-test")
    async def queue_test():
        from integrations.queues import local

        return await local(vault)

    @app.get("/api/domain")
    def domain():
        return room.knowledge.pack

    @app.post("/api/search")
    def search(q: Query):
        return room.knowledge.search(q.text)

    @app.post("/api/calls", status_code=201)
    def new(data: New):
        return {"id": vault.create(data.name, data.identity, data.campaign)}

    @app.get("/api/calls/{id}")
    def detail(id: str):
        c = vault.detail(id)
        latest = {}
        changes = []
        for e in reversed(c["offers"]):
            d = e["data"]
            k = (e["call"], d["currency"], d["scope"].strip().casefold())
            if k in latest and Decimal(latest[k]["data"]["amount"]) != Decimal(
                d["amount"]
            ):
                changes.append({"previous": latest[k], "current": e})
            latest[k] = e
        c["current_offers"] = sorted(
            latest.values(),
            key=lambda e: (
                e["data"]["currency"],
                e["data"]["scope"],
                Decimal(e["data"]["amount"]),
            ),
        )
        c["changes"] = changes
        return c

    @app.get("/sdk/livekit-client.esm.mjs")
    def audio_client():
        file = Path("node_modules/livekit-client/dist/livekit-client.esm.mjs")
        if not file.is_file():
            raise HTTPException(503, "Install the operator audio client with npm ci")
        return FileResponse(file, media_type="text/javascript")

    @app.post("/api/calls/{id}/join")
    def operator_join(id: str):
        from datetime import timedelta

        bridge = vault.job("bridge:" + id)
        c = vault.detail(id)
        if c["status"] != "active" or c["transport"] != "livekit" or not bridge:
            raise Conflict("An active LiveKit room is required")
        from livekit import api

        grant = api.VideoGrants(
            room_join=True,
            room=bridge["room"],
            can_publish_sources=["microphone"],
            can_publish_data=False,
        )
        token = (
            api.AccessToken()
            .with_identity("twin-operator")
            .with_name("Operator")
            .with_grants(grant)
            .with_ttl(timedelta(minutes=10))
        )
        return {"url": os.environ["LIVEKIT_URL"], "token": token.to_jwt()}

    @app.get("/api/calls/{id}/brief", response_class=PlainTextResponse)
    def brief(id: str):
        return room.brief(id)

    @app.post("/api/calls/{id}/consent")
    def consent(id: str, data: Consent):
        if vault.detail(id)["transport"] not in ("internal", "rehearsal"):
            raise Conflict("Provider owns the consent event for this call")
        vault.event(id, data.nonce, "consent", {"basis": data.basis})
        return {"status": "active"}

    @app.post("/api/calls/{id}/mode")
    def mode(id: str, data: Mode):
        if vault.detail(id)["transport"] == "vapi":
            raise Conflict("Use the Vapi call monitor for live takeover")
        vault.event(id, data.nonce, "mode", {"mode": data.mode})
        return {"mode": data.mode}

    @app.post("/api/calls/{id}/end")
    def end(id: str, data: Close):
        vault.event(
            id,
            data.nonce,
            "revoke" if data.outcome == "revoked" else "end",
            {"outcome": data.outcome},
        )
        return {"status": "ended"}

    @app.post("/api/calls/{id}/turn")
    async def turn(id: str, data: Turn):
        return await consult(room, id, data.nonce, data.speaker, data.text)

    @app.post("/api/calls/{id}/partial")
    def partial(id: str, data: Query):
        return room.lookup(id, data.text)

    @app.post("/api/calls/{id}/offer")
    def offer(id: str, data: Offer):
        vault.event(
            id, data.nonce, "offer", data.model_dump(mode="json", exclude={"nonce"})
        )
        return {"saved": True}

    @app.post("/api/calls/{id}/commitment")
    def note(id: str, data: Note):
        vault.event(id, data.nonce, "commitment", {"text": data.text})
        return {"saved": True}

    @app.post("/api/calls/{id}/draft")
    def draft(id: str, data: Draft):
        return enqueue(vault, id, data.channel, data.text, data.nonce)

    @app.post("/api/rehearsals", status_code=202)
    async def launch_rehearsal(data: Batch):
        if len(rehearsals) >= 3:
            raise HTTPException(429, "Three rehearsal groups are already running")
        ready = asyncio.get_running_loop().create_future()

        def opened(call):
            if not ready.done():
                ready.set_result(call)

        async def group():
            try:
                await room.rehearse(data.lines, opened, interval=2.5)
            except Exception as exc:
                if not ready.done():
                    ready.set_exception(exc)
                else:
                    import logging

                    logging.getLogger(__name__).exception("Rehearsal failed")

        task = asyncio.create_task(group())
        rehearsals.add(task)
        task.add_done_callback(rehearsals.discard)
        return {"first_call": await ready, "lines": data.lines}

    @app.post("/api/rehearse")
    async def rehearsal(data: Batch):
        return {"calls": await room.rehearse(data.lines)}

    @app.post("/api/terms")
    def terms(data: Price):
        return room.knowledge.terms(data.seats, data.monthly_benefit)

    @app.post("/api/calls/{id}/proposal")
    def pdf(id: str, data: Proposal):
        from .proposals import proposal

        content = proposal(
            room, id, data.seats, data.months, data.prepaid, data.monthly_benefit
        )
        return Response(
            content,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="proposal.pdf"'},
        )

    @app.post("/api/scenarios")
    def simulate(data: Sim):
        return scenarios(terms(data), data.low, data.high)

    @app.post("/api/arena")
    def replay():
        return arena(vault)

    @app.get("/api/vault")
    def verify():
        return vault.verify()

    @app.get("/api/calls/{id}/feed")
    async def feed(id: str, request: Request, after: int = 0):
        vault.detail(id)

        async def stream():
            nonlocal after
            heartbeat = 0.0
            while not await request.is_disconnected():

                def read(cursor):
                    with vault.db() as db:
                        return [
                            dict(r)
                            for r in db.execute(
                                "SELECT seq,at,kind,data FROM events WHERE call=? AND seq>? ORDER BY seq LIMIT 100",
                                (id, cursor),
                            )
                        ]

                events = await asyncio.to_thread(read, after)
                for e in events:
                    after = e["seq"]
                    e["data"] = json.loads(e["data"])
                    yield f"id: {after}\ndata: {canonical(e)}\n\n"
                if not events and time.monotonic() - heartbeat >= 15:
                    heartbeat = time.monotonic()
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.08)

        return StreamingResponse(stream(), media_type="text/event-stream")

    def provider(id):
        c = vault.detail(id)
        if c["transport"] != "vapi":
            raise HTTPException(403, "Provider call mismatch")
        return c

    @app.post("/hooks/vapi/{id}/chat/completions")
    async def completion(id: str, body: dict):
        c = provider(id)
        turns = body.get("messages", [])
        if not isinstance(turns, list) or not turns or not isinstance(turns[-1], dict):
            raise ValueError("Expected conversation messages")
        t = turns[-1]
        if (
            t.get("role") != "user"
            or not isinstance(t.get("content"), str)
            or not 0 < len(t["content"]) <= 4000
        ):
            raise ValueError("Expected a final user utterance")
        nonce = hashlib.sha256(canonical(turns).encode()).hexdigest()
        if c["status"] != "active":
            answer = "The session has ended. Goodbye."
        elif t["content"].strip().casefold().rstrip(".!?") in {
            "stop",
            "stop calling me",
            "please end the call",
            "revoke consent",
        }:
            vault.event(id, nonce, "revoke", {"outcome": "revoked"})
            answer = "Understood. Goodbye."
        else:
            result = await consult(room, id, nonce, "counterparty", t["content"])
            answer = reply(room, result)
        base = {
            "id": "chatcmpl-" + nonce[:14],
            "model": "twin",
            "created": int(time.time()),
        }
        if body.get("stream"):

            def chunks():
                for delta, stop in [
                    ({"role": "assistant", "content": answer}, None),
                    ({}, "stop"),
                ]:
                    chunk = {
                        **base,
                        "object": "chat.completion.chunk",
                        "choices": [
                            {"index": 0, "delta": delta, "finish_reason": stop}
                        ],
                    }
                    yield "data: " + canonical(chunk) + "\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(chunks(), media_type="text/event-stream")
        return {
            **base,
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": answer},
                    "finish_reason": "stop",
                }
            ],
        }

    @app.post("/hooks/vapi/{id}/events")
    def provider_event(id: str, body: dict):
        c = provider(id)
        msg = body.get("message", {})
        if (
            msg.get("type") == "end-of-call-report" or msg.get("status") == "ended"
        ) and c["status"] != "ended":
            vault.event(id, "vapi-ended", "end", {"outcome": "completed"})
        return {"ok": True}

    from .desk import install

    install(app, room)
    from .personal import install_personal

    install_personal(app, room)
    from .learning import routes

    routes(app, room)
    return app
