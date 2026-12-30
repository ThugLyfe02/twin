"""Local event vault. Each command is one serialized, replay-safe SQLite transaction."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


def now():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def rows(cursor):
    return [dict(r) for r in cursor]


class Conflict(ValueError):
    pass


def private_key(directory):
    target = directory / "vault.key"
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
            file.write(secrets.token_bytes(32))
        try:
            os.link(file.name, target)
        except FileExistsError:
            pass
        finally:
            os.unlink(file.name)
    return target.read_bytes()


class Vault:
    def __init__(self, directory):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.key = private_key(folder)
        self.path = folder / "room.sqlite3"
        self.cipher_key = os.environ.get("TWIN_SQLCIPHER_KEY")
        self.driver = sqlite3
        if self.cipher_key is not None:
            try:
                raw = bytes.fromhex(self.cipher_key)
            except ValueError:
                raise ValueError(
                    "TWIN_SQLCIPHER_KEY must be a 32-byte hexadecimal key"
                ) from None
            if len(raw) != 32:
                raise ValueError("TWIN_SQLCIPHER_KEY must be a 32-byte hexadecimal key")
            self.cipher_key = raw.hex()
            from sqlcipher3 import dbapi2

            self.driver = dbapi2
        from .sources import initialize

        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            initialize(db)
            db.executescript("""
              CREATE TABLE IF NOT EXISTS calls(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, contact TEXT NOT NULL, campaign TEXT NOT NULL,
                transport TEXT NOT NULL, status TEXT NOT NULL, mode TEXT NOT NULL, started TEXT NOT NULL,
                outcome TEXT, consent TEXT);
              CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY, call TEXT NOT NULL REFERENCES calls(id), nonce TEXT NOT NULL,
                at TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, digest TEXT NOT NULL,
                UNIQUE(call,nonce));
              CREATE INDEX IF NOT EXISTS event_call ON events(call,seq);
              CREATE INDEX IF NOT EXISTS call_contact ON calls(contact,campaign);
              CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, data TEXT NOT NULL);
            """)

    @contextmanager
    def db(self, write=False):
        db = self.driver.connect(self.path, timeout=15)
        db.row_factory = self.driver.Row
        try:
            if self.cipher_key:
                db.execute(f"""PRAGMA key = "x'{self.cipher_key}'" """)
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def digest(self, prev, call, nonce, at, kind, data):
        return hmac.new(
            self.key,
            canonical([prev, call, nonce, at, kind, data]).encode(),
            hashlib.sha256,
        ).hexdigest()

    def _append(self, db, call, nonce, kind, data):
        prev = db.execute(
            "SELECT digest FROM events WHERE call=? ORDER BY seq DESC LIMIT 1", (call,)
        ).fetchone()
        at = now()
        signature = self.digest(prev[0] if prev else "", call, nonce, at, kind, data)
        db.execute(
            "INSERT INTO events(call,nonce,at,kind,data,digest) VALUES(?,?,?,?,?,?)",
            (call, nonce, at, kind, canonical(data), signature),
        )

    def create(self, name, identity, campaign, transport="internal", id=None):
        call = id or uuid.uuid4().hex
        contact = hmac.new(
            self.key, identity.strip().casefold().encode(), hashlib.sha256
        ).hexdigest()
        with self.db(True) as db:
            prior = db.execute("SELECT * FROM calls WHERE id=?", (call,)).fetchone()
            if prior:
                if (prior["contact"], prior["campaign"], prior["transport"]) != (
                    contact,
                    campaign,
                    transport,
                ):
                    raise Conflict("Call identity mismatch")
                return call
            db.execute(
                "INSERT INTO calls VALUES(?,?,?,?,?,'waiting','copilot',?,NULL,NULL)",
                (call, name, contact, campaign, transport, now()),
            )
            self._append(
                db, call, "created", "created", {"name": name, "transport": transport}
            )
        return call

    def _get(self, db, call):
        row = db.execute("SELECT * FROM calls WHERE id=?", (call,)).fetchone()
        if not row:
            raise KeyError("Unknown call")
        return dict(row)

    def event(self, call, nonce, kind, data):
        with self.db(True) as db:
            c = self._get(db, call)
            prior = db.execute(
                "SELECT kind,data FROM events WHERE call=? AND nonce=?", (call, nonce)
            ).fetchone()
            if prior:
                if prior[0] != kind or prior[1] != canonical(data):
                    raise Conflict("Event ID already used for different content")
                return
            if c["status"] == "ended":
                raise Conflict("Call has ended")
            if kind == "consent":
                if c["status"] != "waiting":
                    raise Conflict("Consent already recorded")
                db.execute(
                    "UPDATE calls SET status='active',consent=? WHERE id=?",
                    (data["basis"], call),
                )
            elif kind in ("end", "revoke"):
                db.execute(
                    "UPDATE calls SET status='ended',outcome=? WHERE id=?",
                    (data.get("outcome", "revoked"), call),
                )
            elif c["status"] != "active":
                raise Conflict("Capture requires affirmative consent")
            elif kind == "mode":
                db.execute("UPDATE calls SET mode=? WHERE id=?", (data["mode"], call))
            self._append(db, call, nonce, kind, data)
            if kind == "turn" and data.get("offer"):
                self._append(
                    db,
                    call,
                    "quote:" + nonce,
                    "offer",
                    {**data["offer"], "transcript_id": nonce},
                )
            if kind == "end" and c["consent"]:
                from .workflows import close_drafts

                close_drafts(self, db, c, data["outcome"])

    def list(self):
        with self.db() as db:
            return rows(
                db.execute(
                    "SELECT id,name,campaign,transport,status,mode,started,outcome FROM calls ORDER BY started DESC,rowid DESC LIMIT 200"
                )
            )

    def detail(self, call):
        with self.db() as db:
            db.execute("BEGIN")
            c = self._get(db, call)
            events = rows(
                db.execute(
                    "SELECT seq,at,kind,data FROM events WHERE call=? ORDER BY seq",
                    (call,),
                )
            )
            recall = (
                rows(
                    db.execute(
                        """SELECT e.call,e.at,e.kind,e.data FROM events e JOIN calls old ON old.id=e.call
                WHERE old.contact=? AND old.campaign=? AND old.transport=? AND old.id!=? AND e.kind IN ('commitment','offer')
                AND COALESCE(old.outcome,'')!='revoked' ORDER BY e.seq DESC LIMIT 12""",
                        (c["contact"], c["campaign"], c["transport"], call),
                    )
                )
                if c["consent"] and c["outcome"] != "revoked"
                else []
            )
            offers = (
                rows(
                    db.execute(
                        """SELECT e.call,e.at,e.seq,e.data,c.name FROM events e JOIN calls c ON c.id=e.call
                WHERE c.campaign=? AND c.transport=? AND e.kind='offer' AND COALESCE(c.outcome,'')!='revoked'
                ORDER BY e.seq DESC""",
                        (c["campaign"], c["transport"]),
                    )
                )
                if c["consent"] and c["outcome"] != "revoked"
                else []
            )
        for item in events + recall + offers:
            item["data"] = json.loads(item["data"])
        del c["contact"]
        return dict(c, events=events, recall=recall, offers=offers)

    def verify(self):
        with self.db() as db:
            heads = {}
            count = 0
            for r in db.execute("SELECT * FROM events ORDER BY seq"):
                check = self.digest(
                    heads.get(r["call"], ""),
                    r["call"],
                    r["nonce"],
                    r["at"],
                    r["kind"],
                    json.loads(r["data"]),
                )
                if not hmac.compare_digest(r["digest"], check):
                    raise ValueError(f"Signature mismatch at event {r['seq']}")
                heads[r["call"]] = check
                count += 1
            return {"calls": len(heads), "events": count, "verified": True}

    def job(self, key, data=None):
        with self.db(data is not None) as db:
            if data is not None:
                db.execute(
                    "INSERT INTO jobs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                    (key, canonical(data)),
                )
            row = db.execute("SELECT data FROM jobs WHERE id=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None
