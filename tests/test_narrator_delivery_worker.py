import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from transcriber.workbench import audiobook_delivery_worker as worker
from transcriber.narrator_synthesis import canonical, sha


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = {"work_dir":temporary.name}
        self.job,self.book,self.project = "a"*64,"b"*64,"c"*64
        self.target = {"server":"https://fixture.test","account":"reader","library":"books",
                       "folder":"folder","root":"/books"}
        self.key = sha(canonical(self.target))
        (Path(temporary.name)/"audiobooks"/self.job).mkdir(parents=True)
        self.receipt = None
        self.row = {"job_id":self.job,"book_id":self.book,"plan_sha256":"d"*64,"local_audio":True}
        self.project_row = {"project_id":self.project,"plan_sha256":"d"*64}
        self.intent = {"mode":"api","destination_key":self.key}
        self.library = object()
        self.patches = [
            patch.object(worker,"list_books",return_value={"books":[self.row],"truncated":False,"skipped":0}),
            patch.object(worker,"list_projects",return_value={"projects":[self.project_row],"truncated":False,"skipped":0}),
            patch.object(worker.lifecycle,"read_intent",side_effect=lambda *a:self.intent),
            patch.object(worker.lifecycle,"require_destination"),
            patch.object(worker,"delivery_receipt",return_value=None),
            patch.object(worker.api,"api_receipt",side_effect=lambda *a:self.receipt),
            patch.object(worker.api,"library_access",return_value=([{"key":self.key,"target":self.target}],True)),
            patch.object(worker.api,"prepare_delivery",side_effect=lambda *a:self.set_phase("pending")),
            patch.object(worker.api,"deliver_api",side_effect=lambda *a:self.transfer()),
            patch.object(worker.api,"check_api_index",side_effect=lambda *a:{"state":"not_indexed"}),
            patch.object(worker.api,"recover_uncertain",side_effect=lambda *a,**kw:kw["index_state"]),
        ]
        self.mocks = [p.start() for p in self.patches]
        for p in self.patches:
            self.addCleanup(p.stop)

    def set_phase(self,phase):
        self.receipt = {"state":phase,"target":self.target,"project_id":self.project}
        return self.receipt

    def transfer(self):
        self.set_phase("transferred")
        return {"state":"transferred"}

    def tick(self,now):
        return worker.tick(self.config,self.library,now=now)

    def test_approved_intent_recovers_without_browser_and_never_reuploads(self):
        self.assertEqual(self.tick(100)["state"],"transferred")
        self.mocks[8].assert_called_once()
        self.assertIsNone(self.tick(101))
        self.tick(116)
        self.mocks[8].assert_called_once()
        self.mocks[9].assert_called_once()
        self.mocks[9].side_effect = lambda *a: (self.set_phase("indexed"),{"state":"indexed"})[1]
        self.assertEqual(self.tick(1000)["state"],"indexed")
        self.assertIsNone(self.tick(2000))

    def test_uncertain_upload_only_reconciles(self):
        self.set_phase("uncertain")
        self.tick(100)
        self.mocks[8].assert_not_called()
        self.mocks[9].assert_called_once()

    def test_no_intent_or_wrong_account_never_uploads(self):
        self.intent = None
        self.assertIsNone(self.tick(100))
        self.intent = {"mode":"api","destination_key":self.key}
        self.mocks[6].return_value = ([],True)
        self.assertIsNone(self.tick(200))
        self.mocks[7].assert_not_called()
        self.mocks[8].assert_not_called()

    def test_conflict_and_retry_budget_persist(self):
        self.set_phase("uncertain")
        self.mocks[9].side_effect = None
        self.mocks[9].return_value = {"state":"conflict"}
        self.tick(100)
        self.assertIsNone(self.tick(10000))
        self.assertEqual(worker.summary(self.config,self.job,self.book)["state"],"conflict")
        worker.monitor_path(self.config,self.job).unlink()
        self.mocks[9].return_value = {"state":"not_indexed"}
        for i in range(worker.MAX_CHECKS):
            self.tick(20000+i*1000)
        self.assertIsNone(self.tick(100000))
        self.assertEqual(worker.summary(self.config,self.job,self.book)["state"],"exhausted")

    def test_interrupted_upload_reservation_is_not_repeated(self):
        def interrupted(*args):
            self.set_phase("uncertain")
            raise KeyboardInterrupt()
        self.mocks[8].side_effect = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.tick(100)
        self.assertEqual(worker.read_monitor(self.config,self.job,self.book)["state"],"attempting")
        self.tick(200)
        self.mocks[8].assert_called_once()
        self.mocks[9].assert_called_once()

    def test_removed_intent_before_receipt_never_uploads(self):
        self.mocks[2].side_effect = [self.intent,None]
        self.assertIsNone(self.tick(100))
        self.mocks[7].assert_not_called()
        self.mocks[8].assert_not_called()
