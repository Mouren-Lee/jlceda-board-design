"""Heuristic layout score for a JLCEDA PCB snapshot JSON.

This is a deterministic review aid built from the exported .eprj2 snapshot. It
is not the CuMind V11 model score and must not replace geometry checks,
native DRC, or ratline verification.

Usage:
    python scripts/score_pcb_layout.py <pcb_snapshot.json> [--json] [--fail-under 60]
"""
import argparse
import json
import math
import re
import sys
from statistics import median

try:
    from check_pcb_geom import check_pcb_geometry
except ImportError:
    check_pcb_geometry = None

POWER_NET_RE = re.compile(
    r"(?i)(gnd|vss|vcc|vdd|vbus|vbat|vin|vout|power|(?:\+|-)?\d+(?:\.\d+)?v\d*)"
)


def to_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def point_list(component):
    if "x" not in component or "y" not in component:
        return None
    return (to_float(component["x"]), to_float(component["y"]))


def nearest_distances(points):
    result = []
    for index, point in enumerate(points):
        distances = [
            math.hypot(point[0] - other[0], point[1] - other[1])
            for other_index, other in enumerate(points)
            if other_index != index
        ]
        if distances:
            result.append(min(distances))
    return result


def aligned_count(points, tolerance=5.0):
    count = 0
    for index, point in enumerate(points):
        if any(
            other_index != index
            and (
                abs(point[0] - other[0]) <= tolerance
                or abs(point[1] - other[1]) <= tolerance
            )
            for other_index, other in enumerate(points)
        ):
            count += 1
    return count


def outline_points(outline):
    points = []
    for item in outline or []:
        polygon = item.get("polygon") if isinstance(item, dict) else None
        if not isinstance(polygon, list):
            continue
        if all(
            isinstance(point, (list, tuple))
            and len(point) >= 2
            and isinstance(point[0], (int, float))
            and isinstance(point[1], (int, float))
            for point in polygon
        ):
            points.extend((float(point[0]), float(point[1])) for point in polygon)
            continue
        numbers = [
            float(value)
            for value in polygon
            if isinstance(value, (int, float))
        ]
        points.extend(
            (numbers[index], numbers[index + 1])
            for index in range(0, len(numbers) - 1, 2)
        )
    return points


def board_bbox(snapshot):
    points = outline_points(snapshot.get("outline", []))
    if not points:
        points = [
            (to_float(pad.get("x")), to_float(pad.get("y")))
            for pad in snapshot.get("pads", [])
            if "x" in pad and "y" in pad
        ]
    if not points:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return {
        "min_x": min(xs),
        "min_y": min(ys),
        "max_x": max(xs),
        "max_y": max(ys),
        "width": max(xs) - min(xs),
        "height": max(ys) - min(ys),
    }


def net_lengths(snapshot):
    lengths = {}
    for net in snapshot.get("nets", []):
        name = str(net.get("net", "")).strip()
        if name:
            lengths[name] = to_float(net.get("length"))
    for track in snapshot.get("tracks", []):
        name = str(track.get("net", "")).strip()
        if not name:
            continue
        length = math.hypot(
            to_float(track.get("x2")) - to_float(track.get("x1")),
            to_float(track.get("y2")) - to_float(track.get("y1")),
        )
        lengths[name] = max(lengths.get(name, 0.0), length)
    return lengths


def score_layout(snapshot):
    components = snapshot.get("components", [])
    pads = snapshot.get("pads", [])
    tracks = snapshot.get("tracks", [])
    vias = snapshot.get("vias", [])
    nets = snapshot.get("nets", [])
    outline = snapshot.get("outline", [])
    if not all(isinstance(value, list) for value in (components, pads, tracks, vias, nets, outline)):
        raise ValueError("snapshot fields must be lists")

    points = [point for point in (point_list(c) for c in components) if point]
    distances = nearest_distances(points)
    crowded = sum(1 for distance in distances if distance < 30.0)
    aligned = aligned_count(points)
    bbox = board_bbox(snapshot)

    lengths = net_lengths(snapshot)
    named_nets = sorted(lengths)
    routed_nets = [name for name in named_nets if lengths[name] > 0.0]
    unrouted_nets = [name for name in named_nets if lengths[name] <= 0.0]
    power_ground_vias = sum(
        1
        for via in vias
        if POWER_NET_RE.search(str(via.get("net", "")))
    )

    component_count = len(components)
    completion_score = len(routed_nets) / len(named_nets) if named_nets else 0.0
    alignment_score = aligned / component_count if component_count else 0.0
    spacing_score = (
        1.0 - crowded / component_count if component_count else 0.0
    )
    via_score = min(1.0, len(vias) / max(1.0, component_count * 0.5))
    outline_score = 1.0 if outline else 0.0
    base_score = 100.0 * (
        0.40 * completion_score
        + 0.20 * alignment_score
        + 0.20 * spacing_score
        + 0.10 * via_score
        + 0.10 * outline_score
    )
    geometry = (
        check_pcb_geometry(snapshot)
        if check_pcb_geometry is not None
        else {"passed": None, "summary": {"total_errors": 0}, "errors": []}
    )
    geometry_errors = geometry["summary"]["total_errors"]
    geometry_factor = max(0.5, 1.0 - min(geometry_errors, 20) * 0.025)
    score = base_score * geometry_factor

    findings = []
    if not components:
        findings.append("NO_COMPONENTS")
    if not pads:
        findings.append("NO_PADS")
    if not tracks:
        findings.append("NO_TRACKS")
    if not vias:
        findings.append("NO_VIAS")
    if not outline:
        findings.append("NO_OUTLINE")
    if unrouted_nets:
        findings.append(f"UNROUTED_NETS={len(unrouted_nets)}")
    if crowded:
        findings.append(f"CROWDED_COMPONENTS={crowded}")
    if component_count and alignment_score < 0.5:
        findings.append("LOW_COMPONENT_ALIGNMENT")
    if geometry_errors:
        findings.append(f"GEOMETRY_ERRORS={geometry_errors}")

    return {
        "kind": "heuristic-layout-score",
        "version": 1,
        "score": round(score, 2),
        "base_score": round(base_score, 2),
        "geometry_factor": round(geometry_factor, 4),
        "grade": "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D",
        "score_basis": {
            "completion": round(0.40 * completion_score * 100, 2),
            "alignment": round(0.20 * alignment_score * 100, 2),
            "spacing": round(0.20 * spacing_score * 100, 2),
            "via_density": round(0.10 * via_score * 100, 2),
            "outline": round(0.10 * outline_score * 100, 2),
        },
        "geometry": {
            "passed": geometry["passed"],
            "total_errors": geometry_errors,
            "errors": geometry["errors"][:50],
        },
        "metrics": {
            "components": component_count,
            "pads": len(pads),
            "tracks": len(tracks),
            "vias": len(vias),
            "power_ground_vias": power_ground_vias,
            "layers": len(snapshot.get("layers", [])),
            "named_nets": len(named_nets),
            "routed_nets": len(routed_nets),
            "unrouted_nets": len(unrouted_nets),
            "median_nearest_component_mil": round(median(distances), 2) if distances else None,
            "crowded_components": crowded,
            "aligned_components": aligned,
            "board_bbox": bbox,
        },
        "findings": findings,
        "unrouted_net_names": unrouted_nets[:50],
    }


def main():
    parser = argparse.ArgumentParser(
        description="Score PCB layout heuristically from a JLCEDA snapshot."
    )
    parser.add_argument("snapshot", help="Path to pcb_snapshot.json")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    parser.add_argument(
        "--fail-under",
        type=float,
        help="Return non-zero when the score is below this value",
    )
    args = parser.parse_args()

    try:
        with open(args.snapshot, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        if not isinstance(snapshot, dict):
            raise ValueError("snapshot root must be a JSON object")
        result = score_layout(snapshot)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        metrics = result["metrics"]
        print(
            f"PCB LAYOUT SCORE: {result['score']} ({result['grade']}) | "
            f"components={metrics['components']} pads={metrics['pads']} "
            f"tracks={metrics['tracks']} vias={metrics['vias']} "
            f"routed_nets={metrics['routed_nets']}/{metrics['named_nets']} "
            f"geometry_errors={result['geometry']['total_errors']} | "
            f"heuristic"
        )
        for finding in result["findings"]:
            print("  FINDING:", finding)
        if result["unrouted_net_names"]:
            print("  UNROUTED:", ", ".join(result["unrouted_net_names"]))

    if args.fail_under is not None and result["score"] < args.fail_under:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
