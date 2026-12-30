"""Race up to five internal PBX queues. A DTMF signal explicitly identifies the ready supervisor."""

import argparse
import asyncio
import json
import os
import re
import uuid
from pathlib import Path

from integrations.routes import E164
from twin.runtime import open_room


async def first_ready(lanes, probe, release, timeout):
    """Transfer ownership of the first confirmed lane; release all others, including failed attempts."""
    if not 1 <= len(lanes) <= 5:
        raise ValueError("A queue race needs one to five lines")
    tasks = {asyncio.create_task(probe(i, lane)): i for i, lane in enumerate(lanes)}
    winner = None
    failures = []
    pending = set(tasks)
    try:
        async with asyncio.timeout(timeout):
            while pending:
                done, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                for task in sorted(done, key=tasks.get):
                    error = task.exception()
                    if error:
                        failures.append(type(error).__name__)
                        continue
                    if task.result():
                        winner = tasks[task]
                        return winner
            raise RuntimeError("No supervisor confirmation: " + ", ".join(failures))
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(release(i) for i in range(len(lanes)) if i != winner))


async def local(vault):
    states = {}

    async def probe(i, delay):
        states[i] = "on hold"
        await asyncio.sleep(delay)
        states[i] = "supervisor confirmed"
        return True

    async def release(i):
        states[i] = "released"

    winner = await first_ready([0.35, 0.25, 0.1, 0.4, 0.3], probe, release, 2)
    result = {
        "transport": "synthetic PBX",
        "winner": winner + 1,
        "lines": {str(i + 1): s for i, s in states.items()},
        "brief": f"Line {winner + 1}. Supervisor ready.",
    }
    vault.job("queue:last", result)
    return result


async def live(manifest, vault):
    from datetime import timedelta

    import httpx
    from livekit import api, rtc

    lines = manifest["lines"]
    timeout = int(manifest.get("timeout_seconds", 7200))
    if not 1 <= timeout <= 7200 or not 1 <= len(lines) <= 5:
        raise ValueError(
            "Use 1–5 enrolled PBX lanes and a timeout of up to 7200 seconds"
        )
    for item in [*lines, manifest["operator"]]:
        if not E164.fullmatch(item["number"]) or not item.get("written_opt_in"):
            raise ValueError(
                "All endpoints must be enrolled with a written opt-in reference"
            )
        if not re.fullmatch(r"[0-9w*#]{0,25}", item.get("dtmf", "")):
            raise ValueError("Invalid DTMF routing sequence")
    prefix = "queue-" + uuid.uuid4().hex[:14]
    names = [f"{prefix}-{i + 1}" for i in range(len(lines))]
    monitors = {}
    operator_room = prefix + "-operator"
    trunk = os.environ["LIVEKIT_OUTBOUND_TRUNK"]
    url = os.environ["LIVEKIT_URL"]
    operator_connected = False
    async with api.LiveKitAPI() as lk:

        async def monitor(name):
            await lk.room.create_room(
                api.CreateRoomRequest(name=name, empty_timeout=30)
            )
            token = (
                api.AccessToken()
                .with_identity("queue-monitor")
                .with_grants(api.VideoGrants(room_join=True, room=name))
                .to_jwt()
            )
            client = rtc.Room()
            await client.connect(url, token, rtc.RoomOptions(auto_subscribe=False))
            return client

        async def drop(name):
            try:
                await lk.room.delete_room(api.DeleteRoomRequest(room=name))
            except api.TwirpError as e:
                if e.code != "not_found":
                    raise

        async def dial(name, item, identity):
            return await lk.sip.create_sip_participant(
                api.CreateSIPParticipantRequest(
                    sip_trunk_id=trunk,
                    sip_call_to=item["number"],
                    room_name=name,
                    participant_identity=identity,
                    dtmf=item.get("dtmf", ""),
                    wait_until_answered=True,
                    max_call_duration=timedelta(seconds=timeout + 90),
                )
            )

        async def probe(i, item):
            name = names[i]
            r = monitors[i] = await monitor(name)
            ready = asyncio.Event()
            confirmed = False

            @r.on("sip_dtmf_received")
            def keypad(packet):
                nonlocal confirmed
                if (
                    packet.participant
                    and packet.participant.identity == "service"
                    and packet.digit == "2"
                ):
                    confirmed = True
                    ready.set()

            @r.on("participant_disconnected")
            def departed(p):
                if p.identity == "service":
                    ready.set()

            await dial(name, item, "service")
            await ready.wait()
            return confirmed and "service" in r.remote_participants

        async def release(i):
            if i in monitors:
                await monitors[i].disconnect()
            await drop(names[i])

        winner = None
        op = None
        source = None
        try:
            winner = await first_ready(lines, probe, release, timeout)
            op = await monitor(operator_room)
            await dial(operator_room, manifest["operator"], "operator")
            brief = f"Line {winner + 1}. Supervisor ready."
            # Publish only to the separate operator room, then move the SIP participant onto the winning bridge.
            async with httpx.AsyncClient(timeout=12) as client:
                r = await client.post(
                    "https://api.elevenlabs.io/v1/text-to-speech/"
                    + os.environ["ELEVEN_VOICE_ID"],
                    params={"output_format": "pcm_16000"},
                    headers={"xi-api-key": os.environ["ELEVEN_API_KEY"]},
                    json={"text": brief, "model_id": "eleven_flash_v2_5"},
                )
                r.raise_for_status()
            source = rtc.AudioSource(16000, 1)
            await op.local_participant.publish_track(
                rtc.LocalAudioTrack.create_audio_track("private brief", source)
            )
            for start in range(0, len(r.content), 640):
                data = r.content[start : start + 640]
                await source.capture_frame(
                    rtc.AudioFrame(data, 16000, 1, len(data) // 2)
                )
            await source.wait_for_playout()
            await lk.room.move_participant(
                api.MoveParticipantRequest(
                    room=operator_room,
                    identity="operator",
                    destination_room=names[winner],
                )
            )
            operator_connected = True
            result = {
                "transport": "livekit",
                "room": names[winner],
                "winner": winner + 1,
                "brief": brief,
            }
            vault.job("queue:last", result)
            return result
        finally:
            if op:
                await op.disconnect()
            if source:
                await source.aclose()
            await drop(operator_room)
            if winner is not None:
                if operator_connected:
                    await monitors[winner].disconnect()
                else:
                    await release(winner)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "--enrolled-pbx",
        type=Path,
        help="Dial the explicitly enrolled PBX and operator lines in this manifest",
    )
    a = p.parse_args()
    vault = open_room().vault
    print(
        json.dumps(
            asyncio.run(
                live(json.loads(a.enrolled_pbx.read_text()), vault)
                if a.enrolled_pbx
                else local(vault)
            ),
            indent=2,
        )
    )
