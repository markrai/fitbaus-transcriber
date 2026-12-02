import json
from pathlib import Path
import subprocess
import sys
import unittest

from transcriber.contract import AudioIdentity, Cue, TranscriptWindow
from transcriber.stem.explicit_notation import NOTATION_VERSION
from transcriber.stem.latex_validation import validate_latex
from transcriber.stem.notation_latex import LATEX_VERSION
from transcriber.stem.notation_narration import NARRATION_NOTATION_VERSION, recognize_window


class StemEngineBoundaryTests(unittest.TestCase):
    def test_current_policy_tuple(self):
        self.assertEqual(
            (NOTATION_VERSION, LATEX_VERSION, NARRATION_NOTATION_VERSION),
            ("explicit-notation-v16", "explicit-ast-latex-v12", "explicit-narration-v18"),
        )

    def test_partial_book_window_needs_no_model_or_full_book(self):
        identity = AudioIdentity("library", "book", "a" * 64)
        text = "Take the square root of 5."
        cue = Cue(300100, 303100, text)
        window = TranscriptWindow(identity, 300000, 600000, (cue,))
        result = recognize_window(window)
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.latex, r"\sqrt{5}")
        self.assertEqual((match.start_ms, match.end_ms), (300100, 303100))
        self.assertEqual(len(match.spans), 1)
        span = match.spans[0]
        self.assertEqual(span.source_text, "square root of 5")
        self.assertEqual(text[span.start:span.end], span.source_text)
        self.assertEqual(window.cues, (cue,))
        self.assertEqual(recognize_window(window), result)

    def test_latex_validation_preserves_allowlist_and_limits(self):
        self.assertEqual(validate_latex(r"\sqrt{5}"), r"\sqrt{5}")
        for text in (r"\href{x}{y}", r"\input{x}", "x" * 513, "{x", "x}", "{" * 17 + "x" + "}" * 17):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    validate_latex(text)

    def test_recognition_runs_without_site_packages(self):
        source = (
            "import json, sys\n"
            "from transcriber.stem.notation_narration import recognize_narration\n"
            "print(json.dumps([m.latex for m in recognize_narration('square root of 5')]))\n"
        )
        result = subprocess.run(
            [sys.executable, "-S", "-c", source],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, check=True, timeout=20,
        )
        self.assertEqual(json.loads(result.stdout), [r"\sqrt{5}"])
