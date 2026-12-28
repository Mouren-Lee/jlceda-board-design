"""Offline tests for Gerber consistency and G36 integration."""

from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_gerber_g36
from check_gerber_consistency import verify_gerber_consistency
from pcb_review import review_snapshot
from rule_registry import load_registry

OUTLINE_GERBER = """%FSLAX45Y45*%
%MOMM*%
G01*
X0Y0D02*
X1000000Y0D01*
X1000000Y2000000D01*
X0Y2000000D01*
X0Y0D01*
M02*
"""

COPPER_LINE_GERBER = """%FSLAX45Y45*%
%MOMM*%
G01*
X0Y0D02*
X1000000Y0D01*
M02*
"""

VIA_DRILL = """M48
METRIC,TZ
T1C0.3048
%
T1
X1000Y1000
X2000Y1000
M30
"""

G36_ISLAND_GERBER = """%FSLAX45Y45*%
%MOMM*%
%LPD*%
G36*
X100000Y100000D02*
X200000Y100000D01*
X200000Y200000D01*
X100000Y200000D01*
X100000Y100000D01*
G37*
M02*
"""


def g36_rect_gerber(x0_mm, y0_mm, x1_mm, y1_mm):
    def units(value):
        return int(round(value * 100000))

    return (
        "%FSLAX45Y45*%\n%MOMM*%\n%LPD*%\nG36*\n"
        f"X{units(x0_mm)}Y{units(y0_mm)}D02*\n"
        f"X{units(x1_mm)}Y{units(y0_mm)}D01*\n"
        f"X{units(x1_mm)}Y{units(y1_mm)}D01*\n"
        f"X{units(x0_mm)}Y{units(y1_mm)}D01*\n"
        f"X{units(x0_mm)}Y{units(y0_mm)}D01*\n"
        "G37*\nM02*\n"
    )


def build_oval_pad_meta(pad_y_mil: float) -> dict:
    return {
        "vias": [
            {"net": "GND", "x": 50.0, "y": 50.0, "outer_dia": 24.0, "drill_dia": 12.0}
        ],
        "pads": [
            {
                "id": "P1",
                "net": "SIG",
                "layer": 1,
                "x": 50.0,
                "y": pad_y_mil,
                "rot": 0,
                "pad": ["OVAL", 59.1, 10.6],
            }
        ],
    }


def build_snapshot(via_count: int = 2) -> dict:
    return {
        "schema": "jlceda-pcb-snapshot-v1",
        "board": {"uuid": "gerber-test", "name": "Test PCB"},
        "source": {"project": "gerber-test.eprj2"},
        "tracks": [
            {
                "id": "t1",
                "net": "SIG",
                "layer": 1,
                "x1": 10.0,
                "y1": -10.0,
                "x2": 90.0,
                "y2": -10.0,
                "width": 8.0,
            }
        ],
        "vias": [
            {
                "id": f"v{index + 1}",
                "net": "GND",
                "x": 100.0 * (index + 1),
                "y": -100.0 * (index + 1),
                "outer_dia": 24.0,
                "drill_dia": 12.0,
            }
            for index in range(via_count)
        ],
        "pads": [],
        "components": [],
        "layers": [],
        "nets": [],
        "outline": [
            {
                "id": "outline-1",
                "layer": 11,
                "polygon": ["R", 0, 0, 393.7008, 787.4016, 0, 0],
            }
        ],
        "pours": [],
        "regions": [],
    }


def write_zip(path: Path, files: dict) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)


class TestGerberConsistency(unittest.TestCase):
    def test_consistent_gerber_passes_with_optional_component_unverified(self):
        snapshot = build_snapshot()
        with tempfile.TemporaryDirectory() as temp_dir:
            gerber_zip = Path(temp_dir) / "Gerber.zip"
            write_zip(
                gerber_zip,
                {
                    "outline.gko": OUTLINE_GERBER,
                    "Test.GTL": COPPER_LINE_GERBER,
                    "via.drl": VIA_DRILL,
                },
            )
            report = verify_gerber_consistency(snapshot, gerber_zip)
        self.assertTrue(report["passed"])
        self.assertEqual(report["problem_count"], 0)
        self.assertEqual(report["checks"]["board_outline"]["status"], "pass")
        self.assertEqual(report["checks"]["via_drills"]["status"], "pass")
        self.assertEqual(report["checks"]["copper_layers"]["status"], "pass")
        self.assertEqual(report["checks"]["components"]["status"], "unverified")
        self.assertFalse(report["checks"]["components"]["identity_verified"])

    def test_via_drill_count_mismatch_fails(self):
        snapshot = build_snapshot(via_count=2)
        with tempfile.TemporaryDirectory() as temp_dir:
            gerber_zip = Path(temp_dir) / "Gerber.zip"
            write_zip(
                gerber_zip,
                {
                    "outline.gko": OUTLINE_GERBER,
                    "Test.GTL": COPPER_LINE_GERBER,
                    "via.drl": VIA_DRILL.replace("X2000Y1000\n", ""),
                },
            )
            report = verify_gerber_consistency(snapshot, gerber_zip)
        self.assertFalse(report["passed"])
        self.assertGreater(report["problem_count"], 0)
        self.assertEqual(report["checks"]["via_drills"]["status"], "fail")

    def test_g36_island_is_reported_by_review(self):
        snapshot = build_snapshot()
        registry, registry_path = load_registry()
        with tempfile.TemporaryDirectory() as temp_dir:
            gerber_zip = Path(temp_dir) / "Gerber.zip"
            write_zip(
                gerber_zip,
                {
                    "outline.gko": OUTLINE_GERBER,
                    "Test.GTL": G36_ISLAND_GERBER,
                    "via.drl": VIA_DRILL,
                },
            )
            report = review_snapshot(
                snapshot,
                registry,
                registry_path,
                gerber_path=gerber_zip,
            )
        self.assertEqual(report["coverage"]["gerber"]["status"], "ran")
        self.assertTrue(report["coverage"]["gerber_ran"])
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["GER-01-CONSISTENCY"]["status"], "pass")
        self.assertEqual(results["GER-02-G36"]["status"], "fail")
        self.assertEqual(report["delivery_status"], "blocked")
        self.assertTrue(
            any(finding["rule_id"] == "GER-02-G36" for finding in report["findings"])
        )

    def test_consistent_gerber_does_not_break_review(self):
        snapshot = build_snapshot()
        registry, registry_path = load_registry()
        with tempfile.TemporaryDirectory() as temp_dir:
            gerber_zip = Path(temp_dir) / "Gerber.zip"
            write_zip(
                gerber_zip,
                {
                    "outline.gko": OUTLINE_GERBER,
                    "Test.GTL": COPPER_LINE_GERBER,
                    "via.drl": VIA_DRILL,
                },
            )
            report = review_snapshot(
                snapshot,
                registry,
                registry_path,
                gerber_path=gerber_zip,
            )
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["GER-01-CONSISTENCY"]["status"], "pass")
        self.assertEqual(results["GER-02-G36"]["status"], "pass")
        self.assertEqual(report["hard_gate_status"], "pass")

    def test_long_oval_pad_near_copper_does_not_create_mixed_net_false_positive(self):
        # Copper spans 0..100 mil in both axes; the oval pad's top edge is 8.7 mil
        # away, so exact pad geometry must not count it as touching copper.
        copper = g36_rect_gerber(0.0, 0.0, 2.54, 2.54)
        with tempfile.TemporaryDirectory() as temp_dir:
            gerber_zip = Path(temp_dir) / "Gerber.zip"
            write_zip(gerber_zip, {"Test.GTL": copper})
            report = check_gerber_g36.analyze_gerber(
                gerber_zip, meta_path=build_oval_pad_meta(-14.0)
            )
        self.assertEqual(report["summary"]["mixed_net_copper"], 0)
        self.assertEqual(report["summary"]["single_via_copper"], 1)

    def test_oval_pad_touching_copper_is_still_detected(self):
        copper = g36_rect_gerber(0.0, 0.0, 2.54, 2.54)
        with tempfile.TemporaryDirectory() as temp_dir:
            gerber_zip = Path(temp_dir) / "Gerber.zip"
            write_zip(gerber_zip, {"Test.GTL": copper})
            report = check_gerber_g36.analyze_gerber(
                gerber_zip, meta_path=build_oval_pad_meta(-10.0)
            )
        self.assertEqual(report["summary"]["mixed_net_copper"], 1)


if __name__ == "__main__":
    unittest.main()
