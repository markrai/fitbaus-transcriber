import unittest
from unittest.mock import patch

from tests import test_narrator_workbench_local_edition as fixtures
from transcriber.narrator_synthesis import SynthesisError, canonical, sha, seal, atomic_bytes
from transcriber.workbench import audiobook_derived_delivery as derived, narrator_local_edition as edition


class DerivedDeliveryTests(unittest.TestCase):
    def setUp(self):
        fixture=fixtures.LocalEditionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        self.book=fixture.book
        self.config=self.book["config"]
        self.project={"project_id":"a"*64,"plan_sha256":self.book["plan"]["plan_sha256"]}
        self.book["project_id"]=self.project["project_id"]
        self.target={"server":"https://fixture.test","account":"reader","library":"books","folder":"folder","root":"/books"}
        self.intent={"mode":"api","project_id":self.project["project_id"],"intent_id":"b"*64,
                     "destination_key":sha(canonical(self.target))}
        self.patches=[
            patch.object(derived.lifecycle,"read_intent",side_effect=lambda *a:self.intent),
            patch.object(derived,"read_project",return_value=(self.project,b"original epub")),
            patch.object(derived.api,"library_access",return_value=([{"key":self.intent["destination_key"],"target":self.target}],True)),
            patch.object(derived.api,"post_json",return_value={"exists":False}),
            patch.object(derived.api,"upload"),
            patch.object(derived.api,"find_index",return_value={"state":"indexed","item_id":"item"}),
        ]
        self.mocks=[p.start() for p in self.patches]
        for p in self.patches:
            self.addCleanup(p.stop)

    def build(self):
        proposal=edition.prepare(self.book)
        with patch.object(edition.completion,"assemble",side_effect=self.fixture.fake_assemble):
            return edition.build(self.book,proposal["proposal_sha256"],"ffmpeg")

    def test_approved_edition_publishes_and_reconciles_without_parent_changes(self):
        before=self.fixture.fixture.files()
        ready=self.build()
        self.assertEqual(ready["delivery"]["state"],"pending")
        folder,pointer,auth=derived.pointers(self.config)[0]
        self.assertFalse(auth["production_acceptance"])
        self.assertTrue(derived.protects(self.config,{self.project["plan_sha256"]}))
        self.assertEqual(derived.tick(self.config,object(),now=100),auth)
        self.mocks[4].assert_called_once()
        self.assertEqual(self.mocks[3].call_args.args[2]["directory"],
                         "Fixture - FitBaus " + self.book["job_id"])
        uploaded_record = self.mocks[4].call_args.args[2]
        self.assertEqual(uploaded_record["title"], "Fixture")
        self.assertFalse(uploaded_record["production_acceptance"])
        self.assertEqual(derived.receipt(folder,auth)["phase"],"transferred")
        self.assertEqual(derived.tick(self.config,object(),now=200),auth)
        self.assertEqual(edition.saved(self.book)["delivery"]["phase"],"indexed")
        self.assertIsNone(derived.tick(self.config,object(),now=10000))
        self.mocks[4].assert_called_once()
        self.assertEqual(self.fixture.fixture.files(),before)

    def test_local_only_does_not_publish_retroactively(self):
        saved=self.intent
        self.intent=None
        ready=self.build()
        self.assertNotIn("delivery",ready)
        self.intent=saved
        self.assertEqual(derived.pointers(self.config),[])
        self.assertIsNone(derived.tick(self.config,object(),now=100))
        self.mocks[4].assert_not_called()

    def test_changed_destination_invalidates_proposal(self):
        proposal=edition.prepare(self.book)
        self.intent={**self.intent,"intent_id":"c"*64}
        with self.assertRaises(SynthesisError):
            edition.build(self.book,proposal["proposal_sha256"],"ffmpeg")
        self.mocks[4].assert_not_called()

    def test_interrupted_upload_never_reuploads(self):
        self.build()
        self.mocks[4].side_effect=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            derived.tick(self.config,object(),now=100)
        folder,_,auth=derived.pointers(self.config)[0]
        self.assertEqual(derived.receipt(folder,auth)["phase"],"uncertain")
        derived.tick(self.config,object(),now=200)
        self.mocks[4].assert_called_once()
        self.mocks[5].assert_called_once()

    def test_wrong_account_and_corrupted_audio_hold(self):
        ready=self.build()
        self.mocks[2].return_value=([],True)
        self.assertIsNone(derived.tick(self.config,object(),now=100))
        self.mocks[4].assert_not_called()
        self.mocks[2].return_value=([{"key":self.intent["destination_key"],"target":self.target}],True)
        folder,pointer,auth=derived.pointers(self.config)[0]
        (folder/ready["completion_id"]/pointer["audio"]).write_bytes(b"corrupt")
        derived.tick(self.config,object(),now=200)
        self.assertEqual(derived.receipt(folder,auth)["state"],"blocked")
        self.mocks[4].assert_not_called()

    def test_missing_title_is_refused_before_remote_requests(self):
        self.build()
        folder,pointer,auth=derived.pointers(self.config)[0]
        directory=folder/pointer["completion_id"]
        ledger,record=edition.checked(directory,auth["parent_job_id"],auth["plan_sha256"],
                                      auth["completion_id"],audio=pointer["audio"])
        malformed=seal({k:v for k,v in record.items() if k not in ("title","output_sha256")},
                       "output_sha256")
        auth=seal({**{k:v for k,v in auth.items() if k!="authorization_id"},
                   "output_sha256":malformed["output_sha256"]},"authorization_id")
        pointer={**pointer,"output_sha256":malformed["output_sha256"],"delivery":auth}
        atomic_bytes(directory/(pointer["audio"]+".json"),canonical(malformed))
        atomic_bytes(folder/edition.POINTER,canonical(pointer))
        with self.assertRaisesRegex(SynthesisError,"Invalid derived mastering title"):
            derived.inputs(self.config,folder,pointer,auth,pending=True)
        derived.tick(self.config,object(),now=100)
        self.assertEqual(derived.receipt(folder,auth)["state"],"blocked")
        self.mocks[3].assert_not_called()
        self.mocks[4].assert_not_called()
