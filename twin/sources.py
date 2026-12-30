"""Campaign-scoped document chunks for read-through evidence and pre-call dossiers."""

import hashlib
import re

from .store import now


def initialize(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS sources(
        rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, campaign TEXT NOT NULL, title TEXT NOT NULL,
        locator TEXT NOT NULL, captured TEXT NOT NULL, body TEXT NOT NULL);
      CREATE VIRTUAL TABLE IF NOT EXISTS source_search USING fts5(body,content='sources',content_rowid='rowid');
      CREATE TRIGGER IF NOT EXISTS source_insert AFTER INSERT ON sources BEGIN
        INSERT INTO source_search(rowid,body) VALUES(new.rowid,new.body);
      END;
    """)


def ingest(vault, campaign, title, locator, body):
    if not all(x.strip() for x in (campaign, title, locator, body)):
        raise ValueError(
            "A campaign, title, locator and non-empty document are required"
        )
    if len(body) > 5_000_000:
        raise ValueError("Split documents larger than five million characters")
    tokens = re.findall(r"\S+", body)
    ids = []
    with vault.db(True) as db:
        for i in range(0, len(tokens), 180):
            chunk = " ".join(tokens[i : i + 220])
            id = (
                "ref-"
                + hashlib.sha256(
                    "\x00".join((campaign, title, locator, str(i), chunk)).encode()
                ).hexdigest()[:20]
            )
            db.execute(
                "INSERT OR IGNORE INTO sources(id,campaign,title,locator,captured,body) VALUES(?,?,?,?,?,?)",
                (id, campaign, title, locator, now(), chunk),
            )
            ids.append(id)
    return ids


def retrieve(vault, campaign, query, limit=4):
    tokens = re.findall(r"[\w]+", query.casefold())
    terms = ['"' + t + '"' for t in dict.fromkeys(tokens) if len(t) > 2][:24]
    with vault.db() as db:
        if not terms:
            return []
        return [
            dict(r)
            for r in db.execute(
                """SELECT s.id,s.title,s.locator,s.captured,s.body
         FROM source_search JOIN sources s ON s.rowid=source_search.rowid
         WHERE source_search MATCH ? AND s.campaign=? ORDER BY bm25(source_search),s.rowid DESC LIMIT ?""",
                (" OR ".join(terms), campaign, limit),
            )
        ]


def dossier(vault, campaign):
    with vault.db() as db:
        return [
            dict(r)
            for r in db.execute(
                """SELECT id,title,locator,captured,body FROM sources
            WHERE campaign=? ORDER BY rowid DESC LIMIT 30""",
                (campaign,),
            )
        ]
