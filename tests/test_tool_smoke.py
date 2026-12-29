"""Offline smoke tests for the higher-risk helper scripts."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent
if str(TEST_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_DIR))

from common import FIXTURES, SCRIPTS, run_script

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_install_zip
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
    def test_build_install_zip_uses_versioned_archive_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir)
            (repo / "VERSION").write_text("v1.2.1\n", encoding="utf-8")
            (repo / "SKILL.md").write_text("# skill\n", encoding="utf-8")

            self.assertEqual(build_install_zip.read_version(repo), "1.2.1")
            self.assertEqual(
                Path(build_install_zip.default_output_path("1.2.1", repo)).name,
                "jlceda-board-design-v1.2.1.zip",
            )
            with self.assertRaises(ValueError):
                build_install_zip.normalize_version("2026-12-29")

            output = repo / "release.zip"
            digest = build_install_zip.build_archive(output, repo_root=repo)
            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
            self.assertIn("jlceda-board-design/VERSION", names)
            self.assertIn("jlceda-board-design/SKILL.md", names)
            self.assertEqual(len(digest), 64)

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

    def test_check_sch_graph_layout_collision_and_hardware_erc(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "sch_erc.json"
            plan = {
                "components": [
                    {"designator": "U1", "name": "STM32F103C8T6", "body_bbox": [300, 100, 400, 250]},
                    {"designator": "D1", "name": "USBLC6-2SC6"},
                ],
                "pins": [
                    {"id": "U1.44", "designator": "U1", "pin_name": "BOOT0", "net": "+3V3", "x": 100, "y": 200, "nc": False},
                    {"id": "U1.42", "designator": "U1", "pin_name": "PB6", "net": "I2C1_SCL", "x": 100, "y": 150, "nc": False},
                    {"id": "U2.1", "designator": "U2", "pin_name": "SCL", "net": "I2C1_SCL", "x": 200, "y": 150, "nc": False},
                    {"id": "Y2.1", "designator": "Y2", "pin_name": "1", "net": "PC14", "x": 100, "y": 100, "nc": False},
                    {"id": "H1.5", "designator": "H1", "pin_name": "5", "net": "PC14", "x": 200, "y": 100, "nc": False},
                    {"id": "D1.5", "designator": "D1", "pin_name": "VBUS", "net": "+12V", "x": 100, "y": 50, "nc": False},
                ],
                "wires": [
                    {"net": "+3V3", "x1": 100, "y1": 200, "x2": 150, "y2": 200},
                    {"net": "I2C1_SCL", "x1": 100, "y1": 150, "x2": 200, "y2": 150},
                    {"net": "PC14", "x1": 100, "y1": 100, "x2": 200, "y2": 100},
                    {"net": "+12V", "x1": 100, "y1": 50, "x2": 150, "y2": 50},
                ],
                "flags": [
                    {"net": "+3V3", "x": 150, "y": 200, "type": "Power"},
                    {"net": "+12V", "x": 150, "y": 50, "type": "Power"},
                ],
                "labels": [],
                "texts": [
                    {"id": "txt1", "kind": "component_attr", "parent_designator": "C4", "text": "100nF", "bbox": [130, 145, 170, 155]}
                ],
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            process = run_script("check_sch_graph.py", plan_path, "--json")
            self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
            report = json.loads(process.stdout)
            self.assertTrue(report["passed"])
            self.assertEqual(report["summary"]["layout_collisions"], 1)
            self.assertEqual(report["summary"]["hardware_erc_warnings"], 4)

            strict_proc = run_script("check_sch_graph.py", plan_path, "--json", "--strict-layout")
            self.assertEqual(strict_proc.returncode, 1)

    def test_check_sch_graph_page_and_title_block_bounds(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "sch_page_bounds.json"
            plan = {
                "sheet": {
                    "page_bbox": [0, 0, 1655, 1170],
                    "title_block_bbox": [985, 0, 1655, 200],
                },
                "zones": [
                    {"id": "zone1", "bbox": [0, 0, 500, 500]},
                ],
                "components": [
                    {"designator": "U1", "body_bbox": [100, 100, 200, 200]},
                    {"designator": "U2", "body_bbox": [1600, 100, 1700, 220]},
                ],
                "pins": [
                    {"id": "U1.1", "net": "SIG", "x": 100, "y": 100, "nc": False},
                    {"id": "U2.1", "net": "SIG", "x": 200, "y": 100, "nc": False},
                ],
                "wires": [
                    {"net": "SIG", "x1": 100, "y1": 100, "x2": 200, "y2": 100}
                ],
                "flags": [],
                "labels": [],
                "texts": [
                    {
                        "id": "notes",
                        "kind": "note_text",
                        "text": "Notes",
                        "bbox": [1000, 50, 1100, 100],
                    }
                ],
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            process = run_script("check_sch_graph.py", plan_path, "--json")
            self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
            report = json.loads(process.stdout)
            self.assertTrue(report["passed"])
            self.assertGreaterEqual(report["summary"]["layout_collisions"], 4)
            joined = "\n".join(report["layout_issues"])
            self.assertIn("[OUTSIDE-ZONE]", joined)
            self.assertIn("[OUTSIDE-PAGE]", joined)
            self.assertIn("[TITLE-BLOCK-OVERLAP]", joined)

            strict_proc = run_script(
                "check_sch_graph.py", plan_path, "--json", "--strict-layout"
            )
            self.assertEqual(strict_proc.returncode, 1)

    def test_check_eprj3_detects_dangling_poured(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "DanglingPour.eprj3"
            root.mkdir()
            index = {
                "format": "folder",
                "name": "DanglingPour",
                "profile": {
                    "boards": {"b1": {"title": "Board1"}},
                    "schematics": {},
                    "sheets": {},
                    "pcbs": {"p1": {"title": "PCB1", "board": "b1"}},
                    "panels": {},
                },
            }
            (root / "DanglingPour.eprj3").write_text(json.dumps(index), encoding="utf-8")
            pcb_path = root / "pcb" / "PCB1.epcb2"
            pcb_path.parent.mkdir(parents=True)
            pcb_path.write_text(
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|\n'
                '{"type":"POURED","id":"[\\"POURED\\",\\"missing_pour\\"]"}||{"pourFill":[]}|\n',
                encoding="utf-8",
            )
            process = run_script("check_eprj3.py", root, "--json")
            self.assertEqual(process.returncode, 0)
            report = json.loads(process.stdout)
            self.assertTrue(report["passed"])
            self.assertEqual(len(report["warnings"]), 1)
            self.assertIn("[REF_DANGLING]", report["warnings"][0])

    def test_live_smoke_runner_cli_and_content_digest(self):
        import run_live_smoke

        help_proc = subprocess.run(
            [sys.executable, str(TEST_DIR / "run_live_smoke.py"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("--skip-manufacture", help_proc.stdout)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "DigestBoard_eprj3"
            (root / "pcb").mkdir(parents=True)
            idx = root / "DigestBoard_eprj3.eprj3"
            idx.write_text('{"format":"folder"}', encoding="utf-8")
            epcb = root / "pcb" / "PCB1.epcb2"
            epcb.write_text("line1\n", encoding="utf-8")
            d1 = run_live_smoke.compute_project_content_digest(idx)
            d2 = run_live_smoke.compute_project_content_digest(root)
            self.assertEqual(d1["kind"], "directory")
            self.assertEqual(d1["sha256"], d2["sha256"])
            epcb.write_text("line1_modified\n", encoding="utf-8")
            d3 = run_live_smoke.compute_project_content_digest(root)
            self.assertNotEqual(d1["sha256"], d3["sha256"])

            # Ensure check_eprj2 signature called by run_live_smoke works cleanly
            import check_eprj2

            missing_eprj2 = Path(temp_dir) / "Missing.eprj2"
            eprj2_rep = check_eprj2.check_project(missing_eprj2, scan_backup=False)
            self.assertFalse(eprj2_rep["passed"])

    def test_export_sch_wire_line_normalization(self):
        import check_sch_graph
        import export_sch_snapshot

        # 1. Continuous 3-point L-shaped polyline (6 numbers) -> 2 segments
        segs_l = export_sch_snapshot.expand_wire_line(
            "wL", "SIG1", [100, 200, 150, 200, 150, 250]
        )
        self.assertEqual(len(segs_l), 2)

        # 2. Continuous 4-point Z-shaped polyline (8 numbers) -> 3 segments
        segs_z = export_sch_snapshot.expand_wire_line(
            "wZ", "SIG2", [0, 0, 100, 0, 100, 50, 200, 50]
        )
        self.assertEqual(len(segs_z), 3)

        # 3. Merged JLCEDA 4-tuple WIRE group (collinear + reversed + diagonal transitions)
        merged_flat = [
            645, 1080, 645, 1065,
            645, 1080, 670, 1080,
            670, 1100, 670, 1080,
            695, 1080, 670, 1080,
            695, 1080, 695, 1065,
            730, 1080, 695, 1080,
        ]
        segs_flat = export_sch_snapshot.expand_wire_line("wVbus", "VBUS", merged_flat)
        self.assertEqual(len(segs_flat), 6)

        # Same 4-tuples represented as [[x, y], ...] point pairs -> still 6 clean segments
        merged_pairs = [
            [merged_flat[i], merged_flat[i + 1]] for i in range(0, len(merged_flat), 2)
        ]
        segs_pairs = export_sch_snapshot.expand_wire_line("wVbus", "VBUS", merged_pairs)
        self.assertEqual(len(segs_pairs), 6)

        # Verify zero [SAME-NET-OVERLAP] in check_sch_graph
        report = check_sch_graph.check_schematic(
            {
                "pins": [
                    {"id": "U1.1", "net": "VBUS", "x": 645, "y": 1065, "nc": False},
                    {"id": "C1.1", "net": "VBUS", "x": 695, "y": 1065, "nc": False},
                    {"id": "R1.1", "net": "VBUS", "x": 730, "y": 1080, "nc": False},
                ],
                "wires": segs_flat,
                "flags": [{"net": "VBUS", "x": 670, "y": 1100, "type": "Power"}],
                "labels": [],
            }
        )
        self.assertTrue(report["passed"], report["errors"])
        self.assertEqual(report["errors"], [])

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
