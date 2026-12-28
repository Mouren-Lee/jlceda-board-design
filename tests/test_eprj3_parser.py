"""Offline tests for the .eprj3 record-stream board parser."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from parse_eprj3_board import parse_eprj3_project
from pcb_review import review_snapshot
from rule_registry import load_registry


def record(prefix: dict, payload: dict) -> str:
    return (
        json.dumps(prefix, ensure_ascii=False)
        + "||"
        + json.dumps(payload, ensure_ascii=False)
        + "|\n"
    )


def build_minimal_project(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "Demo.eprj3").write_text(
        json.dumps(
            {
                "format": "folder",
                "name": "Demo",
                "profile": {"pcbs": {"p1": {"title": "PCB1"}}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    pcb_dir = root / "pcb"
    pcb_dir.mkdir()
    lines = []
    lines.append(
        record(
            {"type": "DOCHEAD"},
            {"docType": "FOOTPRINT", "uuid": "fp1"},
        )
    )
    lines.append(
        record(
            {"type": "PAD", "id": "e15"},
            {
                "layerId": 1,
                "num": "1",
                "centerX": 10,
                "centerY": 5,
                "padAngle": 0,
                "defaultPad": {
                    "padType": "RECT",
                    "width": 20,
                    "height": 10,
                },
                "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                "plated": True,
                "locked": False,
            },
        )
    )
    lines.append(
        record(
            {"type": "PAD", "id": "e16"},
            {
                "layerId": 1,
                "num": "2",
                "centerX": -10,
                "centerY": 0,
                "padAngle": 0,
                "defaultPad": {
                    "padType": "OVAL",
                    "width": 20,
                    "height": 10,
                },
                "hole": {"holeType": "ROUND", "width": 0, "height": 0},
                "plated": True,
                "locked": False,
            },
        )
    )
    lines.append(
        record(
            {"type": "DOCHEAD"},
            {
                "docType": "PCB",
                "uuid": "board1",
                "editVersion": "4.1.140",
                "updateTime": 1,
            },
        )
    )
    for layer_id, layer_type, name in (
        (1, "TOP", "Top Layer"),
        (2, "BOTTOM", "Bottom Layer"),
        (15, "SIGNAL", "GND"),
        (16, "SIGNAL", "PWR"),
        (11, "OUTLINE", "Board Outline Layer"),
        (12, "MULTI", "Multi-Layer"),
    ):
        lines.append(
            record(
                {"type": "LAYER", "id": json.dumps(["LAYER", layer_id])},
                {
                    "layerId": layer_id,
                    "layerType": layer_type,
                    "layerName": name,
                    "use": True,
                    "show": True,
                    "locked": False,
                },
            )
        )
    lines.append(
        record(
            {"type": "NET", "id": json.dumps(["NET", "SIG"])},
            {},
        )
    )
    lines.append(
        record(
            {"type": "NET", "id": json.dumps(["NET", "GND"])},
            {},
        )
    )
    lines.append(
        record(
            {"type": "PAD_NET", "id": json.dumps(["PAD_NET", "c1", "1", "e15"])},
            {"padNet": "SIG"},
        )
    )
    lines.append(
        record(
            {"type": "PAD_NET", "id": json.dumps(["PAD_NET", "c1", "2", "e16"])},
            {"padNet": "GND"},
        )
    )
    lines.append(
        record(
            {"type": "ATTR", "id": "a1"},
            {"parentId": "c1", "key": "Footprint", "value": "fp1"},
        )
    )
    lines.append(
        record(
            {"type": "ATTR", "id": "a2"},
            {"parentId": "c1", "key": "Designator", "value": "R1"},
        )
    )
    lines.append(
        record(
            {"type": "COMPONENT", "id": "c1"},
            {
                "layerId": 2,
                "x": 100,
                "y": -200,
                "angle": 90,
                "locked": False,
                "attrs": {"DeviceName": "{\"name\":\"RES\"}"},
            },
        )
    )
    lines.append(
        record(
            {"type": "LINE", "id": "t1"},
            {
                "netName": "SIG",
                "layerId": 1,
                "startX": 105,
                "startY": -190,
                "endX": 150,
                "endY": -190,
                "width": 8,
                "locked": False,
            },
        )
    )
    lines.append(
        record(
            {"type": "VIA", "id": "v1"},
            {
                "netName": "GND",
                "centerX": 0,
                "centerY": 0,
                "holeDiameter": 12,
                "viaDiameter": 24,
                "viaType": "NORMAL",
                "locked": False,
            },
        )
    )
    lines.append(
        record(
            {"type": "POLY", "id": "outline1"},
            {
                "layerId": 11,
                "width": 8,
                "path": ["R", 0, 0, 500, 500, 0, 10],
                "locked": False,
            },
        )
    )
    lines.append(
        record(
            {"type": "POURED", "id": json.dumps(["POURED", "g1"])},
            {"pourFill": []},
        )
    )
    (pcb_dir / "PCB1.epcb2").write_text("".join(lines), encoding="utf-8")


class TestEprj3Parser(unittest.TestCase):
    def test_parse_minimal_eprj3_project(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "Demo_eprj3"
            build_minimal_project(root)
            model = parse_eprj3_project(root)

        self.assertEqual(model["schema"], "jlceda-pcb-snapshot-v1")
        self.assertEqual(model["board"], {"uuid": "board1", "name": "PCB1"})
        self.assertEqual(model["counts"]["components"], 1)
        self.assertEqual(model["counts"]["pads"], 2)
        self.assertEqual(model["counts"]["tracks"], 1)
        self.assertEqual(model["counts"]["vias"], 1)
        self.assertEqual(model["counts"]["nets"], 2)
        self.assertEqual(model["counts"]["layers"], 6)
        self.assertEqual(model["counts"]["outline"], 1)
        self.assertEqual(model["counts"]["pours"], 0)
        self.assertEqual(
            {net["net"] for net in model["nets"]},
            {"SIG", "GND"},
        )
        self.assertEqual(model["fidelity"]["authoritative"], False)
        self.assertEqual(model["fidelity"]["geometry_exact"], False)
        self.assertEqual(model["fidelity"]["poured_fill_groups"], 1)

        component = model["components"][0]
        self.assertEqual(component["designator"], "R1")
        self.assertEqual(component["layer"], 2)
        self.assertEqual(component["rotation"], 90.0)
        self.assertEqual(component["pad_ids"], ["c1e15", "c1e16"])

        pads = {pad["id"]: pad for pad in model["pads"]}
        self.assertEqual(pads["c1e15"]["x"], 105.0)
        self.assertEqual(pads["c1e15"]["y"], -190.0)
        self.assertEqual(pads["c1e15"]["net"], "SIG")
        self.assertEqual(pads["c1e15"]["pad"], ["RECT", 20.0, 10.0, 0])
        self.assertEqual(pads["c1e16"]["x"], 100.0)
        self.assertEqual(pads["c1e16"]["y"], -210.0)
        self.assertEqual(pads["c1e16"]["net"], "GND")
        self.assertEqual(pads["c1e16"]["pad"], ["OVAL", 20.0, 10.0, 0])

        self.assertEqual(model["tracks"][0]["id"], "t1")
        self.assertEqual(model["tracks"][0]["net"], "SIG")
        self.assertEqual(model["vias"][0]["id"], "v1")
        self.assertEqual(model["vias"][0]["outer_dia"], 24.0)
        self.assertEqual(model["outline"][0]["id"], "outline1")
        self.assertEqual(
            model["outline"][0]["polygon"]["polygon"],
            ["R", 0, 0, 500, 500, 0, 10],
        )

    def test_parsed_model_is_non_authoritative_in_review(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "Demo_eprj3"
            build_minimal_project(root)
            model = parse_eprj3_project(root)

        registry, registry_path = load_registry()
        hard_only = copy.deepcopy(registry)
        hard_only["rules"] = [
            rule for rule in hard_only["rules"] if rule["enforcement"] == "hard"
        ]
        report = review_snapshot(model, hard_only, registry_path)
        self.assertEqual(report["hard_gate_status"], "pass")
        self.assertFalse(report["coverage"]["snapshot_authoritative"])
        self.assertIn(
            "输入不是 EDA API 权威快照",
            " ".join(report["coverage"]["limitations"]),
        )
        self.assertEqual(report["delivery_status"], "review_required")

    def test_parser_rejects_eprj2(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "legacy.eprj2"
            path.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "eprj2"):
                parse_eprj3_project(path)


if __name__ == "__main__":
    unittest.main()
