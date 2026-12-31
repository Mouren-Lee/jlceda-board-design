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

    def test_check_sch_graph_solid_zones_and_dnp_mask(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "sch_solid_zones.json"
            plan = {
                "sheet": {
                    "page_bbox": [0, 0, 1170, 825],
                    "title_block_bbox": [500, 0, 1170, 200],
                },
                "zones": [
                    {"id": "grid1", "kind": "solid_zone", "bbox": [20, 400, 580, 800]},
                    {"id": "dnp1", "kind": "dnp_mask", "bbox": [300, 420, 500, 560]},
                ],
                "components": [
                    {"designator": "U1", "body_bbox": [100, 500, 200, 600]},
                    {"designator": "U2", "body_bbox": [350, 450, 450, 520]},
                ],
                "pins": [
                    {"id": "U1.1", "net": "SIG", "x": 200, "y": 550, "nc": False},
                    {"id": "U2.1", "net": "SIG", "x": 350, "y": 550, "nc": False},
                ],
                "wires": [
                    {"net": "SIG", "x1": 200, "y1": 550, "x2": 350, "y2": 550}
                ],
                "flags": [],
                "labels": [],
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            strict_proc = run_script(
                "check_sch_graph.py", plan_path, "--json", "--strict-layout"
            )
            self.assertEqual(strict_proc.returncode, 0, strict_proc.stdout or strict_proc.stderr)
            report = json.loads(strict_proc.stdout)
            self.assertTrue(report["passed"])
            self.assertEqual(report["summary"]["layout_collisions"], 0)

            # A lone dnp_mask without main zones must not trigger [OUTSIDE-ZONE]
            plan["zones"] = [{"id": "dnp1", "kind": "dnp_mask", "bbox": [300, 420, 500, 560]}]
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            strict_proc2 = run_script(
                "check_sch_graph.py", plan_path, "--json", "--strict-layout"
            )
            self.assertEqual(strict_proc2.returncode, 0, strict_proc2.stdout or strict_proc2.stderr)

    def test_check_sch_graph_note_text_flag_and_body_collision(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan_path = Path(temp_dir) / "sch_title_overlap.json"
            plan = {
                "components": [
                    {"designator": "R4", "body_bbox": [200, 440, 220, 480]},
                ],
                "pins": [
                    {"id": "R4.1", "net": "GND", "x": 210, "y": 440, "nc": False},
                ],
                "wires": [
                    {"net": "GND", "x1": 210, "y1": 440, "x2": 210, "y2": 420},
                    {"net": "USB_DP", "x1": 180, "y1": 412, "x2": 250, "y2": 412},
                ],
                "flags": [
                    {"net": "GND", "x": 210, "y": 420, "type": "Ground"},
                ],
                "labels": [],
                "texts": [
                    {
                        "id": "title1",
                        "kind": "note_text",
                        "text": "复位与启动配置",
                        "bbox": [160, 400, 260, 418],
                    },
                    {
                        "id": "attr1",
                        "kind": "component_attr",
                        "parent_designator": "R4",
                        "text": "100kΩ",
                        "bbox": [202, 450, 230, 462],
                    },
                    {
                        "id": "lbl1",
                        "kind": "net_label",
                        "net": "LONG_SIGNAL_NET",
                        "text": "LONG_SIGNAL_NET",
                        "bbox": [204, 445, 214, 520],
                    },
                ],
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            strict_proc = run_script(
                "check_sch_graph.py", plan_path, "--json", "--strict-layout"
            )
            self.assertEqual(strict_proc.returncode, 1)
            report = json.loads(strict_proc.stdout)
            joined = "\n".join(report["layout_issues"])
            self.assertIn("[TEXT-FLAG-COLLISION]", joined)
            self.assertIn("[ATTR-BODY-COLLISION]", joined)
            self.assertIn("[LABEL-BODY-COLLISION]", joined)
            self.assertIn("[FLAG-WIRE-COLLISION]", joined)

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
            self.assertTrue(plan.get("source_snapshot_sha256"))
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
            self.assertIn("geom check: before=1", apply.stdout)
            self.assertIn("-> after=1", apply.stdout)

            # Applying the old plan against the mutated snapshot must be blocked by SHA-256 guard
            stale_apply = run_script(
                "pcb_edit_apply.py",
                after_path,
                plan_path,
            )
            self.assertNotEqual(stale_apply.returncode, 0)
            self.assertIn("stale plan mismatch", stale_apply.stderr + stale_apply.stdout)

            # Batch multi-net rip-up & reroute smoke
            batch_plan = Path(temp_dir) / "route_batch.json"
            batch_route = run_script(
                "pcb_multilayer_router.py",
                snapshot,
                "--nets",
                "PA0:8:1,2;PA1:8:1,2",
                "--reroute-rounds",
                "3",
                "--out",
                batch_plan,
            )
            self.assertEqual(batch_route.returncode, 0, batch_route.stderr or batch_route.stdout)
            bplan = json.loads(batch_plan.read_text(encoding="utf-8"))
            self.assertEqual(bplan.get("replace_nets"), ["PA0", "PA1"])
            self.assertEqual(set(bplan.get("routed_order", [])), {"PA0", "PA1"})

    def test_check_pcb_geom_polygon_pad_normalization(self):
        import check_pcb_geom

        raw = {
            "id": "usb_vbus",
            "net": "VBUS",
            "layer": 1,
            "x": 500.0,
            "y": -100.0,
            "rot": 90.0,
            "pad": [
                "POLYGON",
                [490.0, -75.0, "L", 510.0, -75.0, "L", 510.0, -126.2, "L", 490.0, -126.2],
            ],
        }
        npad = check_pcb_geom.normalize_pad(raw)
        self.assertAlmostEqual(npad["x"], 500.0, places=2)
        self.assertAlmostEqual(npad["y"], -100.6, places=2)
        self.assertAlmostEqual(npad["w"], 20.0, places=2)
        self.assertAlmostEqual(npad["h"], 51.2, places=2)
        self.assertAlmostEqual(npad["aabb_hh"], 25.6, places=2)
        self.assertEqual(npad["rot"], 0.0)

    def test_router_reports_trapped_pad_nearby_blocking_nets(self):
        import pcb_multilayer_router as router_mod

        # Pad A is completely boxed in on L1 by BLK1 & BLK2 (no vias allowed in box);
        # Pad B is wide open. Router must pinpoint Pad A (smallest exp) and list BLK1/BLK2.
        snap = {
            "outline": [{"polygon": ["R", 0.0, 0.0, 500.0, 500.0, 0.0, 0.0]}],
            "layers": [
                {"id": 1, "name": "Top", "type": "SIGNAL", "layerStatus": 1},
                {"id": 2, "name": "Bottom", "type": "SIGNAL", "layerStatus": 1},
            ],
            "components": [
                {"designator": "U1", "pad_ids": ["p1"]},
                {"designator": "H1", "pad_ids": ["p2"]},
            ],
            "pads": [
                {"id": "p1", "net": "SIG", "layer": 1, "x": 100.0, "y": -100.0, "w": 12.0, "h": 12.0, "pad_number": "1"},
                {"id": "p2", "net": "SIG", "layer": 1, "x": 400.0, "y": -400.0, "w": 12.0, "h": 12.0, "pad_number": "2"},
            ],
            "tracks": [
                {"id": "t1", "net": "BLK1", "layer": 1, "x1": 80.0, "y1": -80.0, "x2": 120.0, "y2": -80.0, "width": 8.0},
                {"id": "t2", "net": "BLK1", "layer": 1, "x1": 120.0, "y1": -80.0, "x2": 120.0, "y2": -120.0, "width": 8.0},
                {"id": "t3", "net": "BLK2", "layer": 1, "x1": 120.0, "y1": -120.0, "x2": 80.0, "y2": -120.0, "width": 8.0},
                {"id": "t4", "net": "BLK2", "layer": 1, "x1": 80.0, "y1": -120.0, "x2": 80.0, "y2": -80.0, "width": 8.0},
            ],
            "vias": [],
        }
        rt = router_mod.Router(snap, step=2.0, clearance=6.5, margin=16.0, via_smd_min=8.0)
        with self.assertRaises(RuntimeError) as ctx:
            rt.route_net_full("SIG", 6.0, [1, 2], 12.0, 20.0)
        msg = str(ctx.exception)
        self.assertIn("U1.1", msg)
        self.assertIn("nearby_blocking_nets=", msg)
        self.assertIn("BLK1", msg)
        self.assertIn("BLK2", msg)

    def test_stage6_pour_fanout_plan_smoke(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            snap_path = Path(temp_dir) / "board4l.json"
            plan_path = Path(temp_dir) / "stage6_plan.json"
            after_path = Path(temp_dir) / "stage6_after.json"
            js_path = Path(temp_dir) / "push_stage6.js"
            snap = {
                "board": {"uuid": "pcb_demo_uuid", "name": "PCB1"},
                "outline": [{"polygon": ["R", 0.0, 0.0, 600.0, 500.0, 0.0, 40.0]}],
                "layers": [
                    {"id": 1, "name": "Top", "type": "SIGNAL", "layerStatus": 1},
                    {"id": 15, "name": "Inner1_GND", "type": "SIGNAL", "layerStatus": 1},
                    {"id": 16, "name": "Inner2_PWR", "type": "SIGNAL", "layerStatus": 1},
                    {"id": 2, "name": "Bottom", "type": "SIGNAL", "layerStatus": 1},
                ],
                "components": [
                    {"designator": "C1", "pad_ids": ["c1_1", "c1_2"]},
                    {"designator": "C2", "pad_ids": ["c2_1", "c2_2"]},
                ],
                "pads": [
                    {"id": "c1_1", "net": "+3V3", "layer": 1, "x": 150.0, "y": -150.0, "w": 30.0, "h": 30.0, "pad_number": "1"},
                    {"id": "c1_2", "net": "GND", "layer": 1, "x": 220.0, "y": -150.0, "w": 30.0, "h": 30.0, "pad_number": "2"},
                    {"id": "c2_1", "net": "+3V3", "layer": 2, "x": 350.0, "y": -260.0, "w": 30.0, "h": 30.0, "pad_number": "1"},
                    {"id": "c2_2", "net": "GND", "layer": 2, "x": 420.0, "y": -260.0, "w": 30.0, "h": 30.0, "pad_number": "2"},
                ],
                "tracks": [],
                "vias": [],
                "pours": [],
            }
            snap_path.write_text(json.dumps(snap), encoding="utf-8")
            proc = run_script(
                "pcb_pour_fanout_plan.py",
                snap_path,
                "--out-plan",
                plan_path,
                "--out-snapshot",
                after_path,
                "--out-js",
                js_path,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(plan["layer_count"], 4)
            self.assertEqual(len(plan["add_pours"]), 4)
            self.assertEqual(plan["stats"]["+3V3"]["failed_clusters"], 0)
            self.assertEqual(plan["stats"]["GND"]["failed_clusters"], 0)
            self.assertGreaterEqual(len(plan["add_vias"]), 4)
            self.assertEqual(plan["verification"]["introduced_drc"], 0)
            self.assertEqual(plan["verification"]["new_geom_errors"], 0)
            self.assertEqual(plan["verification"]["pour_20h_violations"], 0)
            js_text = js_path.read_text(encoding="utf-8")
            self.assertIn("pcb_PrimitivePour.create", js_text)
            self.assertIn("rebuildAllCopperRegions", js_text)

            # Second-round invocation on a snapshot that ALREADY has same-net tracks & vias
            # (regression guard for dist_seg_to_seg / dist_seg_to_pad dict signatures + hole-to-hole)
            proc2 = run_script(
                "pcb_pour_fanout_plan.py",
                after_path,
                "--no-pours",
                "--out-plan",
                Path(temp_dir) / "stage6_round2.json",
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr or proc2.stdout)

    def test_hole_to_hole_and_placement_hard_gates(self):
        import check_pcb_geom
        from pcb_review import review_snapshot
        from rule_registry import load_registry

        # 1. Same-net vias closer than 0.30mm (11.8 mil) drill wall must fail GEO-08B-HOLE-TO-HOLE
        snap = {
            "schema": "jlceda-pcb-snapshot-v1",
            "outline": [{"polygon": ["R", 0.0, 0.0, 600.0, 500.0, 0.0, 0.0]}],
            "layers": [
                {"id": 1, "name": "Top", "type": "SIGNAL", "layerStatus": 1},
                {"id": 15, "name": "Inner1_GND", "type": "SIGNAL", "layerStatus": 1},
                {"id": 16, "name": "Inner2_PWR", "type": "SIGNAL", "layerStatus": 1},
                {"id": 2, "name": "Bottom", "type": "SIGNAL", "layerStatus": 1},
            ],
            "components": [
                {"designator": "SW1", "layer": 1, "x": 200.0, "y": -200.0, "pad_ids": ["sw1_1", "sw1_2"]},
                {"designator": "JP1", "layer": 2, "x": 210.0, "y": -200.0, "pad_ids": ["jp1_1"]},
            ],
            "pads": [
                {"id": "sw1_1", "net": "NRST", "layer": 1, "x": 180.0, "y": -200.0, "w": 30.0, "h": 30.0},
                {"id": "sw1_2", "net": "GND", "layer": 1, "x": 230.0, "y": -200.0, "w": 30.0, "h": 30.0},
                {"id": "jp1_1", "net": "BOOT0", "layer": 12, "x": 210.0, "y": -200.0, "w": 60.0, "h": 60.0},
            ],
            "tracks": [
                {"id": "t_l16", "net": "PA9", "layer": 16, "x1": 50.0, "y1": -50.0, "x2": 1650.0, "y2": -50.0, "width": 6.0},
            ],
            "vias": [
                {"id": "v1", "net": "GND", "x": 350.0, "y": -300.0, "outer_dia": 20.0, "drill_dia": 12.0},
                {"id": "v2", "net": "GND", "x": 370.0, "y": -300.0, "outer_dia": 20.0, "drill_dia": 12.0},
            ],
            "pours": [],
        }
        geom = check_pcb_geom.check_pcb_geometry(snap, min_clearance=6.0)
        self.assertEqual(geom["summary"]["hole_to_hole_violations"], 1)

        registry, registry_path = load_registry()
        rep = review_snapshot(snap, registry, registry_path)
        rule_ids = {f["rule_id"] for f in rep["findings"]}
        self.assertEqual(rep["delivery_status"], "blocked")
        self.assertIn("GEO-08B-HOLE-TO-HOLE", rule_ids)
        self.assertIn("PLACE-01-PAD-OVERLAP", rule_ids)
        self.assertIn("PLACE-02-PLUGGABLE-BOTTOM", rule_ids)
        self.assertIn("ROUTE-ADV-09-INNER-PLANE-BORROW", rule_ids)


if __name__ == "__main__":
    unittest.main()
