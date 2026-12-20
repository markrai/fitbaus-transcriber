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
            patch.object(derived.api,"find_index",return_value={"state":"indexed","item_id":"item","derived_tag":"confirmed"}),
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
        self.assertEqual(ready["delivery"]["destination_key"], self.intent["destination_key"])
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
        self.assertEqual(edition.saved(self.book)["delivery"]["derived_tag"],"confirmed")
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

    def test_failed_transfer_is_recorded_uncertain_not_blocked(self):
        self.build()
        folder,_,auth=derived.pointers(self.config)[0]
        self.mocks[4].side_effect=SynthesisError("Audiobookshelf upload interrupted; verify before retrying")
        derived.tick(self.config,object(),now=100)
        row=derived.receipt(folder,auth)
        self.assertEqual((row["phase"],row["state"]),("uncertain","uncertain"))
        self.mocks[4].assert_called_once()
        self.mocks[5].return_value={"state":"not_indexed"}
        with patch.object(derived.recovery,"classify",return_value="retry"), \
                patch.object(derived.api,"resolve_destination",return_value=self.target), \
                patch.object(derived.recovery,"supported",return_value=True):
            derived.tick(self.config,object(),now=row["next_at"])
        row=derived.receipt(folder,auth)
        self.assertEqual((row["phase"],row["state"]),("uncertain","uncertain"))
        self.assertEqual(self.mocks[4].call_count,2)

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


    def test_new_server_retries_discarded_upload_once(self):
        from types import SimpleNamespace
        from transcriber.workbench import audiobook_upload_recovery as recovery
        self.build()
        library=SimpleNamespace(get_json=lambda path: {"serverVersion":"2.39.0"})
        self.mocks[4].side_effect=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            derived.tick(self.config,library,now=100)
        folder,_,auth=derived.pointers(self.config)[0]
        self.mocks[4].side_effect=None
        self.mocks[5].return_value={"state":"not_indexed"}
        derived.tick(self.config,library,now=250)
        self.assertEqual(derived.receipt(folder,auth)["state"],"settling")
        self.mocks[2].return_value=([{"key":self.intent["destination_key"],"target":self.target}],True)
        with patch.object(derived.api,"resolve_destination",return_value=self.target):
            derived.tick(self.config,library,now=350)
        self.assertEqual(derived.receipt(folder,auth)["phase"],"transferred")
        self.assertEqual(recovery.read(folder,auth["authorization_id"],self.target)["attempts"],[100,350])
        self.assertEqual(self.mocks[4].call_count,2)
        self.mocks[5].return_value={"state":"indexed","item_id":"item"}
        derived.tick(self.config,library,now=400)
        self.assertEqual(derived.receipt(folder,auth)["phase"],"indexed")
        self.assertIsNone(derived.tick(self.config,library,now=10000))
        self.assertEqual(self.mocks[4].call_count,2)

    def test_old_server_and_occupied_folder_hold(self):
        from types import SimpleNamespace
        self.build()
        self.mocks[4].side_effect=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            derived.tick(self.config,object(),now=100)
        folder,_,auth=derived.pointers(self.config)[0]
        self.mocks[5].return_value={"state":"not_indexed"}
        derived.tick(self.config,SimpleNamespace(get_json=lambda path:{"serverVersion":"2.36.0"}),now=250)
        self.assertEqual(derived.receipt(folder,auth)["state"],"upgrade_required")
        self.mocks[3].return_value={"exists":True}
        derived.tick(self.config,object(),now=500)
        self.assertEqual(derived.receipt(folder,auth)["state"],"occupied")
        self.mocks[4].assert_called_once()


    def test_corrupt_derived_inventory_remains_protected_in_collection(self):
        from transcriber.workbench import narrator
        self.build()
        folder,pointer,auth=derived.pointers(self.config)[0]
        with patch.object(narrator, "read_config", return_value=self.config), \
                patch.object(self.fixture.app, "projects", return_value={"projects":[{
                    **self.project,"source_sha256":"d"*64,"title":"Fixture","author":"Author",
                    "sections":[0],"segment_count":self.book["plan"]["segment_count"]}],
                    "skipped":0,"truncated":False}), \
                patch.object(self.fixture.app,"library",return_value={"books":[],"skipped":0,
                    "truncated":False,"delivery_available":False}), \
                patch.object(narrator.lifecycle,"annotate_collection"):
            version=self.fixture.app.collection()["groups"][0]["versions"][0]
            self.assertTrue(version["delivery_protected"])
            self.assertIn("derived_delivery",version)
            atomic_bytes(folder/edition.POINTER,b"invalid")
            version=self.fixture.app.collection()["groups"][0]["versions"][0]
            self.assertTrue(version["delivery_protected"])
            self.assertTrue(version["derived_delivery_error"])


    def test_missing_metadata_tag_does_not_retry_or_change_content_acceptance(self):
        self.build()
        derived.tick(self.config,object(),now=100)
        self.mocks[5].return_value={"state":"indexed","item_id":"item","derived_tag":"missing"}
        derived.tick(self.config,object(),now=200)
        folder,_,auth=derived.pointers(self.config)[0]
        self.assertEqual(derived.receipt(folder,auth)["derived_tag"],"missing")
        self.assertEqual(edition.saved(self.book)["delivery"]["derived_tag"],"missing")
        self.assertEqual(derived.receipt(folder,auth)["phase"],"indexed")
        self.assertFalse(auth["production_acceptance"])
        self.assertIsNone(derived.tick(self.config,object(),now=10000))
        self.mocks[4].assert_called_once()

    def test_legacy_indexed_receipt_is_not_republished(self):
        self.build()
        derived.tick(self.config,object(),now=100)
        derived.tick(self.config,object(),now=200)
        folder,_,auth=derived.pointers(self.config)[0]
        prior=derived.receipt(folder,auth)
        legacy=seal({k:v for k,v in prior.items() if k not in ("derived_tag","receipt_id")},"receipt_id")
        atomic_bytes(folder/derived.FILE,canonical(legacy))
        self.assertEqual(derived.receipt(folder,auth),legacy)
        self.assertEqual(derived.status(folder,auth)["derived_tag"],"unknown")
        self.assertIsNone(derived.tick(self.config,object(),now=10000))
        self.mocks[4].assert_called_once()


    def test_authorize_existing_local_edition_without_remastering(self):
        from transcriber.workbench import audiobook_projects
        saved_intent=self.intent
        self.intent=None
        ready=self.build()
        folder=edition.workspace(self.config,self.book["job_id"])
        directory=folder/ready["completion_id"]
        before={p.name:p.read_bytes() for p in directory.iterdir() if p.is_file()}
        self.assertEqual(derived.pointers(self.config),[])
        request={"job_id":self.book["job_id"],"completion_id":ready["completion_id"],
                 "output_sha256":ready["output_sha256"],"project_id":self.project["project_id"],
                 "intent_id":None,"private_research":True,"api_destination":saved_intent["destination_key"]}
        with patch.object(audiobook_projects,"list_projects",return_value={"projects":[self.project],"skipped":0,"truncated":False}), \
                patch.object(derived.api,"resolve_destination",return_value=self.target), \
                patch.object(edition.completion,"assemble") as assemble, \
                patch.object(edition.completion,"build") as build:
            summary=derived.local_summaries(self.config,[self.project])[self.project["project_id"]]
            self.assertTrue(summary["can_deliver"])
            result=derived.authorize_saved(self.config,object(),request)
            self.assertEqual(result["phase"],"pending")
            assemble.assert_not_called()
            build.assert_not_called()
            with self.assertRaises(SynthesisError):
                derived.authorize_saved(self.config,object(),request)
        self.assertEqual(before,{p.name:p.read_bytes() for p in directory.iterdir() if p.is_file()})
        _,_,auth=derived.pointers(self.config)[0]
        self.assertEqual(auth["schema"],derived.SAVED_AUTH)
        self.assertFalse(auth["production_acceptance"])
        derived.tick(self.config,object(),now=100)
        derived.tick(self.config,object(),now=200)
        self.assertEqual(derived.receipt(folder,auth)["phase"],"indexed")
        self.mocks[4].assert_called_once()

    def test_saved_delivery_refuses_changed_approval_and_corruption(self):
        from transcriber.workbench import audiobook_projects
        intent=self.intent
        self.intent=None
        ready=self.build()
        folder=edition.workspace(self.config,self.book["job_id"])
        path=folder/edition.POINTER
        original=path.read_bytes()
        request={"job_id":self.book["job_id"],"completion_id":ready["completion_id"],
                 "output_sha256":ready["output_sha256"],"project_id":self.project["project_id"],
                 "intent_id":None,"private_research":True,"api_destination":intent["destination_key"]}
        with patch.object(audiobook_projects,"list_projects",return_value={"projects":[self.project],"skipped":0,"truncated":False}), \
                patch.object(derived.api,"resolve_destination",return_value=self.target):
            self.intent={**intent,"destination_key":"f"*64}
            with self.assertRaises(SynthesisError):
                derived.authorize_saved(self.config,object(),request)
            with self.assertRaises(SynthesisError):
                derived.authorize_saved(self.config,object(),{**request,"intent_id":intent["intent_id"]})
            self.intent=None
            (folder/ready["completion_id"]/ready["audio"]).write_bytes(b"corrupted")
            with self.assertRaises(SynthesisError):
                derived.authorize_saved(self.config,object(),request)
        self.assertEqual(path.read_bytes(),original)
        self.mocks[4].assert_not_called()


    def test_saved_delivery_endpoint_requires_explicit_consent(self):
        from transcriber.workbench import narrator
        app=self.fixture.app
        request={"job_id":"a"*64,"completion_id":"b"*64,"output_sha256":"c"*64,
                 "project_id":"d"*64,"intent_id":None,"api_destination":"e"*64,"private_research":False}
        with patch.object(derived,"authorize_saved") as authorize:
            with self.assertRaises(narrator.NarratorUIError):
                app.authorize_local_delivery(object(),request)
            authorize.assert_not_called()
            app.running=True
            with self.assertRaises(narrator.NarratorUIError):
                app.authorize_local_delivery(object(),{**request,"private_research":True})
            authorize.assert_not_called()
            self.assertFalse(app.delivery_lock.locked())
