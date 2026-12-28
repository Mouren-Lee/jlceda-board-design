"""Offline tests for the manufacturing export helper."""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from export_manufacture import JS_SOURCE, _decode_file, _safe_filename


class TestManufactureExportHelpers(unittest.TestCase):
    def test_filenames_are_basename_safe_and_get_expected_suffix(self):
        self.assertEqual(
            _safe_filename("Test_Project_CPL", "CPL.csv", ".csv"),
            "Test_Project_CPL.csv",
        )
        self.assertEqual(
            _safe_filename("../escape/Gerber.zip", "Gerber.zip", ".zip"),
            "Gerber.zip",
        )
        self.assertEqual(_safe_filename("", "BOM.csv", ".csv"), "BOM.csv")

    def test_decode_file_accepts_base64_payload(self):
        filename, data = _decode_file(
            {"name": "Gerber", "data": base64.b64encode(b"zip-data").decode("ascii")},
            "Gerber.zip",
            ".zip",
        )
        self.assertEqual(filename, "Gerber.zip")
        self.assertEqual(data, b"zip-data")

    def test_decode_file_rejects_missing_payload(self):
        with self.assertRaises(RuntimeError):
            _decode_file({}, "BOM.csv", ".csv")

    def test_js_uses_official_apis_without_save_dialog(self):
        self.assertIn("getGerberFile", JS_SOURCE)
        self.assertIn("getBomFile", JS_SOURCE)
        self.assertIn("getPickAndPlaceFile", JS_SOURCE)
        self.assertIn("flyingProbeTestingFile: true", JS_SOURCE)
        self.assertIn("btoa", JS_SOURCE)
        self.assertNotIn("sys_FileSystem.saveFile", JS_SOURCE)


if __name__ == "__main__":
    unittest.main()
