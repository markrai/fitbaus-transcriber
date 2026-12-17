import io
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave

from transcriber.narrator_synthesis import SynthesisError, canonical, seal, sha
from transcriber.workbench.narrator_alignment import compare_program, reconstruct_timeline, verify_decoded
from transcriber.workbench.narrator_timing import checked_timeline
from transcriber.workbench.narrator_timeline import build_timeline, TIMELINE_NAME


def voice(frames, seed):
    return [round(5000 * math.sin(2 * math.pi * (180 + seed * 27 + i / 1700) * i / 24000)
                  + 1800 * math.sin(2 * math.pi * (630 + seed * 19) * i / 24000))
            for i in range(frames)]


def wav_bytes(frames):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setparams((1, 2, 24000, len(frames), "NONE", "not compressed"))
        audio.writeframes(pcm(frames))
    return stream.getvalue()


def pcm(frames):
    return struct.pack("<%dh" % len(frames), *frames)


class NarratorAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.samples = [voice(24000, i) for i in range(3)]
        self.raw = [wav_bytes(row) for row in self.samples]
        rows = []
        for index in range(3):
            text = "Passage %d." % index
            rows.append({"index": index, "section_index": int(index == 2),
                         "start_char": index * 20, "end_char": index * 20 + len(text),
                         "text": text, "text_sha256": sha(text.encode())})
        self.plan = seal({"source_sha256": "a" * 64, "policy": "exact-source-chunks-v1",
                          "segment_count": 3, "segments": rows}, "plan_sha256")
        self.book = seal({"job_id": "b" * 64, "m4b_sha256": "c" * 64, "m4b_bytes": 123,
                          "plan_sha256": self.plan["plan_sha256"], "chapter_pause_s": 1.0,
                          "seconds": 4.0, "chapters": [
                              {"start_s": 0.0, "end_s": 2.0},
                              {"start_s": 3.0, "end_s": 4.0}]}, "book_id")
        self.timeline = reconstruct_timeline(self.plan, self.book, self.load)
        self.program = self.samples[0] + self.samples[1] + [0] * 24000 + self.samples[2]

    def load(self, segment):
        return self.raw[segment["index"]]

    def compare(self, program):
        return compare_program(io.BytesIO(pcm(program)), self.plan, self.timeline,
                               self.load, len(program))

    def test_exact_and_scaled_pcm(self):
        for program in (self.program, [round(x * .5) for x in self.program]):
            report = self.compare(program)
            self.assertEqual(report["checked_blocks"], 3)
            self.assertEqual(report["quiet_blocks"], 1)
            self.assertGreater(report["min_correlation"], .999)

    def test_delayed_audio_is_rejected_even_at_same_length(self):
        delayed = [0] * 12000 + self.program[:-12000]
        with self.assertRaises(SynthesisError):
            self.compare(delayed)

    def test_chapter_gap_with_unexpected_audio_is_rejected(self):
        damaged = self.program[:48000] + self.samples[0] + self.program[72000:]
        with self.assertRaises(SynthesisError):
            self.compare(damaged)

    def test_checkpoint_changed_after_reconstruction(self):
        self.raw[0] = wav_bytes(voice(24000, 8))
        with self.assertRaisesRegex(SynthesisError, "Checkpoint changed"):
            self.compare(self.program)

    def test_missing_timeline_requires_explicit_reconstruction(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaises(SynthesisError):
                checked_timeline(directory, self.book, self.plan, self.timeline)
            self.assertEqual(checked_timeline(directory, self.book, self.plan, self.timeline,
                                              reconstruct=True), (self.timeline, "reconstructed"))
            self.assertFalse((directory / TIMELINE_NAME).exists())

    def test_resealed_ranges_or_checkpoint_fingerprints_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / TIMELINE_NAME
            path.write_bytes(canonical(self.timeline))
            self.assertEqual(checked_timeline(directory, self.book, self.plan, self.timeline),
                             (self.timeline, "captured"))
            for change in ("edge", "fingerprint"):
                with self.subTest(change=change):
                    ranges = [dict(row) for row in self.timeline["segments"]]
                    if change == "edge":
                        ranges[0]["end_frame"] += 12000
                        ranges[1]["start_frame"] += 12000
                    else:
                        ranges[0]["checkpoint_audio_sha256"] = "d" * 64
                    resealed = build_timeline(self.plan, self.book, ranges)
                    path.write_bytes(canonical(resealed))
                    with self.assertRaisesRegex(SynthesisError, "disagrees"):
                        checked_timeline(directory, self.book, self.plan, self.timeline,
                                         reconstruct=True)
                    self.assertEqual(path.read_bytes(), canonical(resealed))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_real_aac_readback_and_delayed_encoded_audio(self):
        ffmpeg = shutil.which("ffmpeg")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for index, program in enumerate((self.program, [0] * 12000 + self.program[:-12000])):
                wav = root / ("%d.wav" % index)
                m4b = root / ("%d.m4b" % index)
                wav.write_bytes(wav_bytes(program))
                subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", str(wav),
                                "-c:a", "aac", "-b:a", "64k", str(m4b)], check=True, timeout=30)
                if index == 0:
                    report = verify_decoded(ffmpeg, m4b, self.plan, self.timeline, self.load)
                    self.assertEqual(report["checked_blocks"], 3)
                else:
                    with self.assertRaises(SynthesisError):
                        verify_decoded(ffmpeg, m4b, self.plan, self.timeline, self.load)


if __name__ == "__main__":
    unittest.main()
