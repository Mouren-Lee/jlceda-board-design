"""Equivalent teardrop fallback generator for JLCEDA Pro (used when no native teardrop API exists).

Policy:
    When a future JLCEDA Pro release exposes a verified native teardrop creation
    API (inspectable via ``lceda-pro doc api`` or ``scripts/probe_eda_api.js``),
    prefer calling the native API directly instead of this Fill-based fallback.

The script plans teardrop copper fills offline from a PCB snapshot exported by
``export_pcb_snapshot.py`` and can inject them into a live ``HALF_OFFLINE``
session through ``pcb_PrimitiveFill.create``. Every candidate is a same-net
solid fill formed by the convex hull of the via/through-hole pad circle and a
short cross-section of the incident track (straight-tangent teardrop).

Usage:
    python scripts/add_teardrops.py plan <snapshot.json> [--output plan.json]
        [--layers 1,2] [--length-factor 0.75] [--clearance 6.5]
        [--no-vias] [--no-th-pads] [--max 400]

    python scripts/add_teardrops.py apply <plan.json> --session <id>
        [--project <project.eprj2|project.eprj3>] [--backup-dir <dir>]
        [--allow-existing-drc] [--keep-on-drc] [--no-backup]
        [--created-out created.json] [--timeout 180000]

    python scripts/add_teardrops.py remove <created.json> --session <id>
        [--timeout 180000]

Safety gates (apply):
    - session mode must be HALF_OFFLINE;
    - the original ``.eprj2`` file or ``.eprj3`` folder is backed up first
      (unless --no-backup) and is edited in place afterwards;
    - baseline DRC must be 0 unless --allow-existing-drc is given;
    - post-apply DRC is run in a separate invoke and any new violation rolls
      back all fills created by this run (unless --keep-on-drc).

This is a geometric equivalent, not the GUI's arc teardrop engine. Review the
plan JSON and verify DRC/Gerber after applying.
"""
import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    from check_pcb_geom import select_board_bbox as _select_board_bbox
except ImportError:
    _select_board_bbox = None
try:
    from _eda_client import (
        resolve_exe as _shared_resolve_exe,
        resolve_project_index as _shared_resolve_project_index,
    )
except ImportError:
    _shared_resolve_exe = None
    _shared_resolve_project_index = None

DEFAULT_EXE = r"D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe"
TH_LAYER = 12
OUTER_COPPER = (1, 2)
ENDPOINT_TOL_MIL = 0.6
DIRECTION_DEDUPE_DEG = 5.0


def resolve_exe():
    if _shared_resolve_exe is not None:
        return _shared_resolve_exe()
    env_exe = os.environ.get("LCEDA_PRO")
    if env_exe:
        return env_exe
    for name in ("lceda-pro", "lceda-pro.exe"):
        found = shutil.which(name)
        if found:
            return found
    return DEFAULT_EXE


def parse_envelope(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    return None


def run_lceda(exe, args, timeout_sec):
    return subprocess.run(
        [exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
    )


def invoke_js(exe, session, source, timeout_ms):
    with tempfile.NamedTemporaryFile(
        "w", suffix=".js", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(source)
        code_path = Path(handle.name)
    try:
        process = run_lceda(
            exe,
            [
                "invoke",
                "--session",
                session,
                "--code-file",
                str(code_path),
                "--timeout",
                str(timeout_ms),
            ],
            timeout_ms / 1000.0 + 30.0,
        )
    finally:
        try:
            code_path.unlink()
        except OSError:
            pass
    envelope = parse_envelope(process.stdout) or parse_envelope(process.stderr)
    if process.returncode != 0 or not envelope or not envelope.get("ok"):
        message = process.stderr.strip() or process.stdout.strip() or "invoke failed"
        raise RuntimeError(message)
    return envelope.get("value")


def query_mode(exe, session):
    process = run_lceda(
        exe, ["mode", "query", "--session", session], timeout_sec=30
    )
    envelope = parse_envelope(process.stdout) or parse_envelope(process.stderr)
    if process.returncode != 0 or not envelope or not envelope.get("ok"):
        raise RuntimeError("failed to query run mode")
    value = envelope.get("value") or {}
    return value.get("mode")


def session_project_path(exe, session):
    process = run_lceda(exe, ["session", "list"], timeout_sec=30)
    envelope = parse_envelope(process.stdout) or parse_envelope(process.stderr)
    if process.returncode != 0 or not envelope or not envelope.get("ok"):
        return None
    for item in envelope.get("value") or []:
        if item.get("sessionId") == session:
            path = item.get("path")
            return Path(path) if path else None
    return None


def normalize_pad(raw):
    layer = int(raw.get("layer", 1))
    x = float(raw["x"])
    y = float(raw["y"])
    rot = float(raw.get("rot", raw.get("rotation", 0.0))) % 360.0

    raw_shape = ""
    if isinstance(raw.get("shape"), str):
        raw_shape = raw["shape"].strip().upper()
    elif isinstance(raw.get("pad"), list) and raw["pad"] and isinstance(raw["pad"][0], str):
        raw_shape = raw["pad"][0].strip().upper()

    if isinstance(raw.get("pad"), list) and len(raw["pad"]) >= 3:
        w0, h0 = float(raw["pad"][1]), float(raw["pad"][2])
    elif "w" in raw and "h" in raw:
        w0, h0 = float(raw["w"]), float(raw["h"])
    else:
        w0, h0 = 24.0, 24.0

    if layer == TH_LAYER and (w0 < 10.0 or h0 < 10.0):
        diameter = max(w0, h0, 63.0)
        w0, h0 = diameter, diameter
        if raw_shape in ("", "ELLIPSE", "CIRCLE", "ROUND", "OVAL", "OBROUND"):
            raw_shape = "CIRCLE"

    if raw_shape in ("CIRCLE", "ROUND"):
        shape = "CIRCLE"
    elif raw_shape == "ELLIPSE":
        shape = "CIRCLE" if abs(w0 - h0) <= 0.1 else "ELLIPSE"
    elif raw_shape in ("OVAL", "OBROUND", "SLOT"):
        shape = "CIRCLE" if abs(w0 - h0) <= 0.1 else "OVAL"
    else:
        shape = "RECT"

    return {
        "id": raw.get("id", raw.get("primitiveId", "")),
        "net": raw.get("net") or "",
        "layer": layer,
        "x": x,
        "y": y,
        "w": w0,
        "h": h0,
        "shape": shape,
        "rot": rot,
        "is_th": layer == TH_LAYER,
    }


def extract_polygon_source(polygon):
    if isinstance(polygon, dict):
        polygon = polygon.get("polygon")
    return polygon


def parse_outline_bounds(snapshot):
    if _select_board_bbox is not None:
        bb = _select_board_bbox(snapshot.get("outline", []) or [])
        if bb is not None:
            return bb
    for item in snapshot.get("outline", []) or []:
        source = extract_polygon_source(item.get("polygon"))
        if isinstance(source, list) and len(source) >= 5 and source[0] == "R":
            try:
                x, y, w, h = (float(v) for v in source[1:5])
            except (TypeError, ValueError):
                continue
            return (min(x, x + w), min(y, y - h), max(x, x + w), max(y, y - h))
    return None


def copper_layer_count(snapshot):
    return len(enabled_copper_layers(snapshot))


def enabled_copper_layers(snapshot):
    layers = snapshot.get("layers") or []
    enabled = set()
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        if layer.get("type") != "SIGNAL" or int(layer.get("layerStatus", 1)) != 1:
            continue
        try:
            enabled.add(int(layer.get("id")))
        except (TypeError, ValueError):
            continue
    return enabled


def circle_points(cx, cy, radius, segments=32):
    points = []
    for index in range(segments):
        angle = 2.0 * math.pi * index / segments
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def convex_hull(points):
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in points))
    if len(pts) <= 1:
        return pts
    lower = []
    for point in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], point) <= 0:
            lower.pop()
        lower.append(point)
    upper = []
    for point in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], point) <= 0:
            upper.pop()
        upper.append(point)
    return lower[:-1] + upper[:-1]


def orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def on_segment(a, b, p, eps=1e-9):
    return (
        min(a[0], b[0]) - eps <= p[0] <= max(a[0], b[0]) + eps
        and min(a[1], b[1]) - eps <= p[1] <= max(a[1], b[1]) + eps
    )


def segments_intersect(a, b, c, d, eps=1e-9):
    o1 = orient(a, b, c)
    o2 = orient(a, b, d)
    o3 = orient(c, d, a)
    o4 = orient(c, d, b)
    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    if abs(o1) <= eps and on_segment(a, b, c):
        return True
    if abs(o2) <= eps and on_segment(a, b, d):
        return True
    if abs(o3) <= eps and on_segment(c, d, a):
        return True
    if abs(o4) <= eps and on_segment(c, d, b):
        return True
    return False


def point_segment_distance(px, py, x1, y1, x2, y2):
    dx = x2 - x1
    dy = y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-18:
        return math.hypot(px - x1, py - y1)
    t = ((px - x1) * dx + (py - y1) * dy) / length_sq
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def segment_segment_distance(a, b, c, d):
    if segments_intersect(a, b, c, d):
        return 0.0
    return min(
        point_segment_distance(a[0], a[1], c[0], c[1], d[0], d[1]),
        point_segment_distance(b[0], b[1], c[0], c[1], d[0], d[1]),
        point_segment_distance(c[0], c[1], a[0], a[1], b[0], b[1]),
        point_segment_distance(d[0], d[1], a[0], a[1], b[0], b[1]),
    )


def point_in_polygon(px, py, polygon):
    inside = False
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        if point_segment_distance(px, py, x1, y1, x2, y2) <= 1e-7:
            return True
        if (y1 > py) != (y2 > py):
            x_cross = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_cross:
                inside = not inside
    return inside


def polygon_point_distance(px, py, polygon):
    if point_in_polygon(px, py, polygon):
        return 0.0
    best = float("inf")
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        best = min(best, point_segment_distance(px, py, x1, y1, x2, y2))
    return best


def polygon_segment_distance(segment, polygon):
    a = (segment[0], segment[1])
    b = (segment[2], segment[3])
    if point_in_polygon(a[0], a[1], polygon) or point_in_polygon(b[0], b[1], polygon):
        return 0.0
    best = float("inf")
    count = len(polygon)
    for index in range(count):
        c = polygon[index]
        d = polygon[(index + 1) % count]
        if segments_intersect(a, b, c, d):
            return 0.0
        best = min(best, segment_segment_distance(a, b, c, d))
    return best


def polygon_bbox(polygon):
    xs = [point[0] for point in polygon]
    ys = [point[1] for point in polygon]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_distance(a, b):
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def obstacle_distance(polygon, obstacle):
    if obstacle["kind"] == "circle":
        distance = polygon_point_distance(obstacle["x"], obstacle["y"], polygon)
        return max(0.0, distance - obstacle["radius"])
    return max(
        0.0,
        polygon_segment_distance(
            (
                obstacle["x1"],
                obstacle["y1"],
                obstacle["x2"],
                obstacle["y2"],
            ),
            polygon,
        )
        - obstacle["half_width"],
    )


def build_obstacles(snapshot, layers):
    obstacles = {layer: [] for layer in layers}
    for track in snapshot.get("tracks", []) or []:
        layer = int(track.get("layer", -1))
        if layer not in obstacles:
            continue
        x1, y1 = float(track["x1"]), float(track["y1"])
        x2, y2 = float(track["x2"]), float(track["y2"])
        half_width = float(track.get("width", 0.0)) / 2.0
        obstacles[layer].append(
            {
                "kind": "segment",
                "net": track.get("net") or "",
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "half_width": half_width,
                "bbox": (
                    min(x1, x2) - half_width,
                    min(y1, y2) - half_width,
                    max(x1, x2) + half_width,
                    max(y1, y2) + half_width,
                ),
            }
        )
    for via in snapshot.get("vias", []) or []:
        radius = float(via.get("outer_dia", 0.0)) / 2.0
        x, y = float(via["x"]), float(via["y"])
        for layer in layers:
            obstacles[layer].append(
                {
                    "kind": "circle",
                    "net": via.get("net") or "",
                    "x": x,
                    "y": y,
                    "radius": radius,
                    "bbox": (x - radius, y - radius, x + radius, y + radius),
                }
            )
    for raw_pad in snapshot.get("pads", []) or []:
        pad = normalize_pad(raw_pad)
        if pad["layer"] == TH_LAYER:
            target_layers = list(layers)
        elif pad["layer"] in obstacles:
            target_layers = [pad["layer"]]
        else:
            continue
        half_w = pad["w"] / 2.0
        half_h = pad["h"] / 2.0
        if pad["shape"] == "RECT":
            radius = math.hypot(half_w, half_h)
        else:
            radius = max(half_w, half_h)
        for layer in target_layers:
            obstacles[layer].append(
                {
                    "kind": "circle",
                    "net": pad["net"],
                    "x": pad["x"],
                    "y": pad["y"],
                    "radius": radius,
                    "bbox": (
                        pad["x"] - radius,
                        pad["y"] - radius,
                        pad["x"] + radius,
                        pad["y"] + radius,
                    ),
                }
            )
    return obstacles


def build_anchors(snapshot, layers, include_vias, include_th_pads):
    anchors = []
    if include_vias:
        for via in snapshot.get("vias", []) or []:
            net = via.get("net") or ""
            radius = float(via.get("outer_dia", 0.0)) / 2.0
            if not net or radius <= 0.0:
                continue
            anchors.append(
                {
                    "kind": "via",
                    "id": via.get("id", ""),
                    "net": net,
                    "x": float(via["x"]),
                    "y": float(via["y"]),
                    "radius": radius,
                }
            )
    if include_th_pads:
        for raw_pad in snapshot.get("pads", []) or []:
            pad = normalize_pad(raw_pad)
            if not pad["is_th"] or pad["shape"] != "CIRCLE" or not pad["net"]:
                continue
            radius = (pad["w"] + pad["h"]) / 4.0
            if radius <= 0.0:
                continue
            anchors.append(
                {
                    "kind": "pad",
                    "id": pad["id"],
                    "net": pad["net"],
                    "x": pad["x"],
                    "y": pad["y"],
                    "radius": radius,
                }
            )
    return anchors


def incident_tracks(tracks, anchor, layers):
    hits = []
    for track in tracks:
        layer = int(track.get("layer", -1))
        if layer not in layers:
            continue
        if (track.get("net") or "") != anchor["net"]:
            continue
        x1, y1 = float(track["x1"]), float(track["y1"])
        x2, y2 = float(track["x2"]), float(track["y2"])
        start_hit = math.hypot(x1 - anchor["x"], y1 - anchor["y"]) <= ENDPOINT_TOL_MIL
        end_hit = math.hypot(x2 - anchor["x"], y2 - anchor["y"]) <= ENDPOINT_TOL_MIL
        if start_hit and end_hit:
            continue
        if start_hit:
            far = (x2, y2)
        elif end_hit:
            far = (x1, y1)
        else:
            continue
        length = math.hypot(far[0] - anchor["x"], far[1] - anchor["y"])
        if length <= 1e-6:
            continue
        hits.append(
            {
                "layer": layer,
                "dx": far[0] - anchor["x"],
                "dy": far[1] - anchor["y"],
                "length": length,
                "width": float(track.get("width", 0.0)),
            }
        )
    deduped = []
    for hit in sorted(hits, key=lambda item: item["width"], reverse=True):
        angle = math.atan2(hit["dy"], hit["dx"])
        duplicate = False
        for kept in deduped:
            if kept["layer"] != hit["layer"]:
                continue
            delta = abs((angle - math.atan2(kept["dy"], kept["dx"]) + math.pi) % (2.0 * math.pi) - math.pi)
            if math.degrees(delta) <= DIRECTION_DEDUPE_DEG:
                duplicate = True
                break
        if not duplicate:
            deduped.append(hit)
    return deduped


def build_teardrop_polygon(anchor, hit, length_factor):
    radius = anchor["radius"]
    half_width = hit["width"] / 2.0
    if half_width >= radius - 0.25:
        return None, 0.0, "track_not_narrower"
    ux = hit["dx"] / hit["length"]
    uy = hit["dy"] / hit["length"]
    nx, ny = -uy, ux
    length = radius + length_factor * 2.0 * radius
    length = max(length, radius + max(half_width, 2.0))
    length = min(length, hit["length"] - half_width)
    if length < radius + 2.0:
        return None, 0.0, "track_too_short"
    end_x = anchor["x"] + ux * length
    end_y = anchor["y"] + uy * length
    points = circle_points(anchor["x"], anchor["y"], radius)
    points.append((end_x + nx * half_width, end_y + ny * half_width))
    points.append((end_x - nx * half_width, end_y - ny * half_width))
    return convex_hull(points), length, None


def plan_teardrops(snapshot, args):
    layers = [int(value) for value in args.layers.split(",") if value.strip()]
    valid_layers = enabled_copper_layers(snapshot)
    if not valid_layers:
        valid_layers = set(OUTER_COPPER) | set(range(15, 41))
    layers = [layer for layer in layers if layer in valid_layers]
    if not layers:
        raise ValueError("no valid copper layers specified")
    obstacles = build_obstacles(snapshot, layers)
    board_bounds = parse_outline_bounds(snapshot)
    anchors = build_anchors(snapshot, layers, not args.no_vias, not args.no_th_pads)
    tracks = snapshot.get("tracks", []) or []
    candidates = []
    skipped = []
    skip_counts = {}
    max_count = args.max

    for anchor in anchors:
        if len(candidates) >= max_count:
            break
        for hit in incident_tracks(tracks, anchor, layers):
            if len(candidates) >= max_count:
                break
            polygon, tear_length, reason = build_teardrop_polygon(
                anchor, hit, args.length_factor
            )
            if polygon is None:
                skip_counts[reason] = skip_counts.get(reason, 0) + 1
                if len(skipped) < 50:
                    skipped.append(
                        {
                            "anchor": anchor["id"],
                            "kind": anchor["kind"],
                            "net": anchor["net"],
                            "layer": hit["layer"],
                            "reason": reason,
                        }
                    )
                continue
            if board_bounds:
                xmin, ymin, xmax, ymax = board_bounds
                if not all(
                    xmin - 0.01 <= x <= xmax + 0.01 and ymin - 0.01 <= y <= ymax + 0.01
                    for x, y in polygon
                ):
                    skip_counts["outside_board"] = skip_counts.get("outside_board", 0) + 1
                    if len(skipped) < 50:
                        skipped.append(
                            {
                                "anchor": anchor["id"],
                                "kind": anchor["kind"],
                                "net": anchor["net"],
                                "layer": hit["layer"],
                                "reason": "outside_board",
                            }
                        )
                    continue
            candidate_bbox = polygon_bbox(polygon)
            worst = None
            for obstacle in obstacles[hit["layer"]]:
                if obstacle["net"] == anchor["net"]:
                    continue
                if bbox_distance(candidate_bbox, obstacle["bbox"]) >= args.clearance:
                    continue
                distance = obstacle_distance(polygon, obstacle)
                if distance < args.clearance - 1e-6:
                    if worst is None or distance < worst[0]:
                        worst = (distance, obstacle["net"])
            if worst is not None:
                skip_counts["clearance"] = skip_counts.get("clearance", 0) + 1
                if len(skipped) < 50:
                    skipped.append(
                        {
                            "anchor": anchor["id"],
                            "kind": anchor["kind"],
                            "net": anchor["net"],
                            "layer": hit["layer"],
                            "reason": "clearance",
                            "distance_mil": round(worst[0], 3),
                            "obstacle_net": worst[1],
                        }
                    )
                continue
            candidate = {
                "id": "TD-%04d" % (len(candidates) + 1),
                "anchor_kind": anchor["kind"],
                "anchor_id": anchor["id"],
                "net": anchor["net"],
                "layer": hit["layer"],
                "anchor": [round(anchor["x"], 4), round(anchor["y"], 4)],
                "radius": round(anchor["radius"], 4),
                "track_width": round(hit["width"], 4),
                "length": round(tear_length, 4),
                "bbox": [round(value, 4) for value in candidate_bbox],
                "points": [[round(x, 4), round(y, 4)] for x, y in polygon],
            }
            candidates.append(candidate)
            obstacles[hit["layer"]].append(
                {
                    "kind": "circle",
                    "net": anchor["net"],
                    "x": anchor["x"],
                    "y": anchor["y"],
                    "radius": anchor["radius"],
                    "bbox": (
                        anchor["x"] - anchor["radius"],
                        anchor["y"] - anchor["radius"],
                        anchor["x"] + anchor["radius"],
                        anchor["y"] + anchor["radius"],
                    ),
                }
            )

    return {
        "schema": "jlceda-teardrop-plan-v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "snapshot": str(args.input),
        "copper_layers": copper_layer_count(snapshot),
        "params": {
            "layers": layers,
            "length_factor": args.length_factor,
            "clearance_mil": args.clearance,
            "include_vias": not args.no_vias,
            "include_th_pads": not args.no_th_pads,
            "max": max_count,
        },
        "counts": {
            "anchors": len(anchors),
            "candidates": len(candidates),
            "skipped": skip_counts,
        },
        "candidates": candidates,
        "skipped": skipped,
    }


BASELINE_DRC_JS = r"""
const copperLayers = __COPPER_LAYERS__;
if (copperLayers >= 4) {
  const cfgs = await eda.pcb_Drc.getAllRuleConfigurations();
  const target = (cfgs || []).find((cfg) => /Multiple Layers/i.test(cfg.name || ""));
  if (!target) throw new Error("multi-layer (>=4) DRC rule configuration not found");
  await eda.pcb_Drc.overwriteCurrentRuleConfiguration(target.config);
} else if (copperLayers === 2) {
  const cfgs = await eda.pcb_Drc.getAllRuleConfigurations();
  const target = (cfgs || []).find((cfg) => /2\s*Layers|Two\s*Layers|Single.*Double|Double/i.test(cfg.name || ""));
  if (!target) throw new Error("2-layer DRC rule configuration not found");
  await eda.pcb_Drc.overwriteCurrentRuleConfiguration(target.config);
}
const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
const rat = await eda.pcb_Document.getRatlines({ limit: 500 });
return {
  state: drc && drc.state,
  totalCount: Number(drc && drc.totalCount ? drc.totalCount : 0),
  violationCount: (drc && drc.violations ? drc.violations.length : 0),
  ratlines: Number(rat && rat.total ? rat.total : 0),
  violations: drc && drc.violations ? drc.violations.slice(0, 2000) : [],
};
"""


APPLY_JS = r"""
const PLAN = __PLAN__;
const created = [];
const failures = [];
for (const item of (PLAN.candidates || [])) {
  try {
    const pts = item.points || [];
    if (pts.length < 3) {
      failures.push({ id: item.id, reason: "polygon has fewer than 3 points" });
      continue;
    }
    const source = [pts[0][0], pts[0][1], "L"];
    for (let i = 1; i < pts.length; i++) {
      source.push(pts[i][0], pts[i][1]);
    }
    source.push(pts[0][0], pts[0][1]);
    const polygon = eda.pcb_MathPolygon.createPolygon(source);
    if (!polygon) {
      failures.push({ id: item.id, reason: "createPolygon returned undefined" });
      continue;
    }
    const fill = await eda.pcb_PrimitiveFill.create(
      item.layer, polygon, item.net, 0, 0, false
    );
    if (!fill) {
      failures.push({ id: item.id, reason: "pcb_PrimitiveFill.create returned null" });
      continue;
    }
    created.push({
      plan_id: item.id,
      primitive_id: fill.getState_PrimitiveId(),
      net: item.net,
      layer: item.layer,
    });
  } catch (error) {
    failures.push({ id: item.id, reason: String((error && error.message) || error) });
  }
}
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
const saved = await eda.pcb_Document.save();
return { created, failures, saved };
"""


REMOVE_JS = r"""
const ids = __IDS__;
const before = (await eda.pcb_PrimitiveFill.getAll() || []).length;
const ok = await eda.pcb_PrimitiveFill.delete(ids);
const after = (await eda.pcb_PrimitiveFill.getAll() || []).length;
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
const saved = await eda.pcb_Document.save();
return { deleted: ok, before, after, saved };
"""


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def ensure_safety(exe, session):
    mode = query_mode(exe, session)
    if mode != "HALF_OFFLINE":
        raise RuntimeError(
            f"session mode is {mode!r}; HALF_OFFLINE is required before writing"
        )


def run_drc(exe, session, copper_layers, timeout_ms):
    source = BASELINE_DRC_JS.replace("__COPPER_LAYERS__", str(int(copper_layers or 0)))
    return invoke_js(exe, session, source, timeout_ms)


def is_eprj3(project):
    return project.suffix.lower() == ".eprj3"


def project_state(project):
    project = Path(project)
    if not is_eprj3(project):
        stat = project.stat()
        return (stat.st_mtime_ns, stat.st_size, 1)
    root = project.parent
    files = [project]
    for name in ("sch", "pcb", "panel"):
        folder = root / name
        if folder.is_dir():
            files.extend(path for path in folder.rglob("*") if path.is_file())
    stats = [path.stat() for path in files]
    return (
        max((stat.st_mtime_ns for stat in stats), default=0),
        sum(stat.st_size for stat in stats),
        len(stats),
    )


def backup_project(project, backup_dir=None):
    project = Path(project)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if is_eprj3(project):
        root = project.parent
        target_dir = Path(backup_dir) if backup_dir else root.parent / "backup"
        target = target_dir / f"{root.name}_before_teardrops_{stamp}"
        counter = 1
        while target.exists():
            target = target_dir / f"{root.name}_before_teardrops_{stamp}_{counter}"
            counter += 1
        root_resolved = root.resolve()
        target_resolved = target.resolve()
        if target_resolved == root_resolved or root_resolved in target_resolved.parents:
            raise RuntimeError(
                "backup directory must be outside the .eprj3 project root"
            )
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(root, target)
        if not (target / project.name).is_file():
            raise RuntimeError(f"backup is missing .eprj3 index: {target}")
        return target

    target_dir = Path(backup_dir) if backup_dir else project.parent / "backup"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{project.stem}_before_teardrops_{stamp}.eprj2"
    shutil.copy2(project, target)
    if target.stat().st_size != project.stat().st_size:
        raise RuntimeError(f"backup size mismatch: {target}")
    return target


def wait_for_file_change(project, before, timeout_sec=15.0):
    deadline = time.time() + timeout_sec
    while True:
        after = project_state(project)
        if after != before:
            return after, True
        if time.time() >= deadline:
            return after, False
        time.sleep(0.25)


def cmd_plan(args):
    snapshot = load_json(args.input)
    plan = plan_teardrops(snapshot, args)
    if args.output:
        write_json(args.output, plan)
    counts = plan["counts"]
    print(
        "TEARDROP PLAN: candidates=%d anchors=%d skipped=%s"
        % (counts["candidates"], counts["anchors"], json.dumps(counts["skipped"], ensure_ascii=False))
    )
    if args.output:
        print("plan written:", args.output)
    return 0


def cmd_apply(args):
    plan = load_json(args.input)
    candidates = plan.get("candidates") or []
    if not candidates:
        print("error: plan has no candidates", file=sys.stderr)
        return 2
    exe = resolve_exe()
    if not os.path.isfile(exe):
        print(f"error: lceda-pro executable not found: {exe}", file=sys.stderr)
        return 2
    ensure_safety(exe, args.session)
    raw_project = Path(args.project) if args.project else session_project_path(exe, args.session)
    project = None
    if raw_project is not None:
        if _shared_resolve_project_index is not None:
            try:
                project = _shared_resolve_project_index(raw_project)
            except RuntimeError:
                project = None
        elif raw_project.is_dir():
            cands = sorted(p for p in raw_project.iterdir() if p.is_file() and p.suffix.lower() == ".eprj3")
            project = cands[0].resolve() if len(cands) == 1 else None
        elif raw_project.is_file():
            project = raw_project.resolve()
    if project is None or not project.is_file():
        print(
            "error: cannot resolve the session project path; pass --project <abs path .eprj2|.eprj3|eprj3-dir>",
            file=sys.stderr,
        )
        return 2
    copper_layers = plan.get("copper_layers", 0)

    backup_path = None
    if not args.no_backup:
        backup_path = backup_project(project, args.backup_dir)
        print("backup:", backup_path)

    baseline = run_drc(exe, args.session, copper_layers, args.timeout)
    baseline_total = int(baseline.get("totalCount", 0))
    print(
        "baseline DRC: totalCount=%d ratlines=%s"
        % (baseline_total, baseline.get("ratlines"))
    )
    if baseline_total > 0 and not args.allow_existing_drc:
        print(
            "error: baseline DRC is not 0; fix violations first or pass --allow-existing-drc",
            file=sys.stderr,
        )
        return 3

    stat_before = project_state(project)
    payload = json.dumps({"candidates": candidates}, ensure_ascii=False)
    result = invoke_js(
        exe, args.session, APPLY_JS.replace("__PLAN__", payload), args.timeout
    )
    created = result.get("created") or []
    failures = result.get("failures") or []
    _, file_changed = wait_for_file_change(project, stat_before)
    print(
        "apply: created=%d failures=%d saved=%s file_changed=%s"
        % (len(created), len(failures), result.get("saved"), file_changed)
    )
    for failure in failures[:10]:
        print("  failure:", json.dumps(failure, ensure_ascii=False))
    if not file_changed:
        print("warning: disk project mtime/size did not change after save()", file=sys.stderr)

    created_path = Path(args.created_out) if args.created_out else Path(args.input).with_suffix(".created.json")
    write_json(
        created_path,
        {
            "schema": "jlceda-teardrop-created-v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "plan": str(args.input),
            "project": str(project),
            "backup": str(backup_path) if backup_path else None,
            "created": created,
            "failures": failures,
        },
    )
    print("created record:", created_path)
    if not created:
        return 4

    post = run_drc(exe, args.session, copper_layers, args.timeout)
    post_total = int(post.get("totalCount", 0))
    print(
        "post DRC: totalCount=%d ratlines=%s (baseline=%d)"
        % (post_total, post.get("ratlines"), baseline_total)
    )
    if post_total > baseline_total and not args.keep_on_drc:
        created_ids = {item.get("primitive_id") for item in created if item.get("primitive_id")}
        offending = set()
        for violation in post.get("violations") or []:
            for type_key, id_key in (("obj1Type", "obj1"), ("obj2Type", "obj2")):
                obj_type = str(violation.get(type_key) or "")
                obj_id = violation.get(id_key)
                if "fill" in obj_type.lower() and obj_id in created_ids:
                    offending.add(obj_id)
        if offending:
            prune_ids = sorted(offending)
            remove_result = invoke_js(
                exe,
                args.session,
                REMOVE_JS.replace("__IDS__", json.dumps(prune_ids)),
                args.timeout,
            )
            print(
                "prune: removed=%d offending fills (before=%s after=%s)"
                % (
                    len(prune_ids),
                    remove_result.get("before"),
                    remove_result.get("after"),
                )
            )
            created = [
                item
                for item in created
                if item.get("primitive_id") not in offending
            ]
            write_json(
                created_path,
                {
                    "schema": "jlceda-teardrop-created-v1",
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "plan": str(args.input),
                    "project": str(project),
                    "backup": str(backup_path) if backup_path else None,
                    "created": created,
                    "failures": failures,
                    "pruned": prune_ids,
                },
            )
            recheck = run_drc(exe, args.session, copper_layers, args.timeout)
            recheck_total = int(recheck.get("totalCount", 0))
            print("prune DRC: totalCount=%d" % recheck_total)
            if recheck_total <= baseline_total:
                print(
                    "TEARDROP APPLY: OK (kept=%d pruned=%d)"
                    % (len(created), len(prune_ids))
                )
                return 0
        remaining_ids = [
            item["primitive_id"] for item in created if item.get("primitive_id")
        ]
        if remaining_ids:
            remove_result = invoke_js(
                exe,
                args.session,
                REMOVE_JS.replace("__IDS__", json.dumps(remaining_ids)),
                args.timeout,
            )
            print(
                "rollback: removed=%d fills (before=%s after=%s)"
                % (
                    len(remaining_ids),
                    remove_result.get("before"),
                    remove_result.get("after"),
                )
            )
        write_json(
            created_path,
            {
                "schema": "jlceda-teardrop-created-v1",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "plan": str(args.input),
                "project": str(project),
                "backup": str(backup_path) if backup_path else None,
                "created": [],
                "failures": failures,
                "rolled_back": remaining_ids,
            },
        )
        recheck = run_drc(exe, args.session, copper_layers, args.timeout)
        print("rollback DRC: totalCount=%s" % recheck.get("totalCount"))
        return 5

    if post_total > baseline_total:
        print(
            "warning: DRC increased by %d but --keep-on-drc was set"
            % (post_total - baseline_total),
            file=sys.stderr,
        )
        return 6
    print("TEARDROP APPLY: OK")
    return 0


def cmd_remove(args):
    record = load_json(args.input)
    ids = [
        item.get("primitive_id")
        for item in (record.get("created") or [])
        if item.get("primitive_id")
    ]
    if not ids:
        print("error: no primitive ids in created record", file=sys.stderr)
        return 2
    exe = resolve_exe()
    if not os.path.isfile(exe):
        print(f"error: lceda-pro executable not found: {exe}", file=sys.stderr)
        return 2
    ensure_safety(exe, args.session)
    result = invoke_js(
        exe,
        args.session,
        REMOVE_JS.replace("__IDS__", json.dumps(ids)),
        args.timeout,
    )
    print(
        "TEARDROP REMOVE: ids=%d before=%s after=%s saved=%s"
        % (len(ids), result.get("before"), result.get("after"), result.get("saved"))
    )
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="plan teardrops offline from a PCB snapshot")
    plan_parser.add_argument("input", help="PCB snapshot JSON from export_pcb_snapshot.py")
    plan_parser.add_argument("--output", "-o", help="write plan JSON to this path")
    plan_parser.add_argument("--layers", default="1,2", help="copper layer ids to process, comma separated (default: 1,2; 6-layer example: 1,2,16)")
    plan_parser.add_argument("--length-factor", type=float, default=0.75, help="taper length beyond pad radius in multiples of pad diameter (default: 0.75)")
    plan_parser.add_argument("--clearance", type=float, default=6.5, help="minimum clearance to other-net copper in mil (default: 6.5)")
    plan_parser.add_argument("--max", type=int, default=400, help="maximum number of candidates (default: 400)")
    plan_parser.add_argument("--no-vias", action="store_true", help="skip via anchors")
    plan_parser.add_argument("--no-th-pads", action="store_true", help="skip through-hole pad anchors")
    plan_parser.set_defaults(func=cmd_plan)

    apply_parser = subparsers.add_parser("apply", help="apply a teardrop plan to a live session")
    apply_parser.add_argument("input", help="teardrop plan JSON")
    apply_parser.add_argument("--session", required=True, help="lceda-pro session id")
    apply_parser.add_argument("--project", help="path to the .eprj2/.eprj3 project (defaults to session path)")
    apply_parser.add_argument("--backup-dir", help="backup directory (default: <project dir>/backup)")
    apply_parser.add_argument("--created-out", help="write created fill record JSON to this path")
    apply_parser.add_argument("--allow-existing-drc", action="store_true", help="apply even when baseline DRC is not 0")
    apply_parser.add_argument("--keep-on-drc", action="store_true", help="keep fills even if DRC increases (not recommended)")
    apply_parser.add_argument("--no-backup", action="store_true", help="skip the automatic project backup (not recommended)")
    apply_parser.add_argument("--timeout", type=int, default=180000, help="invoke timeout in ms (default: 180000)")
    apply_parser.set_defaults(func=cmd_apply)

    remove_parser = subparsers.add_parser("remove", help="delete fills recorded by a previous apply")
    remove_parser.add_argument("input", help="created record JSON")
    remove_parser.add_argument("--session", required=True, help="lceda-pro session id")
    remove_parser.add_argument("--timeout", type=int, default=180000, help="invoke timeout in ms (default: 180000)")
    remove_parser.set_defaults(func=cmd_remove)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
