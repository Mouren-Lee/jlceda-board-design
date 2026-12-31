"""Offline tests for the constraint registry and verifiable PCB review report."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_pcb_geom
import pcb_offline_drc
import score_pcb_layout
from pcb_review import audit_route_style, review_snapshot
from render_pcb_review_html import render_html_report
from rule_registry import RegistryError, compare, evaluate_rules, load_registry


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def signal_layers(count: int) -> list:
    ids = [1, 2, 15, 16][:count]
    return [
        {"id": layer_id, "name": f"L{layer_id}", "type": "SIGNAL", "layerStatus": 1}
        for layer_id in ids
    ]


def minimal_snapshot(tracks=None, vias=None, pads=None, components=None, layers=None, pours=None) -> dict:
    return {
        "schema": "jlceda-pcb-snapshot-v1",
        "board": {"uuid": "test", "name": "PCB1"},
        "tracks": tracks or [],
        "vias": vias or [],
        "pads": pads or [],
        "components": components or [],
        "layers": layers or signal_layers(4),
        "nets": [],
        "outline": [{"layer": 11, "polygon": ["R", -200, 200, 1600, 1200, 0, 0]}],
        "pours": pours or [],
    }


class TestConstraintRegistry(unittest.TestCase):
    def test_registry_is_valid_and_drives_core_defaults(self):
        registry, path = load_registry()
        self.assertEqual(registry["schema"], "jlceda-constraints-v1")
        self.assertTrue(path.exists())
        self.assertGreaterEqual(len(registry["rules"]), 15)
        thresholds = registry["thresholds"]
        self.assertAlmostEqual(check_pcb_geom.ANGLE_MIN_DEG, thresholds["angle_min_deg"])
        self.assertAlmostEqual(check_pcb_geom.VIA_DRILL_MIN_MIL, thresholds["via_drill_min_mil"])
        self.assertAlmostEqual(
            pcb_offline_drc.DEFAULT_CLEARANCE_MIL,
            thresholds["offline_drc_clearance_mil"],
        )

    def test_condition_states_and_operators(self):
        registry, _ = load_registry()
        rule = next(
            item for item in registry["rules"] if item["id"] == "GEO-09-POUR-20H"
        )
        mini_registry = {**registry, "rules": [rule]}
        context = {
            "coverage": {
                "pour_20h_observable": False,
                "pour_20h_verified": False,
            },
            "gates": {"geometry": {"summary": {"pour_20h_violations": 0}}},
        }
        result = evaluate_rules(mini_registry, context, scope="pcb")[0]
        self.assertEqual(result["status"], "not_applicable")

        context["coverage"]["pour_20h_observable"] = True
        result = evaluate_rules(mini_registry, context, scope="pcb")[0]
        self.assertEqual(result["status"], "unverified")

        context["coverage"]["pour_20h_verified"] = True
        result = evaluate_rules(mini_registry, context, scope="pcb")[0]
        self.assertEqual(result["status"], "pass")

        context["gates"]["geometry"]["summary"]["pour_20h_violations"] = 2
        result = evaluate_rules(mini_registry, context, scope="pcb")[0]
        self.assertEqual(result["status"], "fail")
        self.assertTrue(compare(2, ">=", 2))
        self.assertFalse(compare(2, "<", 2))

    def test_duplicate_rule_ids_are_rejected(self):
        registry, _ = load_registry()
        registry = copy.deepcopy(registry)
        registry["rules"].append(dict(registry["rules"][0]))
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "constraints.json"
            path.write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(RegistryError):
                load_registry(path)

    def test_environment_registry_override_changes_checker_default(self):
        registry, _ = load_registry()
        registry = copy.deepcopy(registry)
        registry["thresholds"]["planning_clearance_mil"] = 6.0
        registry["thresholds"]["hole_to_hole_min_mil"] = 0.0
        with tempfile.TemporaryDirectory() as temp_dir:
            rules_path = Path(temp_dir) / "constraints.json"
            rules_path.write_text(
                json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            environment = os.environ.copy()
            environment["JLCEDA_CONSTRAINTS_PATH"] = str(rules_path)
            process = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "check_pcb_geom.py"),
                    str(FIXTURES / "stm32f103c8t6_minsys_snapshot.json"),
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        self.assertEqual(process.returncode, 0, process.stderr)
        payload = json.loads(process.stdout)
        self.assertEqual(payload["summary"]["total_errors"], 0)

    def test_nested_poured_fill_sources_drive_20h_check(self):
        pour = {
            "layer": 15,
            "fills": [{"source": ["R", 40, -40, 920, 920, 0, 0]}],
        }
        self.assertEqual(check_pcb_geom.pour_bbox(pour), (40, -960, 960, -40))
        snapshot = {
            "tracks": [],
            "vias": [],
            "pads": [],
            "outline": [{"layer": 11, "polygon": ["R", 0, 0, 1000, 1000, 0, 0]}],
            "pours": [pour],
        }
        passed = check_pcb_geom.check_pcb_geometry(snapshot, min_clearance=6.0)
        self.assertTrue(passed["passed"])
        self.assertEqual(passed["summary"]["pour_20h_violations"], 0)

        pour["fills"][0]["source"] = ["R", 20, -20, 960, 960, 0, 0]
        failed = check_pcb_geom.check_pcb_geometry(snapshot, min_clearance=6.0)
        self.assertFalse(failed["passed"])
        self.assertEqual(failed["summary"]["pour_20h_violations"], 1)


class TestRuleSourceConvergence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry, cls.registry_path = load_registry()

    def test_planned_rules_are_registered_but_not_evaluated(self):
        planned = {
            rule["id"]
            for rule in self.registry["rules"]
            if rule.get("status") == "planned"
        }
        self.assertEqual(planned, {"PW-10-SWITCH-NODE-AREA"})
        evaluated = {
            result["id"] for result in evaluate_rules(self.registry, {}, scope="pcb")
        }
        self.assertTrue(planned.isdisjoint(evaluated))

    def test_layout_score_rule_matches_review_threshold(self):
        rule = next(
            item for item in self.registry["rules"] if item["id"] == "LAYOUT-00-SCORE"
        )
        self.assertEqual(
            float(rule["threshold"]),
            float(self.registry["thresholds"]["layout_score_review_min"]),
        )

    def test_layout_score_uses_supplied_thresholds(self):
        stm32 = load_fixture("stm32f103c8t6_minsys_snapshot.json")
        loose = score_pcb_layout.score_layout(
            stm32, thresholds={"planning_clearance_mil": 6.0}
        )
        tight = score_pcb_layout.score_layout(
            stm32, thresholds={"planning_clearance_mil": 6.5}
        )
        self.assertEqual(loose["geometry"]["total_errors"], 1)
        self.assertEqual(tight["geometry"]["total_errors"], 5)
        self.assertGreater(loose["score"], tight["score"])

        at32 = load_fixture("at32f407rct7_minsys_snapshot.json")
        downgraded = score_pcb_layout.score_layout(
            at32, thresholds={"layout_score_grade_a_min": 99.0}
        )
        self.assertEqual(downgraded["grade"], "B")

    def test_review_passes_registry_thresholds_to_layout_score(self):
        registry = copy.deepcopy(self.registry)
        registry["thresholds"]["planning_clearance_mil"] = 6.0
        report = review_snapshot(
            load_fixture("stm32f103c8t6_minsys_snapshot.json"),
            registry,
            self.registry_path,
            snapshot_path=FIXTURES / "stm32f103c8t6_minsys_snapshot.json",
        )
        self.assertEqual(
            report["gates"]["layout_score"]["geometry"]["total_errors"], 1
        )

    def test_invalid_registry_override_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "constraints.json"
            bad_path.write_text("{broken json", encoding="utf-8")
            environment = os.environ.copy()
            environment["JLCEDA_CONSTRAINTS_PATH"] = str(bad_path)
            process = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "check_pcb_geom.py"),
                    str(FIXTURES / "stm32f103c8t6_minsys_snapshot.json"),
                    "--json",
                ],
                cwd=REPO_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("invalid JSON", process.stderr)


class TestRouteAdvisoryRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        registry, _ = load_registry()
        cls.thresholds = {
            key: float(value) for key, value in registry["thresholds"].items()
        }

    def _pad_audit(self, tracks, pad_rotation=0):
        pad = {
            "id": "p1",
            "net": "SIG",
            "layer": 1,
            "x": 0,
            "y": 0,
            "w": 40,
            "h": 20,
            "rot": pad_rotation,
            "shape": "RECT",
            "pad_number": "1",
        }
        component = {
            "id": "c1",
            "designator": "R1",
            "layer": 1,
            "x": 0,
            "y": 0,
            "pad_ids": ["p1"],
        }
        snapshot = minimal_snapshot(
            tracks=tracks, pads=[pad], components=[component]
        )
        return audit_route_style(snapshot, self.thresholds)

    def _via_audit(self, vias, layers, pours=None):
        snapshot = minimal_snapshot(vias=vias, layers=layers, pours=pours)
        return audit_route_style(snapshot, self.thresholds)

    def test_pad_exit_accepts_short_edge_center_and_rotated_local_axis(self):
        horizontal = self._pad_audit(
            [
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 0,
                    "x2": 100,
                    "y2": 0,
                    "width": 8,
                }
            ]
        )
        self.assertEqual(horizontal["metrics"]["pad_exit_candidate_count"], 0)
        rotated = self._pad_audit(
            [
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 0,
                    "x2": 0,
                    "y2": 100,
                    "width": 8,
                }
            ],
            pad_rotation=90,
        )
        self.assertEqual(rotated["metrics"]["pad_exit_candidate_count"], 0)

    def test_pad_exit_flags_side_diagonal_offset_and_early_turn(self):
        cases = {
            "side": [
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 0,
                    "x2": 0,
                    "y2": 100,
                    "width": 8,
                }
            ],
            "diagonal": [
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 0,
                    "x2": 100,
                    "y2": 100,
                    "width": 8,
                }
            ],
            "offset": [
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 10,
                    "x2": 100,
                    "y2": 10,
                    "width": 8,
                }
            ],
            "early_turn": [
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 0,
                    "x2": 22,
                    "y2": 0,
                    "width": 8,
                },
                {
                    "id": "t2",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 22,
                    "y1": 0,
                    "x2": 22,
                    "y2": 100,
                    "width": 8,
                },
            ],
        }
        for expected, tracks in cases.items():
            with self.subTest(reason=expected):
                audit = self._pad_audit(tracks)
                reasons = {
                    item["reason"] for item in audit["evidence"]["pad_exits"]
                }
                self.assertIn(expected, reasons, audit["evidence"]["pad_exits"])

    def test_pad_exit_square_and_th_rect_forbid_diagonal_corner(self):
        sq_pad = {
            "id": "sq1",
            "net": "SIG",
            "layer": 1,
            "x": 0,
            "y": 0,
            "w": 30,
            "h": 30,
            "rot": 0,
            "shape": "RECT",
            "pad_number": "1",
        }
        th_rect = {
            "id": "th1",
            "net": "SIG",
            "layer": 12,
            "x": 200,
            "y": 0,
            "w": 60,
            "h": 60,
            "hole": 32,
            "rot": 0,
            "shape": "RECT",
            "pad_number": "1",
        }
        thresholds = load_registry()[0]["thresholds"]
        # Square SMD vertical orthogonal exit must pass (not flagged as 'side')
        ok_snap = minimal_snapshot(
            pads=[sq_pad],
            tracks=[{"id": "t_ok", "net": "SIG", "layer": 1, "x1": 0, "y1": 0, "x2": 0, "y2": 60, "width": 8}],
        )
        ok_audit = audit_route_style(ok_snap, thresholds)
        self.assertEqual(ok_audit["metrics"]["pad_exit_candidate_count"], 0)

        # Diagonal corner exits on both square SMD and square TH Pin-1 must be flagged
        bad_snap = minimal_snapshot(
            pads=[sq_pad, th_rect],
            tracks=[
                {"id": "t_sq_diag", "net": "SIG", "layer": 1, "x1": 0, "y1": 0, "x2": 40, "y2": 40, "width": 8},
                {"id": "t_th_diag", "net": "SIG", "layer": 1, "x1": 200, "y1": 0, "x2": 250, "y2": 50, "width": 8},
            ],
        )
        bad_audit = audit_route_style(bad_snap, thresholds)
        exits = bad_audit["evidence"]["pad_exits"]
        self.assertEqual(len(exits), 2)
        self.assertTrue(all(item["reason"] == "diagonal" for item in exits))

    def test_return_via_threshold_and_reference_plane_gate(self):
        ground = {
            "id": "g1",
            "net": "GND",
            "x": 500,
            "y": -500,
            "outer_dia": 24,
            "drill_dia": 12,
        }
        near = {
            "id": "s1",
            "net": "SIG",
            "x": 530,
            "y": -500,
            "outer_dia": 24,
            "drill_dia": 12,
        }
        far = {
            "id": "s2",
            "net": "SIG",
            "x": 700,
            "y": -500,
            "outer_dia": 24,
            "drill_dia": 12,
        }
        four_near = self._via_audit([ground, near], signal_layers(4))
        self.assertTrue(four_near["checked"]["return_via"])
        self.assertEqual(four_near["metrics"]["return_via_candidate_count"], 0)

        four_far = self._via_audit([ground, far], signal_layers(4))
        self.assertEqual(four_far["metrics"]["return_via_candidate_count"], 1)

        two_without_pour = self._via_audit([ground, far], signal_layers(2), pours=[])
        self.assertFalse(two_without_pour["checked"]["return_via"])
        self.assertIsNone(two_without_pour["metrics"]["return_via_candidate_count"])

        two_with_pour = self._via_audit(
            [ground, far],
            signal_layers(2),
            pours=[
                {
                    "layer": 1,
                    "net": "GND",
                    "polygon": ["R", -200, 200, 1600, 1200, 0, 0],
                }
            ],
        )
        self.assertTrue(two_with_pour["checked"]["return_via"])
        self.assertEqual(two_with_pour["metrics"]["return_via_candidate_count"], 1)

    def test_no_ground_via_marks_non_ground_vias_as_candidates(self):
        audit = self._via_audit(
            [
                {
                    "id": "s1",
                    "net": "SIG",
                    "x": 0,
                    "y": 0,
                    "outer_dia": 24,
                    "drill_dia": 12,
                }
            ],
            signal_layers(4),
        )
        self.assertEqual(audit["metrics"]["return_via_candidate_count"], 1)
        self.assertIsNone(audit["evidence"]["return_vias"][0]["distance_mil"])
        self.assertEqual(audit["evidence"]["return_vias"][0]["reason"], "no_ground_via")

    def test_review_reports_both_new_advisories(self):
        pad = {
            "id": "p1",
            "net": "SIG",
            "layer": 1,
            "x": 0,
            "y": 0,
            "w": 40,
            "h": 20,
            "rot": 0,
            "shape": "RECT",
            "pad_number": "1",
        }
        component = {
            "id": "c1",
            "designator": "R1",
            "layer": 1,
            "x": 0,
            "y": 0,
            "pad_ids": ["p1"],
        }
        snapshot = minimal_snapshot(
            tracks=[
                {
                    "id": "t1",
                    "net": "SIG",
                    "layer": 1,
                    "x1": 0,
                    "y1": 0,
                    "x2": 0,
                    "y2": 100,
                    "width": 8,
                }
            ],
            vias=[
                {
                    "id": "g1",
                    "net": "GND",
                    "x": 500,
                    "y": -500,
                    "outer_dia": 24,
                    "drill_dia": 12,
                },
                {
                    "id": "s2",
                    "net": "SIG",
                    "x": 700,
                    "y": -500,
                    "outer_dia": 24,
                    "drill_dia": 12,
                },
            ],
            pads=[pad],
            components=[component],
            layers=signal_layers(4),
        )
        registry, registry_path = load_registry()
        report = review_snapshot(snapshot, registry, registry_path)
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["ROUTE-ADV-07-PAD-EXIT"]["status"], "fail")
        self.assertEqual(results["ROUTE-ADV-08-RETURN-VIA"]["status"], "fail")
        self.assertTrue(report["coverage"]["advisory"]["pad_exit_checked"])
        self.assertTrue(report["coverage"]["advisory"]["return_via_checked"])
        finding_ids = {finding["rule_id"] for finding in report["findings"]}
        self.assertIn("ROUTE-ADV-07-PAD-EXIT", finding_ids)
        self.assertIn("ROUTE-ADV-08-RETURN-VIA", finding_ids)


class TestPcbReviewReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry, cls.registry_path = load_registry()

    def review_fixture(self, name: str, registry=None):
        fixture_path = FIXTURES / name
        snapshot = load_fixture(name)
        return review_snapshot(
            snapshot,
            registry or self.registry,
            self.registry_path,
            snapshot_path=fixture_path,
        )

    def test_usb_snapshot_is_blocked_with_structured_evidence(self):
        report = self.review_fixture("usb_ttl_232_485_snapshot.json")
        self.assertEqual(report["delivery_status"], "blocked")
        self.assertEqual(report["hard_gate_status"], "fail")
        self.assertEqual(report["gates"]["geometry"]["summary"]["total_errors"], 16)
        self.assertEqual(report["gates"]["offline_drc"]["count"], 0)
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["GEO-02-RIGHT-ANGLE"]["status"], "fail")
        self.assertEqual(results["GEO-02-RIGHT-ANGLE"]["observed"], 13)
        self.assertEqual(results["GEO-03-ACUTE-ANGLE"]["observed"], 3)
        self.assertEqual(results["GEO-09-POUR-20H"]["status"], "not_applicable")
        self.assertGreater(report["summary"]["p0"], 0)
        self.assertTrue(any(finding["locations"] for finding in report["findings"]))

    def test_stm32_without_pours_marks_20h_not_observable(self):
        report = self.review_fixture("stm32f103c8t6_minsys_snapshot.json")
        # Fixture contains real overlapping VBAT vias (GEO-08B-HOLE-TO-HOLE) and SW1<->H4/JP1 overlap (PLACE-01)
        self.assertEqual(report["hard_gate_status"], "fail")
        self.assertEqual(report["coverage"]["pour_20h_status"], "not_observable")
        self.assertEqual(report["coverage"]["native_drc"]["status"], "not_run")
        self.assertEqual(report["gates"]["geometry"]["summary"]["total_errors"], 1)
        self.assertEqual(report["gates"]["geometry"]["summary"]["hole_to_hole_violations"], 1)
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["GEO-08B-HOLE-TO-HOLE"]["status"], "fail")
        self.assertEqual(results["PLACE-01-PAD-OVERLAP"]["status"], "fail")
        self.assertEqual(results["GEO-09-POUR-20H"]["status"], "not_applicable")
        self.assertEqual(results["DRC-01-NATIVE"]["status"], "not_applicable")
        self.assertEqual(results["RAT-01-NATIVE"]["status"], "not_applicable")
        self.assertIn("not_observable", " ".join(report["coverage"]["limitations"]))

    def test_native_drc_input_drives_native_rules(self):
        native_payload = {
            "ok": True,
            "value": {
                "ruleName": "JLCPCB Capability(Multiple Layers Board)",
                "drcTotal": 105,
                "ratTotal": 84,
                "drcGroups": {
                    "otherClearance/Other Spacing": 2,
                    "copperThickness1oz/Safe Spacing": 5,
                    "Common/No Connection": 98,
                },
                "ratNets": {"GND": 45, "+3V3": 19, "NRST": 5},
                "drcViolationsIsArray": True,
            },
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            native_path = Path(temp_dir) / "native_drc.json"
            native_path.write_text(
                json.dumps(native_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            report = review_snapshot(
                load_fixture("stm32f103c8t6_minsys_snapshot.json"),
                self.registry,
                self.registry_path,
                snapshot_path=FIXTURES / "stm32f103c8t6_minsys_snapshot.json",
                native_drc_path=native_path,
            )
        self.assertEqual(report["delivery_status"], "blocked")
        self.assertEqual(report["hard_gate_status"], "fail")
        self.assertEqual(report["coverage"]["native_drc"]["status"], "ran")
        self.assertTrue(report["coverage"]["native_drc_ran"])
        self.assertEqual(report["gates"]["native_drc"]["total_count"], 105)
        self.assertEqual(report["gates"]["native_drc"]["ratline_count"], 84)
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["DRC-01-NATIVE"]["status"], "fail")
        self.assertEqual(results["DRC-01-NATIVE"]["observed"], 105)
        self.assertEqual(results["RAT-01-NATIVE"]["status"], "fail")
        self.assertEqual(results["RAT-01-NATIVE"]["observed"], 84)
        self.assertTrue(
            any(finding["rule_id"] == "DRC-01-NATIVE" for finding in report["findings"])
        )
        self.assertTrue(
            any(finding["rule_id"] == "RAT-01-NATIVE" for finding in report["findings"])
        )

    def test_at32_verifies_20h_and_reports_dangling_candidates(self):
        report = self.review_fixture("at32f407rct7_minsys_snapshot.json")
        self.assertEqual(report["hard_gate_status"], "pass")
        self.assertEqual(report["coverage"]["pour_20h_status"], "verified")
        self.assertTrue(report["coverage"]["pours_included"])
        self.assertEqual(report["gates"]["geometry"]["summary"]["pour_20h_violations"], 0)
        self.assertGreater(report["advisory"]["metrics"]["dangling_stub_count"], 0)
        self.assertTrue(
            any(
                finding["rule_id"] == "ROUTE-ADV-04-DANGLING-STUB"
                for finding in report["findings"]
            )
        )

    def test_registry_threshold_override_changes_the_gate(self):
        registry = copy.deepcopy(self.registry)
        registry["thresholds"]["final_clearance_mil"] = 6.5
        with tempfile.TemporaryDirectory() as temp_dir:
            rules_path = Path(temp_dir) / "constraints.json"
            rules_path.write_text(
                json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            loaded, resolved = load_registry(rules_path)
            snapshot = load_fixture("stm32f103c8t6_minsys_snapshot.json")
            report = review_snapshot(
                snapshot,
                loaded,
                resolved,
                snapshot_path=FIXTURES / "stm32f103c8t6_minsys_snapshot.json",
            )
        self.assertEqual(report["gates"]["geometry"]["clearance_mil"], 6.5)
        self.assertEqual(report["gates"]["geometry"]["summary"]["total_errors"], 5)
        self.assertEqual(report["hard_gate_status"], "fail")

    def test_nested_native_drc_envelope_compatibility(self):
        nested_payload = {
            "ok": True,
            "value": {
                "ratTotal": 0,
                "ratNets": {},
                "drc": {
                    "state": "passed",
                    "totalCount": 0,
                    "violations": [],
                    "groups": [{"name": "Clearance Error", "count": 0}],
                },
            },
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            native_path = Path(temp_dir) / "nested_drc.json"
            native_path.write_text(
                json.dumps(nested_payload, ensure_ascii=False), encoding="utf-8"
            )
            report = review_snapshot(
                load_fixture("stm32f103c8t6_minsys_snapshot.json"),
                self.registry,
                self.registry_path,
                native_drc_path=native_path,
            )
        self.assertEqual(report["gates"]["native_drc"]["total_count"], 0)
        self.assertEqual(report["gates"]["native_drc"]["ratline_count"], 0)
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["DRC-01-NATIVE"]["status"], "pass")
        self.assertEqual(results["RAT-01-NATIVE"]["status"], "pass")

    def test_thermal_ep_via_exempts_p0_while_regular_smd_via_blocks(self):
        qfn_ep = {
            "id": "U1.57",
            "net": "GND",
            "layer": 1,
            "x": 500.0,
            "y": -500.0,
            "w": 130.0,
            "h": 130.0,
            "rot": 0.0,
            "shape": "RECT",
            "pad_number": "57",
        }
        regular_smd = {
            "id": "R1.1",
            "net": "GND",
            "layer": 1,
            "x": 800.0,
            "y": -500.0,
            "w": 32.0,
            "h": 35.0,
            "rot": 0.0,
            "shape": "RECT",
            "pad_number": "1",
        }
        ep_via = {
            "id": "v_ep",
            "net": "GND",
            "x": 500.0,
            "y": -500.0,
            "outer_dia": 24.0,
            "drill_dia": 12.0,
        }
        snap_ep = minimal_snapshot(vias=[ep_via], pads=[qfn_ep, regular_smd])
        report_ep = review_snapshot(snap_ep, self.registry, self.registry_path)
        self.assertEqual(report_ep["hard_gate_status"], "pass")
        self.assertEqual(report_ep["delivery_status"], "review_required")
        res_ep = {item["id"]: item for item in report_ep["rule_results"]}
        self.assertEqual(res_ep["GEO-05-VIA-SMD"]["status"], "pass")
        self.assertEqual(res_ep["GEO-05B-THERMAL-EP-VIA"]["status"], "fail")
        self.assertEqual(res_ep["GEO-05B-THERMAL-EP-VIA"]["observed"], 1)

        bad_via = {
            "id": "v_bad",
            "net": "GND",
            "x": 800.0,
            "y": -500.0,
            "outer_dia": 24.0,
            "drill_dia": 12.0,
        }
        snap_bad = minimal_snapshot(vias=[bad_via], pads=[qfn_ep, regular_smd])
        report_bad = review_snapshot(snap_bad, self.registry, self.registry_path)
        self.assertEqual(report_bad["hard_gate_status"], "fail")
        self.assertEqual(report_bad["delivery_status"], "blocked")

    def test_silkscreen_pad_overlap_rule_pl22(self):
        pad = {
            "id": "R1.1",
            "net": "SIG",
            "layer": 1,
            "x": 200.0,
            "y": -200.0,
            "w": 30.0,
            "h": 30.0,
            "rot": 0.0,
            "shape": "RECT",
            "pad_number": "1",
        }
        snap = minimal_snapshot(pads=[pad])
        snap["silkscreen"] = [
            {
                "id": "s1",
                "layer": 3,
                "text": "R1",
                "x": 200.0,
                "y": -200.0,
                "bbox": [190.0, -210.0, 210.0, -190.0],
            }
        ]
        report = review_snapshot(snap, self.registry, self.registry_path)
        self.assertTrue(report["coverage"]["silkscreen_included"])
        results = {item["id"]: item for item in report["rule_results"]}
        self.assertEqual(results["PL-22-SILK-OVERLAP"]["status"], "fail")
        self.assertEqual(results["PL-22-SILK-OVERLAP"]["observed"], 1)

        snap["silkscreen"][0]["bbox"] = [250.0, -210.0, 280.0, -190.0]
        clean_report = review_snapshot(snap, self.registry, self.registry_path)
        clean_results = {item["id"]: item for item in clean_report["rule_results"]}
        self.assertEqual(clean_results["PL-22-SILK-OVERLAP"]["status"], "pass")

    def test_wide_power_track_short_detected_by_offline_drc(self):
        snap = minimal_snapshot(
            tracks=[
                {"id": "t1", "net": "+5V", "layer": 1, "x1": 100.0, "y1": -100.0, "x2": 300.0, "y2": -100.0, "width": 40.0},
                {"id": "t2", "net": "GND", "layer": 1, "x1": 100.0, "y1": -136.0, "x2": 300.0, "y2": -136.0, "width": 40.0},
            ]
        )
        violations = pcb_offline_drc.check(snap, 6.0)
        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0]["type"], "TT")
        self.assertLess(violations[0]["gap"], 0.0)

    def test_stage4_unrouted_layout_score_and_pad_collision(self):
        c1 = {"id": "u1", "designator": "U1", "layer": 1, "x": 300.0, "y": -300.0, "pad_ids": ["u1p1"]}
        c2 = {"id": "u2", "designator": "U2", "layer": 1, "x": 360.0, "y": -300.0, "pad_ids": ["u2p1"]}
        p1 = {"id": "u1p1", "net": "A", "layer": 1, "x": 300.0, "y": -300.0, "w": 100.0, "h": 100.0, "shape": "RECT"}
        p2 = {"id": "u2p1", "net": "B", "layer": 1, "x": 360.0, "y": -300.0, "w": 100.0, "h": 100.0, "shape": "RECT"}
        colliding = minimal_snapshot(components=[c1, c2], pads=[p1, p2])
        res_col = score_pcb_layout.score_layout(colliding)
        self.assertEqual(res_col["stage"], "placement")
        self.assertEqual(len(res_col["metrics"]["pad_bbox_collisions"]), 1)

        c2_far = {**c2, "x": 600.0}
        p2_far = {**p2, "x": 600.0}
        clean = minimal_snapshot(components=[c1, c2_far], pads=[p1, p2_far])
        res_clean = score_pcb_layout.score_layout(clean)
        self.assertEqual(res_clean["stage"], "placement")
        self.assertEqual(res_clean["metrics"]["pad_bbox_collisions"], [])
        self.assertGreaterEqual(res_clean["score"], 85.0)


class TestHtmlReport(unittest.TestCase):
    def test_html_is_standalone_and_contains_interactive_svg(self):
        snapshot = load_fixture("usb_ttl_232_485_snapshot.json")
        registry, registry_path = load_registry()
        report = review_snapshot(
            snapshot,
            registry,
            registry_path,
            snapshot_path=FIXTURES / "usb_ttl_232_485_snapshot.json",
        )
        html_text = render_html_report(snapshot, report, title="测试 <review>")
        self.assertTrue(html_text.startswith("<!doctype html>"))
        self.assertIn("测试 &lt;review&gt;", html_text)
        self.assertIn('<svg id="board-svg"', html_text)
        self.assertIn("data-layer=", html_text)
        self.assertIn("const initial =", html_text)
        self.assertIn("locate-button", html_text)
        self.assertNotIn("<script src=", html_text)
        self.assertNotIn("<link rel=", html_text)


class TestReviewCli(unittest.TestCase):
    def test_cli_writes_json_and_html_and_fails_on_blocked(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_json = Path(temp_dir) / "review.json"
            output_html = Path(temp_dir) / "review.html"
            process = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "pcb_review.py"),
                    str(FIXTURES / "usb_ttl_232_485_snapshot.json"),
                    "--output-json",
                    str(output_json),
                    "--output-html",
                    str(output_html),
                    "--fail-on-blocked",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(process.returncode, 1, process.stderr)
            self.assertTrue(output_json.exists())
            self.assertTrue(output_html.exists())
            payload = json.loads(output_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "jlceda-pcb-review-v1")
            self.assertEqual(payload["delivery_status"], "blocked")
            self.assertIn("delivery_status=blocked", process.stdout)


if __name__ == "__main__":
    unittest.main()
