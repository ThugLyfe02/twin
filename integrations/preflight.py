"""Read-only checks for the first Vapi call. Never prints credential values."""

import asyncio
import os
from urllib.parse import quote, urlsplit

import httpx

REQUIRED = (
    "VAPI_API_KEY",
    "VAPI_PHONE_ID",
    "ELEVEN_API_KEY",
    "ELEVEN_VOICE_ID",
    "TWIN_PUBLIC_URL",
    "TWIN_VAPI_SECRET",
)


async def check():
    missing = [name for name in REQUIRED if not os.getenv(name)]
    if missing:
        print("Missing settings: " + ", ".join(missing))
        return False
    origin = urlsplit(os.environ["TWIN_PUBLIC_URL"])
    if origin.scheme != "https" or not origin.hostname or origin.username:
        print("TWIN_PUBLIC_URL needs a public HTTPS origin.")
        return False
    passed = True
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        checks = [
            (
                "Vapi originating number",
                "https://api.vapi.ai/phone-number/"
                + quote(os.environ["VAPI_PHONE_ID"], safe=""),
                {"Authorization": "Bearer " + os.environ["VAPI_API_KEY"]},
            ),
            (
                "ElevenLabs voice access",
                "https://api.elevenlabs.io/v1/voices/"
                + quote(os.environ["ELEVEN_VOICE_ID"], safe=""),
                {"xi-api-key": os.environ["ELEVEN_API_KEY"]},
            ),
            (
                "Authenticated callback",
                os.environ["TWIN_PUBLIC_URL"].rstrip("/")
                + "/hooks/vapi/preflight/events",
                {"X-Twin-Token": os.environ["TWIN_VAPI_SECRET"]},
            ),
        ]
        for label, url, headers in checks:
            try:
                if label == "Authenticated callback":
                    response = await client.post(
                        url, headers=headers, json={"message": {}}
                    )
                    ok = (
                        response.status_code == 404
                        and response.headers.get("content-type", "").startswith(
                            "application/json"
                        )
                        and "Unknown call" in response.text
                    )
                else:
                    response = await client.get(url, headers=headers)
                    ok = response.is_success
                print(
                    f"{label}: {'PASS' if ok else 'FAIL'} (HTTP {response.status_code})"
                )
                passed = passed and ok
            except httpx.HTTPError:
                print(f"{label}: connection failed")
                passed = False
    print(
        "Confirm ElevenLabs is connected in Vapi and the destination is your enrolled test phone."
    )
    return passed


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(check()) else 1)
