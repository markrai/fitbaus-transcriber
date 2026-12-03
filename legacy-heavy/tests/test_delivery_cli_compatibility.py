from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch


class DeliveryCLICompatibilityTests(unittest.TestCase):
    def test_legacy_entrypoint_keeps_original_default_work_directory(self):
        from transcriber.enrichment import epub_delivery
        root = Path(__file__).resolve().parents[1]
        with patch.object(epub_delivery, "main", return_value=0) as main, self.assertRaises(SystemExit) as error:
            runpy.run_path(str(root / "epub_delivery.py"), run_name="__main__")
        self.assertEqual(error.exception.code, 0)
        main.assert_called_once_with(default_work_dir=root / "work")
