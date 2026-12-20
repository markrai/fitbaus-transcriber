import os
import io
import json
import threading
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from transcriber.narrator_synthesis import canonical, seal, sha, SynthesisError, JOB_SCHEMA
from transcriber.workbench import audiobook_cleanup as cleanup
from transcriber.workbench.audiobook_library import list_books, open_verified, release_proof
from transcriber.workbench.audiobook_delivery import (DESTINATION_ENV, delivery_root, publish_file,
    deliver_project, delivery_receipt, delivery_summary, destination_identity)
from transcriber.workbench.audiobook_projects import save_project
from transcriber.workbench.narrator import NarratorWorkbench, NarratorUIError
from transcriber.workbench.coordinator import Library
from transcriber.workbench import audiobook_api_delivery as api_delivery


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Resolve macOS's /var -> /private/var link: delivery deliberately refuses linked folders.
        root = Path(temporary.name).resolve()
        self.config = {"work_dir": str(root / "workspace")}
        self.target = root / "library"
        self.target.mkdir()
        self.job = "a" * 64
        self.raw = b"fixture audiobook"
        self.directory = Path(self.config["work_dir"]) / "audiobooks" / self.job
        self.directory.mkdir(parents=True)
        self.record = seal({"schema": "fitbaus.narrator-audiobook/v1",
                            "job_id": self.job, "plan_sha256": "b" * 64,
                            "title": "../Unsafe title", "author": "Writer",
                            "chapters": [], "seconds": 1.0,
                            "m4b_sha256": sha(self.raw), "m4b_bytes": len(self.raw),
                            "peak_dbfs": -3.0, "chapter_pause_s": 1.0, "bitrate": "64k",
                            "research_only": True, "synthesis_qualified": False}, "book_id")
        (self.directory / "book.json").write_bytes(canonical(self.record))
        (self.directory / "book.m4b").write_bytes(self.raw)
        environment = patch.dict(os.environ, {DESTINATION_ENV: str(self.target)})
        environment.start()
        self.addCleanup(environment.stop)

    def publish(self):
        return publish_file(self.config, self.job, self.record["book_id"])

    def test_verified_idempotent_non_overwriting_delivery(self):
        self.assertEqual(self.publish()["state"], "delivered")
        files = list(self.target.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].suffix, ".m4b")
        self.assertEqual(files[0].read_bytes(), self.raw)
        self.assertEqual(self.publish()["state"], "already_delivered")
        files[0].write_bytes(b"x" * len(self.raw))
        with self.assertRaises(SynthesisError):
            self.publish()
        self.assertEqual(files[0].read_bytes(), b"x" * len(self.raw))
        self.assertEqual(list(self.target.iterdir()), files)

    def test_changed_source_and_stale_version_fail(self):
        with self.assertRaises(SynthesisError):
            publish_file(self.config, self.job, "c" * 64)
        (self.directory / "book.m4b").write_bytes(b"x" * len(self.raw))
        with self.assertRaises(SynthesisError):
            self.publish()
        self.assertEqual(list(self.target.iterdir()), [])

    def test_disabled_and_overlapping_destination(self):
        for path in ("", "relative", self.config["work_dir"]):
            with patch.dict(os.environ, {DESTINATION_ENV: path}):
                with self.assertRaises(SynthesisError):
                    delivery_root(self.config)

    def project(self):
        raw = b"fixture epub bytes"
        source = {"source_sha256": sha(raw), "manifest_sha256": "c" * 64,
                  "title": self.record["title"], "author": self.record["author"]}
        plan = {"plan_sha256": self.record["plan_sha256"], "segment_count": 1,
                "segments": [{"section_index": 0}]}
        return save_project(self.config, source, plan, raw), raw

    def test_grouped_delivery_is_verified_idempotent_and_persisted(self):
        project, raw = self.project()
        destination = destination_identity()
        args = (self.config, self.job, self.record["book_id"], project["project_id"], destination)
        self.assertEqual(deliver_project(*args)["state"], "delivered")
        folder, = self.target.iterdir()
        self.assertTrue(folder.is_dir())
        self.assertEqual((folder / "book.m4b").read_bytes(), self.raw)
        self.assertEqual((folder / "source.epub").read_bytes(), raw)
        self.assertIn(b"AI-generated", (folder / "reader.txt").read_bytes())
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "transferred")
        self.assertEqual(deliver_project(*args)["state"], "already_delivered")
        with self.assertRaises(SynthesisError):
            self.publish()
        (folder / "source.epub").write_bytes(b"modified")
        with self.assertRaises(SynthesisError):
            deliver_project(*args)
        self.assertEqual((folder / "source.epub").read_bytes(), b"modified")
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "failed")

    def test_offline_delivery_can_be_retried_without_synthesis(self):
        project, raw = self.project()
        destination = destination_identity()
        args = (self.config, self.job, self.record["book_id"], project["project_id"], destination)
        self.target.rmdir()
        with self.assertRaises(SynthesisError):
            deliver_project(*args)
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "failed")
        self.target.mkdir()
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            self.assertEqual(app.deliver(request)["state"], "delivered")
        self.assertEqual(delivery_receipt(self.config, self.job, self.record["book_id"])["state"], "transferred")

    def test_existing_flat_delivery_is_not_duplicated(self):
        project, _ = self.project()
        self.publish()
        result = deliver_project(self.config, self.job, self.record["book_id"], project["project_id"],
                                 destination_identity())
        self.assertEqual(result["state"], "already_delivered")
        self.assertFalse(result["bundle"])
        self.assertEqual(len(list(self.target.iterdir())), 1)
        self.assertEqual(delivery_summary(self.config, self.job, self.record["book_id"]), "audio_only")

    def test_changed_destination_fails_without_copy(self):
        project, _ = self.project()
        previous = destination_identity()
        other = self.target.parent / "other"
        other.mkdir()
        with patch.dict(os.environ, {DESTINATION_ENV: str(other)}):
            with self.assertRaises(SynthesisError):
                deliver_project(self.config, self.job, self.record["book_id"], project["project_id"], previous)
            self.assertEqual(list(other.iterdir()), [])

    def test_existing_local_book_with_saved_project_uses_grouped_delivery(self):
        project, raw = self.project()
        app = NarratorWorkbench()
        app.book = {"job_id": self.job, "assembled": {"book_id": self.record["book_id"]},
                    "delivery": "local"}
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            result = app.deliver(request)
            self.assertTrue(result["bundle"])
            self.assertEqual(app.book["delivery"], "transferred")
            self.assertEqual(app.deliver(request)["state"], "already_delivered")
        folder, = self.target.iterdir()
        self.assertEqual((folder / "book.m4b").read_bytes(), self.raw)
        self.assertEqual((folder / "source.epub").read_bytes(), raw)
        receipt = delivery_receipt(self.config, self.job, self.record["book_id"])
        self.assertEqual(receipt["project_id"], project["project_id"])

    def test_ambiguous_matching_project_cannot_fall_back_to_flat_delivery(self):
        project, _ = self.project()
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config), \
                patch("transcriber.workbench.narrator.list_projects", return_value={
                    "projects": [project, {**project, "project_id": "d" * 64}],
                    "truncated": False, "skipped": 0}):
            with self.assertRaises(NarratorUIError):
                app.deliver(request)
        self.assertEqual(list(self.target.iterdir()), [])

    def api_server(self):
        state = {"files": {}, "uploads": 0, "permission": True, "drop": False, "indexed": False,
                 "version": "2.36.0"}
        directory = api_delivery.directory_name(self.record)
        item_path = "/private-books/" + directory

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_value(self, value, status=200):
                raw = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def authorized(self):
                return self.headers.get("Authorization") == "Bearer fixture-token"

            def do_POST(self):
                if not self.authorized():
                    return self.send_value({}, 401)
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/api/authorize":
                    return self.send_value({"user": {"id": "fixture-user", "isActive": True,
                                                     "permissions": {"upload": state["permission"]}}})
                if self.path == "/api/filesystem/pathexists":
                    data = json.loads(raw)
                    state["path_probe"] = data
                    return self.send_value({"exists": bool(state["files"])})
                if self.path == "/api/upload":
                    state["uploads"] += 1
                    mime = BytesParser(policy=default).parsebytes(
                        b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
                    state["fields"] = {}
                    for part in mime.iter_parts():
                        name = part.get_filename()
                        payload = part.get_payload(decode=True)
                        if name:
                            state["files"][name] = payload
                        else:
                            state["fields"][part.get_param("name", header="content-disposition")] = payload.decode()
                    if state["drop"]:
                        self.close_connection = True
                        return
                    return self.send_value({})
                return self.send_value({}, 404)

            def do_GET(self):
                if not self.authorized():
                    return self.send_value({}, 401)
                if self.path == "/status":
                    return self.send_value({"app":"audiobookshelf","serverVersion":state["version"],"isInit":True})
                if self.path == "/api/libraries":
                    return self.send_value({"libraries": [
                        {"id": "books", "name": "Private books", "mediaType": "book",
                         "folders": [{"id": "folder", "fullPath": "/private-books"}]},
                        {"id": "podcasts", "name": "Podcasts", "mediaType": "podcast", "folders": []}]})
                if self.path.startswith("/api/libraries/books/items?"):
                    return self.send_value({"total": int(state["indexed"]),
                                            "results": [{"id": "item", "path": item_path}] if state["indexed"] else []})
                if self.path == "/api/items/item?expanded=1":
                    def file(name, ino):
                        return {"ino": ino, "metadata": {"path": item_path + "/" + name,
                                                        "size": len(state["files"][name])}}
                    return self.send_value({"id": "item", "libraryId": "books", "path": item_path,
                                            "isMissing": False, "isInvalid": False,
                                            "media": {"audioFiles": [file("book.m4b", "audio")],
                                                      "ebookFile": file("source.epub", "ebook"),
                                                      "tags": state.get("tags", [])}})
                names = {"/api/items/item/file/audio": "book.m4b", "/api/items/item/file/ebook": "source.epub"}
                if self.path in names:
                    raw = state["files"][names[self.path]]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                return self.send_value({}, 404)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        library = Library("http://127.0.0.1:" + str(server.server_port), "fixture", "fixture-token")
        return library, state

    def test_api_lifecycle_upload_existing_mastered_book_and_verify_remote_bytes(self):
        project, raw = self.project()
        library, state = self.api_server()
        rows = api_delivery.destinations(library)
        self.assertEqual([row["label"] for row in rows], ["Private books"])
        target = api_delivery.resolve_destination(library, rows[0]["key"])
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            result = app.deliver_api(library, request, target)
            self.assertEqual(result["state"], "transferred")
            self.assertEqual(state["uploads"], 1)
            self.assertEqual(state["files"]["book.m4b"], self.raw)
            self.assertEqual(state["files"]["source.epub"], raw)
            self.assertNotIn("metadata.json", state["files"])
            self.assertEqual(state["fields"]["overwrite"], "false")
            self.assertEqual(state["fields"]["folder"], "folder")
            self.assertEqual(state["path_probe"]["directory"], state["fields"]["title"])
            self.assertEqual(app.check_index(library, {k: v for k, v in request.items()
                                                        if k != "private_research"})["state"], "not_indexed")
            state["indexed"] = True
            check = app.check_index(library, {"job_id": self.job, "book_id": self.record["book_id"]})
            self.assertEqual(check["state"], "indexed")
            self.assertEqual(app.deliver_api(library, request, target)["state"], "indexed")
            self.assertEqual(state["uploads"], 1)
            state["files"]["source.epub"] = b"x" * len(raw)
            self.assertEqual(app.check_index(library, {"job_id": self.job, "book_id": self.record["book_id"]})["state"],
                             "conflict")
            self.assertEqual(state["uploads"], 1)
            state["files"]["source.epub"] = raw
            state["files"]["book.m4b"] = b"x" * len(self.raw)
            self.assertEqual(app.check_index(library, {"job_id": self.job, "book_id": self.record["book_id"]})["state"],
                             "conflict")
        self.assertEqual(api_delivery.api_receipt(self.config, self.job, self.record["book_id"])["project_id"],
                         project["project_id"])

    def test_derived_upload_sidecar_and_index_tag_observation(self):
        project, raw = self.project()
        library, state = self.api_server()
        target = api_delivery.destinations(library)[0]["target"]
        record = {**self.record, "production_acceptance": False}
        api_delivery.upload(library, target, record, raw, io.BytesIO(self.raw), len(self.raw))
        self.assertEqual(state["files"]["book.m4b"], self.raw)
        self.assertEqual(state["files"]["source.epub"], raw)
        self.assertEqual(json.loads(state["files"]["metadata.json"]), {"tags": [api_delivery.DERIVED_TAG]})
        self.assertEqual(state["fields"]["title"], api_delivery.directory_name(self.record))
        self.assertEqual(state["fields"]["overwrite"], "false")
        state["indexed"] = True
        state["tags"] = ["Existing tag", api_delivery.DERIVED_TAG]
        result = api_delivery.find_index(library, target, record, project)
        self.assertEqual(result["state"], "indexed")
        self.assertEqual(result["derived_tag"], "confirmed")
        state["tags"] = ["Existing tag"]
        result = api_delivery.find_index(library, target, record, project)
        self.assertEqual(result["state"], "indexed")
        self.assertEqual(result["derived_tag"], "missing")
        state["tags"] = None
        self.assertEqual(api_delivery.find_index(library, target, record, project)["derived_tag"], "unknown")
        self.assertNotIn("derived_tag", api_delivery.find_index(library, target, self.record, project))
        self.assertEqual(state["uploads"], 1)

    def test_api_ambiguous_response_reconciles_without_second_upload(self):
        project, _ = self.project()
        library, state = self.api_server()
        target = api_delivery.destinations(library)[0]["target"]
        args = (self.config, library, self.job, self.record["book_id"], project["project_id"], target)
        state["drop"] = True
        with self.assertRaises(SynthesisError):
            api_delivery.deliver_api(*args)
        self.assertEqual(api_delivery.api_summary(self.config, self.job, self.record["book_id"])["state"], "uncertain")
        self.assertEqual(api_delivery.deliver_api(*args)["state"], "not_indexed")
        state["indexed"] = True
        self.assertEqual(api_delivery.deliver_api(*args)["state"], "indexed")
        self.assertEqual(state["uploads"], 1)
        with self.assertRaises(SynthesisError):
            api_delivery.deliver_api(*args[:-1], {**target, "account": "different-user"})
        self.assertEqual(state["uploads"], 1)

    def test_uncertain_recovery_requires_absence_and_new_server(self):
        from transcriber.workbench import audiobook_upload_recovery as recovery
        project, _ = self.project()
        library, state = self.api_server()
        target = api_delivery.destinations(library)[0]["target"]
        args = (self.config, library, self.job, self.record["book_id"], project["project_id"], target)
        state["drop"] = True
        with patch.object(api_delivery.time,"time",return_value=100):
            with self.assertRaises(SynthesisError):
                api_delivery.deliver_api(*args)
        recover = lambda now: api_delivery.recover_uncertain(
            self.config,library,self.job,self.record["book_id"],can_upload=True,now=now,index_state="not_indexed")
        self.assertEqual(recover(300),"occupied")
        self.assertEqual(state["uploads"],1)
        state["files"].clear()
        self.assertEqual(recover(400),"upgrade_required")
        state["version"]="2.39.0"
        self.assertEqual(recover(500),"settling")
        self.assertEqual(recover(550),"settling")
        state["drop"]=False
        self.assertEqual(recover(560),"transferred")
        self.assertEqual(state["uploads"],2)
        journal=recovery.read(self.directory,self.record["book_id"],target)
        self.assertEqual(journal["attempts"],[100,560])
        self.assertEqual(recover(800),"not_indexed")
        self.assertEqual(state["uploads"],2)

    def release_fixture(self):
        job = seal({"schema": JOB_SCHEMA, "plan_sha256": self.record["plan_sha256"],
                    "segment_count": 1, "adapter_sha256": "d" * 64,
                    "reference_profile_sha256": "e" * 64,
                    "research_only": True, "synthesis_qualified": False}, "job_id")
        old_directory = self.directory
        self.job = job["job_id"]
        self.directory = old_directory.with_name(self.job)
        old_directory.rename(self.directory)
        self.record = seal({**{k: v for k, v in self.record.items() if k != "book_id"},
                            "job_id": self.job}, "book_id")
        (self.directory / "book.json").write_bytes(canonical(self.record))
        checkpoints = Path(self.config["work_dir"]) / "narrator-research" / self.job
        checkpoints.mkdir(parents=True)
        (checkpoints / "job.json").write_bytes(canonical(job))
        (checkpoints / "000000.wav").write_bytes(b"checkpoint")
        project, raw = self.project()
        library, state = self.api_server()
        target = api_delivery.destinations(library)[0]["target"]
        api_delivery.deliver_api(self.config, library, self.job, self.record["book_id"],
                                 project["project_id"], target)
        state["indexed"] = True
        return project, raw, library, state, checkpoints

    def test_release_requires_fresh_verification_and_retains_publication(self):
        project, raw, library, state, checkpoints = self.release_fixture()
        app = NarratorWorkbench()
        request = {"action": "review", "kind": "release", "identity": self.job}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config), \
                patch("transcriber.workbench.narrator.gpu_ownership.acquire", return_value=("fixture", {})), \
                patch("transcriber.workbench.narrator.gpu_ownership.release"):
            review = app.storage_cleanup(request)
            self.assertEqual(review["bytes"], len(self.raw) + sum(p.stat().st_size for p in checkpoints.iterdir()))
            self.assertEqual(review["job_count"], 1)
            confirm = {**request, "action": "delete", "token": review["token"], "confirm": True}
            with self.assertRaises(NarratorUIError):
                app.storage_cleanup(confirm)
            state["files"]["book.m4b"] = b"x" * len(self.raw)
            with self.assertRaisesRegex(NarratorUIError, "Remote audio and EPUB"):
                app.storage_cleanup(confirm, library=library)
            self.assertTrue(checkpoints.exists())
            self.assertEqual((self.directory / "book.m4b").read_bytes(), self.raw)
            state["files"]["book.m4b"] = self.raw
            result = app.storage_cleanup(confirm, library=library)
            self.assertFalse(result["cleanup_pending"])
            self.assertFalse(checkpoints.exists())
            self.assertFalse((self.directory / "book.m4b").exists())
            self.assertEqual(state["files"]["source.epub"], raw)
            self.assertEqual(state["files"]["book.m4b"], self.raw)
            self.assertIsNotNone(release_proof(self.config, self.record))
            book = list_books(self.config)["books"][0]
            self.assertEqual(book["book_id"], self.record["book_id"])
            self.assertFalse(book["local_audio"])
            with self.assertRaises(OSError):
                open_verified(self.config, self.job)
            app = NarratorWorkbench()
            identity = {"job_id": self.job, "book_id": self.record["book_id"]}
            state["permission"] = False
            self.assertEqual(app.check_index(library, identity)["state"], "indexed")
            version = app.collection()["groups"][0]["versions"][0]
            self.assertEqual(version["lifecycle"]["stage"], "remote_only")
            state["indexed"] = False
            self.assertEqual(app.check_index(library, identity)["state"], "not_indexed")
            version = app.collection()["groups"][0]["versions"][0]
            self.assertEqual(version["lifecycle"]["stage"], "needs_attention")
            self.assertFalse(version["books"][0]["local_audio"])
            self.assertEqual(state["uploads"], 1)
        self.assertEqual(api_delivery.api_receipt(self.config, self.job, self.record["book_id"])["project_id"],
                         project["project_id"])

    def test_release_cleanup_rollback_and_recovery(self):
        _, _, library, state, checkpoints = self.release_fixture()
        plan = cleanup.release_plan(self.config, self.job)
        rename = os.rename
        calls = 0

        def fail_second(source, target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("fixture staging failure")
            return rename(source, target)

        with patch.object(cleanup.os, "rename", side_effect=fail_second):
            with self.assertRaisesRegex(SynthesisError, "original storage restored"):
                cleanup.release_local(self.config, library, self.job, plan["token"])
        self.assertFalse(cleanup.pending_cleanup(self.config))
        self.assertTrue(checkpoints.exists())
        self.assertEqual((self.directory / "book.m4b").read_bytes(), self.raw)
        plan = cleanup.release_plan(self.config, self.job)
        with patch.object(cleanup.shutil, "rmtree", side_effect=OSError("fixture cleanup failure")):
            result = cleanup.release_local(self.config, library, self.job, plan["token"])
        self.assertTrue(result["cleanup_pending"])
        self.assertTrue(cleanup.pending_cleanup(self.config))
        cleanup.recover_cleanup(self.config)
        self.assertFalse(cleanup.pending_cleanup(self.config))
        self.assertFalse(list_books(self.config)["books"][0]["local_audio"])
        self.assertEqual(state["uploads"], 1)

    def test_missing_audio_without_release_proof_not_treated_as_published(self):
        (self.directory / "book.m4b").unlink()
        result = list_books(self.config)
        self.assertEqual(result["books"], [])
        self.assertEqual(result["skipped"], 1)

    def test_api_discovery_requires_upload_permission(self):
        library, state = self.api_server()
        state["permission"] = False
        self.assertEqual(api_delivery.destinations(library), [])
        self.assertEqual(state["uploads"], 0)

    def test_multipart_reports_exact_length_and_rejects_changed_bytes(self):
        progress = []
        raw = b"a" * 150000
        body = api_delivery.Multipart({"title": "Title"}, [
            ("book.m4b", "audio/mp4", io.BytesIO(raw), len(raw), sha(raw))],
            lambda sent, total: progress.append((sent, total)))
        chunks = list(body)
        self.assertEqual(sum(map(len, chunks)), body.length)
        self.assertLessEqual(max(map(len, chunks)), api_delivery.CHUNK)
        self.assertEqual(progress[-1], (body.length, body.length))
        corrupt = api_delivery.Multipart({}, [("book.m4b", "audio/mp4", io.BytesIO(b"bad"), 3, sha(b"yes"))])
        with self.assertRaises(SynthesisError):
            list(corrupt)

    def test_explicit_approval_and_idle_required(self):
        app = NarratorWorkbench()
        request = {"job_id": self.job, "book_id": self.record["book_id"], "private_research": True}
        with patch("transcriber.workbench.narrator.read_config", return_value=self.config):
            with self.assertRaises(NarratorUIError):
                app.deliver({**request, "private_research": False})
            app.running = True
            with self.assertRaises(NarratorUIError):
                app.deliver(request)
            app.running = False
            self.assertEqual(app.deliver(request)["state"], "delivered")


if __name__ == "__main__":
    unittest.main()


