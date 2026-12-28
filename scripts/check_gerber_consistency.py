"""Check consistency between exported Gerber files and a PCB snapshot.

The gate is intentionally fail-closed for required checks: missing outline,
copper-layer, or via-drill evidence is reported as unverified instead of pass.
Optional component identity is checked when FlyingProbeTesting.json is present.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_ID = "jlceda-gerber-consistency-v1"
COPPER_EXTENSIONS = {
    ".gtl": 1,
    ".gbl": 2,
    ".g1": 15,
    ".g2": 16,
    ".g3": 17,
    ".g4": 18,
}
GERBER_FORMAT_RE = re.compile(r"%FS[LT][AI]X(\d)(\d)Y(\d)(\d)\*%")
COORDINATE_TOKEN_RE = re.compile(r"([XY])([+-]?\d+)")
EXCELLON_TOOL_RE = re.compile(r"^T(\d+).*?C([0-9.]+)", re.IGNORECASE)
EXCELLON_SELECT_RE = re.compile(r"^T(\d+)$", re.IGNORECASE)
EXCELLON_HIT_RE = re.compile(r"^[XY][+-]?\d+", re.IGNORECASE)


def _load_snapshot(path: Path) -> Dict[str, Any]:
    snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(snapshot, dict):
        raise ValueError("snapshot root must be a JSON object")
    return snapshot


def _read_gerber_files(gerber_path: Path) -> Dict[str, str]:
    path = Path(gerber_path)
    files: Dict[str, str] = {}
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as archive:
            for name in archive.namelist():
                if name.endswith("/"):
                    continue
                normalized = PurePosixPath(name).name
                files[normalized] = archive.read(name).decode("utf-8", errors="ignore")
        return files
    if path.is_dir():
        for name in sorted(os.listdir(path)):
            file_path = path / name
            if file_path.is_file():
                files[name] = file_path.read_text(encoding="utf-8", errors="ignore")
        return files
    raise FileNotFoundError(f"Gerber path must be a .zip file or directory: {gerber_path}")


def _snapshot_board_bbox(snapshot: Dict[str, Any]) -> Optional[Tuple[float, float, float, float]]:
    import check_pcb_geom

    return check_pcb_geom.select_board_bbox(snapshot.get("outline") or [])


def _parse_gerber_bbox_mm(text: str) -> Optional[Dict[str, float]]:
    format_match = GERBER_FORMAT_RE.search(text)
    x_decimals = int(format_match.group(2)) if format_match else 5
    y_decimals = int(format_match.group(4)) if format_match else 5
    x_scale = 10.0 ** (-x_decimals)
    y_scale = 10.0 ** (-y_decimals)
    unit_multiplier = 25.4 if "%MOIN*%" in text.upper() else 1.0
    current_x: Optional[float] = None
    current_y: Optional[float] = None
    xs: List[float] = []
    ys: List[float] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("G04", "%")):
            continue
        x_match = re.search(r"X([+-]?\d+)", line)
        y_match = re.search(r"Y([+-]?\d+)", line)
        if not x_match and not y_match:
            continue
        if x_match:
            current_x = int(x_match.group(1)) * x_scale * unit_multiplier
        if y_match:
            current_y = int(y_match.group(1)) * y_scale * unit_multiplier
        if current_x is not None and current_y is not None:
            xs.append(current_x)
            ys.append(current_y)
    if not xs or not ys:
        return None
    return {
        "min_x_mm": round(min(xs), 4),
        "min_y_mm": round(min(ys), 4),
        "max_x_mm": round(max(xs), 4),
        "max_y_mm": round(max(ys), 4),
        "width_mm": round(max(xs) - min(xs), 4),
        "height_mm": round(max(ys) - min(ys), 4),
    }


def _parse_excellon(text: str) -> Dict[str, Any]:
    unit_multiplier = 25.4 if re.search(r"\bINCH\b", text, re.IGNORECASE) else 1.0
    tool_diameters: Dict[str, float] = {}
    hits_by_tool: Dict[str, int] = defaultdict(int)
    current_tool: Optional[str] = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        tool_match = EXCELLON_TOOL_RE.match(line)
        if tool_match:
            current_tool = f"T{int(tool_match.group(1))}"
            tool_diameters[current_tool] = round(
                float(tool_match.group(2)) * unit_multiplier, 4
            )
            hits_by_tool.setdefault(current_tool, 0)
            continue
        select_match = EXCELLON_SELECT_RE.match(line)
        if select_match:
            current_tool = f"T{int(select_match.group(1))}"
            continue
        if current_tool and EXCELLON_HIT_RE.match(line):
            hits_by_tool[current_tool] += 1
    diameter_hits: Counter[float] = Counter()
    for tool, count in hits_by_tool.items():
        if count:
            diameter_hits[round(tool_diameters.get(tool, 0.0), 4)] += count
    return {
        "total_hits": sum(hits_by_tool.values()),
        "diameters_mm": sorted(diameter_hits.elements()),
        "hits_by_tool": dict(sorted(hits_by_tool.items())),
    }


def _diameter_lists_match(
    snapshot_diameters: List[float],
    gerber_diameters: List[float],
    tolerance_mm: float = 0.02,
) -> bool:
    if len(snapshot_diameters) != len(gerber_diameters):
        return False
    for left, right in zip(sorted(snapshot_diameters), sorted(gerber_diameters)):
        if abs(float(left) - float(right)) > tolerance_mm:
            return False
    return True


def _check_outline(
    files: Dict[str, str],
    snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    candidates = [
        (name, text)
        for name, text in files.items()
        if name.lower().endswith(".gko")
        or any(token in name.lower() for token in ("outline", "boardedge", "edge"))
    ]
    if not candidates:
        return {
            "status": "unverified",
            "required": True,
            "reason": "no Gerber outline file (.gko or outline/edge filename) found",
        }
    boxes = [_parse_gerber_bbox_mm(text) for _, text in candidates]
    boxes = [box for box in boxes if box is not None]
    if not boxes:
        return {
            "status": "unverified",
            "required": True,
            "reason": "outline file found but no numeric Gerber coordinates parsed",
        }
    min_x = min(box["min_x_mm"] for box in boxes)
    min_y = min(box["min_y_mm"] for box in boxes)
    max_x = max(box["max_x_mm"] for box in boxes)
    max_y = max(box["max_y_mm"] for box in boxes)
    width_mm = round(max_x - min_x, 4)
    height_mm = round(max_y - min_y, 4)
    snapshot_bbox = _snapshot_board_bbox(snapshot)
    if snapshot_bbox is None:
        return {
            "status": "unverified",
            "required": True,
            "reason": "snapshot has no valid board outline bbox",
            "gerber_mm": [width_mm, height_mm],
        }
    snapshot_width_mm = round((snapshot_bbox[2] - snapshot_bbox[0]) * 0.0254, 4)
    snapshot_height_mm = round((snapshot_bbox[3] - snapshot_bbox[1]) * 0.0254, 4)
    passed = (
        abs(width_mm - snapshot_width_mm) <= 0.1
        and abs(height_mm - snapshot_height_mm) <= 0.1
    )
    return {
        "status": "pass" if passed else "fail",
        "required": True,
        "snapshot_mm": [snapshot_width_mm, snapshot_height_mm],
        "gerber_mm": [width_mm, height_mm],
        "files": [name for name, _ in candidates],
        "tolerance_mm": 0.1,
    }


def _check_copper_layers(
    files: Dict[str, str],
    snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    found_extensions = sorted(
        {
            os.path.splitext(name)[1].lower()
            for name in files
            if os.path.splitext(name)[1].lower() in COPPER_EXTENSIONS
        }
    )
    expected_layers = set()
    for track in snapshot.get("tracks", []):
        if isinstance(track, dict) and track.get("layer") is not None:
            expected_layers.add(int(track["layer"]))
    for pour in snapshot.get("pours", []):
        if isinstance(pour, dict) and pour.get("layer") is not None:
            expected_layers.add(int(pour["layer"]))
    for pad in snapshot.get("pads", []):
        if isinstance(pad, dict) and pad.get("layer") is not None:
            layer = int(pad["layer"])
            if layer != 12:
                expected_layers.add(layer)
    expected_layers = {layer for layer in expected_layers if 1 <= layer <= 2 or 15 <= layer <= 18}
    extension_for_layer = {layer: extension for extension, layer in COPPER_EXTENSIONS.items()}
    expected_extensions = sorted(extension_for_layer[layer] for layer in expected_layers)
    missing = sorted(set(expected_extensions) - set(found_extensions))
    extra = sorted(set(found_extensions) - set(expected_extensions))
    if not expected_extensions:
        status = "unverified"
    else:
        status = "pass" if not missing else "fail"
    return {
        "status": status,
        "required": True,
        "expected_copper_layers": sorted(expected_layers),
        "expected_extensions": expected_extensions,
        "found_extensions": found_extensions,
        "missing_extensions": missing,
        "extra_extensions": extra,
    }


def _check_via_drills(
    files: Dict[str, str],
    snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    vias = [via for via in snapshot.get("vias", []) if isinstance(via, dict)]
    via_files = {
        name: text
        for name, text in files.items()
        if "via" in name.lower() or "过孔" in name
    }
    all_drill_files = {
        name: text
        for name, text in files.items()
        if os.path.splitext(name)[1].lower() in {".drl", ".xln", ".ncd", ".dnc", ".drill"}
        or "drill" in name.lower()
    }
    if not vias:
        parsed_via = [_parse_excellon(text) for text in via_files.values()]
        via_hits = sum(item["total_hits"] for item in parsed_via)
        return {
            "status": "pass" if via_hits == 0 else "fail",
            "required": True,
            "snapshot_via_count": 0,
            "gerber_via_drill_hits": via_hits,
            "diameter_verified": True,
            "files": sorted(via_files),
        }
    if not via_files:
        tht_pads = [
            pad
            for pad in snapshot.get("pads", [])
            if isinstance(pad, dict) and int(pad.get("layer", 1)) == 12
        ]
        if len(all_drill_files) == 1 and not tht_pads:
            via_files = all_drill_files
        else:
            return {
                "status": "unverified",
                "required": True,
                "reason": "no via-specific drill file found; cannot isolate via holes from component holes",
                "drill_files": sorted(all_drill_files),
            }
    parsed = [_parse_excellon(text) for text in via_files.values()]
    gerber_hits = sum(item["total_hits"] for item in parsed)
    gerber_diameters = sorted(
        diameter
        for item in parsed
        for diameter in item["diameters_mm"]
    )
    snapshot_diameters = []
    for via in vias:
        raw_drill = via.get("drill_dia", via.get("hole", via.get("drill")))
        if raw_drill is not None:
            snapshot_diameters.append(round(float(raw_drill) * 0.0254, 4))
    diameter_verified = len(snapshot_diameters) == len(vias)
    count_ok = gerber_hits == len(vias)
    diameters_ok = (
        diameter_verified
        and _diameter_lists_match(snapshot_diameters, gerber_diameters)
    )
    passed = count_ok and diameters_ok
    return {
        "status": "pass" if passed else "fail",
        "required": True,
        "snapshot_via_count": len(vias),
        "gerber_via_drill_hits": gerber_hits,
        "snapshot_drill_diameters_mm": sorted(snapshot_diameters),
        "gerber_drill_diameters_mm": gerber_diameters,
        "diameter_verified": diameter_verified,
        "files": sorted(via_files),
    }


def _check_components(
    files: Dict[str, str],
    snapshot: Dict[str, Any],
) -> Dict[str, Any]:
    flying_probe = next(
        (text for name, text in files.items() if name.lower() == "flyingprobetesting.json"),
        None,
    )
    if flying_probe is None:
        return {
            "status": "unverified",
            "required": False,
            "identity_verified": False,
            "reason": "FlyingProbeTesting.json is not present; component designators are not checked",
        }
    try:
        payload = json.loads(flying_probe)
    except json.JSONDecodeError as exc:
        return {
            "status": "unverified",
            "required": False,
            "identity_verified": False,
            "reason": f"FlyingProbeTesting.json is invalid: {exc}",
        }
    component_section = payload.get("components") if isinstance(payload, dict) else None
    fields = component_section.get("fields") if isinstance(component_section, dict) else None
    rows = component_section.get("rows") if isinstance(component_section, dict) else None
    if not isinstance(fields, list) or not isinstance(rows, list):
        return {
            "status": "unverified",
            "required": False,
            "identity_verified": False,
            "reason": "FlyingProbeTesting.json has no components.fields/components.rows",
        }
    name_index = fields.index("COMPONENT_NAME") if "COMPONENT_NAME" in fields else (
        1 if rows and isinstance(rows[0], list) and len(rows[0]) > 1 else 0
    )
    gerber_designators = {
        str(row[name_index]).strip()
        for row in rows
        if isinstance(row, list) and len(row) > name_index and str(row[name_index]).strip()
    }
    snapshot_designators = {
        str(component.get("designator")).strip()
        for component in snapshot.get("components", [])
        if isinstance(component, dict) and component.get("designator")
    }
    missing = sorted(snapshot_designators - gerber_designators)
    extra_all = sorted(gerber_designators - snapshot_designators)
    standalone_pads = [
        name for name in extra_all if re.match(r"^PAD\d+$", name, re.IGNORECASE)
    ]
    extra = [name for name in extra_all if name not in standalone_pads]
    passed = not missing and not extra
    return {
        "status": "pass" if passed else "fail",
        "required": True,
        "identity_verified": True,
        "snapshot_component_count": len(snapshot_designators),
        "gerber_component_count": len(gerber_designators),
        "missing_in_gerber": missing,
        "extra_in_gerber": extra,
        "ignored_standalone_pads": standalone_pads,
    }


def verify_gerber_consistency(
    snapshot: Dict[str, Any],
    gerber_path: Path,
) -> Dict[str, Any]:
    """Run consistency checks and return a machine-readable result."""
    files = _read_gerber_files(Path(gerber_path))
    checks = {
        "board_outline": _check_outline(files, snapshot),
        "via_drills": _check_via_drills(files, snapshot),
        "copper_layers": _check_copper_layers(files, snapshot),
        "components": _check_components(files, snapshot),
    }
    failed_checks = [
        name for name, check in checks.items() if check.get("status") == "fail"
    ]
    unverified_required = [
        name
        for name, check in checks.items()
        if check.get("status") == "unverified" and check.get("required")
    ]
    unverified_optional = [
        name
        for name, check in checks.items()
        if check.get("status") == "unverified" and not check.get("required")
    ]
    problem_count = len(failed_checks) + len(unverified_required)
    return {
        "schema": SCHEMA_ID,
        "gerber": str(gerber_path),
        "passed": problem_count == 0,
        "problem_count": problem_count,
        "failed_check_count": len(failed_checks),
        "unverified_required_check_count": len(unverified_required),
        "unverified_optional_check_count": len(unverified_optional),
        "failed_checks": failed_checks,
        "unverified_required_checks": unverified_required,
        "unverified_optional_checks": unverified_optional,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check Gerber consistency against a PCB snapshot."
    )
    parser.add_argument("--snapshot", required=True, type=Path, help="pcb_snapshot.json")
    parser.add_argument("--gerber", required=True, type=Path, help="Gerber.zip or extracted directory")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON report path")
    args = parser.parse_args()
    snapshot = _load_snapshot(args.snapshot)
    report = verify_gerber_consistency(snapshot, args.gerber)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
