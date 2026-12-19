import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from transcriber.workbench import narrator_edition_repair as orchestration
from transcriber.workbench import narrator_local_edition as edition
from transcriber.narrator_synthesis import SynthesisError, seal
from transcriber import narrator_completion, narrator_contract, narrator_literary_repair, narrator_policy
from tests.test_narrator_targeted_repair import Renderer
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

    def test_checked_worker_candidate_and_tampered_asset(self):
        directory = edition.opened(self.book)
        plan = self.book["plan"]
        job, policy, contract = narrator_completion.parent(directory, plan)
        segment = plan["segments"][1]
        projection = narrator_literary_repair.propose(segment, 0, len(segment["text"]), policy["presentation"]["name"])
        task = seal({"segment_index":1,"pieces":[0],"projections":[projection],
                     "routes":[narrator_policy.route(policy,"prose",3,3)]},"task_sha256")
        repair_plan = seal({"tasks":[task]},"repair_plan_sha256")
        folder = orchestration.location(self.book,create=True)
        runtime = {"contract_sha256":narrator_contract.identity(contract),
                   "reference_profile_sha256":job["reference_profile_sha256"],
                   "verifier":contract["verification"]["verifier"]}
        with patch.object(orchestration.targeted,"make_plan",return_value=repair_plan):
            target, report = orchestration.targeted.run(directory,plan,repair_plan,folder,
                Renderer(),lambda raw: projection["spoken"],runtime,max_new=1)
        self.assertEqual(report["counts"],{"candidate":1})
        pointer = {"job_id":job["job_id"],"run_id":target.name,"report_sha256":report["report_sha256"]}
        candidates, blocked, assets = orchestration.checked_report(self.book,directory,repair_plan,pointer)
        self.assertEqual(blocked,set())
        request, proposal = edition.draft(directory,plan,candidates=candidates,blocked=blocked)
        self.assertTrue(proposal["can_complete"])
        self.assertEqual(proposal["counts"]["repair-candidate"],1)
        self.assertEqual([(f["segment_index"], f["piece"]) for f in proposal["findings"]
                          if f["status"] == "repair-candidate"], [(1, 0)])
        self.assertEqual(request["reviews"][0]["replacement"][0]["basis"],"external-evidence")
        item = candidates[(1,0)][1][0]
        (assets / (item["audio_sha256"]+".wav")).write_bytes(b"corrupt")
        with self.assertRaises(SynthesisError):
            orchestration.checked_report(self.book,directory,repair_plan,pointer)
