import io
import struct
import unittest
import wave
from unittest.mock import patch
from types import SimpleNamespace

try:
    import numpy as np
except ImportError:
    np = None

from transcriber.narrator_synthesis import SynthesisError, sha
from transcriber.workbench import narrator_timing
from transcriber.workbench.narrator_sentence_timing import measure_sentences, piece_audio, select_pieces, OfflineWords


def word(text, start, end, probability=.95):
    return {"text": text, "start_s": start, "end_s": end, "probability": probability}


def wav(frames):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 24000, len(frames), "NONE", "not compressed"))
        audio.writeframes(struct.pack("<%dh" % len(frames), *frames))
    return output.getvalue()


class SentenceTimingTests(unittest.TestCase):
    def setUp(self):
        self.row = {"segment_index": 2, "piece_index": 0, "source_text": "Hello there. Good morning.",
                    "source_start_char": 100, "start_frame": 25200, "end_frame": 120000,
                    "untrimmed_start_frame": 24000, "untrimmed_end_frame": 120000}
        self.words = [word(" Hello", .1, .4), word(" there.", .4, .8),
                      word(" Good", 1.4, 1.7), word(" morning.", 1.7, 2.3)]

    def test_measured_edges_preserve_text_and_pause(self):
        cues, reason = measure_sentences(self.row, self.words)
        self.assertIsNone(reason)
        self.assertEqual([(c["start_frame"], c["end_frame"]) for c in cues],
                         [(26400, 43200), (57600, 79200)])
        self.assertEqual("".join(c["text"] for c in cues), self.row["source_text"])
        self.assertEqual([c["source_start_char"] for c in cues], [100, 113])

    @unittest.skipIf(np is None, "NumPy is not installed in this test environment")
    def test_numpy_scalars_match_python_float_results(self):
        words = [{**row, **{key: np.float64(row[key]) for key in
                            ("start_s", "end_s", "probability")}} for row in self.words]
        self.assertEqual(measure_sentences(self.row, words), measure_sentences(self.row, self.words))
        words[0]["probability"] = np.float64(.59)
        self.assertEqual(measure_sentences(self.row, words), (None, "uncertain_word"))

    @unittest.skipIf(np is None, "NumPy is not installed in this test environment")
    def test_live_recognizer_output_normalizes_to_json_scalars(self):
        reader = OfflineWords.__new__(OfflineWords)
        recognized = SimpleNamespace(word="Hello", start=np.float64(.1),
                                     end=np.float32(.4), probability=np.float64(.95))
        reader.model = SimpleNamespace(transcribe=lambda *args, **kwargs:
                                       ([SimpleNamespace(words=[recognized])], None))
        words = reader(wav([1, 2, 3, 4, 5, 6]))
        for key in ("start_s", "end_s", "probability"):
            self.assertIs(type(words[0][key]), float)
        from transcriber.narrator_synthesis import canonical
        canonical(words)

    def test_uncertain_or_different_reading_keeps_piece(self):
        for words in (self.words[:-1], [*self.words[:3], word("evening", 1.7, 2.3)],
                      [*self.words[:3], word("morning", 1.7, 2.3, .2)],
                      [*self.words[:3], word("morning", 1.6, 2.3)],
                      [*self.words[:3], word("morning", 1.7, 4.1)]):
            with self.subTest(words=words):
                cues, reason = measure_sentences(self.row, words)
                self.assertIsNone(cues)
                self.assertIsNotNone(reason)

    def test_abbreviation_is_not_a_sentence_boundary(self):
        row = {**self.row, "source_text": "Dr. Smith spoke. Then silence."}
        words = [word("Dr.", .1, .2), word("Smith", .2, .4), word("spoke.", .4, .8),
                 word("Then", 1.4, 1.7), word("silence.", 1.7, 2.3)]
        cues, reason = measure_sentences(row, words)
        self.assertIsNone(reason)
        self.assertEqual([c["text"] for c in cues], ["Dr. Smith spoke. ", "Then silence."])

    def test_selection_is_bounded_and_distributed(self):
        rows = [{**self.row, "piece_index": i, "end_frame": 480000} for i in range(20)]
        selected, eligible = select_pieces(rows, 4)
        self.assertEqual(eligible, 20)
        self.assertEqual([r["piece_index"] for r in selected], [2, 7, 12, 17])
        with self.assertRaises(SynthesisError):
            select_pieces(rows, 13)

    def test_checkpoint_pcm_slice_is_exact(self):
        raw = wav([1, 2, 3, 4, 5, 6])
        segment = {"start_frame": 100, "checkpoint_audio_sha256": sha(raw)}
        row = {"untrimmed_start_frame": 102, "untrimmed_end_frame": 105}
        self.assertEqual(piece_audio(raw, segment, row), wav([3, 4, 5]))
        with self.assertRaises(SynthesisError):
            piece_audio(raw, {**segment, "checkpoint_audio_sha256": "0" * 64}, row)

    def test_piece_timing_cli_flag_and_default(self):
        for args, piece, screen in (
                ([], False, False),
                (["--piece-timing"], True, False),
                (["--screen-chunks"], True, True),
                (["--piece-timing", "--screen-chunks"], True, True)):
            with patch("transcriber.workbench.narrator.read_config", return_value={}), \
                    patch.object(narrator_timing.shutil, "which", return_value="ffprobe"), \
                    patch.object(narrator_timing, "build_candidate", return_value={}) as build, \
                    patch.object(narrator_timing.sys, "stdout", new=io.StringIO()):
                self.assertEqual(narrator_timing.main(["--job-id", "a" * 64, *args]), 0)
                build.assert_called_once_with({}, "a" * 64, "ffprobe",
                                              reconstruct=False, piece_timing=piece, screen_chunks=screen)


if __name__ == "__main__":
    unittest.main()
