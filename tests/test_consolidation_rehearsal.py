import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("consolidation_rehearsal",
    Path(__file__).resolve().parents[1] / "scripts" / "consolidation-rehearsal.py")
REHEARSAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REHEARSAL)


@unittest.skipUnless(shutil.which("git"), "Git required")
class ConsolidationRehearsalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.canonical = self.make_repo("canonical", {"LICENSE": "same license\n",
                                                      "transcriber/__main__.py": "pass\n",
                                                      "README.md": "canonical\n"})
        self.heavy = self.make_repo("heavy", {"LICENSE": "same license\n",
                                              "app.py": "pass\n", "heavy.py": "pass\n",
                                              "README.md": "heavy\n"})

    def make_repo(self, name, files):
        root = self.root / name
        root.mkdir()
        REHEARSAL.git(root, "init", "--object-format=sha1", "--quiet")
        for path, text in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.commit(root)
        return root

    def commit(self, root):
        REHEARSAL.git(root, "add", ".")
        REHEARSAL.git(root, "commit", "--quiet", "-m", "fixture")

    def test_exact_tree_union_and_ancestry_preserves_originals(self):
        before = [REHEARSAL.source_head(root) for root in (self.canonical, self.heavy)]
        (self.heavy / "README.md").write_text("dirty worktree\n", encoding="utf-8")
        (self.heavy / "untracked.txt").write_text("not included\n", encoding="utf-8")
        report = REHEARSAL.rehearsal(self.canonical, self.heavy)
        self.assertEqual(report["verdict"], "HISTORY_TREE_REHEARSAL_PASS")
        self.assertEqual(report["combined_files"], 7)
        self.assertEqual(report["canonical_commit"], before[0])
        self.assertEqual(report["heavy_commit"], before[1])
        self.assertTrue(report["both_histories_reachable"])
        self.assertTrue(report["temporary_repository_removed"])
        self.assertFalse(report["migration_qualified"])
        self.assertFalse(report["published"])
        self.assertEqual(before, [REHEARSAL.source_head(root) for root in (self.canonical, self.heavy)])
        self.assertEqual((self.heavy / "README.md").read_text(encoding="utf-8"), "dirty worktree\n")
        self.assertTrue((self.heavy / "untracked.txt").is_file())
        second = REHEARSAL.rehearsal(self.canonical, self.heavy)
        self.assertEqual(report["combined_tree_sha"], second["combined_tree_sha"])

    def test_license_and_prefix_fail_closed(self):
        (self.heavy / "LICENSE").write_text("different\n", encoding="utf-8")
        self.commit(self.heavy)
        with self.assertRaisesRegex(ValueError, "LICENSE"):
            REHEARSAL.rehearsal(self.canonical, self.heavy)
        (self.heavy / "LICENSE").write_text("same license\n", encoding="utf-8")
        self.commit(self.heavy)
        (self.canonical / "LEGACY-HEAVY").mkdir()
        (self.canonical / "LEGACY-HEAVY" / "existing.txt").write_text("collision", encoding="utf-8")
        self.commit(self.canonical)
        with self.assertRaisesRegex(ValueError, "prefix"):
            REHEARSAL.rehearsal(self.canonical, self.heavy)

    def test_path_validation(self):
        for paths in (("a/F", "A/g"), ("a", "a/b"), ("dir/NUL.txt",), ("file.",)):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                REHEARSAL.validate_paths(dict.fromkeys(paths))
        with self.assertRaises(ValueError):
            REHEARSAL.rehearsal(self.canonical, self.canonical)

    def test_retained_import_uses_audited_head_and_operator_identity(self):
        from unittest.mock import patch
        heavy_head = REHEARSAL.source_head(self.heavy)
        canonical_head = REHEARSAL.source_head(self.canonical)
        stage = self.root / "integration"
        with self.assertRaisesRegex(ValueError, "audited"):
            REHEARSAL.prepare_import(self.canonical, self.heavy, stage, "0" * 40)
        self.assertFalse(stage.exists())
        identity = {"GIT_AUTHOR_NAME": "Operator", "GIT_AUTHOR_EMAIL": "operator@example.invalid",
                    "GIT_COMMITTER_NAME": "Operator", "GIT_COMMITTER_EMAIL": "operator@example.invalid"}
        with patch.object(REHEARSAL, "operator_identity", return_value=identity):
            report = REHEARSAL.prepare_import(self.canonical, self.heavy, stage, heavy_head)
        self.assertEqual(report["verdict"], "LOCAL_HISTORY_IMPORT_READY")
        self.assertEqual(REHEARSAL.sha(stage, "rev-parse", report["integration_ref"]), report["integration_commit"])
        self.assertEqual(REHEARSAL.line(stage, "show", "-s", "--format=%an", report["integration_commit"]), "Operator")
        self.assertEqual(report["combined_files"], 7)
        self.assertFalse(report["published"])
        self.assertFalse(report["history_rights_reviewed"])
        self.assertEqual(REHEARSAL.source_head(self.canonical), canonical_head)
        self.assertEqual(REHEARSAL.source_head(self.heavy), heavy_head)
        self.assertFalse((stage / "legacy-heavy").exists())
        with patch.object(REHEARSAL, "operator_identity", return_value=identity), self.assertRaises(FileExistsError):
            REHEARSAL.prepare_import(self.canonical, self.heavy, stage, heavy_head)
