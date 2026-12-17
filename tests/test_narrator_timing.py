from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave

from transcriber.narrator_synthesis import SynthesisError
from transcriber.workbench.narrator_timing import candidate_windows, encoded_timing, milliseconds, probe_audio


def stream(duration):
    return {"streams": [{"codec_name": "aac", "profile": "LC", "sample_rate": "24000",
                         "channels": 1, "time_base": "1/24000", "start_pts": 0,
                         "duration_ts": duration}]}


def priming():
    return {"packets": [{"pts": -1024, "duration": 1024, "side_data_list": [
        {"side_data_type": "Skip Samples", "skip_samples": 1024, "discard_padding": 0}]}]}


class NarratorTimingTests(unittest.TestCase):
    def test_expected_priming_and_container_rounding(self):
        value = encoded_timing({"program_frames": 24012}, stream(24024), priming())
        self.assertEqual(value["start_frame"], 0)
        self.assertEqual(value["duration_delta_frames"], 12)
        self.assertEqual(value["priming_frames"], 1024)
        self.assertEqual(milliseconds(24012), 1001)

    def test_rejects_bad_encoded_stream(self):
        for field, value in (("duration_ts", 25000), ("start_pts", 1), ("time_base", "1/48000"),
                             ("profile", "HE-AAC"), ("channels", 2)):
            with self.subTest(field=field):
                data = stream(24024)
                data["streams"][0][field] = value
                with self.assertRaises(SynthesisError):
                    encoded_timing({"program_frames": 24012}, data, priming())

    def test_rejects_unexpected_priming(self):
        data = priming()
        data["packets"][0]["side_data_list"][0]["skip_samples"] = 0
        with self.assertRaises(SynthesisError):
            encoded_timing({"program_frames": 24000}, stream(24000), data)
        with self.assertRaises(SynthesisError):
            encoded_timing({"program_frames": 24000}, stream(24000), {"packets": []})

    def test_cross_window_cue_keeps_exact_source_and_segment_identity(self):
        timeline = {"segments": [
            {"segment_index": 0, "start_frame": 299 * 24000, "end_frame": 301 * 24000,
             "source_text": "A sentence crossing a boundary."},
            {"segment_index": 1, "start_frame": 302 * 24000, "end_frame": 303 * 24000,
             "source_text": "Next chapter."},
        ]}
        windows = candidate_windows(timeline, {"duration_frames": 303 * 24000})
        self.assertEqual([(w["start_ms"], w["end_ms"]) for w in windows], [(0, 300000), (300000, 303000)])
        first, continuation = windows[0]["cues"][0], windows[1]["cues"][0]
        self.assertEqual((first["start_ms"], first["end_ms"]), (299000, 300000))
        self.assertEqual((continuation["start_ms"], continuation["end_ms"]), (300000, 301000))
        self.assertEqual(first["text"], continuation["text"])
        self.assertEqual(first["segment_index"], continuation["segment_index"])
        self.assertEqual(windows[1]["cues"][1]["start_ms"], 302000)

    def test_tail_rounding_clips_without_scaling(self):
        timeline = {"segments": [{"segment_index": 0, "start_frame": 0,
                                  "end_frame": 24023, "source_text": "Text."}]}
        windows = candidate_windows(timeline, {"duration_frames": 24000})
        self.assertEqual(windows[0]["cues"][0]["end_ms"], 1000)

    def test_overlapping_or_collapsed_intervals_are_rejected(self):
        row = {"segment_index": 0, "start_frame": 0, "end_frame": 24000, "source_text": "Text."}
        for other in ({**row, "segment_index": 1}, {**row, "start_frame": 24000, "end_frame": 24001}):
            with self.subTest(other=other):
                with self.assertRaises(SynthesisError):
                    candidate_windows({"segments": [row, other]}, {"duration_frames": 48000})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and FFprobe required")
    def test_real_aac_container_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            wav = Path(temporary) / "input.wav"
            m4b = Path(temporary) / "book.m4b"
            frames = 24012
            with wave.open(str(wav), "wb") as audio:
                audio.setparams((1, 2, 24000, frames, "NONE", "not compressed"))
                audio.writeframes(b"\x01\x00" * frames)
            subprocess.run([shutil.which("ffmpeg"), "-nostdin", "-v", "error", "-i", str(wav),
                            "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(m4b)],
                           check=True, timeout=30)
            timing = encoded_timing({"program_frames": frames}, *probe_audio(shutil.which("ffprobe"), m4b))
            self.assertLessEqual(abs(timing["duration_delta_frames"]), 24)
            self.assertEqual(timing["start_frame"], 0)


if __name__ == "__main__":
    unittest.main()
