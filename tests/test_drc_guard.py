"""Offline tests for the DRC iteration guard and project snapshot restore."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from drc_guard import (
    create_project_snapshot,
    evaluate_drc_history,
    restore_project_snapshot,
    verify_project_snapshot,
)


class TestDrcHistory(unittest.TestCase):
    def test_clean_history_stops(self):
        result = evaluate_drc_history([10, 6, 0])
        self.assertTrue(result["tripped"] is False)
        self.assertEqual(result["action"], "none")
        self.assertEqual(result["reason"], "drc_clean")

    def test_improving_history_continues(self):
        result = evaluate_drc_history([10, 6])
        self.assertFalse(result["tripped"])
        self.assertEqual(result["action"], "next_fix")
        self.assertEqual(result["remaining_attempts"], 2)

    def test_regression_trips_immediately(self):
        result = evaluate_drc_history([10, 12])
        self.assertTrue(result["tripped"])
        self.assertEqual(result["reason"], "regressed")
        self.assertEqual(result["action"], "restore_backup")

    def test_two_flat_attempts_trip(self):
        result = evaluate_drc_history([4, 4, 4])
        self.assertTrue(result["tripped"])
        self.assertEqual(result["reason"], "no_progress")
        self.assertEqual(result["remaining_attempts"], 0)

    def test_one_flat_attempt_still_allows_one_more(self):
        result = evaluate_drc_history([4, 4])
        self.assertFalse(result["tripped"])
        self.assertEqual(result["remaining_attempts"], 1)

    def test_empty_history_is_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_drc_history([])


class TestProjectSnapshotGuard(unittest.TestCase):
    def test_file_snapshot_verify_and_restore(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project = root / "demo.eprj2"
            project.write_bytes(b"original-project")
            manifest = create_project_snapshot(project, root / "backup")
            self.assertTrue(verify_project_snapshot(manifest)["passed"])
            project.write_bytes(b"bad-edit")
            self.assertTrue(verify_project_snapshot(manifest)["passed"])
            with self.assertRaises(ValueError):
                restore_project_snapshot(manifest, confirm=False)
            restored = restore_project_snapshot(manifest, confirm=True)
            self.assertEqual(project.read_bytes(), b"original-project")
            self.assertTrue(Path(restored["preserved_path"]).exists())
            self.assertEqual(Path(restored["preserved_path"]).read_bytes(), b"bad-edit")

    def test_directory_snapshot_restores_whole_project_tree(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project = root / "demo.eprj3"
            (project / "pcb").mkdir(parents=True)
            (project / "demo.eprj3").write_text("index", encoding="utf-8")
            (project / "pcb" / "board.epcb2").write_text("original-board", encoding="utf-8")
            manifest = create_project_snapshot(project, root / "backup")
            self.assertTrue(verify_project_snapshot(manifest)["passed"])
            (project / "pcb" / "board.epcb2").write_text("bad-board", encoding="utf-8")
            (project / "pcb" / "extra.epcb2").write_text("extra", encoding="utf-8")
            restored = restore_project_snapshot(manifest, confirm=True)
            self.assertEqual(
                (project / "pcb" / "board.epcb2").read_text(encoding="utf-8"),
                "original-board",
            )
            self.assertFalse((project / "pcb" / "extra.epcb2").exists())
            preserved = Path(restored["preserved_path"])
            self.assertTrue((preserved / "pcb" / "extra.epcb2").exists())

    def test_eprj3_index_file_promotes_to_whole_directory_snapshot(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project_dir = root / "Board_eprj3"
            (project_dir / "pcb").mkdir(parents=True)
            index_file = project_dir / "Board_eprj3.eprj3"
            index_file.write_text('{"format":"folder"}', encoding="utf-8")
            pcb_file = project_dir / "pcb" / "PCB1.epcb2"
            pcb_file.write_text("good-pcb-stream", encoding="utf-8")

            manifest = create_project_snapshot(index_file, root / "backup")
            self.assertEqual(manifest["kind"], "directory")
            self.assertEqual(Path(manifest["project_path"]), project_dir.resolve())
            self.assertEqual(Path(manifest["index_path"]), index_file.resolve())
            self.assertTrue(verify_project_snapshot(manifest)["passed"])

            pcb_file.write_text("corrupted-pcb-stream", encoding="utf-8")
            restore_project_snapshot(manifest, confirm=True)
            self.assertEqual(pcb_file.read_text(encoding="utf-8"), "good-pcb-stream")

            with self.assertRaises(ValueError):
                create_project_snapshot(index_file, project_dir / "backup")

    def test_modified_backup_fails_verification(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project = root / "demo.eprj2"
            project.write_bytes(b"original")
            manifest = create_project_snapshot(project, root / "backup")
            Path(manifest["backup_path"]).write_bytes(b"tampered")
            verification = verify_project_snapshot(manifest)
            self.assertFalse(verification["passed"])
            self.assertEqual(verification["reason"], "digest_mismatch")


if __name__ == "__main__":
    unittest.main()
