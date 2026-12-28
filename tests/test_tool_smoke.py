"""Offline smoke tests for the higher-risk helper scripts."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent
if str(TEST_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_DIR))

from common import FIXTURES, SCRIPTS, run_script

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from export_pcb_snapshot import resolve_project


def write_record(path: Path, doc_type: str, uuid: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = {"type": "DOCHEAD", "ticket": 1, "id": "doc"}
    payload = {"docType": doc_type, "uuid": uuid}
    path.write_text(
        json.dumps(prefix, ensure_ascii=False)
        + "||"
        + json.dumps(payload, ensure_ascii=False)
        + "|\n",
        encoding="utf-8",
    )


class TestToolSmoke(unittest.TestCase):
    def test_resolve_project_accepts_eprj3_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "Demo_eprj3"
            root.mkdir()
            index = root / "Demo.eprj3"
            index.write_text("{}", encoding="utf-8")
            self.assertEqual(resolve_project(root), index.resolve())
            self.assertEqual(resolve_project(index), index.resolve())

            eprj2 = Path(temp_dir) / "Demo.eprj2"
            eprj2.write_text("", encoding="utf-8")
            self.assertEqual(resolve_project(eprj2), eprj2.resolve())

            with self.assertRaises(RuntimeError):
                resolve_project(Path(temp_dir) / "not-a-project.txt")
            with self.assertRaises(RuntimeError):
                resolve_project(Path(temp_dir))

    def test_check_eprj2_minimal_project(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_path = Path(temp_dir) / "Minimal.eprj2"
            connection = sqlite3.connect(project_path)
            connection.executescript(
                """
                CREATE TABLE projects (
                    uuid TEXT, branch_uuid TEXT, name TEXT, updated_at TEXT,
                    boards TEXT, pcb_count INTEGER
                );
                CREATE TABLE branches (uuid TEXT, name TEXT, history_uuid TEXT);
                CREATE TABLE project_structures (
                    id INTEGER, project_uuid TEXT, branch_uuid TEXT, structure TEXT
                );
                CREATE TABLE history_data (id INTEGER, dataStr TEXT);
                CREATE TABLE project_images (id INTEGER);
                CREATE TABLE project_history_a1b2c3 (id INTEGER);
                """
            )
            connection.execute(
                "INSERT INTO projects VALUES (?,?,?,?,?,?)",
                ("p1", "a1b2c3", "Minimal", "2026-12-28 00:00:00", "{}", 1),
            )
            connection.execute(
                "INSERT INTO branches VALUES (?,?,?)",
                ("a1b2c3", "main", "h1"),
            )
            structure = {
                "boards": {"b1": {"title": "Board1"}},
                "schematics": {"s1": {"name": "Sch1", "board": "b1"}},
                "sheets": {
                    "sh1": {"title": "P1", "schematic_uuid": "s1"}
                },
                "pcbs": {"p1": {"title": "PCB1", "board": "b1"}},
                "panels": {},
                "blockSymbols": {},
            }
            connection.execute(
                "INSERT INTO project_structures VALUES (?,?,?,?)",
                (1, "p1", "a1b2c3", json.dumps(structure)),
            )
            connection.execute("INSERT INTO history_data VALUES (?,?)", (1, None))
            connection.commit()
            connection.close()

            process = run_script(
                "check_eprj2.py", project_path, "--json", "--no-backup-scan"
            )
            self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
            report = json.loads(process.stdout)
            self.assertTrue(report["passed"])
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["warnings"], [])

    def test_check_eprj3_minimal_project(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "MinimalProject.eprj3"
            root.mkdir()
            index = {
                "format": "folder",
                "name": "MinimalProject",
                "profile": {
                    "boards": {"b1": {"title": "Board1"}},
                    "schematics": {"s1": {"name": "Sch1", "board": "b1"}},
                    "sheets": {
                        "sh1": {
                            "schematic_uuid": "s1",
                            "title": "P1",
                        }
                    },
                    "pcbs": {"p1": {"title": "PCB1", "board": "b1"}},
                    "panels": {},
                },
            }
            (root / "MinimalProject.eprj3").write_text(
                json.dumps(index, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            write_record(root / "pcb" / "PCB1.epcb2", "PCB", "p1")
            write_record(root / "sch" / "Sch1" / "P1.esch2", "SCH_PAGE", "sh1")
            write_record(root / "sch" / "Sch1" / "Sch1.ecfg", "SETTINGS", "cfg")

            process = run_script("check_eprj3.py", root, "--json")
            self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
            report = json.loads(process.stdout)
            self.assertTrue(report["passed"])
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["source_count"], 2)
            self.assertEqual(report["config_count"], 1)
            self.assertEqual(report["record_count"], 2)

    def test_check_sch_graph_minimal_graph(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "sch_plan.json"
            plan = {
                "pins": [
                    {"id": "U1.1", "net": "SIG", "x": 100, "y": 200, "nc": False},
                    {"id": "R1.1", "net": "SIG", "x": 200, "y": 200, "nc": False},
                ],
                "wires": [
                    {"net": "SIG", "x1": 100, "y1": 200, "x2": 200, "y2": 200}
                ],
                "flags": [],
                "labels": [],
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            process = run_script("check_sch_graph.py", plan_path, "--json")
            self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
            report = json.loads(process.stdout)
            self.assertTrue(report["passed"])
            self.assertEqual(report["summary"]["pins"], 2)
            self.assertEqual(report["summary"]["wires"], 1)
            self.assertEqual(report["summary"]["errors"], 0)

    def test_teardrop_plan_smoke(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "teardrop_plan.json"
            process = run_script(
                "add_teardrops.py",
                "plan",
                FIXTURES / "stm32f103c8t6_minsys_snapshot.json",
                "--output",
                output,
            )
            self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
            plan = json.loads(output.read_text(encoding="utf-8"))
            self.assertGreater(len(plan.get("candidates", [])), 0)
            self.assertIn("params", plan)

    def test_router_and_edit_apply_smoke(self):
        snapshot = FIXTURES / "stm32f103c8t6_minsys_snapshot.json"
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "route_pa0.json"
            after_path = Path(temp_dir) / "after.json"
            route = run_script(
                "pcb_multilayer_router.py",
                snapshot,
                "--nets",
                "PA0:8:1,2",
                "--out",
                plan_path,
            )
            self.assertEqual(route.returncode, 0, route.stderr or route.stdout)
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(plan.get("replace_nets"), ["PA0"])
            self.assertGreater(len(plan.get("tracks", [])), 0)
            self.assertEqual(len(plan.get("vias", [])), 0)

            apply = run_script(
                "pcb_edit_apply.py",
                snapshot,
                plan_path,
                "--out-snapshot",
                after_path,
            )
            self.assertEqual(apply.returncode, 0, apply.stderr or apply.stdout)
            self.assertTrue(after_path.exists())
            self.assertIn("offline violations: before=0 after=0", apply.stdout)
            self.assertIn("geom check: before=0", apply.stdout)


if __name__ == "__main__":
    unittest.main()
