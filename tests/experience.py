"""Optional Chromium integration test. Uses a disposable data directory only."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import expect, sync_playwright

from twin.learning import ingest
from twin.store import Vault


def exercise(directory):
    vault = Vault(directory)
    target = vault.create("Synthetic", "test", "Benchmark")
    vault.event(target, "yes", "consent", {"basis": "synthetic"})
    rows = []
    for day in range(1, 21):
        for tactic, text in (
            ("hold", "We cannot reduce the price."),
            ("clarify", "Can you clarify the price?"),
        ):
            key = f"{day}-{tactic}"
            rows.extend(
                [
                    {
                        "kind": "email",
                        "id": key,
                        "deal": key,
                        "speaker": "owner",
                        "date": "2024-12-12",
                        "text": text,
                    },
                    {
                        "kind": "outcome",
                        "deal": key,
                        "date": f"2025-01-{day:02d}",
                        "outcome": "won" if tactic == "hold" else "lost",
                    },
                ]
            )
    ingest(vault, target, rows)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("TWIN_")
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "twin", "serve", "--port", str(port)],
        env={**env, "TWIN_DATA": directory},
        stdout=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(trust_env=False) as client:
            for _ in range(100):
                try:
                    client.get(origin).raise_for_status()
                    break
                except httpx.ConnectError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Test server unavailable")
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda event: errors.append(str(event)))
            page.goto(origin)
            panel = page.locator("#labBody")
            expect(panel).to_contain_text("Observed lead · hold")
            page.select_option("#labSource", "call")
            expect(panel).to_contain_text("0 distinct cases")
            page.select_option("#labSource", "email")
            expect(panel).to_contain_text("40 closed")
            with page.expect_download() as result:
                page.click("#labExport")
            assert "price,email,0,hold,20,0" in result.value.path().read_text()
            for width in (390, 768, 820, 1060, 1360):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth") == width
            page.click("#inspectMemory")
            expect(page.locator("#deskContent")).to_contain_text("80 active sources")
            assert not errors, errors
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        exercise(directory)
