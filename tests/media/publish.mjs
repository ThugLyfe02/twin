import {
  Room,
  AudioSource,
  AudioFrame,
  LocalAudioTrack,
  TrackSource,
  TrackPublishOptions,
  dispose,
} from "@livekit/rtc-node";
import { readFileSync } from "node:fs";
const room = new Room();
await room.connect("ws://edge:7880", readFileSync("/run/twin-test-token", "utf8"), {
  autoSubscribe: true,
});
const src = new AudioSource(16000, 1);
const track = LocalAudioTrack.createAudioTrack("routing-test", src);
await room.localParticipant.publishTrack(
  track,
  new TrackPublishOptions({ source: TrackSource.SOURCE_MICROPHONE }),
);
for (let i = 0; i < 150; i++) {
  const frame = new AudioFrame(
    Int16Array.from({ length: 320 }, (_, n) =>
      Math.round(1000 * Math.sin((2 * Math.PI * 400 * n) / 16000)),
    ),
    16000,
    1,
    320,
  );
  await src.captureFrame(frame);
}
await src.waitForPlayout();
await room.disconnect();
await dispose();
