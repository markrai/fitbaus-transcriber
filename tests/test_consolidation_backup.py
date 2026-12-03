import importlib.util
import io
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("backup_rehearsal",
    Path(__file__).resolve().parents[1] / "scripts" / "consolidation-backup.py")
BACKUP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BACKUP)


class ConsolidationBackupTests(unittest.TestCase):
    def test_gpu_capture_exact_restore_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "work"
            (source / "nested").mkdir(parents=True)
            (source / "nested" / "private.json").write_bytes(b"private text")
            (source / "empty").mkdir()
            archive = root / "work.tar"
            report = BACKUP.capture_gpu(source, archive)
            self.assertEqual(report["verdict"], "DATA_RESTORE_REHEARSAL_PASS")
            self.assertTrue(report["cold_source_bytes_verified"])
            self.assertEqual(report["files"], 1)
            self.assertEqual(report["directories"], 2)
            self.assertEqual(report["restored_bytes"], 12)
            self.assertFalse(report["migration_qualified"])
            self.assertNotIn("private", str(report))
            with self.assertRaises(ValueError):
                BACKUP.capture_gpu(source, archive)
            self.assertEqual((source / "nested" / "private.json").read_bytes(), b"private text")
            self.assertFalse(list(root.glob("fitbaus-restore-*")))

    def test_cpu_integrity_and_corrupt_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "data"
            source.mkdir()
            db = source / "jobs.sqlite3"
            with sqlite3.connect(db) as connection:
                connection.execute("CREATE TABLE example (value TEXT)")
                connection.execute("INSERT INTO example VALUES ('private')")
            connection.close()
            archive = root / "data.tar"
            with tarfile.open(archive, "w") as writer:
                writer.add(source, arcname=".")
            result = BACKUP.verify(archive, "cpu")
            self.assertEqual(result["sqlite_integrity_checks"], 1)
            self.assertFalse(result["cold_source_bytes_verified"])
            db.write_bytes(b"not sqlite")
            with tarfile.open(archive, "w") as writer:
                writer.add(source, arcname=".")
            with self.assertRaises(sqlite3.Error):
                BACKUP.verify(archive, "cpu")

    def test_bad_entries_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "data.tar"
            for name, kind in (("../escape", tarfile.REGTYPE), ("a", tarfile.SYMTYPE),
                               ("a", tarfile.LNKTYPE), ("NUL.txt", tarfile.REGTYPE)):
                with self.subTest(name=name, kind=kind):
                    with tarfile.open(archive, "w") as writer:
                        info = tarfile.TarInfo(name)
                        info.type = kind
                        info.linkname = "target"
                        writer.addfile(info, io.BytesIO(b""))
                    with self.assertRaises(ValueError):
                        BACKUP.verify(archive, "gpu")
            self.assertFalse((root / "escape").exists())
