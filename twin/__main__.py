import argparse
import asyncio
import json
from pathlib import Path

from .analysis import arena
from .runtime import open_room
from .workflows import deliver


def main():
    p = argparse.ArgumentParser(prog="python -m twin")
    sub = p.add_subparsers(dest="cmd", required=True)
    server = sub.add_parser("serve")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", default=8765, type=int)
    batch = sub.add_parser("rehearse")
    batch.add_argument(
        "--lines", default=6, type=int, choices=range(1, 31), metavar="1..30"
    )
    review = sub.add_parser("arena")
    review.add_argument("--day", help="UTC YYYY-MM-DD")
    review.add_argument(
        "--export", type=Path, help="Obsidian-compatible brief directory"
    )
    night = sub.add_parser("nightwatch")
    night.add_argument("--utc-hour", type=int, choices=range(24), default=2)
    sub.add_parser("verify")
    sub.add_parser(
        "deliver", help="Deliver the next queued draft to the configured workflow"
    )
    args = p.parse_args()
    if args.cmd == "serve":
        import uvicorn

        uvicorn.run(
            "twin.api:make_app",
            factory=True,
            host=args.host,
            port=args.port,
            proxy_headers=False,
        )
        return
    room = open_room()
    if args.cmd == "nightwatch":
        from .nightly import watch

        asyncio.run(watch(room.vault, args.utc_hour))
        return
    if args.cmd == "rehearse":
        data = asyncio.run(room.rehearse(args.lines))
    elif args.cmd == "arena":
        data = arena(room.vault, args.day)
        if args.export:
            args.export.mkdir(parents=True, exist_ok=True, mode=0o700)
            with room.vault.db() as db:
                ids = [
                    r[0]
                    for r in db.execute(
                        """SELECT DISTINCT c.id FROM calls c JOIN events e ON c.id=e.call
                    WHERE c.status='ended' AND c.outcome!='revoked' AND e.kind='end' AND substr(e.at,1,10)=?""",
                        (data["day"],),
                    )
                ]
            for call in ids:
                (args.export / (call + ".md")).write_text(room.brief(call))
            data["exported"] = len(ids)
    elif args.cmd == "verify":
        data = room.vault.verify()
    else:
        data = asyncio.run(deliver(room.vault))
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
