"""Read-only PCB snapshot review and verifiable delivery report generator.

The command consumes an exported PCB snapshot and a machine-readable constraint
registry. It never modifies JLCEDA project files. The output is a JSON report
that records rule results, gate metrics, coverage gaps, and location-bearing
findings so a reviewer can reproduce every conclusion.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import check_gerber_consistency
import check_gerber_g36
import check_pcb_geom
import pcb_offline_drc
import score_pcb_layout
from render_pcb_review_html import render_html_report
from rule_registry import evaluate_rules, load_registry

REVIEW_SCHEMA = "jlceda-pcb-review-v1"
ANGLE_ERROR_RE = re.compile(r"\[ANGLE ([0-9.]+)deg\]")
LOCATION_RE = re.compile(r"(?:at|@)\s*\(([-0-9.]+),\s*([-0-9.]+)\)")

ADVISORY_EVIDENCE_KEYS = {
    "ROUTE-ADV-01-FRAGMENT": "fragments",
    "ROUTE-ADV-02-LONG-DIAGONAL": "long_diagonals",
    "ROUTE-ADV-03-UNSPLIT-T": "unsplit_t",
    "ROUTE-ADV-04-DANGLING-STUB": "dangling_stubs",
    "ROUTE-ADV-05-COMPONENT-CENTER": "component_passthroughs",
    "ROUTE-ADV-06-PARALLEL-REDUNDANT": "parallel_redundant",
    "ROUTE-ADV-07-PAD-EXIT": "pad_exits",
    "ROUTE-ADV-08-RETURN-VIA": "return_vias",
    "ROUTE-ADV-09-INNER-PLANE-BORROW": "inner_plane_borrows",
    "PL-22-SILK-OVERLAP": "silk_pad_overlaps",
    "PLACE-01-PAD-OVERLAP": "component_pad_overlaps",
    "PLACE-02-PLUGGABLE-BOTTOM": "pluggable_bottom",
}

GROUND_NET_NAMES = {"GND", "AGND", "PGND", "DGND"}
PLUGGABLE_ALWAYS_TOP_RE = re.compile(r"(?i)^(SW|KEY|BTN|JP|USB|TYPEC)\d*")
HEADER_RE = re.compile(r"(?i)^(H|J|P|CN|CON)\d+")
POWER_PLANE_NET_RE = re.compile(
    r"(?i)^([apds]?gnd\d*|gnd_[a-z0-9_]+|vss[a-z0-9_]*|vbus\d*|vcc[a-z0-9_]*|vdd[a-z0-9_]*|"
    r"[+\-]?\d+([._]\d+)?v\d*[a-z]*|[+\-]?v\d+([._]\d+)?[a-z]*)$"
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _track_id(track: Dict[str, Any], index: int) -> str:
    return str(track.get("id") or f"track#{index}")


def _track_length(track: Dict[str, Any]) -> float:
    return math.hypot(
        _float(track.get("x2")) - _float(track.get("x1")),
        _float(track.get("y2")) - _float(track.get("y1")),
    )


def _track_midpoint(track: Dict[str, Any]) -> Tuple[float, float]:
    return (
        (_float(track.get("x1")) + _float(track.get("x2"))) * 0.5,
        (_float(track.get("y1")) + _float(track.get("y2"))) * 0.5,
    )


def _endpoint_key(point: Sequence[float]) -> Tuple[float, float]:
    return round(float(point[0]), 3), round(float(point[1]), 3)


def _point_segment_info(
    point_x: float,
    point_y: float,
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
) -> Tuple[float, float, float, float]:
    delta_x = end_x - start_x
    delta_y = end_y - start_y
    squared = delta_x * delta_x + delta_y * delta_y
    if squared <= 1e-12:
        return math.hypot(point_x - start_x, point_y - start_y), 0.0, start_x, start_y
    t = ((point_x - start_x) * delta_x + (point_y - start_y) * delta_y) / squared
    t = max(0.0, min(1.0, t))
    foot_x = start_x + t * delta_x
    foot_y = start_y + t * delta_y
    return math.hypot(point_x - foot_x, point_y - foot_y), t, foot_x, foot_y


def _angle_difference_deg(first: float, second: float) -> float:
    diff = abs(first - second) % 360.0
    return min(diff, 360.0 - diff)


def _track_angle_deg(track: Dict[str, Any]) -> float:
    return math.degrees(
        math.atan2(
            _float(track.get("y2")) - _float(track.get("y1")),
            _float(track.get("x2")) - _float(track.get("x1")),
        )
    )


def _shared_endpoint(first: Dict[str, Any], second: Dict[str, Any]) -> bool:
    first_points = {
        _endpoint_key((_float(first.get("x1")), _float(first.get("y1")))),
        _endpoint_key((_float(first.get("x2")), _float(first.get("y2")))),
    }
    second_points = {
        _endpoint_key((_float(second.get("x1")), _float(second.get("y1")))),
        _endpoint_key((_float(second.get("x2")), _float(second.get("y2")))),
    }
    return bool(first_points & second_points)


def _normalized_pads(snapshot: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    normalized = []
    for raw_pad in snapshot.get("pads", []):
        if not isinstance(raw_pad, dict):
            continue
        try:
            normalized.append((raw_pad, check_pcb_geom.normalize_pad(raw_pad)))
        except (KeyError, TypeError, ValueError):
            continue
    return normalized


def _pours(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = snapshot.get("pours")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _point_anchored(
    point_x: float,
    point_y: float,
    net: str,
    layer: int,
    vias: Sequence[Dict[str, Any]],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    pours: Sequence[Dict[str, Any]],
    tolerance: float,
) -> bool:
    for via in vias:
        radius = max(_float(via.get("outer_dia", via.get("diameter", 24.0))) * 0.5, 0.25)
        if math.hypot(point_x - _float(via.get("x")), point_y - _float(via.get("y"))) <= radius + tolerance:
            return True
    for _, pad in normalized_pads:
        if int(pad["layer"]) not in (check_pcb_geom.TH_LAYER, int(layer)):
            continue
        if check_pcb_geom.dist_point_to_pad(point_x, point_y, pad) <= tolerance:
            return True
    for pour in pours:
        pour_layer = int(_float(pour.get("layer"), 0))
        pour_net = str(pour.get("net") or "")
        if pour_layer != int(layer):
            continue
        if pour_net and net and pour_net != net:
            continue
        bbox = check_pcb_geom.pour_bbox(pour)
        if bbox is None:
            continue
        if (
            bbox[0] - tolerance <= point_x <= bbox[2] + tolerance
            and bbox[1] - tolerance <= point_y <= bbox[3] + tolerance
        ):
            return True
    return False


def _build_endpoint_graph(
    tracks: Sequence[Dict[str, Any]],
) -> Dict[Tuple[str, int, float, float], List[Tuple[Tuple[float, float], int]]]:
    graph: Dict[Tuple[str, int, float, float], List[Tuple[Tuple[float, float], int]]] = defaultdict(list)
    for index, track in enumerate(tracks):
        net = str(track.get("net") or "")
        layer = int(_float(track.get("layer"), 1))
        first = _endpoint_key((_float(track.get("x1")), _float(track.get("y1"))))
        second = _endpoint_key((_float(track.get("x2")), _float(track.get("y2"))))
        if first == second:
            continue
        graph[(net, layer, first[0], first[1])].append((second, index))
        graph[(net, layer, second[0], second[1])].append((first, index))
    return graph


def _component_center(
    component: Dict[str, Any],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> Optional[Tuple[float, float]]:
    pad_ids = {str(item) for item in component.get("pad_ids", []) if item is not None}
    pads = [pad for _, pad in normalized_pads if str(pad.get("id")) in pad_ids]
    if pads:
        min_x = min(float(pad["x"]) - float(pad["aabb_hw"]) for pad in pads)
        max_x = max(float(pad["x"]) + float(pad["aabb_hw"]) for pad in pads)
        min_y = min(float(pad["y"]) - float(pad["aabb_hh"]) for pad in pads)
        max_y = max(float(pad["y"]) + float(pad["aabb_hh"]) for pad in pads)
        return (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
    if "x" in component and "y" in component:
        return _float(component.get("x")), _float(component.get("y"))
    return None


def _audit_fragments(tracks: Sequence[Dict[str, Any]], minimum_length: float) -> List[Dict[str, Any]]:
    findings = []
    for index, track in enumerate(tracks):
        length = _track_length(track)
        if 1e-6 < length < minimum_length:
            midpoint_x, midpoint_y = _track_midpoint(track)
            findings.append(
                {
                    "track_id": _track_id(track, index),
                    "net": str(track.get("net") or ""),
                    "layer": int(_float(track.get("layer"), 1)),
                    "length_mil": round(length, 3),
                    "xy_mil": [round(midpoint_x, 3), round(midpoint_y, 3)],
                }
            )
    return sorted(findings, key=lambda item: item["length_mil"])


def _audit_long_diagonals(
    tracks: Sequence[Dict[str, Any]],
    maximum_length: float,
    oct_tolerance: float,
) -> List[Dict[str, Any]]:
    findings = []
    for index, track in enumerate(tracks):
        delta_x = abs(_float(track.get("x2")) - _float(track.get("x1")))
        delta_y = abs(_float(track.get("y2")) - _float(track.get("y1")))
        if min(delta_x, delta_y) <= 1e-6 or abs(delta_x - delta_y) > oct_tolerance:
            continue
        length = _track_length(track)
        if length <= maximum_length:
            continue
        midpoint_x, midpoint_y = _track_midpoint(track)
        findings.append(
            {
                "track_id": _track_id(track, index),
                "net": str(track.get("net") or ""),
                "layer": int(_float(track.get("layer"), 1)),
                "length_mil": round(length, 3),
                "xy_mil": [round(midpoint_x, 3), round(midpoint_y, 3)],
            }
        )
    return sorted(findings, key=lambda item: item["length_mil"], reverse=True)


def _audit_unsplit_t(
    tracks: Sequence[Dict[str, Any]],
    tolerance: float,
) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, int], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
    for index, track in enumerate(tracks):
        groups[(str(track.get("net") or ""), int(_float(track.get("layer"), 1)))].append((index, track))
    findings = []
    seen = set()
    for (net, layer), segments in groups.items():
        for host_index, host in segments:
            host_length = _track_length(host)
            if host_length <= 1e-6:
                continue
            host_dx = _float(host.get("x2")) - _float(host.get("x1"))
            host_dy = _float(host.get("y2")) - _float(host.get("y1"))
            host_x1, host_y1 = _float(host.get("x1")), _float(host.get("y1"))
            host_x2, host_y2 = _float(host.get("x2")), _float(host.get("y2"))
            for branch_index, branch in segments:
                if host_index == branch_index:
                    continue
                branch_length = _track_length(branch)
                if branch_length <= 1e-6:
                    continue
                branch_dx = _float(branch.get("x2")) - _float(branch.get("x1"))
                branch_dy = _float(branch.get("y2")) - _float(branch.get("y1"))
                cross = abs(host_dx * branch_dy - host_dy * branch_dx)
                if cross <= 0.02 * host_length * branch_length:
                    continue
                for branch_x, branch_y in (
                    (_float(branch.get("x1")), _float(branch.get("y1"))),
                    (_float(branch.get("x2")), _float(branch.get("y2"))),
                ):
                    distance, t, _, _ = _point_segment_info(
                        branch_x, branch_y, host_x1, host_y1, host_x2, host_y2
                    )
                    if distance > tolerance or not (0.05 < t < 0.95):
                        continue
                    key = (
                        host_index,
                        branch_index,
                        round(branch_x, 3),
                        round(branch_y, 3),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    findings.append(
                        {
                            "host_id": _track_id(host, host_index),
                            "branch_id": _track_id(branch, branch_index),
                            "net": net,
                            "layer": layer,
                            "xy_mil": [round(branch_x, 3), round(branch_y, 3)],
                            "host_length_mil": round(host_length, 3),
                            "branch_length_mil": round(branch_length, 3),
                        }
                    )
    return findings


def _audit_dangling_stubs(
    tracks: Sequence[Dict[str, Any]],
    vias: Sequence[Dict[str, Any]],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    pours: Sequence[Dict[str, Any]],
    tolerance: float,
) -> List[Dict[str, Any]]:
    graph = _build_endpoint_graph(tracks)
    findings = []
    for (net, layer, point_x, point_y), neighbors in graph.items():
        if len(neighbors) != 1:
            continue
        if _point_anchored(point_x, point_y, net, layer, vias, normalized_pads, pours, tolerance):
            continue
        neighbor_point, track_index = neighbors[0]
        track = tracks[track_index]
        findings.append(
            {
                "track_id": _track_id(track, track_index),
                "net": net,
                "layer": layer,
                "xy_mil": [round(point_x, 3), round(point_y, 3)],
                "other_endpoint_mil": [round(neighbor_point[0], 3), round(neighbor_point[1], 3)],
                "length_mil": round(_track_length(track), 3),
            }
        )
    return findings


def _audit_component_passthroughs(
    components: Sequence[Dict[str, Any]],
    tracks: Sequence[Dict[str, Any]],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    threshold: float,
) -> List[Dict[str, Any]]:
    findings = []
    for component_index, component in enumerate(components):
        if not isinstance(component, dict):
            continue
        center = _component_center(component, normalized_pads)
        if center is None:
            continue
        component_layer = int(_float(component.get("layer"), 1))
        center_x, center_y = center
        for track_index, track in enumerate(tracks):
            if int(_float(track.get("layer"), 1)) != component_layer:
                continue
            if _track_length(track) < 31.5:
                continue
            distance, t, _, _ = _point_segment_info(
                center_x,
                center_y,
                _float(track.get("x1")),
                _float(track.get("y1")),
                _float(track.get("x2")),
                _float(track.get("y2")),
            )
            if distance > threshold or not (0.15 < t < 0.85):
                continue
            midpoint_x, midpoint_y = _track_midpoint(track)
            findings.append(
                {
                    "component": str(component.get("designator") or component.get("name") or component.get("id") or f"component#{component_index}"),
                    "component_id": str(component.get("id") or ""),
                    "layer": component_layer,
                    "track_id": _track_id(track, track_index),
                    "net": str(track.get("net") or ""),
                    "center_distance_mil": round(distance, 3),
                    "component_center_mil": [round(center_x, 3), round(center_y, 3)],
                    "xy_mil": [round(midpoint_x, 3), round(midpoint_y, 3)],
                }
            )
    return findings


def _audit_parallel_redundant(
    tracks: Sequence[Dict[str, Any]],
    width_factor: float,
    minimum_overlap: float,
) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, int], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
    for index, track in enumerate(tracks):
        net = str(track.get("net") or "")
        if not net or score_pcb_layout.POWER_NET_RE.search(net):
            continue
        if _track_length(track) < minimum_overlap:
            continue
        groups[(net, int(_float(track.get("layer"), 1)))].append((index, track))
    findings = []
    for (net, layer), segments in groups.items():
        for first_index, first in segments:
            first_length = _track_length(first)
            first_width = _float(first.get("width"), 0.0)
            if first_length <= 1e-6 or first_width <= 0.0:
                continue
            first_x = _float(first.get("x1"))
            first_y = _float(first.get("y1"))
            unit_x = (_float(first.get("x2")) - first_x) / first_length
            unit_y = (_float(first.get("y2")) - first_y) / first_length
            first_angle = _track_angle_deg(first)
            for second_index, second in segments:
                if first_index >= second_index or _shared_endpoint(first, second):
                    continue
                second_length = _track_length(second)
                second_width = _float(second.get("width"), 0.0)
                if second_length <= 1e-6 or second_width <= 0.0:
                    continue
                if _angle_difference_deg(first_angle, _track_angle_deg(second)) > 2.0:
                    continue
                second_x1, second_y1 = _float(second.get("x1")), _float(second.get("y1"))
                second_x2, second_y2 = _float(second.get("x2")), _float(second.get("y2"))
                normal_x, normal_y = -unit_y, unit_x
                perpendicular = max(
                    abs((second_x1 - first_x) * normal_x + (second_y1 - first_y) * normal_y),
                    abs((second_x2 - first_x) * normal_x + (second_y2 - first_y) * normal_y),
                )
                if perpendicular < 0.5 or perpendicular >= width_factor * max(first_width, second_width):
                    continue
                first_projection = (second_x1 - first_x) * unit_x + (second_y1 - first_y) * unit_y
                second_projection = (second_x2 - first_x) * unit_x + (second_y2 - first_y) * unit_y
                low = min(first_projection, second_projection)
                high = max(first_projection, second_projection)
                overlap = min(first_length, high) - max(0.0, low)
                if overlap < minimum_overlap:
                    continue
                midpoint_x, midpoint_y = _track_midpoint(first)
                findings.append(
                    {
                        "line_ids": [_track_id(first, first_index), _track_id(second, second_index)],
                        "net": net,
                        "layer": layer,
                        "perpendicular_mil": round(perpendicular, 3),
                        "overlap_mil": round(overlap, 3),
                        "xy_mil": [round(midpoint_x, 3), round(midpoint_y, 3)],
                    }
                )
    return findings


def _is_ground_net(net: Any) -> bool:
    return str(net or "").strip().upper() in GROUND_NET_NAMES


def _signal_copper_layer_count(snapshot: Dict[str, Any]) -> int:
    layers = snapshot.get("layers")
    if not isinstance(layers, list):
        return 0
    active = set()
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        if str(layer.get("type") or "").strip().upper() != "SIGNAL":
            continue
        if layer.get("layerStatus", 1) in (0, "0", False):
            continue
        try:
            layer_id = int(layer.get("id"))
        except (TypeError, ValueError):
            continue
        if layer_id in (1, 2) or 15 <= layer_id <= 30:
            active.add(layer_id)
    return len(active)


def _pad_designator_map(snapshot: Dict[str, Any]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for component in snapshot.get("components", []):
        if not isinstance(component, dict):
            continue
        designator = str(
            component.get("designator")
            or component.get("name")
            or component.get("id")
            or ""
        )
        for pad_id in component.get("pad_ids") or []:
            if pad_id is not None:
                mapping[str(pad_id)] = designator
    return mapping


def _pad_number(raw_pad: Dict[str, Any]) -> str:
    for key in ("pad_number", "pad_num", "number", "name"):
        value = raw_pad.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _audit_pad_exits(
    snapshot: Dict[str, Any],
    tracks: Sequence[Dict[str, Any]],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    endpoint_tolerance: float,
    runout_mil: float,
    center_offset_ratio: float,
) -> Dict[str, Any]:
    """Flag pad-local exits that deviate from the short-edge center convention."""
    designators = _pad_designator_map(snapshot)
    graph = _build_endpoint_graph(tracks)
    endpoints_by_key: Dict[Tuple[str, int], List[Tuple[Tuple[float, float], Tuple[float, float], int]]] = defaultdict(list)
    for track_index, track in enumerate(tracks):
        net = str(track.get("net") or "")
        layer = int(_float(track.get("layer"), 1))
        first = (_float(track.get("x1")), _float(track.get("y1")))
        second = (_float(track.get("x2")), _float(track.get("y2")))
        if first == second:
            continue
        endpoints_by_key[(net, layer)].append((first, second, track_index))
        endpoints_by_key[(net, layer)].append((second, first, track_index))

    findings: List[Dict[str, Any]] = []
    seen = set()
    examined = 0
    diagonal_ratio = math.tan(math.radians(1.0))
    for raw_pad, pad in normalized_pads:
        net = str(pad.get("net") or "")
        layer = int(pad.get("layer") or 1)
        shape = str(pad.get("shape") or "")
        is_th = bool(pad.get("is_th"))
        if not net:
            continue
        if is_th:
            if shape != "RECT":
                continue
        elif shape not in ("RECT", "OVAL"):
            continue
        width = float(pad.get("w") or 0.0)
        height = float(pad.get("h") or 0.0)
        if min(width, height) <= 0.0:
            continue
        examined += 1
        is_square = abs(width - height) <= 0.5
        long_axis = 0 if width >= height else 1
        long_size = max(width, height)
        across_size = min(width, height)
        pad_id = str(pad.get("id") or "")
        designator = designators.get(pad_id) or str(
            raw_pad.get("designator") or raw_pad.get("d") or ""
        )
        pad_number = _pad_number(raw_pad)

        check_layers = (1, 2, 15, 16) if is_th else (layer,)
        for check_layer in check_layers:
            for point, other, track_index in endpoints_by_key.get((net, check_layer), []):
                if check_pcb_geom.dist_point_to_pad(point[0], point[1], pad) > endpoint_tolerance:
                    continue
                if check_pcb_geom.dist_point_to_pad(other[0], other[1], pad) <= endpoint_tolerance:
                    continue
                start = check_pcb_geom.to_pad_local(point[0], point[1], pad)
                end = check_pcb_geom.to_pad_local(other[0], other[1], pad)
                delta_x = end[0] - start[0]
                delta_y = end[1] - start[1]
                magnitude = max(abs(delta_x), abs(delta_y))
                cross_magnitude = min(abs(delta_x), abs(delta_y))
                if magnitude <= 1e-6:
                    continue

                reason: Optional[str] = None
                exit_axis = 0 if abs(delta_x) >= abs(delta_y) else 1
                runout: Optional[float] = None
                if cross_magnitude > max(1e-6, diagonal_ratio * magnitude):
                    reason = "diagonal"
                elif is_th:
                    # For square/rect through-hole pads (e.g. pin-1), only forbid 45-degree corner exits.
                    continue
                elif not is_square and exit_axis != long_axis:
                    reason = "side"
                else:
                    axis_for_check = exit_axis if is_square else long_axis
                    axis_len = width if axis_for_check == 0 else height
                    cross_len = height if axis_for_check == 0 else width
                    perpendicular = start[1 - axis_for_check]
                    if abs(perpendicular) > endpoint_tolerance + center_offset_ratio * cross_len:
                        reason = "offset"
                    else:
                        runout = abs(end[axis_for_check]) - axis_len * 0.5
                        track_width = _float(tracks[track_index].get("width"), 0.0)
                        required = min(runout_mil, track_width) if track_width > 0 else runout_mil
                        if runout + endpoint_tolerance < required:
                            next_key = (net, check_layer, *_endpoint_key(other))
                            for next_point, next_index in graph.get(next_key, []):
                                if next_index == track_index:
                                    continue
                                next_local = check_pcb_geom.to_pad_local(next_point[0], next_point[1], pad)
                                next_dx = next_local[0] - end[0]
                                next_dy = next_local[1] - end[1]
                                next_magnitude = max(abs(next_dx), abs(next_dy))
                                if next_magnitude <= 1e-6:
                                    continue
                                if exit_axis == 0:
                                    if abs(next_dy) > 1e-6:
                                        reason = "early_turn"
                                        break
                                elif abs(next_dx) > 1e-6:
                                    reason = "early_turn"
                                    break
                if not reason:
                    continue
                key = (pad_id or f"{pad['x']:.3f}:{pad['y']:.3f}", track_index, reason)
                if key in seen:
                    continue
                seen.add(key)
                track = tracks[track_index]
                findings.append(
                    {
                        "designator": designator,
                        "pad_number": pad_number,
                        "net": net,
                        "layer": check_layer,
                        "track_id": _track_id(track, track_index),
                        "reason": reason,
                        "xy_mil": [round(float(pad["x"]), 3), round(float(pad["y"]), 3)],
                        "from_mil": [round(point[0], 3), round(point[1], 3)],
                        "to_mil": [round(other[0], 3), round(other[1], 3)],
                        "pad_local_from_mil": [round(start[0], 3), round(start[1], 3)],
                        "pad_local_to_mil": [round(end[0], 3), round(end[1], 3)],
                        "runout_mil": round(runout, 3) if runout is not None else None,
                    }
                )
    findings.sort(
        key=lambda item: (
            str(item.get("designator") or ""),
            str(item.get("pad_number") or ""),
            str(item.get("reason") or ""),
            str(item.get("track_id") or ""),
        )
    )
    return {
        "checked": examined > 0,
        "pads_examined": examined,
        "candidates": findings,
    }


def _audit_return_vias(
    snapshot: Dict[str, Any],
    vias: Sequence[Dict[str, Any]],
    pours: Sequence[Dict[str, Any]],
    thresholds: Dict[str, float],
) -> Dict[str, Any]:
    """Check non-ground vias against nearby ground stitching vias (L18)."""
    ground_vias = []
    other_vias = []
    for index, via in enumerate(vias):
        net = str(via.get("net") or "").strip()
        if not net:
            continue
        record = {
            "id": str(via.get("id") or f"via#{index}"),
            "net": net,
            "x": _float(via.get("x")),
            "y": _float(via.get("y")),
        }
        if _is_ground_net(net):
            ground_vias.append(record)
        else:
            other_vias.append(record)

    layer_count = _signal_copper_layer_count(snapshot)
    has_ground_pour = any(_is_ground_net(pour.get("net")) for pour in pours)
    minimum_layers = int(thresholds.get("return_via_min_signal_layers", 4))
    max_distance = float(thresholds.get("return_via_max_distance_mil", 39.37))
    applicable = layer_count >= minimum_layers or has_ground_pour
    if not applicable:
        return {
            "checked": False,
            "status": "not_observable",
            "reason": "需要 4 层及以上或存在 GND 铺铜作为参考平面证据",
            "copper_layer_count": layer_count,
            "has_ground_pour": has_ground_pour,
            "ground_via_count": len(ground_vias),
            "non_ground_via_count": len(other_vias),
            "candidates": [],
        }

    findings = []
    for via in other_vias:
        nearest = None
        nearest_distance = None
        for ground in ground_vias:
            distance = math.hypot(via["x"] - ground["x"], via["y"] - ground["y"])
            if nearest_distance is None or distance < nearest_distance:
                nearest_distance = distance
                nearest = ground
        if nearest_distance is not None and nearest_distance <= max_distance + 1e-9:
            continue
        findings.append(
            {
                "via_id": via["id"],
                "net": via["net"],
                "xy_mil": [round(via["x"], 3), round(via["y"], 3)],
                "reason": (
                    "no_ground_via"
                    if nearest is None
                    else "distance_exceeds_threshold"
                ),
                "nearest_ground_via_id": nearest["id"] if nearest else None,
                "nearest_ground_net": nearest["net"] if nearest else None,
                "nearest_ground_via_xy_mil": (
                    [round(nearest["x"], 3), round(nearest["y"], 3)]
                    if nearest
                    else None
                ),
                "distance_mil": (
                    round(nearest_distance, 3) if nearest_distance is not None else None
                ),
            }
        )
    findings.sort(
        key=lambda item: (
            float("inf") if item.get("distance_mil") is None else item["distance_mil"]
        ),
        reverse=True,
    )
    return {
        "checked": True,
        "status": "verified",
        "reason": (
            "已按非地过孔到最近 GND 类过孔的中心距评估"
            if ground_vias
            else "未发现 GND/AGND/PGND/DGND 类过孔；所有非地过孔列为候选"
        ),
        "copper_layer_count": layer_count,
        "has_ground_pour": has_ground_pour,
        "ground_via_count": len(ground_vias),
        "non_ground_via_count": len(other_vias),
        "candidates": findings,
    }


def _silkscreen_bbox(item: Dict[str, Any]) -> Optional[Tuple[float, float, float, float]]:
    bbox = item.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
        try:
            x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            if x1 >= x0 and y1 >= y0:
                return (x0, y0, x1, y1)
        except (TypeError, ValueError):
            pass
    if "x" not in item or "y" not in item:
        return None
    text = str(item.get("text") or "").strip()
    if not text:
        return None
    x = _float(item.get("x"))
    y = _float(item.get("y"))
    font_size = max(_float(item.get("font_size"), 35.0), 10.0)
    width = max(len(text) * font_size * 0.62, font_size * 0.5)
    rot = math.radians(_float(item.get("rotation"), 0.0))
    hw = (abs(math.cos(rot)) * width + abs(math.sin(rot)) * font_size) * 0.5
    hh = (abs(math.sin(rot)) * width + abs(math.cos(rot)) * font_size) * 0.5
    return (x - hw, y - hh, x + hw, y + hh)


def _audit_silk_pad_overlaps(
    snapshot: Dict[str, Any],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    min_clearance: float,
) -> Dict[str, Any]:
    raw_silk = snapshot.get("silkscreen")
    included = isinstance(raw_silk, list)
    if not included:
        return {"checked": False, "overlaps": []}
    overlaps: List[Dict[str, Any]] = []
    for index, item in enumerate(raw_silk):
        if not isinstance(item, dict):
            continue
        layer = int(_float(item.get("layer"), 0))
        if layer not in (3, 4):
            continue
        target_copper = 1 if layer == 3 else 2
        bb = _silkscreen_bbox(item)
        if bb is None:
            continue
        sxmin, symin, sxmax, symax = bb
        text = str(item.get("text") or "").strip()
        silk_id = str(item.get("id") or f"silk#{index}")
        for _raw_pad, npad in normalized_pads:
            if not (npad["is_th"] or npad["layer"] == target_copper):
                continue
            pxmin = npad["x"] - npad["aabb_hw"]
            pxmax = npad["x"] + npad["aabb_hw"]
            pymin = npad["y"] - npad["aabb_hh"]
            pymax = npad["y"] + npad["aabb_hh"]
            dx = max(pxmin - sxmax, sxmin - pxmax, 0.0)
            dy = max(pymin - symax, symin - pymax, 0.0)
            gap = math.hypot(dx, dy)
            if gap < min_clearance - 1e-6:
                overlaps.append(
                    {
                        "silk_id": silk_id,
                        "text": text,
                        "layer": layer,
                        "pad_id": str(npad["id"]),
                        "net": str(npad["net"] or ""),
                        "gap_mil": round(gap, 2),
                        "xy_mil": [round((sxmin + sxmax) * 0.5, 2), round((symin + symax) * 0.5, 2)],
                    }
                )
                break
    return {"checked": True, "overlaps": overlaps}


def _audit_component_pad_overlaps(
    snapshot: Dict[str, Any],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Detect same-layer AND through-hole cross-layer component pad-bbox overlaps."""
    pad_map = {str(npad.get("id") or ""): npad for _, npad in normalized_pads if npad.get("id")}
    boxes = []
    for comp in snapshot.get("components", []) or []:
        if not isinstance(comp, dict):
            continue
        des = str(comp.get("designator") or comp.get("id") or "?")
        layer = int(_float(comp.get("layer"), 1))
        ps = [pad_map[str(pid)] for pid in (comp.get("pad_ids") or []) if str(pid) in pad_map]
        if not ps:
            continue
        xmin = min(p["x"] - p["aabb_hw"] for p in ps)
        xmax = max(p["x"] + p["aabb_hw"] for p in ps)
        ymin = min(p["y"] - p["aabb_hh"] for p in ps)
        ymax = max(p["y"] + p["aabb_hh"] for p in ps)
        has_th = any(p["is_th"] for p in ps)
        boxes.append((des, layer, has_th, (xmin, ymin, xmax, ymax)))

    overlaps: List[Dict[str, Any]] = []
    for i in range(len(boxes)):
        d1, l1, th1, b1 = boxes[i]
        for j in range(i + 1, len(boxes)):
            d2, l2, th2, b2 = boxes[j]
            if l1 != l2 and not (th1 or th2):
                continue
            ox = min(b1[2], b2[2]) - max(b1[0], b2[0])
            oy = min(b1[3], b2[3]) - max(b1[1], b2[1])
            if ox > 0.5 and oy > 0.5:
                cx = (max(b1[0], b2[0]) + min(b1[2], b2[2])) * 0.5
                cy = (max(b1[1], b2[1]) + min(b1[3], b2[3])) * 0.5
                overlaps.append(
                    {
                        "comp1": d1,
                        "comp2": d2,
                        "layer1": l1,
                        "layer2": l2,
                        "cross_layer_th": l1 != l2,
                        "overlap_mil": [round(ox, 2), round(oy, 2)],
                        "xy_mil": [round(cx, 2), round(cy, 2)],
                    }
                )
    overlaps.sort(key=lambda item: (item["comp1"], item["comp2"]))
    return overlaps


def _audit_pluggable_bottom(
    snapshot: Dict[str, Any],
    normalized_pads: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Flag tactile switches, jumpers, USB, and auxiliary headers placed on bottom layer L2."""
    pad_map = {str(npad.get("id") or ""): npad for _, npad in normalized_pads if npad.get("id")}
    comps = [c for c in (snapshot.get("components") or []) if isinstance(c, dict)]
    has_top_long_header = False
    for comp in comps:
        des = str(comp.get("designator") or "").strip()
        if int(_float(comp.get("layer"), 1)) == 1 and HEADER_RE.match(des):
            pids = [str(pid) for pid in (comp.get("pad_ids") or []) if str(pid) in pad_map]
            if len(pids) >= 8 and any(pad_map[pid]["is_th"] for pid in pids):
                has_top_long_header = True
                break

    findings: List[Dict[str, Any]] = []
    for comp in comps:
        if int(_float(comp.get("layer"), 1)) != 2:
            continue
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        reason = None
        if PLUGGABLE_ALWAYS_TOP_RE.match(des):
            reason = "operable_part_on_bottom"
        elif has_top_long_header and HEADER_RE.match(des):
            pids = [str(pid) for pid in (comp.get("pad_ids") or []) if str(pid) in pad_map]
            if any(pad_map[pid]["is_th"] for pid in pids):
                reason = "th_header_on_bottom_conflicts_with_bus_pins"
        if reason:
            findings.append(
                {
                    "designator": des,
                    "layer": 2,
                    "reason": reason,
                    "xy_mil": [round(_float(comp.get("x")), 2), round(_float(comp.get("y")), 2)],
                }
            )
    findings.sort(key=lambda item: item["designator"])
    return findings


def _audit_inner_plane_borrows(
    snapshot: Dict[str, Any],
    tracks: Sequence[Dict[str, Any]],
    thresholds: Dict[str, float],
) -> Dict[str, Any]:
    """Flag L15 signal routing or excessive L16 signal borrowing on 4-layer boards."""
    layer_count = _signal_copper_layer_count(snapshot)
    has_inner_tracks = any(int(_float(t.get("layer"), 1)) in (15, 16) for t in tracks)
    if layer_count < 4 and not has_inner_tracks:
        return {"checked": False, "violations": []}

    max_nets = int(thresholds.get("l16_borrow_max_nets", 5))
    max_len = float(thresholds.get("l16_borrow_max_length_mil", 1500.0))
    l15_len_by_net: Dict[str, float] = defaultdict(float)
    l16_len_by_net: Dict[str, float] = defaultdict(float)
    l15_xy: Dict[str, List[float]] = {}
    l16_xy: Dict[str, List[float]] = {}

    for t in tracks:
        layer = int(_float(t.get("layer"), 1))
        if layer not in (15, 16):
            continue
        net = str(t.get("net") or "").strip()
        if not net or POWER_PLANE_NET_RE.match(net):
            continue
        seg_len = _track_length(t)
        mx, my = _track_midpoint(t)
        if layer == 15:
            l15_len_by_net[net] += seg_len
            l15_xy.setdefault(net, [round(mx, 2), round(my, 2)])
        else:
            l16_len_by_net[net] += seg_len
            l16_xy.setdefault(net, [round(mx, 2), round(my, 2)])

    violations: List[Dict[str, Any]] = []
    for net, length in sorted(l15_len_by_net.items()):
        violations.append(
            {
                "layer": 15,
                "reason": "signal_on_gnd_plane_l15",
                "nets": [net],
                "total_length_mil": round(length, 2),
                "xy_mil": l15_xy[net],
            }
        )
    l16_total_len = sum(l16_len_by_net.values())
    if len(l16_len_by_net) > max_nets or l16_total_len > max_len + 1e-6:
        first_net = sorted(l16_len_by_net.keys())[0]
        violations.append(
            {
                "layer": 16,
                "reason": "l16_power_plane_excessive_signal_borrow",
                "nets": sorted(l16_len_by_net.keys()),
                "net_count": len(l16_len_by_net),
                "total_length_mil": round(l16_total_len, 2),
                "xy_mil": l16_xy[first_net],
            }
        )
    return {"checked": True, "violations": violations}


def audit_route_style(snapshot: Dict[str, Any], thresholds: Dict[str, float]) -> Dict[str, Any]:
    """Return advisory route-hygiene metrics with reproducible evidence."""
    tracks = [
        item
        for item in snapshot.get("tracks", [])
        if isinstance(item, dict)
        and all(key in item for key in ("x1", "y1", "x2", "y2"))
    ]
    vias = [item for item in snapshot.get("vias", []) if isinstance(item, dict)]
    normalized_pads = _normalized_pads(snapshot)
    pours = _pours(snapshot)

    fragment_minimum = thresholds.get("fragment_segment_min_mil", 19.685)
    long_diagonal_maximum = thresholds.get("long_diagonal_max_mil", 118.11)
    oct_tolerance = thresholds.get("segment_oct_tolerance_mil", 0.1)
    endpoint_tolerance = thresholds.get("route_endpoint_tolerance_mil", 0.6)
    component_center_threshold = thresholds.get("component_center_threshold_mil", 13.78)
    width_factor = thresholds.get("parallel_trace_width_factor", 2.0)
    parallel_overlap = thresholds.get("parallel_overlap_min_mil", 19.685)
    pad_exit_runout = thresholds.get("pad_exit_runout_mil", 7.874)
    pad_exit_center_ratio = thresholds.get("pad_exit_center_offset_ratio", 0.10)

    fragments = _audit_fragments(tracks, fragment_minimum)
    long_diagonals = _audit_long_diagonals(tracks, long_diagonal_maximum, oct_tolerance)
    unsplit_t = _audit_unsplit_t(tracks, endpoint_tolerance)
    component_passthroughs = _audit_component_passthroughs(
        snapshot.get("components", []), tracks, normalized_pads, component_center_threshold
    )
    parallel_redundant = _audit_parallel_redundant(tracks, width_factor, parallel_overlap)
    dangling_checked = bool(pours)
    dangling_stubs = (
        _audit_dangling_stubs(tracks, vias, normalized_pads, pours, endpoint_tolerance)
        if dangling_checked
        else []
    )
    pad_exit = _audit_pad_exits(
        snapshot,
        tracks,
        normalized_pads,
        endpoint_tolerance,
        pad_exit_runout,
        pad_exit_center_ratio,
    )
    return_via = _audit_return_vias(snapshot, vias, pours, thresholds)
    silk_clearance = thresholds.get("silk_pad_clearance_min_mil", 2.0)
    silk_overlap = _audit_silk_pad_overlaps(snapshot, normalized_pads, silk_clearance)
    component_pad_overlaps = _audit_component_pad_overlaps(snapshot, normalized_pads)
    pluggable_bottom = _audit_pluggable_bottom(snapshot, normalized_pads)
    inner_plane_borrow = _audit_inner_plane_borrows(snapshot, tracks, thresholds)

    return {
        "checked": {
            "dangling_stub": dangling_checked,
            "component_passthrough": True,
            "parallel_redundant": True,
            "pad_exit": pad_exit["checked"],
            "return_via": return_via["checked"],
            "silk_overlap": silk_overlap["checked"],
            "component_pad_overlap": True,
            "pluggable_bottom": True,
            "inner_plane_borrow": inner_plane_borrow["checked"],
        },
        "coverage": {
            "copper_layer_count": return_via["copper_layer_count"],
            "has_ground_pour": return_via["has_ground_pour"],
            "return_via_status": return_via["status"],
            "return_via_reason": return_via["reason"],
            "ground_via_count": return_via["ground_via_count"],
            "non_ground_via_count": return_via["non_ground_via_count"],
        },
        "metrics": {
            "fragment_count": len(fragments),
            "long_diagonal_count": len(long_diagonals),
            "unsplit_t_count": len(unsplit_t),
            "dangling_stub_count": len(dangling_stubs) if dangling_checked else None,
            "component_passthrough_count": len(component_passthroughs),
            "parallel_redundant_count": len(parallel_redundant),
            "pad_exit_candidate_count": (
                len(pad_exit["candidates"]) if pad_exit["checked"] else None
            ),
            "return_via_candidate_count": (
                len(return_via["candidates"]) if return_via["checked"] else None
            ),
            "silk_pad_overlap_count": (
                len(silk_overlap["overlaps"]) if silk_overlap["checked"] else None
            ),
            "component_pad_overlap_count": len(component_pad_overlaps),
            "pluggable_bottom_count": len(pluggable_bottom),
            "inner_plane_borrow_violation_count": (
                len(inner_plane_borrow["violations"]) if inner_plane_borrow["checked"] else None
            ),
        },
        "evidence": {
            "fragments": fragments[:50],
            "long_diagonals": long_diagonals[:50],
            "unsplit_t": unsplit_t[:50],
            "dangling_stubs": dangling_stubs[:50],
            "component_passthroughs": component_passthroughs[:50],
            "parallel_redundant": parallel_redundant[:50],
            "pad_exits": pad_exit["candidates"][:50],
            "return_vias": return_via["candidates"][:50],
            "silk_pad_overlaps": silk_overlap["overlaps"][:50],
            "component_pad_overlaps": component_pad_overlaps[:50],
            "pluggable_bottom": pluggable_bottom[:50],
            "inner_plane_borrows": inner_plane_borrow["violations"][:50],
        },
    }


def _geometry_result(
    snapshot: Dict[str, Any],
    thresholds: Dict[str, float],
    clearance: float,
) -> Dict[str, Any]:
    return check_pcb_geom.check_pcb_geometry(
        snapshot,
        via_smd_min=thresholds.get("via_smd_edge_min_mil", check_pcb_geom.VIA_SMD_MIN_MIL),
        min_clearance=clearance,
        pour_20h_min=thresholds.get(
            "pour_20h_pullback_min_mil", check_pcb_geom.POUR_20H_MIN_MIL
        ),
        via_drill_min=thresholds.get("via_drill_min_mil", check_pcb_geom.VIA_DRILL_MIN_MIL),
        via_annular_min=thresholds.get(
            "via_annular_ring_min_mil", check_pcb_geom.VIA_ANNULAR_DIFF_MIN_MIL
        ),
        thermal_ep_min_dim=thresholds.get(
            "thermal_ep_min_dim_mil", check_pcb_geom.THERMAL_EP_MIN_DIM_MIL
        ),
        thermal_ep_max_drill=thresholds.get(
            "thermal_ep_max_drill_mil", check_pcb_geom.THERMAL_EP_MAX_DRILL_MIL
        ),
        hole_to_hole_min=thresholds.get(
            "hole_to_hole_min_mil", check_pcb_geom.HOLE_TO_HOLE_MIN_MIL
        ),
    )


def _shadowed_geometry_errors(geometry: Dict[str, Any]) -> List[str]:
    return [error for error in geometry.get("errors", []) if str(error).startswith("[SCHEMA]")]


def _offline_drc_result(snapshot: Dict[str, Any], clearance: float) -> Dict[str, Any]:
    violations = pcb_offline_drc.check(snapshot, clearance)
    cluster_count = 0
    if violations:
        try:
            cluster_count = len(pcb_offline_drc.cluster(violations))
        except (KeyError, TypeError, ValueError):
            cluster_count = None
    ordered = sorted(
        violations,
        key=lambda item: (_float(item.get("gap"), float("inf")), str(item.get("type") or "")),
    )
    return {
        "clearance_mil": clearance,
        "count": len(violations),
        "cluster_count": cluster_count,
        "violations_sample": ordered[:200],
    }


def _parse_native_drc(path: Path) -> Dict[str, Any]:
    """Normalize an EDA native DRC result envelope or a direct result object."""
    resolved = Path(path)
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and raw.get("ok") is False:
        raise ValueError("native DRC file reports ok=false")
    payload = raw
    if isinstance(raw, dict) and isinstance(raw.get("value"), dict):
        payload = raw["value"]
    elif isinstance(raw, dict) and isinstance(raw.get("result"), dict):
        payload = raw["result"]
    if not isinstance(payload, dict):
        raise ValueError("native DRC JSON root must be an object")

    nested_drc = payload.get("drc") if isinstance(payload.get("drc"), dict) else {}

    def pick(*keys: str) -> Any:
        for key in keys:
            if key in payload and payload[key] is not None:
                return payload[key]
        for key in keys:
            if key in nested_drc and nested_drc[key] is not None:
                return nested_drc[key]
        return None

    total_count = pick("drcTotal", "totalCount", "total_count")
    raw_rat = pick("ratTotal", "ratlines", "ratline_count")
    if isinstance(raw_rat, dict):
        ratline_count = raw_rat.get("total")
    elif isinstance(raw_rat, list):
        ratline_count = len(raw_rat)
    else:
        ratline_count = raw_rat
    if total_count is None or ratline_count is None:
        raise ValueError("native DRC JSON must contain drcTotal/totalCount and ratTotal/ratlines")
    raw_groups = pick("drcGroups", "groups")
    groups: Dict[str, int] = {}
    if isinstance(raw_groups, dict):
        groups = {str(k): int(v) for k, v in raw_groups.items()}
    elif isinstance(raw_groups, list):
        for item in raw_groups:
            if isinstance(item, dict) and item.get("name"):
                groups[str(item["name"])] = int(item.get("count", 0) or 0)
    violations = nested_drc.get("violations") if isinstance(nested_drc.get("violations"), list) else None
    if not groups and violations:
        for v in violations:
            if isinstance(v, dict):
                gkey = f"{v.get('ruleName', 'unknown')}/{v.get('errorType', 'unknown')}"
                groups[gkey] = groups.get(gkey, 0) + 1
    rat_nets = pick("ratNets", "rat_nets") or {}
    if not isinstance(groups, dict) or not isinstance(rat_nets, dict):
        raise ValueError("native DRC groups and ratNets must be objects")
    viol_is_array = payload.get("drcViolationsIsArray")
    if viol_is_array is None and violations is not None:
        viol_is_array = True
    return {
        "status": "ran",
        "source_file": str(resolved),
        "sha256": _sha256_file(resolved),
        "rule_configuration": pick("ruleName", "rule_configuration"),
        "total_count": int(total_count),
        "ratline_count": int(ratline_count),
        "groups": groups,
        "rat_nets": rat_nets,
        "violations_is_array": viol_is_array,
    }


def _empty_native_drc() -> Dict[str, Any]:
    return {
        "status": "not_run",
        "source_file": None,
        "sha256": None,
        "rule_configuration": None,
        "total_count": None,
        "ratline_count": None,
        "groups": {},
        "rat_nets": {},
        "violations_is_array": None,
    }


def _empty_gerber() -> Dict[str, Any]:
    return {
        "status": "not_run",
        "source_file": None,
        "sha256": None,
        "expect_teardrops": False,
        "consistency": None,
        "g36": None,
    }


def _gerber_result(
    snapshot: Dict[str, Any],
    gerber_path: Path,
    expect_teardrops: bool = False,
) -> Dict[str, Any]:
    consistency = check_gerber_consistency.verify_gerber_consistency(
        snapshot, gerber_path
    )
    g36 = check_gerber_g36.analyze_gerber(
        gerber_path,
        meta_path=snapshot,
        parse_only=False,
        expect_teardrops=expect_teardrops,
    )
    summary = g36.get("summary") or {}
    issue_count = sum(
        int(summary.get(key, 0) or 0)
        for key in ("islands", "thermal_stubs", "single_via_copper", "mixed_net_copper")
    )
    g36_problem_count = 1 if g36.get("error") else issue_count
    return {
        "status": "ran",
        "source_file": str(gerber_path),
        "sha256": _sha256_file(gerber_path) if Path(gerber_path).is_file() else None,
        "expect_teardrops": bool(expect_teardrops),
        "consistency": consistency,
        "g36": {
            **g36,
            "issue_count": issue_count,
            "problem_count": g36_problem_count,
        },
    }


def _snapshot_metrics(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    tracks = [item for item in snapshot.get("tracks", []) if isinstance(item, dict)]
    inner_pour_layers = sorted(
        {
            int(_float(pour.get("layer"), 0))
            for pour in _pours(snapshot)
            if int(_float(pour.get("layer"), 0)) >= 15
        }
    )
    board_bbox = check_pcb_geom.select_board_bbox(snapshot.get("outline") or [])
    total_length = sum(_track_length(track) for track in tracks if all(k in track for k in ("x1", "y1", "x2", "y2")))
    return {
        "components": len(snapshot.get("components", [])),
        "pads": len(snapshot.get("pads", [])),
        "tracks": len(tracks),
        "vias": len(snapshot.get("vias", [])),
        "nets": len(snapshot.get("nets", [])),
        "track_length_mil": round(total_length, 2),
        "board_bbox_mil": list(board_bbox) if board_bbox else None,
        "inner_pour_layers": inner_pour_layers,
    }


def _parse_location_from_message(message: str) -> Optional[List[float]]:
    match = LOCATION_RE.search(message)
    if not match:
        return None
    return [float(match.group(1)), float(match.group(2))]


def _geometry_details(rule_id: str, geometry: Dict[str, Any]) -> Tuple[List[str], List[List[float]]]:
    errors = [str(error) for error in geometry.get("errors", [])]
    selected: List[str] = []
    if rule_id == "GEO-00-SCHEMA":
        selected = [error for error in errors if error.startswith("[SCHEMA]")]
    elif rule_id == "GEO-01-SEGMENT-OCT":
        selected = [error for error in errors if error.startswith("[NON-OCT]")]
    elif rule_id in ("GEO-02-RIGHT-ANGLE", "GEO-03-ACUTE-ANGLE", "GEO-04-OTHER-ANGLE"):
        for error in errors:
            match = ANGLE_ERROR_RE.search(error)
            if not match:
                continue
            angle = float(match.group(1))
            if rule_id == "GEO-02-RIGHT-ANGLE" and 85.0 <= angle <= 95.0:
                selected.append(error)
            elif rule_id == "GEO-03-ACUTE-ANGLE" and angle < 85.0:
                selected.append(error)
            elif (
                rule_id == "GEO-04-OTHER-ANGLE"
                and angle < check_pcb_geom.ANGLE_MIN_DEG
                and not (angle < 85.0 or 85.0 <= angle <= 95.0)
            ):
                selected.append(error)
    elif rule_id == "GEO-05-VIA-SMD":
        selected = [error for error in errors if error.startswith("[VIA-SMD-BRIDGE]")]
    elif rule_id == "GEO-05B-THERMAL-EP-VIA":
        selected = [str(note) for note in geometry.get("thermal_ep_notes", [])]
    elif rule_id == "GEO-06-VIA-DRILL":
        selected = [error for error in errors if error.startswith("[VIA-DRILL-")]
    elif rule_id == "GEO-07-VIA-ANNULAR":
        selected = [error for error in errors if error.startswith("[VIA-ANNULAR-MIN]")]
    elif rule_id == "GEO-08-CLEARANCE":
        selected = [error for error in errors if error.startswith("[CLR-")]
    elif rule_id == "GEO-08B-HOLE-TO-HOLE":
        selected = [error for error in errors if error.startswith("[HOLE-TO-HOLE]")]
    elif rule_id == "GEO-09-POUR-20H":
        selected = [error for error in errors if error.startswith("[POUR-20H-")]
    locations = []
    for error in selected[:50]:
        location = _parse_location_from_message(error)
        if location is not None:
            locations.append(location)
    return selected[:30], locations


def _format_violation(violation: Dict[str, Any]) -> str:
    position = violation.get("pos") or []
    position_text = (
        f"@({_float(position[0]):.2f}, {_float(position[1]):.2f})"
        if isinstance(position, (list, tuple)) and len(position) >= 2
        else ""
    )
    return (
        f"{violation.get('type', 'DRC')} gap={_float(violation.get('gap')):.2f} mil "
        f"{violation.get('net1', '')}<->{violation.get('net2', '')} "
        f"L{violation.get('layer', '?')} {position_text}"
    ).strip()


def _format_advisory(kind: str, item: Dict[str, Any]) -> str:
    location = item.get("xy_mil") or item.get("midpoint_mil") or []
    location_text = (
        f"@({_float(location[0]):.2f}, {_float(location[1]):.2f})"
        if isinstance(location, (list, tuple)) and len(location) >= 2
        else ""
    )
    if kind == "fragments":
        return (
            f"fragment net={item.get('net', '')} L{item.get('layer', '?')} "
            f"len={_float(item.get('length_mil')):.2f} mil {location_text}"
        ).strip()
    if kind == "long_diagonals":
        return (
            f"long_diagonal45 net={item.get('net', '')} L{item.get('layer', '?')} "
            f"len={_float(item.get('length_mil')):.2f} mil {location_text}"
        ).strip()
    if kind == "unsplit_t":
        return (
            f"unsplit_t net={item.get('net', '')} L{item.get('layer', '?')} "
            f"host={item.get('host_id', '')} branch={item.get('branch_id', '')} {location_text}"
        ).strip()
    if kind == "dangling_stubs":
        return (
            f"dangling_stub net={item.get('net', '')} L{item.get('layer', '?')} "
            f"id={item.get('track_id', '')} {location_text}"
        ).strip()
    if kind == "component_passthroughs":
        return (
            f"component_passthrough {item.get('component', '?')} net={item.get('net', '')} "
            f"L{item.get('layer', '?')} dist={_float(item.get('center_distance_mil')):.2f} mil "
            f"{location_text}"
        ).strip()
    if kind == "parallel_redundant":
        return (
            f"parallel_redundant net={item.get('net', '')} L{item.get('layer', '?')} "
            f"ids={item.get('line_ids', [])} perp={_float(item.get('perpendicular_mil')):.2f} mil "
            f"overlap={_float(item.get('overlap_mil')):.2f} mil {location_text}"
        ).strip()
    if kind == "pad_exits":
        runout = item.get("runout_mil")
        runout_text = (
            f" runout={_float(runout):.2f} mil" if runout is not None else ""
        )
        return (
            f"pad_exit {item.get('designator', '?')}.{item.get('pad_number', '')} "
            f"net={item.get('net', '')} L{item.get('layer', '?')} "
            f"reason={item.get('reason', '')} track={item.get('track_id', '')}"
            f"{runout_text} {location_text}"
        ).strip()
    if kind == "return_vias":
        distance = item.get("distance_mil")
        distance_text = (
            f"{_float(distance):.2f} mil" if distance is not None else "n/a"
        )
        return (
            f"return_via net={item.get('net', '')} id={item.get('via_id', '')} "
            f"reason={item.get('reason', '')} "
            f"nearest_gnd={item.get('nearest_ground_via_id', '')} "
            f"dist={distance_text} {location_text}"
        ).strip()
    if kind == "silk_pad_overlaps":
        return (
            f"silk_overlap L{item.get('layer', '?')} text={item.get('text', '')!r} "
            f"pad={item.get('pad_id', '')}({item.get('net', '')}) "
            f"gap={_float(item.get('gap_mil')):.2f} mil {location_text}"
        ).strip()
    if kind == "component_pad_overlaps":
        ov = item.get("overlap_mil") or [0, 0]
        return (
            f"pad_overlap {item.get('comp1', '?')}(L{item.get('layer1', '?')})<->"
            f"{item.get('comp2', '?')}(L{item.get('layer2', '?')}) "
            f"overlap={ov[0]}x{ov[1]} mil {location_text}"
        ).strip()
    if kind == "pluggable_bottom":
        return (
            f"pluggable_bottom {item.get('designator', '?')} L2 "
            f"reason={item.get('reason', '')} {location_text}"
        ).strip()
    if kind == "inner_plane_borrows":
        return (
            f"inner_plane_borrow L{item.get('layer', '?')} reason={item.get('reason', '')} "
            f"nets={item.get('nets', [])} total_len={_float(item.get('total_length_mil')):.1f} mil {location_text}"
        ).strip()
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def _finding_details(
    rule_result: Dict[str, Any],
    context: Dict[str, Any],
) -> Tuple[List[str], List[List[float]]]:
    rule_id = rule_result["id"]
    if rule_id.startswith("GEO-"):
        return _geometry_details(rule_id, context["gates"]["geometry"])
    if rule_id == "DRC-00-OFFLINE":
        violations = context["gates"]["offline_drc"].get("violations_sample", [])
        details = [_format_violation(item) for item in violations[:30]]
        locations = [
            [float(item["pos"][0]), float(item["pos"][1])]
            for item in violations[:50]
            if isinstance(item.get("pos"), (list, tuple)) and len(item["pos"]) >= 2
        ]
        return details, locations
    if rule_id in ("DRC-01-NATIVE", "RAT-01-NATIVE"):
        native = context["gates"].get("native_drc", {})
        if rule_id == "DRC-01-NATIVE":
            groups = native.get("groups") or {}
            details = [f"{name}: {count}" for name, count in sorted(groups.items())]
            if not details:
                details = [f"drcTotal={native.get('total_count')}"]
        else:
            rat_nets = native.get("rat_nets") or {}
            details = [f"{name}: {count}" for name, count in sorted(rat_nets.items())]
            if not details:
                details = [f"ratTotal={native.get('ratline_count')}"]
        return details[:30], []
    if rule_id == "GER-01-CONSISTENCY":
        consistency = context["gates"]["gerber"]["consistency"] or {}
        checks = consistency.get("checks") or {}
        details = []
        for name, check in checks.items():
            status = check.get("status")
            if status == "pass":
                continue
            if status == "unverified" and not check.get("required"):
                continue
            reason = check.get("reason") or ""
            detail = f"{name}: {status}"
            if reason:
                detail += f" ({reason})"
            if check.get("missing_extensions"):
                detail += f" missing={check['missing_extensions']}"
            if check.get("missing_in_gerber"):
                detail += f" missing_designators={check['missing_in_gerber']}"
            details.append(detail)
        return details[:30], []
    if rule_id == "GER-02-G36":
        g36 = context["gates"]["gerber"]["g36"] or {}
        if g36.get("error"):
            return [str(g36["error"])], []
        summary = g36.get("summary") or {}
        details = [
            f"{key}={summary[key]}"
            for key in (
                "islands",
                "thermal_stubs",
                "single_via_copper",
                "mixed_net_copper",
                "layers_scanned",
            )
            if key in summary
        ]
        return details[:30], []
    if rule_id in ("LAYOUT-00-SCORE", "PLACE-03-CRYSTAL-LAYER"):
        return list(context["gates"]["layout_score"].get("findings", []))[:30], []
    evidence_key = ADVISORY_EVIDENCE_KEYS.get(rule_id)
    if evidence_key:
        samples = context["advisory"]["evidence"].get(evidence_key, [])
        details = [_format_advisory(evidence_key, item) for item in samples[:30]]
        locations = [
            [float(item["xy_mil"][0]), float(item["xy_mil"][1])]
            for item in samples[:50]
            if isinstance(item.get("xy_mil"), (list, tuple)) and len(item["xy_mil"]) >= 2
        ]
        return details, locations
    return [], []


def _build_findings(
    rule_results: Sequence[Dict[str, Any]],
    context: Dict[str, Any],
) -> List[Dict[str, Any]]:
    severity_order = {"P0": 0, "P1": 1, "P2": 2}
    failed = [result for result in rule_results if result["status"] == "fail"]
    failed.sort(key=lambda result: (severity_order.get(result.get("severity"), 9), result["id"]))
    findings = []
    for index, result in enumerate(failed, start=1):
        details, locations = _finding_details(result, context)
        findings.append(
            {
                "id": f"F{index:03d}",
                "rule_id": result["id"],
                "title": result["title"],
                "severity": result.get("severity") or "P2",
                "enforcement": result.get("enforcement"),
                "observed": result.get("observed"),
                "operator": result.get("operator"),
                "threshold": result.get("threshold"),
                "unit": result.get("unit"),
                "source": result.get("source"),
                "details": details,
                "locations": locations[:50],
            }
        )
    return findings


def review_snapshot(
    snapshot: Dict[str, Any],
    registry: Dict[str, Any],
    registry_path: Path,
    snapshot_path: Optional[Path] = None,
    title: Optional[str] = None,
    native_drc_path: Optional[Path] = None,
    gerber_path: Optional[Path] = None,
    expect_teardrops: bool = False,
) -> Dict[str, Any]:
    """Build a complete read-only review report from one PCB snapshot."""
    schema_errors = check_pcb_geom.validate_schema(snapshot)
    if schema_errors:
        raise ValueError("; ".join(schema_errors))

    thresholds = {key: float(value) for key, value in registry["thresholds"].items()}
    final_clearance = thresholds.get("final_clearance_mil", check_pcb_geom.FINAL_CLEARANCE_MIL)
    planning_clearance = thresholds.get(
        "planning_clearance_mil", check_pcb_geom.PLANNING_CLEARANCE_MIL
    )
    geometry_gate = _geometry_result(snapshot, thresholds, final_clearance)
    geometry_planning = (
        geometry_gate
        if abs(planning_clearance - final_clearance) <= 1e-9
        else _geometry_result(snapshot, thresholds, planning_clearance)
    )
    offline_drc = _offline_drc_result(
        snapshot,
        thresholds.get("offline_drc_clearance_mil", pcb_offline_drc.DEFAULT_CLEARANCE_MIL),
    )
    layout_score = score_pcb_layout.score_layout(snapshot, thresholds=thresholds)
    advisory = audit_route_style(snapshot, thresholds)
    native_drc = (
        _parse_native_drc(native_drc_path)
        if native_drc_path is not None
        else _empty_native_drc()
    )
    native_drc_ran = native_drc["status"] == "ran"
    gerber = (
        _gerber_result(snapshot, gerber_path, expect_teardrops=expect_teardrops)
        if gerber_path is not None
        else _empty_gerber()
    )
    gerber_ran = gerber["status"] == "ran"
    fidelity = snapshot.get("fidelity")
    if not isinstance(fidelity, dict):
        fidelity = {}
    snapshot_authoritative = bool(fidelity.get("authoritative", True))
    source_meta = snapshot.get("source")
    if isinstance(source_meta, dict) and source_meta.get("authoritative") is False:
        snapshot_authoritative = False

    pours = _pours(snapshot)
    inner_pours = [
        pour for pour in pours if int(_float(pour.get("layer"), 0)) >= 15
    ]
    inner_pour_layers = sorted(
        {int(_float(pour.get("layer"), 0)) for pour in inner_pours}
    )
    silkscreen_included = isinstance(snapshot.get("silkscreen"), list)
    coverage = {
        "snapshot_schema": snapshot.get("schema"),
        "snapshot_valid": True,
        "snapshot_authoritative": snapshot_authoritative,
        "fidelity": fidelity or None,
        "units": "mil",
        "pours_included": bool(pours),
        "inner_pours_included": bool(inner_pours),
        "inner_pour_layers": inner_pour_layers,
        "pour_20h_observable": bool(inner_pours),
        "pour_20h_verified": bool(inner_pours),
        "pour_20h_status": "verified" if inner_pours else "not_observable",
        "silkscreen_included": silkscreen_included,
        "native_drc_ran": native_drc_ran,
        "native_drc": {
            "status": native_drc["status"],
            "rule_configuration": native_drc.get("rule_configuration"),
            "total_count": native_drc.get("total_count"),
            "ratline_count": native_drc.get("ratline_count"),
            "note": (
                "已纳入外部 EDA 原生 DRC 结果；仍需确认其结果来自同一工程与保存版本。"
                if native_drc_ran
                else "snapshot 审板不运行 EDA 原生 DRC；投板前必须另行执行 pcb_Drc.checkDetailed。"
            ),
        },
        "gerber_ran": gerber_ran,
        "gerber": {
            "status": gerber["status"],
            "consistency_passed": (
                gerber["consistency"]["passed"] if gerber_ran else None
            ),
            "g36_passed": gerber["g36"]["passed"] if gerber_ran else None,
            "note": (
                "已纳入 Gerber 一致性与 G36 死铜检查；BOM/CPL 与最终投板放行仍需另行复核。"
                if gerber_ran
                else "本报告未提供 Gerber；不能替代 Gerber 一致性和 G36 死铜检查。"
            ),
        },
        "advisory": {
            "pad_exit_checked": advisory["checked"]["pad_exit"],
            "return_via_checked": advisory["checked"]["return_via"],
            "copper_layer_count": advisory["coverage"]["copper_layer_count"],
            "has_ground_pour": advisory["coverage"]["has_ground_pour"],
            "return_via_status": advisory["coverage"]["return_via_status"],
            "return_via_reason": advisory["coverage"]["return_via_reason"],
        },
        "limitations": [
            "这是只读 snapshot 评审，不会修改工程，也不能替代 EDA 原生 DRC。",
            "走线风格项是提示性候选，不是电气短路或制造缺陷的完整证明。",
            "焊盘出线提醒按 SMD 矩形/长圆焊盘本地长轴方向判定，仅作为 P2（提示级）候选，需结合封装方向与局部铜形复核。",
            "回流地孔提醒仅在 4 层及以上或存在 GND 铺铜时评估，按非地过孔到最近 GND 类过孔的中心距计算，不替代回流/EMI 复核。",
            "snapshot 缺少内层铺铜时无法判断 20H，报告会标记为 not_observable，不会把未知状态当作通过；如本板为 4 层板，请提供内层铺铜或另行做原生 DRC 核验。",
            "snapshot 未包含铺铜时无法确认悬空线头是否已锚定到铜皮，ROUTE-ADV-04 不执行。",
            (
                "原生 DRC 结果由外部 JSON 提供时，必须保证其来自同一工程与同一保存版本；本报告不验证其生成时序。"
                if native_drc_ran
                else "未提供原生 DRC JSON 时，报告不会把原生 DRC 视为通过。"
            ),
            (
                "Gerber 一致性检查以快照与导出包为输入，仍需确认导出时间晚于最后一次保存，并复核 BOM/CPL。"
                if gerber_ran
                else "未提供 Gerber 时，报告不会把 Gerber 一致性和 G36 死铜视为通过。"
            ),
        ],
    }
    if not snapshot_authoritative:
        coverage["limitations"].append(
            "输入不是 EDA API 权威快照（来源为离线记录流解析），"
            "仅用于离线诊断和 advisory 审板，不得作为正式投板放行依据。"
        )

    gates = {
        "geometry": {
            "clearance_mil": final_clearance,
            "passed": geometry_gate["passed"],
            "schema_error_count": len(_shadowed_geometry_errors(geometry_gate)),
            "summary": geometry_gate["summary"],
            "errors": geometry_gate["errors"][:200],
            "thermal_ep_notes": geometry_gate.get("thermal_ep_notes", [])[:100],
            "planning_margin": {
                "clearance_mil": planning_clearance,
                "total_errors": geometry_planning["summary"]["total_errors"],
                "errors": geometry_planning["errors"][:50],
            },
        },
        "offline_drc": offline_drc,
        "native_drc": native_drc,
        "gerber": gerber,
        "layout_score": layout_score,
    }
    context = {
        "coverage": coverage,
        "gates": gates,
        "advisory": advisory,
    }
    rule_results = evaluate_rules(registry, context, scope="pcb")
    findings = _build_findings(rule_results, context)

    hard_results = [result for result in rule_results if result.get("enforcement") == "hard"]
    advisory_results = [
        result for result in rule_results if result.get("enforcement") == "advisory"
    ]
    hard_failed = [result for result in hard_results if result["status"] == "fail"]
    hard_unverified = [result for result in hard_results if result["status"] == "unverified"]
    advisory_failed = [result for result in advisory_results if result["status"] == "fail"]
    if hard_failed:
        delivery_status = "blocked"
    elif hard_unverified or advisory_failed or not snapshot_authoritative:
        delivery_status = "review_required"
    else:
        delivery_status = "local_gates_passed"
    hard_gate_status = "fail" if hard_failed else ("unverified" if hard_unverified else "pass")

    severity_counts = {"P0": 0, "P1": 0, "P2": 0}
    for finding in findings:
        severity = finding.get("severity") or "P2"
        severity_counts[severity] = severity_counts.get(severity, 0) + 1

    report = {
        "schema": REVIEW_SCHEMA,
        "generated_at": _utc_now(),
        "tool": "scripts/pcb_review.py",
        "title": title or "PCB Snapshot Review",
        "snapshot": {
            "file": str(snapshot_path) if snapshot_path else None,
            "sha256": _sha256_file(snapshot_path) if snapshot_path and Path(snapshot_path).exists() else None,
            "schema": snapshot.get("schema"),
            "source": snapshot.get("source"),
            "board": snapshot.get("board"),
            "fidelity": snapshot.get("fidelity"),
        },
        "rules": {
            "schema": registry.get("schema"),
            "version": registry.get("version"),
            "path": str(registry_path),
            "sha256": _sha256_file(registry_path),
        },
        "units": registry.get("units", {}),
        "delivery_status": delivery_status,
        "hard_gate_status": hard_gate_status,
        "summary": {
            "delivery_status": delivery_status,
            "hard_gate_status": hard_gate_status,
            "hard_rules_total": len(hard_results),
            "hard_rules_passed": sum(1 for result in hard_results if result["status"] == "pass"),
            "hard_rules_failed": len(hard_failed),
            "hard_rules_unverified": len(hard_unverified),
            "hard_rules_not_applicable": sum(
                1 for result in hard_results if result["status"] == "not_applicable"
            ),
            "advisory_rules_failed": len(advisory_failed),
            "findings_total": len(findings),
            "p0": severity_counts.get("P0", 0),
            "p1": severity_counts.get("P1", 0),
            "p2": severity_counts.get("P2", 0),
        },
        "coverage": coverage,
        "metrics": _snapshot_metrics(snapshot),
        "gates": gates,
        "advisory": advisory,
        "rule_results": rule_results,
        "findings": findings,
    }
    return report


def _load_snapshot(path: Path) -> Dict[str, Any]:
    snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(snapshot, dict):
        raise ValueError("snapshot root must be a JSON object")
    return snapshot


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only PCB snapshot review with machine-readable rules and evidence."
    )
    parser.add_argument("snapshot", type=Path, help="Path to pcb_snapshot.json")
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help="Constraint registry path (default: rules/constraints.json)",
    )
    parser.add_argument("--output-json", type=Path, default=None, help="Write review JSON to this path")
    parser.add_argument("--output-html", type=Path, default=None, help="Write standalone HTML report to this path")
    parser.add_argument(
        "--native-drc",
        type=Path,
        default=None,
        help="Optional EDA native DRC result JSON (drcTotal/ratTotal or lceda-pro envelope)",
    )
    parser.add_argument("--gerber", type=Path, default=None, help="Optional Gerber.zip or extracted Gerber directory")
    parser.add_argument(
        "--expect-teardrops",
        action="store_true",
        help="Pass --expect-teardrops to the G36 dead-copper analyzer",
    )
    parser.add_argument("--title", default=None, help="Report title")
    parser.add_argument(
        "--fail-on-blocked",
        action="store_true",
        help="Return exit code 1 when delivery_status is blocked",
    )
    args = parser.parse_args()

    try:
        snapshot = _load_snapshot(args.snapshot)
        registry, registry_path = load_registry(args.rules)
        report = review_snapshot(
            snapshot,
            registry,
            registry_path,
            snapshot_path=args.snapshot,
            title=args.title,
            native_drc_path=args.native_drc,
            gerber_path=args.gerber,
            expect_teardrops=args.expect_teardrops,
        )
        if args.output_html:
            html_text = render_html_report(snapshot, report, title=report["title"])
            args.output_html.parent.mkdir(parents=True, exist_ok=True)
            args.output_html.write_text(html_text, encoding="utf-8")
        if args.output_json:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        if not args.output_json and not args.output_html:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            summary = report["summary"]
            print(
                f"delivery_status={report['delivery_status']} "
                f"p0={summary['p0']} p1={summary['p1']} p2={summary['p2']} "
                f"hard_failed={summary['hard_rules_failed']} "
                f"hard_unverified={summary['hard_rules_unverified']}"
            )
        if args.fail_on_blocked and report["delivery_status"] == "blocked":
            return 1
        return 0
    except (OSError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
