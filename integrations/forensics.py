"""Align an authorized local recording and attach timestamped word and speaker evidence."""

import argparse
import os
from pathlib import Path

from twin.runtime import open_room
from twin.store import Conflict


def transcribe(room, call, path, device, diarize):
    c = room.vault.detail(call)
    if c["status"] != "active" or not c["consent"]:
        raise Conflict("Open a consented session before importing a recording")
    from hashlib import file_digest

    import whisperx

    with path.open("rb") as file:
        digest = file_digest(file, "sha256").hexdigest()
    model = whisperx.load_model(
        "large-v3-turbo", device, compute_type="int8" if device == "cpu" else "float16"
    )
    audio = whisperx.load_audio(str(path))
    raw = model.transcribe(audio, batch_size=4)
    aligner, metadata = whisperx.load_align_model(
        language_code=raw["language"], device=device
    )
    result = whisperx.align(
        raw["segments"], aligner, metadata, audio, device, return_char_alignments=False
    )
    if diarize:
        from whisperx.diarize import DiarizationPipeline

        pipeline = DiarizationPipeline(token=os.environ["HF_TOKEN"], device=device)
        result = whisperx.assign_word_speakers(pipeline(audio), result)
    for i, segment in enumerate(result["segments"]):
        words = [
            {k: w[k] for k in ("word", "start", "end", "score", "speaker") if k in w}
            for w in segment.get("words", [])
        ]
        data = {
            "recording_sha256": digest,
            "start": segment.get("start"),
            "end": segment.get("end"),
            "speaker": segment.get("speaker", "unassigned"),
            "text": segment["text"],
            "words": words,
        }
        room.vault.event(call, f"alignment:{digest}:{i}", "alignment", data)
    return len(result["segments"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("call")
    p.add_argument("recording", type=Path)
    p.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    p.add_argument("--diarize", action="store_true")
    args = p.parse_args()
    print(
        transcribe(open_room(), args.call, args.recording, args.device, args.diarize),
        "aligned segments",
    )
