import unittest

from transcriber import narrator_presentation as baseline
from transcriber import narrator_presentation_v5_candidate as candidate
from transcriber import narrator_repair_routing as routing
from transcriber.narrator_linguistic_resources import Catalog


class CandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = Catalog()

    def check(self, text):
        result = candidate.propose(text, self.catalog)
        self.assertEqual(baseline.apply_spoken_edits(text, result["edits"]), result["spoken"])
        return result

    def test_dates_and_titles_use_pinned_resources(self):
        result = self.check("September 2d. Dr. Waldman arrived.")
        self.assertEqual(result["spoken"], "September second. Doctor Waldman arrived.")
        self.assertEqual(len([e for e in result["edits"] if e.get("resource")]), 2)
        self.assertTrue(result["protected_spans"])

    def test_currency_and_incomplete_year_are_not_invented(self):
        result = self.check("The 2d stamp was dated 17—. M. Waldman left.")
        self.assertIn("2d", result["spoken"])
        self.assertIn("17—", result["spoken"])
        self.assertIn("M.", result["spoken"])
        self.assertEqual({r["kind"] for r in result["risks"]},
                         {"ambiguous-archaic-number", "incomplete-year", "ambiguous-honorific"})

    def test_literary_brackets_preserve_words_and_citations_hold(self):
        result = self.check("[The moon]")
        self.assertEqual(result["spoken"], "The moon.")
        self.assertNotIn("[", result["spoken"])
        result = self.check("A sentence [12].")
        self.assertIn("[12]", result["spoken"])
        self.assertIn("ambiguous-bracket", {r["kind"] for r in result["risks"]})

    def test_no_source_deletion_or_automatic_boilerplate_removal(self):
        result = self.check("Project Gutenberg edition.")
        self.assertEqual(result["spoken"], "Project Gutenberg edition.")
        self.assertIn("possible-publisher-boilerplate", {r["kind"] for r in result["risks"]})

    def test_ambiguous_date_keeps_source(self):
        result = self.check("September 2th.")
        self.assertIn("2th", result["spoken"])
        self.assertIn("invalid-ordinal", {r["kind"] for r in result["risks"]})


class RoutingTests(unittest.TestCase):
    def action(self, **kwargs):
        result = routing.recommend(**kwargs)
        self.assertFalse(result["acceptance_authorized"])
        return result["action"]

    def test_preservation_and_retained_evidence_precede_regeneration(self):
        self.assertEqual(self.action(accepted=True, reasons=["words-missing"]), "preserve-accepted")
        self.assertEqual(self.action(accepted=False, reasons=["words-missing"], retained_candidates=1),
                         "adjudicate-retained")

    def test_uncertainty_and_presentation_are_not_render_triggers(self):
        self.assertEqual(self.action(accepted=False, reasons=["word-wrong"]), "request-acoustic-evidence")
        self.assertEqual(self.action(accepted=False, reasons=["words-missing"], presentation_risks=["date"]),
                         "review-presentation")
        self.assertEqual(self.action(accepted=False, reasons=["word-wrong"], independent_defect=True),
                         "regenerate-candidate")

    def test_physical_and_budget_and_unknown(self):
        self.assertEqual(self.action(accepted=False, reasons=["over-cap"]), "resegment-candidate")
        self.assertEqual(self.action(accepted=False, reasons=["over-cap"], attempts_used=2), "hold-budget")
        self.assertEqual(self.action(accepted=False, reasons=["new-reason"]), "hold-unclassified")
        with self.assertRaises(ValueError):
            self.action(accepted=False, reasons=[], attempt_budget=-1)


if __name__ == "__main__":
    unittest.main()
