"""Named LiveKit SIP worker. Receive DTMF consent before subscribing to caller audio."""

import asyncio
import os
import uuid

from livekit import rtc
from livekit.agents import AutoSubscribe, JobContext, WorkerOptions, cli, stt
from livekit.plugins import deepgram, elevenlabs

from integrations.audio import Levels
from twin.advisor import consult, delivered, reply
from twin.runtime import open_room
from twin.store import Conflict


async def entrypoint(ctx: JobContext):
    room = open_room()
    await ctx.connect(auto_subscribe=AutoSubscribe.SUBSCRIBE_NONE)
    peer = await ctx.wait_for_participant(kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP)
    call = room.vault.create(
        "SIP line " + peer.identity[-4:],
        peer.attributes.get("sip.phoneNumber", peer.identity),
        os.getenv("TWIN_SIP_CAMPAIGN", "inbound"),
        "livekit",
        id="lk-" + ctx.job.id,
    )
    room.vault.job("bridge:" + call, {"room": ctx.room.name})
    consent = asyncio.Event()
    finished = asyncio.Event()
    latest = {"mode": "autonomous", "reason": "completed"}
    tts = elevenlabs.TTS(
        voice_id=os.environ["ELEVEN_VOICE_ID"],
        model="eleven_flash_v2_5",
        enable_logging=False,
    )
    source = rtc.AudioSource(tts.sample_rate, 1, queue_size_ms=100)
    track = rtc.LocalAudioTrack.create_audio_track("twin-assistant", source)
    voice_publication = await ctx.room.local_participant.publish_track(
        track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
    )
    speech = None
    generation = 0

    async def speak(text):
        async with tts.synthesize(text) as stream:
            async for part in stream:
                await source.capture_frame(part.frame)
        await source.wait_for_playout()

    def interrupt():
        nonlocal generation
        generation += 1
        if speech and not speech.done():
            speech.cancel()
        source.clear_queue()

    @ctx.room.on("sip_dtmf_received")
    def dtmf(packet):
        if not packet.participant or packet.participant.identity != peer.identity:
            return
        if packet.digit == "1":
            consent.set()
        elif packet.digit == "9":
            latest["reason"] = "revoked"
            interrupt()
            finished.set()

    @ctx.room.on("participant_disconnected")
    def departed(person):
        if person.identity == peer.identity:
            finished.set()

    async def capture():
        nonlocal speech
        await asyncio.wait_for(voice_publication.wait_for_subscription(), 30)
        speech = asyncio.create_task(
            speak(
                "This is an AI assistant. Press one to allow transcription and saved call notes. Press nine at any time to stop."
            )
        )
        await speech
        await asyncio.wait_for(consent.wait(), 60)
        room.vault.event(
            call, "keypad", "consent", {"basis": "caller DTMF 1 after disclosure"}
        )
        room.vault.event(call, "start-mode", "mode", {"mode": "autonomous"})

        transcriber = deepgram.STT(
            model="nova-3",
            vad_events=True,
            mip_opt_out=True,
            keyterm=[room.knowledge.pack["name"]],
        )

        async def channel(track, speaker):
            nonlocal speech
            levels = Levels()
            frames = rtc.AudioStream.from_track(
                track=track, sample_rate=16000, num_channels=1, capacity=50
            )

            async def on_turn(text, version, audio):
                nonlocal speech
                turn = await consult(room, call, uuid.uuid4().hex, speaker, text, audio)
                if (
                    version == generation
                    and speaker == "counterparty"
                    and latest["mode"] == "autonomous"
                    and not finished.is_set()
                ):
                    answer = reply(room, turn)
                    await speak(answer)
                    await asyncio.to_thread(delivered, room, call, turn)
                    await asyncio.to_thread(
                        room.turn, call, uuid.uuid4().hex, "assistant", answer
                    )

            try:
                async with transcriber.stream() as stream:

                    async def send_frames():
                        async for frame in frames:
                            levels.frame(frame.frame.data)
                            stream.push_frame(frame.frame)
                        stream.end_input()

                    async def recognize(tasks):
                        nonlocal speech
                        parts = []
                        async for e in stream:
                            if e.type == stt.SpeechEventType.START_OF_SPEECH:
                                interrupt()
                            elif e.type == stt.SpeechEventType.END_OF_SPEECH and parts:
                                text = " ".join(parts)
                                parts.clear()
                                # Recognition keeps draining while the reasoning/TTS task runs.
                                # New speech or operator takeover cancels pending audio immediately.
                                speech = tasks.create_task(
                                    on_turn(text, generation, levels.take())
                                )
                            elif e.alternatives:
                                text = e.alternatives[0].text.strip()
                                if (
                                    text
                                    and e.type == stt.SpeechEventType.INTERIM_TRANSCRIPT
                                ):
                                    await asyncio.to_thread(room.lookup, call, text)
                                elif (
                                    text
                                    and e.type == stt.SpeechEventType.FINAL_TRANSCRIPT
                                ):
                                    parts.append(text)

                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(send_frames())
                        tasks.create_task(recognize(tasks))
            finally:
                await frames.aclose()

        def allowed(person):
            return person.identity in (peer.identity, "twin-operator")

        try:
            async with asyncio.TaskGroup() as channels:

                @ctx.room.on("track_subscribed")
                def subscribed(track, publication, person):
                    if allowed(person) and track.kind == rtc.TrackKind.KIND_AUDIO:
                        channels.create_task(
                            channel(
                                track,
                                "operator"
                                if person.identity == "twin-operator"
                                else "counterparty",
                            )
                        )

                @ctx.room.on("track_published")
                def published(publication, person):
                    if allowed(person) and publication.kind == rtc.TrackKind.KIND_AUDIO:
                        publication.set_subscribed(True)

                try:
                    for person in ctx.room.remote_participants.values():
                        for publication in person.track_publications.values():
                            published(publication, person)
                    await finished.wait()
                finally:
                    ctx.room.off("track_published", published)
                    ctx.room.off("track_subscribed", subscribed)
        finally:
            await transcriber.aclose()

    async def controls():
        def state():
            with room.vault.db() as db:
                return room.vault._get(db, call)

        while not finished.is_set():
            c = await asyncio.to_thread(state)
            if c["status"] == "ended":
                finished.set()
            elif latest["mode"] != c["mode"] and c["status"] == "active":
                latest["mode"] = c["mode"]
                if c["mode"] == "copilot":
                    interrupt()
            await asyncio.sleep(0.1)

    tasks = [asyncio.create_task(f()) for f in (capture, controls, finished.wait)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled():
                task.result()
    finally:
        for task in tasks:
            task.cancel()
        interrupt()
        await asyncio.gather(
            *tasks, *([speech] if speech else []), return_exceptions=True
        )
        await source.aclose()
        await tts.aclose()
        kind = "revoke" if latest["reason"] == "revoked" else "end"
        try:
            room.vault.event(call, "disconnected", kind, {"outcome": latest["reason"]})
        except Conflict:
            pass
        # Each dispatch rule creates a dedicated room. Disconnect the SIP leg when capture stops.
        from livekit import api

        try:
            await ctx.api.room.remove_participant(
                api.RoomParticipantIdentity(room=ctx.room.name, identity=peer.identity)
            )
        except api.TwirpError as error:
            if error.code != "not_found":
                raise


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(entrypoint_fnc=entrypoint, agent_name="twin-voice", port=8093)
    )
