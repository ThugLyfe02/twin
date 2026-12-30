"""Index selected operating documents or an explicitly supplied public source."""

import argparse
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from twin.runtime import open_room
from twin.sources import ingest

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--campaign", required=True)
    p.add_argument("--title", required=True)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--file", type=Path)
    src.add_argument("--url")
    a = p.parse_args()
    if a.url:
        if urlsplit(a.url).scheme != "https":
            p.error("Use an HTTPS source URL")
        response = httpx.post(
            "https://api.firecrawl.dev/v2/scrape",
            timeout=70,
            headers={"Authorization": "Bearer " + os.environ["FIRECRAWL_API_KEY"]},
            json={"url": a.url, "formats": ["markdown"], "onlyMainContent": True},
        )
        response.raise_for_status()
        body = response.json()["data"]["markdown"]
    elif a.file.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        body = "\n\n".join(
            page.extract_text() or "" for page in PdfReader(a.file).pages
        )
    else:
        body = a.file.read_text()
    ids = ingest(open_room().vault, a.campaign, a.title, a.url or str(a.file), body)
    print(f"Indexed {len(ids)} cited chunks in {a.campaign}")
