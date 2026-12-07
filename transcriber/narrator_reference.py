import argparse
import hashlib
import json
from pathlib import Path
import sys
import wave


SCHEMA = "fitbaus.narrator-reference/v1"
NARRATOR_ID = "breeze-b1"
MODEL = "BreezeBlue/Breeze-TTS-2"
MODEL_REVISION = "3e28c5151381a722f1d8661b4118c298caa77aa4"
INFERENCE_REVISION = "a43d19e718b322e1cb3b2aa66f6d37d7945f4b21"
MAX_WAV_BYTES = 16 * 1024 * 1024
MAX_TEXT_BYTES = 32768
MAX_PROFILE_BYTES = 16384


class NarratorError(ValueError):
    pass


def bounded_read(path, limit):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(limit + 1)
    except OSError:
        raise NarratorError("Required private narrator asset is unavailable") from None
    if not raw or len(raw) > limit:
        raise NarratorError("Private narrator asset is empty or oversized")
    return raw


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def reference_profile(audio_path, text_path):
    import io

    audio = bounded_read(audio_path, MAX_WAV_BYTES)
    text = bounded_read(text_path, MAX_TEXT_BYTES)
    try:
        spoken = text.decode("utf-8")
    except UnicodeError:
        raise NarratorError("Reference transcript must be UTF-8") from None
    if not spoken.strip() or "\x00" in spoken:
        raise NarratorError("Reference transcript must contain the exact spoken text")
    try:
        with wave.open(io.BytesIO(audio), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getcomptype()) != (1, 2, 24000, "NONE"):
                raise NarratorError("Reference must be 24 kHz mono PCM16 WAV")
            frames = source.getnframes()
            if not 24000 <= frames <= 120 * 24000:
                raise NarratorError("Reference duration must be between 1 and 120 seconds")
            if len(source.readframes(frames)) != frames * 2:
                raise NarratorError("Reference WAV is truncated")
    except (wave.Error, EOFError):
        raise NarratorError("Invalid reference WAV") from None
    return {
        "schema": SCHEMA,
        "narrator_id": NARRATOR_ID,
        "model": MODEL,
        "model_revision": MODEL_REVISION,
        "inference_revision": INFERENCE_REVISION,
        "precision": "native",
        "reference_audio_sha256": digest(audio),
        "reference_text_sha256": digest(text),
        "reference_frames": frames,
        "sample_rate": 24000,
        "continuity_qualified": False,
    }


def verify_reference(profile_path, audio_path, text_path):
    try:
        expected = json.loads(bounded_read(profile_path, MAX_PROFILE_BYTES))
    except (UnicodeError, ValueError) as error:
        if isinstance(error, NarratorError):
            raise
        raise NarratorError("Invalid narrator reference profile") from None
    actual = reference_profile(audio_path, text_path)
    if not isinstance(expected, dict) or expected != actual:
        raise NarratorError("Private narrator reference does not match the bound profile")
    return actual


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local B1 narrator reference admission; no synthesis")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("bind-reference", "verify-reference"):
        sub = actions.add_parser(action)
        sub.add_argument("--audio", type=Path, required=True)
        sub.add_argument("--text", type=Path, required=True)
        if action == "verify-reference":
            sub.add_argument("--profile", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = (reference_profile(args.audio, args.text) if args.action == "bind-reference"
                  else verify_reference(args.profile, args.audio, args.text))
    except NarratorError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
