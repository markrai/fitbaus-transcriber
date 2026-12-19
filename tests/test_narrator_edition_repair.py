import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from transcriber.workbench import narrator_edition_repair as orchestration
from transcriber.workbench import narrator_local_edition as edition
from transcriber.narrator_synthesis import SynthesisError
from tests import test_narrator_workbench_local_edition as fixtures


class IntegrationTests(unittest.TestCase):
    def test_mixed_replacement_retains_other_pieces(self):
        request = {"authorization":{"allowed_bases":["owner-assumed"]},"reviews":[
            {"segment_index":4,"pieces":[{"choice":{"id":i}} for i in range(3)],"replacement":None}]}
        item = {"projection":{"spoken":"repaired"}}
        self.assertEqual(orchestration.integrate(request,{(4,1):([1],[item])},set()),1)
        row = request["reviews"][0]
        self.assertEqual(row["replacement"],[{"retained_piece":0,"choice":{"id":0}},item,
                                            {"retained_piece":2,"choice":{"id":2}}])
        self.assertEqual([p["choice"] for p in row["pieces"]],[None,None,None])
        self.assertIn("external-evidence",request["authorization"]["allowed_bases"])

    def test_noncontiguous_repair_is_refused(self):
        request = {"authorization":{"allowed_bases":[]},"reviews":[
            {"segment_index":4,"pieces":[{"choice":None} for _ in range(3)],"replacement":None}]}
        with self.assertRaises(SynthesisError):
            orchestration.integrate(request,{(4,0):([0,2],[{}])},set())

    def test_unsupported_repair_runtime_refuses(self):
        with self.assertRaises(SynthesisError):
            orchestration.command({"config":{"backend":"wsl"}},Path("/job"),Path("/repair"),Path("/plan"),Path("/request"))

    def test_no_tasks_avoids_inference(self):
        book = {"plan":{}}
        with patch.object(edition,"opened",return_value=Path("/unused")), \
                patch.object(orchestration,"job_lock"), \
                patch.object(orchestration.targeted,"make_plan",return_value={"tasks":[]}), \
                patch.object(edition,"prepare",return_value={"state":"proposal"}):
            self.assertEqual(orchestration.prepare(book,lambda _:self.fail("unexpected inference")),{"state":"proposal"})


class ProposalTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.LocalEditionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.book = fixture.book
    def test_unresolved_supported_repair_blocks_approval(self):
        directory = edition.opened(self.book)
        request, proposal = edition.draft(directory,self.book["plan"],blocked={(1,0)})
        self.assertFalse(proposal["can_complete"])
        self.assertEqual(proposal["counts"]["blocked"],1)
        self.assertIsNone(request["reviews"][0]["pieces"][0]["choice"])
