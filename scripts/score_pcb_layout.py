"""Heuristic layout score for a JLCEDA PCB snapshot JSON.

This is a deterministic review aid built from an exported .eprj2/.eprj3 snapshot. It
is not the CuMind V11 model score and must not replace geometry checks,
native DRC, or ratline verification.

Usage:
    python scripts/score_pcb_layout.py <pcb_snapshot.json> [--json] [--fail-under 60]
"""
import argparse
from collections import defaultdict
import json
import math
import os
import re
import sys
from statistics import median

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    import check_pcb_geom
    check_pcb_geometry = check_pcb_geom.check_pcb_geometry
    select_board_bbox = check_pcb_geom.select_board_bbox
except ImportError:
    check_pcb_geom = None
    check_pcb_geometry = None
    select_board_bbox = None

POWER_NET_RE = re.compile(
    r"(?i)^([apds]?gnd\d*|gnd_[a-z0-9_]+|[a-z0-9_]+_gnd|vss[a-z0-9_]*|vcc[a-z0-9_]*|vdd[a-z0-9_]*|"
    r"vbus\d*|vbat|vref[+\-a-z0-9_]*|vin|vout|vsys|avdd|dvdd|power|[+\-]?\d+([._]\d+)?v\d*[a-z]*)$"
)
CRYSTAL_DES_RE = re.compile(r"(?i)^(y|xtal)\d+$|^x\d+$")
ANCHOR_DES_RE = re.compile(r"(?i)^(u|ic|usb|j|cn|h|p|k|q|m|sw|bt)\d+$")
SATELLITE_DES_RE = re.compile(r"(?i)^(c|r|l|fb|d|f|led|tvs|rv)\d+$")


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
                or (
                    math.hypot(point[0] - other[0], point[1] - other[1]) <= 140.0
                    and abs(abs(point[0] - other[0]) - abs(point[1] - other[1])) <= tolerance
                )
            )
            for other_index, other in enumerate(points)
        ):
            count += 1
    return count


def board_bbox(snapshot):
    if select_board_bbox is not None:
        bb = select_board_bbox(snapshot.get("outline", []))
        if bb is not None:
            return {
                "min_x": round(bb[0], 2),
                "min_y": round(bb[1], 2),
                "max_x": round(bb[2], 2),
                "max_y": round(bb[3], 2),
                "width": round(bb[2] - bb[0], 2),
                "height": round(bb[3] - bb[1], 2),
            }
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
    meta_lengths = {}
    for net in snapshot.get("nets", []):
        name = str(net.get("net", "")).strip()
        if name:
            meta_lengths[name] = to_float(net.get("length"))
    track_sums = defaultdict(float)
    for track in snapshot.get("tracks", []):
        name = str(track.get("net", "")).strip()
        if not name:
            continue
        track_sums[name] += math.hypot(
            to_float(track.get("x2")) - to_float(track.get("x1")),
            to_float(track.get("y2")) - to_float(track.get("y1")),
        )
    all_names = set(meta_lengths) | set(track_sums)
    return {name: max(meta_lengths.get(name, 0.0), track_sums.get(name, 0.0)) for name in all_names}


def analyze_modular_cohesion(components, pads):
    """Evaluate Anchor-Satellite proximity, crystal same-layer rule, and side counts."""
    comp_by_des = {}
    pad_to_des = {}
    for c in components:
        des = str(c.get("designator", "")).strip()
        if not des or "x" not in c or "y" not in c:
            continue
        layer = int(c.get("layer", 1) or 1)
        comp_by_des[des] = {
            "des": des,
            "x": to_float(c["x"]),
            "y": to_float(c["y"]),
            "layer": layer,
            "id": str(c.get("id", "")),
        }
        for pid in c.get("pad_ids", []) or []:
            pad_to_des[str(pid)] = des

    if not pad_to_des:
        for p in pads:
            pid = str(p.get("id", ""))
            for des, info in comp_by_des.items():
                if info["id"] and pid.startswith(info["id"]):
                    pad_to_des[pid] = des
                    break

    comp_nets = defaultdict(set)
    net_comps = defaultdict(set)
    for p in pads:
        des = str(p.get("d") or pad_to_des.get(str(p.get("id", "")), "")).strip()
        net = str(p.get("net", "")).strip()
        if des and des in comp_by_des and net:
            comp_nets[des].add(net)
            net_comps[net].add(des)

    top_count = sum(1 for c in comp_by_des.values() if c["layer"] == 1)
    bot_count = sum(1 for c in comp_by_des.values() if c["layer"] == 2)

    crystal_layer_mismatches = 0
    crystal_far_count = 0
    for des, info in comp_by_des.items():
        if not CRYSTAL_DES_RE.match(des):
            continue
        clk_nets = [n for n in comp_nets.get(des, ()) if not POWER_NET_RE.match(n)]
        neighbor_mcus = [
            comp_by_des[od]
            for n in clk_nets
            for od in net_comps.get(n, ())
            if od != des and re.match(r"(?i)^(u|ic)\d+$", od)
        ]
        load_caps = [
            comp_by_des[od]
            for n in clk_nets
            for od in net_comps.get(n, ())
            if od != des and re.match(r"(?i)^(c|r)\d+$", od)
        ]
        for mcu in neighbor_mcus:
            if mcu["layer"] != info["layer"]:
                crystal_layer_mismatches += 1
            if math.hypot(mcu["x"] - info["x"], mcu["y"] - info["y"]) > 450.0:
                crystal_far_count += 1
        for cap in load_caps:
            if cap["layer"] != info["layer"]:
                crystal_layer_mismatches += 1

    anchors = {des: info for des, info in comp_by_des.items() if ANCHOR_DES_RE.match(des)}
    sat_distances = []
    scattered_satellites = []
    for des, info in comp_by_des.items():
        if not SATELLITE_DES_RE.match(des) or not anchors:
            continue
        nets_of_sat = comp_nets.get(des, set())
        if not nets_of_sat:
            continue
        sig_nets = [n for n in nets_of_sat if not POWER_NET_RE.match(n)]
        cand_anchors = {
            od for n in sig_nets for od in net_comps.get(n, ()) if od in anchors and od != des
        }
        if not cand_anchors:
            cand_anchors = {
                od for n in nets_of_sat for od in net_comps.get(n, ()) if od in anchors and od != des
            }
        if not cand_anchors:
            continue
        # 3D vertical folding (opposite side directly under IC) adds ~63 mil (1.6 mm) z-thickness
        best_d = min(
            math.hypot(anchors[ad]["x"] - info["x"], anchors[ad]["y"] - info["y"])
            + (0.0 if anchors[ad]["layer"] == info["layer"] else 63.0)
            for ad in cand_anchors
        )
        sat_distances.append(best_d)
        if best_d > 650.0:
            scattered_satellites.append(des)

    if len(sat_distances) >= 3:
        cohesive_ratio = sum(1 for d in sat_distances if d <= 650.0) / len(sat_distances)
        crystal_penalty = min(0.5, 0.15 * crystal_layer_mismatches + 0.10 * crystal_far_count)
        cohesion_score = max(0.0, cohesive_ratio - crystal_penalty)
    else:
        cohesion_score = 1.0

    return {
        "top_components": top_count,
        "bottom_components": bot_count,
        "satellite_count": len(sat_distances),
        "median_satellite_to_anchor_mil": round(median(sat_distances), 2) if sat_distances else None,
        "scattered_satellites": sorted(scattered_satellites),
        "crystal_layer_mismatches": crystal_layer_mismatches,
        "crystal_far_count": crystal_far_count,
        "cohesion_score": cohesion_score,
    }


def score_layout(snapshot, thresholds=None):
    thresholds = thresholds or {}
    components = snapshot.get("components", [])
    pads = snapshot.get("pads", [])
    tracks = snapshot.get("tracks", [])
    vias = snapshot.get("vias", [])
    nets = snapshot.get("nets", [])
    outline = snapshot.get("outline", [])
    if not all(isinstance(value, list) for value in (components, pads, tracks, vias, nets, outline)):
        raise ValueError("snapshot fields must be lists")

    points_by_layer = defaultdict(list)
    for c in components:
        pt = point_list(c)
        if pt is not None:
            points_by_layer[int(c.get("layer", 1) or 1)].append(pt)
    distances = []
    aligned = 0
    for l_pts in points_by_layer.values():
        distances.extend(nearest_distances(l_pts))
        aligned += aligned_count(l_pts)
    # 24 mil allows clean 0402 arrays while separating L1 vs L2 for 3D vertical folding
    crowded = sum(1 for distance in distances if distance < 24.0)
    bbox = board_bbox(snapshot)
    modular = analyze_modular_cohesion(components, pads)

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
    cohesion_score = modular["cohesion_score"]
    via_score = min(1.0, len(vias) / max(1.0, component_count * 0.5))
    outline_score = 1.0 if outline else 0.0
    base_score = 100.0 * (
        0.35 * completion_score
        + 0.15 * alignment_score
        + 0.15 * spacing_score
        + 0.15 * cohesion_score
        + 0.10 * via_score
        + 0.10 * outline_score
    )
    geometry_kwargs = {}
    if check_pcb_geometry is not None and check_pcb_geom is not None:
        geometry_kwargs = {
            "via_smd_min": float(
                thresholds.get("via_smd_edge_min_mil", check_pcb_geom.VIA_SMD_MIN_MIL)
            ),
            "min_clearance": float(
                thresholds.get(
                    "planning_clearance_mil", check_pcb_geom.PLANNING_CLEARANCE_MIL
                )
            ),
            "pour_20h_min": float(
                thresholds.get(
                    "pour_20h_pullback_min_mil", check_pcb_geom.POUR_20H_MIN_MIL
                )
            ),
            "via_drill_min": float(
                thresholds.get("via_drill_min_mil", check_pcb_geom.VIA_DRILL_MIN_MIL)
            ),
            "via_annular_min": float(
                thresholds.get(
                    "via_annular_ring_min_mil", check_pcb_geom.VIA_ANNULAR_DIFF_MIN_MIL
                )
            ),
        }
    geometry = (
        check_pcb_geometry(snapshot, **geometry_kwargs)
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
    if modular["crystal_layer_mismatches"]:
        findings.append(f"CRYSTAL_OPPOSITE_LAYER={modular['crystal_layer_mismatches']}")
    if modular["crystal_far_count"]:
        findings.append(f"CRYSTAL_TOO_FAR={modular['crystal_far_count']}")
    if modular["scattered_satellites"]:
        findings.append(f"SCATTERED_SATELLITES={len(modular['scattered_satellites'])}({','.join(modular['scattered_satellites'][:6])})")
    if geometry_errors:
        findings.append(f"GEOMETRY_ERRORS={geometry_errors}")

    grade_a = float(thresholds.get("layout_score_grade_a_min", 85.0))
    grade_b = float(thresholds.get("layout_score_review_min", 70.0))
    grade_c = float(thresholds.get("layout_score_grade_c_min", 55.0))
    grade = "A" if score >= grade_a else "B" if score >= grade_b else "C" if score >= grade_c else "D"

    return {
        "kind": "heuristic-layout-score",
        "version": 2,
        "score": round(score, 2),
        "base_score": round(base_score, 2),
        "geometry_factor": round(geometry_factor, 4),
        "grade": grade,
        "score_basis": {
            "completion": round(0.35 * completion_score * 100, 2),
            "alignment": round(0.15 * alignment_score * 100, 2),
            "spacing": round(0.15 * spacing_score * 100, 2),
            "modular_cohesion": round(0.15 * cohesion_score * 100, 2),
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
            "top_components": modular["top_components"],
            "bottom_components": modular["bottom_components"],
            "pads": len(pads),
            "tracks": len(tracks),
            "vias": len(vias),
            "power_ground_vias": power_ground_vias,
            "layers": len(snapshot.get("layers", [])),
            "named_nets": len(named_nets),
            "routed_nets": len(routed_nets),
            "unrouted_nets": len(unrouted_nets),
            "median_nearest_component_mil": round(median(distances), 2) if distances else None,
            "median_satellite_to_anchor_mil": modular["median_satellite_to_anchor_mil"],
            "scattered_satellites": modular["scattered_satellites"],
            "crystal_layer_mismatches": modular["crystal_layer_mismatches"],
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
