"""Offline PCB 5-invariant geometry checker (all units in mil).

Usage:
    python scripts/check_pcb_geom.py <pcb_snapshot.json> [--via-smd-min 8.0] [--clearance 6.5] [--json]

Expected JSON schema (tracks, vias, pads are required lists):
{
  "tracks": [
    {"net": "USB_DP", "layer": 1, "x1": 100.0, "y1": -100.0, "x2": 150.0, "y2": -100.0, "width": 11.0}
  ],
  "vias": [
    {"net": "GND", "x": 200.0, "y": -200.0, "outer_dia": 24.0, "drill_dia": 12.0}
  ],
  "pads": [
    {"id": "U1.1", "net": "USB_DP", "layer": 1, "x": 100.0, "y": -100.0, "w": 12.0, "h": 30.0, "rot": 45.0, "shape": "RECT"}
  ]
}

Notes:
- Supports raw JLCEDA pad format where `pad: ["ELLIPSE", 1.7, 66.9]` or `width`/`height` are present.
- Automatically applies the JLCEDA through-hole guard: `layer == 12` is the sole through-hole criterion,
  and if `w < 10.0 and layer == 12`, forces `w = h = max(w, h, 63.0)` with `shape = "CIRCLE"` for
  round/ellipse pads so corner diagonals never cause false clearance errors.
- Supports arbitrary pad rotation angles (0..360 deg) via local-frame rotation transform and exact/refined
  distance for RECT, CIRCLE, OVAL/OBROUND, and ELLIPSE pads.
- Detects both same-net T-junctions and same-net interior X-crossings before angle checking.
"""
import argparse
import json
import math
import os
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    from rule_registry import get_threshold
except ImportError:
    def get_threshold(name, default=None):
        return default

TH_LAYER = 12
ANGLE_MIN_DEG = float(get_threshold("angle_min_deg", 134.5))
OCT_TOL_MIL = float(get_threshold("segment_oct_tolerance_mil", 0.1))
CENTER_EXEMPT_MIL = float(get_threshold("vertex_center_exempt_mil", 1.5))
TJUNC_TOL_MIL = float(get_threshold("t_junction_tolerance_mil", 0.15))
# Metric-aligned defaults: 0.80 mm = 31.496 mil; 0.30 mm = 11.811 mil; 0.50-0.30 = 0.20 mm = 7.874 mil
POUR_20H_MIN_MIL = float(get_threshold("pour_20h_pullback_min_mil", 31.4))
VIA_DRILL_MIN_MIL = float(get_threshold("via_drill_min_mil", 11.8))
VIA_ANNULAR_DIFF_MIN_MIL = float(get_threshold("via_annular_ring_min_mil", 7.8))
HOLE_TO_HOLE_MIN_MIL = float(get_threshold("hole_to_hole_min_mil", 11.8))
VIA_SMD_MIN_MIL = float(get_threshold("via_smd_edge_min_mil", 8.0))
THERMAL_EP_MIN_DIM_MIL = float(get_threshold("thermal_ep_min_dim_mil", 80.0))
THERMAL_EP_MAX_DRILL_MIL = float(get_threshold("thermal_ep_max_drill_mil", 13.5))
PLANNING_CLEARANCE_MIL = float(get_threshold("planning_clearance_mil", 6.5))
FINAL_CLEARANCE_MIL = float(get_threshold("final_clearance_mil", 6.0))


def quant(x, y):
    return (round(float(x), 2), round(float(y), 2))


def validate_schema(data):
    if not isinstance(data, dict):
        return ["[SCHEMA] root JSON must be an object"]
    errs = []
    for key in ("tracks", "vias", "pads"):
        if key not in data:
            errs.append(f"[SCHEMA] missing required top-level key '{key}'")
        elif not isinstance(data[key], list):
            errs.append(f"[SCHEMA] '{key}' must be a list")
    return errs


def normalize_pad(raw):
    layer = int(raw.get("layer", 1))
    x = float(raw["x"])
    y = float(raw["y"])
    rot = float(raw.get("rot", raw.get("rotation", 0.0))) % 360.0

    raw_shape = ""
    if isinstance(raw.get("shape"), str):
        raw_shape = raw["shape"].strip().upper()
    elif isinstance(raw.get("pad"), list) and len(raw["pad"]) >= 1 and isinstance(raw["pad"][0], str):
        raw_shape = raw["pad"][0].strip().upper()

    if "w" in raw and "h" in raw:
        w0, h0 = float(raw["w"]), float(raw["h"])
    elif "width" in raw and "height" in raw:
        w0, h0 = float(raw["width"]), float(raw["height"])
    elif (
        raw_shape == "POLYGON"
        and isinstance(raw.get("pad"), list)
        and len(raw["pad"]) >= 2
        and isinstance(raw["pad"][1], list)
    ):
        # JLCEDA POLYGON pad stores world-space vertex commands e.g. ["POLYGON", [x0, y0, "L", x1, y1, ...]]
        coords = raw["pad"][1]
        xs, ys = [], []
        i = 0
        while i < len(coords):
            item = coords[i]
            if isinstance(item, str):
                i += 1
                continue
            if i + 1 < len(coords) and isinstance(item, (int, float)) and isinstance(coords[i + 1], (int, float)):
                xs.append(float(item))
                ys.append(float(coords[i + 1]))
                i += 2
            else:
                i += 1
        if xs and ys:
            x = (min(xs) + max(xs)) * 0.5
            y = (min(ys) + max(ys)) * 0.5
            w0 = max(max(xs) - min(xs), 1.0)
            h0 = max(max(ys) - min(ys), 1.0)
            rot = 0.0
        else:
            w0, h0 = 24.0, 24.0
    elif isinstance(raw.get("pad"), list) and len(raw["pad"]) >= 3:
        w0, h0 = float(raw["pad"][1]), float(raw["pad"][2])
    else:
        w0, h0 = 24.0, 24.0

    # Guard against JLCEDA ELLIPSE enum code (e.g. ["ELLIPSE", 1.7, 66.9]) on through-hole pads
    if layer == TH_LAYER and (w0 < 10.0 or h0 < 10.0):
        d = max(w0, h0, 63.0)
        w0, h0 = d, d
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

    rad = math.radians(rot)
    cos_r = math.cos(rad)
    sin_r = math.sin(rad)
    if shape == "CIRCLE":
        radius = (w0 + h0) / 4.0
        aabb_hw = aabb_hh = radius
    else:
        radius = None
        aabb_hw = abs(cos_r) * (w0 / 2.0) + abs(sin_r) * (h0 / 2.0)
        aabb_hh = abs(sin_r) * (w0 / 2.0) + abs(cos_r) * (h0 / 2.0)

    hole_dia = 0.0
    raw_hole = raw.get("hole")
    if isinstance(raw_hole, list) and len(raw_hole) >= 2:
        try:
            hole_dia = float(raw_hole[1])
        except (TypeError, ValueError):
            hole_dia = 0.0
    elif isinstance(raw_hole, (int, float)):
        hole_dia = float(raw_hole)

    return {
        "id": raw.get("id", raw.get("primitiveId", "")),
        "net": raw.get("net", ""),
        "layer": layer,
        "x": x,
        "y": y,
        "w": w0,
        "h": h0,
        "shape": shape,
        "radius": radius,
        "rot": rot,
        "cos_neg": cos_r,
        "sin_neg": -sin_r,
        "aabb_hw": aabb_hw,
        "aabb_hh": aabb_hh,
        "is_th": layer == TH_LAYER,
        "hole_dia": hole_dia,
    }


def normalize_via(raw):
    outer = float(raw.get("outer_dia", raw.get("diameter", 24.0)))
    raw_drill = raw.get("drill_dia", raw.get("hole", raw.get("drill")))
    drill = None if raw_drill is None else float(raw_drill)
    return {
        "net": raw.get("net", ""),
        "x": float(raw["x"]),
        "y": float(raw["y"]),
        "r": outer / 2.0,
        "outer": outer,
        "drill": drill,
    }


def _is_num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _arc_extremum_points(x0, y0, sweep_deg, x1, y1):
    """Return cardinal extremum points (x, y) swept by a circular arc from (x0,y0) to (x1,y1)."""
    pts = [(x1, y1)]
    theta = math.radians(float(sweep_deg))
    c = math.hypot(x1 - x0, y1 - y0)
    if c <= 1e-9 or abs(theta) <= 1e-6 or abs(theta) >= 2.0 * math.pi - 1e-6:
        return pts
    sin_half = math.sin(abs(theta) * 0.5)
    if sin_half <= 1e-9:
        return pts
    r = c / (2.0 * sin_half)
    mx, my = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    ux, uy = (x1 - x0) / c, (y1 - y0) / c
    nx, ny = -uy, ux  # left normal for CCW > 0
    tan_half = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half) > 1e9 else (c / (2.0 * tan_half))
    cx, cy = mx + h * nx, my + h * ny
    a0 = math.atan2(y0 - cy, x0 - cx)
    for k in range(-4, 9):
        ang = k * (math.pi * 0.5)
        if theta > 0:
            inside = (a0 - 1e-9) <= ang <= (a0 + theta + 1e-9)
        else:
            inside = (a0 + theta - 1e-9) <= ang <= (a0 + 1e-9)
        if inside:
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def polygon_bbox(poly):
    """Parse JLCEDA polygon representation into (xmin, ymin, xmax, ymax) or None.

    Supports:
      - ['R', x0, y0, w, h, ...]  (top-left (x0, y0), extends +w right and -h down)
      - ['C', cx, cy, r]          (circle)
      - [x0, y0, 'L', x1, y1, 'ARC', angle_deg, x2, y2, ...] (includes arc extrema)
      - [[x0, y0], [x1, y1], ...] or [{'x': x0, 'y': y0}, ...]
      - {'polygon': ...} / {'points': ...}
    """
    if isinstance(poly, dict):
        poly = poly.get("polygon") if "polygon" in poly else poly.get("points")
    if not isinstance(poly, (list, tuple)) or len(poly) == 0:
        return None
    try:
        first = poly[0]
        if isinstance(first, str):
            tag = first.strip().upper()
            if tag == "R" and len(poly) >= 5:
                x0, y0, w, h = float(poly[1]), float(poly[2]), float(poly[3]), float(poly[4])
                xmin, xmax = min(x0, x0 + w), max(x0, x0 + w)
                ymin, ymax = min(y0, y0 - h), max(y0, y0 - h)
                if xmax > xmin and ymax > ymin:
                    return (xmin, ymin, xmax, ymax)
                return None
            if tag == "C" and len(poly) >= 4:
                cx, cy, r = float(poly[1]), float(poly[2]), abs(float(poly[3]))
                if r > 0:
                    return (cx - r, cy - r, cx + r, cy + r)
                return None

        if isinstance(first, (list, tuple, dict)):
            xs, ys = [], []
            for pt in poly:
                if isinstance(pt, dict) and "x" in pt and "y" in pt:
                    xs.append(float(pt["x"]))
                    ys.append(float(pt["y"]))
                elif isinstance(pt, (list, tuple)) and len(pt) >= 2 and _is_num(pt[0]) and _is_num(pt[1]):
                    xs.append(float(pt[0]))
                    ys.append(float(pt[1]))
                else:
                    return None
            if len(xs) >= 3 and max(xs) > min(xs) and max(ys) > min(ys):
                return (min(xs), min(ys), max(xs), max(ys))
            return None

        xs, ys = [], []
        i = 0
        n = len(poly)
        while i < n:
            tok = poly[i]
            if isinstance(tok, str):
                cmd = tok.strip().upper()
                if cmd in ("ARC", "A"):
                    if i + 3 >= n or not (_is_num(poly[i + 1]) and _is_num(poly[i + 2]) and _is_num(poly[i + 3])):
                        return None
                    end_x, end_y = float(poly[i + 2]), float(poly[i + 3])
                    if xs and ys:
                        for ax, ay in _arc_extremum_points(xs[-1], ys[-1], float(poly[i + 1]), end_x, end_y):
                            xs.append(ax)
                            ys.append(ay)
                    else:
                        xs.append(end_x)
                        ys.append(end_y)
                    i += 4
                elif cmd in ("L", "M", "Z"):
                    i += 1
                else:
                    return None
            elif _is_num(tok) and i + 1 < n and _is_num(poly[i + 1]):
                xs.append(float(tok))
                ys.append(float(poly[i + 1]))
                i += 2
            else:
                return None
        if len(xs) >= 3 and max(xs) > min(xs) and max(ys) > min(ys):
            return (min(xs), min(ys), max(xs), max(ys))
    except Exception:
        return None
    return None


def select_board_bbox(outlines):
    """Return the largest-area valid (xmin, ymin, xmax, ymax) among outline items, or None."""
    best = None
    best_area = 0.0
    for item in outlines or []:
        raw_poly = item.get("polygon", item) if isinstance(item, dict) else item
        bb = polygon_bbox(raw_poly)
        if bb is None:
            continue
        area = (bb[2] - bb[0]) * (bb[3] - bb[1])
        if area > best_area:
            best_area = area
            best = bb
    return best


def _polygon_sources(value):
    """Flatten a JLCEDA single/complex polygon source into single polygon arrays."""
    if isinstance(value, dict):
        for key in ("source", "polygon", "points"):
            if key in value:
                return _polygon_sources(value[key])
        return []
    if not isinstance(value, (list, tuple)) or not value:
        return []
    if polygon_bbox(value) is not None:
        return [value]
    sources = []
    for item in value:
        sources.extend(_polygon_sources(item))
    return sources


def pour_polygons(pour):
    """Return all single-polygon source arrays from a snapshot pour record."""
    if not isinstance(pour, dict):
        return []
    sources = []
    fills = pour.get("fills")
    if isinstance(fills, list):
        for fill in fills:
            raw = fill.get("source", fill.get("polygon")) if isinstance(fill, dict) else fill
            if raw is not None:
                sources.extend(_polygon_sources(raw))
    if not sources and pour.get("polygon") is not None:
        sources.extend(_polygon_sources(pour.get("polygon")))
    return sources


def pour_bbox(pour):
    """Return the union bbox of all poured fills in mil, or None."""
    boxes = [box for box in (polygon_bbox(source) for source in pour_polygons(pour)) if box]
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def to_pad_local(px, py, pad):
    dx = px - pad["x"]
    dy = py - pad["y"]
    lx = dx * pad["cos_neg"] - dy * pad["sin_neg"]
    ly = dx * pad["sin_neg"] + dy * pad["cos_neg"]
    return lx, ly


def dist_point_to_ellipse_local(lx, ly, a, b):
    u, v = abs(lx), abs(ly)
    if a <= 1e-9 or b <= 1e-9:
        return math.hypot(u, v)
    if (u * u) / (a * a) + (v * v) / (b * b) <= 1.0:
        return 0.0

    def d2(t):
        ex = a * math.cos(t) - u
        ey = b * math.sin(t) - v
        return ex * ex + ey * ey

    steps = 24
    best_i = 0
    best_val = float("inf")
    half_pi = math.pi * 0.5
    for i in range(steps + 1):
        val = d2(half_pi * i / steps)
        if val < best_val:
            best_val = val
            best_i = i
    lo = half_pi * max(0, best_i - 1) / steps
    hi = half_pi * min(steps, best_i + 1) / steps
    phi = (math.sqrt(5.0) - 1.0) * 0.5
    x1 = hi - phi * (hi - lo)
    x2 = lo + phi * (hi - lo)
    f1, f2 = d2(x1), d2(x2)
    for _ in range(32):
        if f1 < f2:
            hi, x2, f2 = x2, x1, f1
            x1 = hi - phi * (hi - lo)
            f1 = d2(x1)
        else:
            lo, x1, f1 = x1, x2, f2
            x2 = lo + phi * (hi - lo)
            f2 = d2(x2)
    return math.sqrt(min(f1, f2))


def dist_point_to_oval_local(lx, ly, w, h):
    if w >= h:
        r = h * 0.5
        c = (w - h) * 0.5
        return max(dist_point_to_seg(lx, ly, -c, 0.0, c, 0.0) - r, 0.0)
    r = w * 0.5
    c = (h - w) * 0.5
    return max(dist_point_to_seg(lx, ly, 0.0, -c, 0.0, c) - r, 0.0)


def dist_point_to_pad_local(lx, ly, pad):
    shape = pad["shape"]
    if shape == "CIRCLE":
        return max(math.hypot(lx, ly) - pad["radius"], 0.0)
    if shape == "OVAL":
        return dist_point_to_oval_local(lx, ly, pad["w"], pad["h"])
    if shape == "ELLIPSE":
        return dist_point_to_ellipse_local(lx, ly, pad["w"] * 0.5, pad["h"] * 0.5)
    dx = max(abs(lx) - pad["w"] * 0.5, 0.0)
    dy = max(abs(ly) - pad["h"] * 0.5, 0.0)
    return math.hypot(dx, dy)


def dist_point_to_pad(px, py, pad):
    if pad["shape"] == "CIRCLE":
        return max(math.hypot(px - pad["x"], py - pad["y"]) - pad["radius"], 0.0)
    lx, ly = to_pad_local(px, py, pad)
    return dist_point_to_pad_local(lx, ly, pad)


def dist_point_to_seg(px, py, x1, y1, x2, y2):
    vx, vy = x2 - x1, y2 - y1
    l2 = vx * vx + vy * vy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    return math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))


def seg_intersect(a1, a2, b1, b2):
    def ccw(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    d1, d2 = ccw(a1, a2, b1), ccw(a1, a2, b2)
    d3, d4 = ccw(b1, b2, a1), ccw(b1, b2, a2)
    return ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    )


def dist_seg_to_seg(s1, s2):
    a1, a2 = (s1["x1"], s1["y1"]), (s1["x2"], s1["y2"])
    b1, b2 = (s2["x1"], s2["y1"]), (s2["x2"], s2["y2"])
    if seg_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        dist_point_to_seg(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]),
        dist_point_to_seg(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]),
        dist_point_to_seg(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]),
        dist_point_to_seg(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]),
    )


def dist_seg_to_pad(seg, pad):
    shape = pad["shape"]
    if shape == "CIRCLE":
        return max(
            dist_point_to_seg(pad["x"], pad["y"], seg["x1"], seg["y1"], seg["x2"], seg["y2"]) - pad["radius"],
            0.0,
        )

    lx1, ly1 = to_pad_local(seg["x1"], seg["y1"], pad)
    lx2, ly2 = to_pad_local(seg["x2"], seg["y2"], pad)

    if shape == "OVAL":
        if pad["w"] >= pad["h"]:
            r = pad["h"] * 0.5
            c = (pad["w"] - pad["h"]) * 0.5
            core = {"x1": -c, "y1": 0.0, "x2": c, "y2": 0.0}
        else:
            r = pad["w"] * 0.5
            c = (pad["h"] - pad["w"]) * 0.5
            core = {"x1": 0.0, "y1": -c, "x2": 0.0, "y2": c}
        return max(dist_seg_to_seg({"x1": lx1, "y1": ly1, "x2": lx2, "y2": ly2}, core) - r, 0.0)

    if shape == "ELLIPSE":
        def f(u):
            return dist_point_to_pad_local(lx1 + u * (lx2 - lx1), ly1 + u * (ly2 - ly1), pad)

        steps = 16
        best_i = 0
        best_v = float("inf")
        for i in range(steps + 1):
            val = f(i / steps)
            if val <= 1e-6:
                return 0.0
            if val < best_v:
                best_v = val
                best_i = i
        lo = max(0.0, (best_i - 1) / steps)
        hi = min(1.0, (best_i + 1) / steps)
        phi = (math.sqrt(5.0) - 1.0) * 0.5
        u1 = hi - phi * (hi - lo)
        u2 = lo + phi * (hi - lo)
        f1, f2 = f(u1), f(u2)
        for _ in range(28):
            if min(f1, f2) <= 1e-6:
                return 0.0
            if f1 < f2:
                hi, u2, f2 = u2, u1, f1
                u1 = hi - phi * (hi - lo)
                f1 = f(u1)
            else:
                lo, u1, f1 = u1, u2, f2
                u2 = lo + phi * (hi - lo)
                f2 = f(u2)
        return min(f1, f2)

    hw, hh = pad["w"] * 0.5, pad["h"] * 0.5
    if abs(lx1) <= hw and abs(ly1) <= hh:
        return 0.0
    if abs(lx2) <= hw and abs(ly2) <= hh:
        return 0.0
    lseg = {"x1": lx1, "y1": ly1, "x2": lx2, "y2": ly2}
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    best = float("inf")
    for i in range(4):
        c1, c2 = corners[i], corners[(i + 1) % 4]
        edge = {"x1": c1[0], "y1": c1[1], "x2": c2[0], "y2": c2[1]}
        d = dist_seg_to_seg(lseg, edge)
        if d < best:
            best = d
            if best <= 0.0:
                return 0.0
    return best


def vec_angle_deg(v1, v2):
    l1 = math.hypot(v1[0], v1[1])
    l2 = math.hypot(v2[0], v2[1])
    if l1 <= 1e-9 or l2 <= 1e-9:
        return 180.0
    cos_a = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)))
    return math.degrees(math.acos(cos_a))


def split_same_net_intersections(tracks):
    """Split same-layer, same-net segments at both interior T-junctions and
    proper interior X-crossings so angle checks catch 90-deg T and + junctions."""
    by_ln = defaultdict(list)
    for idx, t in enumerate(tracks):
        by_ln[(t["layer"], t["net"])].append((idx, t))

    split_pts = defaultdict(list)
    for (_, _), group in by_ln.items():
        m = len(group)
        if m < 2:
            continue
        for i in range(m):
            idx_a, ta = group[i]
            va_x, va_y = ta["x2"] - ta["x1"], ta["y2"] - ta["y1"]
            la2 = va_x * va_x + va_y * va_y
            if la2 <= 1e-9:
                continue
            for j in range(i + 1, m):
                idx_b, tb = group[j]
                vb_x, vb_y = tb["x2"] - tb["x1"], tb["y2"] - tb["y1"]
                lb2 = vb_x * vb_x + vb_y * vb_y
                if lb2 <= 1e-9:
                    continue

                for px, py in ((ta["x1"], ta["y1"]), (ta["x2"], ta["y2"])):
                    if (
                        math.hypot(px - tb["x1"], py - tb["y1"]) > TJUNC_TOL_MIL
                        and math.hypot(px - tb["x2"], py - tb["y2"]) > TJUNC_TOL_MIL
                    ):
                        tp = ((px - tb["x1"]) * vb_x + (py - tb["y1"]) * vb_y) / lb2
                        if 0.0 < tp < 1.0:
                            proj_x = tb["x1"] + tp * vb_x
                            proj_y = tb["y1"] + tp * vb_y
                            if math.hypot(px - proj_x, py - proj_y) <= TJUNC_TOL_MIL:
                                split_pts[idx_b].append((tp, px, py))

                for px, py in ((tb["x1"], tb["y1"]), (tb["x2"], tb["y2"])):
                    if (
                        math.hypot(px - ta["x1"], py - ta["y1"]) > TJUNC_TOL_MIL
                        and math.hypot(px - ta["x2"], py - ta["y2"]) > TJUNC_TOL_MIL
                    ):
                        tp = ((px - ta["x1"]) * va_x + (py - ta["y1"]) * va_y) / la2
                        if 0.0 < tp < 1.0:
                            proj_x = ta["x1"] + tp * va_x
                            proj_y = ta["y1"] + tp * va_y
                            if math.hypot(px - proj_x, py - proj_y) <= TJUNC_TOL_MIL:
                                split_pts[idx_a].append((tp, px, py))

                denom = va_x * vb_y - va_y * vb_x
                if abs(denom) > 1e-6:
                    dx, dy = tb["x1"] - ta["x1"], tb["y1"] - ta["y1"]
                    u = (dx * vb_y - dy * vb_x) / denom
                    v = (dx * va_y - dy * va_x) / denom
                    if 0.0 < u < 1.0 and 0.0 < v < 1.0:
                        ix = ta["x1"] + u * va_x
                        iy = ta["y1"] + u * va_y
                        far_from_ends = all(
                            math.hypot(ix - ex, iy - ey) > TJUNC_TOL_MIL
                            for ex, ey in (
                                (ta["x1"], ta["y1"]),
                                (ta["x2"], ta["y2"]),
                                (tb["x1"], tb["y1"]),
                                (tb["x2"], tb["y2"]),
                            )
                        )
                        if far_from_ends:
                            split_pts[idx_a].append((u, ix, iy))
                            split_pts[idx_b].append((v, ix, iy))

    expanded = []
    for idx, t in enumerate(tracks):
        pts = split_pts.get(idx)
        if not pts:
            expanded.append((idx, t))
            continue
        pts.sort(key=lambda item: item[0])
        chain = [(t["x1"], t["y1"])]
        for _, px, py in pts:
            if math.hypot(px - chain[-1][0], py - chain[-1][1]) > TJUNC_TOL_MIL:
                chain.append((px, py))
        if math.hypot(t["x2"] - chain[-1][0], t["y2"] - chain[-1][1]) > TJUNC_TOL_MIL:
            chain.append((t["x2"], t["y2"]))
        for k in range(len(chain) - 1):
            seg = dict(t)
            seg["x1"], seg["y1"] = chain[k]
            seg["x2"], seg["y2"] = chain[k + 1]
            expanded.append((idx, seg))
    return expanded


def is_thermal_ep_via(
    via,
    pad,
    min_dim=THERMAL_EP_MIN_DIM_MIL,
    max_drill=THERMAL_EP_MAX_DRILL_MIL,
):
    """Return True if ``via`` is a same-net thermal via fully inside a large QFN/PowerPAD exposed pad."""
    if pad["is_th"] or pad["shape"] != "RECT":
        return False
    if not via["net"] or via["net"] != pad["net"]:
        return False
    if min(pad["w"], pad["h"]) < min_dim - 1e-3:
        return False
    if via["drill"] is not None and max_drill > 0.0 and via["drill"] > max_drill + 1e-3:
        return False
    dx = via["x"] - pad["x"]
    dy = via["y"] - pad["y"]
    lx = dx * pad["cos_neg"] - dy * pad["sin_neg"]
    ly = dx * pad["sin_neg"] + dy * pad["cos_neg"]
    return (
        abs(lx) + via["r"] <= pad["w"] * 0.5 + 0.5
        and abs(ly) + via["r"] <= pad["h"] * 0.5 + 0.5
    )


def check_pcb_geometry(
    data,
    via_smd_min=VIA_SMD_MIN_MIL,
    min_clearance=PLANNING_CLEARANCE_MIL,
    pour_20h_min=POUR_20H_MIN_MIL,
    via_drill_min=VIA_DRILL_MIN_MIL,
    via_annular_min=VIA_ANNULAR_DIFF_MIN_MIL,
    thermal_ep_min_dim=THERMAL_EP_MIN_DIM_MIL,
    thermal_ep_max_drill=THERMAL_EP_MAX_DRILL_MIL,
    hole_to_hole_min=HOLE_TO_HOLE_MIN_MIL,
):
    schema_errors = validate_schema(data)
    if schema_errors:
        return {
            "passed": False,
            "summary": {
                "tracks": 0,
                "vias": 0,
                "pads": 0,
                "non_oct": 0,
                "right_angles_85_95": 0,
                "acute_angles_lt_85": 0,
                "other_angles_lt_135": 0,
                "via_smd_violations": 0,
                "thermal_ep_vias": 0,
                "min_via_smd_mil": None,
                "via_drill_violations": 0,
                "min_via_drill_mil": None,
                "via_annular_violations": 0,
                "hole_to_hole_violations": 0,
                "min_hole_to_hole_mil": None,
                "clearance_violations": 0,
                "pour_20h_violations": 0,
                "total_errors": len(schema_errors),
            },
            "errors": schema_errors,
            "thermal_ep_notes": [],
        }

    tracks = []
    for raw in data["tracks"]:
        tracks.append(
            {
                "net": raw.get("net", ""),
                "layer": int(raw.get("layer", 1)),
                "x1": float(raw["x1"]),
                "y1": float(raw["y1"]),
                "x2": float(raw["x2"]),
                "y2": float(raw["y2"]),
                "width": float(raw.get("width", 8.0)),
            }
        )
    vias = [normalize_via(v) for v in data["vias"]]
    pads = [normalize_pad(p) for p in data["pads"]]

    non_oct_errors = []
    right_angle_errors = []
    acute_angle_errors = []
    other_angle_errors = []
    via_smd_errors = []
    clearance_errors = []

    for idx, t in enumerate(tracks):
        dx = abs(t["x2"] - t["x1"])
        dy = abs(t["y2"] - t["y1"])
        if dx <= 1e-6 and dy <= 1e-6:
            continue
        if not (dy <= OCT_TOL_MIL or dx <= OCT_TOL_MIL or abs(dx - dy) <= OCT_TOL_MIL):
            non_oct_errors.append(
                f"[NON-OCT] track#{idx} L{t['layer']} net={t['net']} ({t['x1']},{t['y1']})->({t['x2']},{t['y2']})"
            )

    smd_centers_by_ln = defaultdict(list)
    global_centers_by_net = defaultdict(list)
    for p in pads:
        if p["is_th"]:
            global_centers_by_net[p["net"]].append((p["x"], p["y"]))
        else:
            smd_centers_by_ln[(p["layer"], p["net"])].append((p["x"], p["y"]))
    for v in vias:
        global_centers_by_net[v["net"]].append((v["x"], v["y"]))

    expanded_tracks = split_same_net_intersections(tracks)
    vertex_vecs = defaultdict(list)
    for orig_idx, t in expanded_tracks:
        dx = t["x2"] - t["x1"]
        dy = t["y2"] - t["y1"]
        if math.hypot(dx, dy) <= 1e-6:
            continue
        p1 = quant(t["x1"], t["y1"])
        p2 = quant(t["x2"], t["y2"])
        vertex_vecs[(t["layer"], t["net"], p1)].append((dx, dy, orig_idx))
        vertex_vecs[(t["layer"], t["net"], p2)].append((-dx, -dy, orig_idx))

    for (layer, net, pt), vecs in vertex_vecs.items():
        if len(vecs) < 2:
            continue
        on_center = any(
            math.hypot(pt[0] - cx, pt[1] - cy) <= CENTER_EXEMPT_MIL
            for cx, cy in smd_centers_by_ln.get((layer, net), ())
        ) or any(
            math.hypot(pt[0] - cx, pt[1] - cy) <= CENTER_EXEMPT_MIL
            for cx, cy in global_centers_by_net.get(net, ())
        )
        if len(vecs) > 2 and on_center:
            continue

        for i in range(len(vecs)):
            for j in range(i + 1, len(vecs)):
                ang = vec_angle_deg(vecs[i][:2], vecs[j][:2])
                if ang < ANGLE_MIN_DEG:
                    msg = (
                        f"[ANGLE {ang:.1f}deg] L{layer} net={net} at {pt} "
                        f"deg={len(vecs)} tracks=({vecs[i][2]},{vecs[j][2]})"
                    )
                    if 85.0 <= ang <= 95.0:
                        right_angle_errors.append(msg)
                    elif ang < 85.0:
                        acute_angle_errors.append(msg)
                    else:
                        other_angle_errors.append(msg)

    smd_pads = [p for p in pads if not p["is_th"]]
    min_via_smd_observed = float("inf")
    via_drill_errors = []
    via_annular_errors = []
    thermal_ep_notes = []
    min_via_drill_observed = float("inf")
    require_drill = (via_drill_min > 0.0) and bool(data.get("schema") or data.get("source"))
    for vi, v in enumerate(vias):
        if v["drill"] is None:
            if require_drill:
                via_drill_errors.append(
                    f"[VIA-DRILL-MISSING] via#{vi}({v['net']})@({v['x']},{v['y']}) missing drill_dia/hole field"
                )
        else:
            if v["drill"] < min_via_drill_observed:
                min_via_drill_observed = v["drill"]
            if via_drill_min > 0.0 and v["drill"] < via_drill_min - 1e-3:
                via_drill_errors.append(
                    f"[VIA-DRILL-MIN] via#{vi}({v['net']})@({v['x']},{v['y']}) "
                    f"drill={v['drill']:.2f} mil < {via_drill_min:.1f} mil (0.30mm ≈ 11.8 mil free standard)"
                )
            ann_diff = v["outer"] - v["drill"]
            if v["outer"] <= v["drill"] or (via_annular_min > 0.0 and ann_diff < via_annular_min - 1e-3):
                via_annular_errors.append(
                    f"[VIA-ANNULAR-MIN] via#{vi}({v['net']})@({v['x']},{v['y']}) "
                    f"outer-drill={v['outer']:.2f}-{v['drill']:.2f}={ann_diff:.2f} mil < {via_annular_min:.1f} mil"
                )
        for p in smd_pads:
            if abs(v["x"] - p["x"]) > p["aabb_hw"] + v["r"] + via_smd_min + 2.0:
                continue
            if abs(v["y"] - p["y"]) > p["aabb_hh"] + v["r"] + via_smd_min + 2.0:
                continue
            edge_dist = dist_point_to_pad(v["x"], v["y"], p) - v["r"]
            if edge_dist < via_smd_min - 1e-3 and is_thermal_ep_via(
                v, p, min_dim=thermal_ep_min_dim, max_drill=thermal_ep_max_drill
            ):
                thermal_ep_notes.append(
                    f"[THERMAL-EP-VIA] via#{vi}({v['net']})@({v['x']},{v['y']}) "
                    f"inside exposed pad {p['id']}({p['w']:.0f}x{p['h']:.0f} mil)"
                )
                continue
            if edge_dist < min_via_smd_observed:
                min_via_smd_observed = edge_dist
            if edge_dist < via_smd_min - 1e-3:
                via_smd_errors.append(
                    f"[VIA-SMD-BRIDGE] via#{vi}({v['net']})@({v['x']},{v['y']}) "
                    f"to SMD {p['id']}({p['net']}) edge_dist={edge_dist:.2f} mil < {via_smd_min}"
                )

    tracks_by_layer = defaultdict(list)
    for idx, t in enumerate(tracks):
        hw = t["width"] * 0.5
        bbox = (
            min(t["x1"], t["x2"]) - hw,
            min(t["y1"], t["y2"]) - hw,
            max(t["x1"], t["x2"]) + hw,
            max(t["y1"], t["y2"]) + hw,
        )
        tracks_by_layer[t["layer"]].append((idx, t, bbox))

    for layer, items in tracks_by_layer.items():
        n = len(items)
        for i in range(n):
            idx1, t1, b1 = items[i]
            for j in range(i + 1, n):
                idx2, t2, b2 = items[j]
                if t1["net"] == t2["net"]:
                    continue
                if (
                    b1[2] + min_clearance < b2[0]
                    or b2[2] + min_clearance < b1[0]
                    or b1[3] + min_clearance < b2[1]
                    or b2[3] + min_clearance < b1[1]
                ):
                    continue
                gap = dist_seg_to_seg(t1, t2) - (t1["width"] + t2["width"]) * 0.5
                if gap < min_clearance - 1e-3:
                    clearance_errors.append(
                        f"[CLR-TRK-TRK] L{layer} track#{idx1}({t1['net']}) vs track#{idx2}({t2['net']}) gap={gap:.2f} mil"
                    )

    for layer, items in tracks_by_layer.items():
        layer_pads = [p for p in pads if p["is_th"] or p["layer"] == layer]
        for idx, t, b in items:
            for p in layer_pads:
                if t["net"] == p["net"]:
                    continue
                if (
                    b[2] + min_clearance < p["x"] - p["aabb_hw"]
                    or p["x"] + p["aabb_hw"] + min_clearance < b[0]
                    or b[3] + min_clearance < p["y"] - p["aabb_hh"]
                    or p["y"] + p["aabb_hh"] + min_clearance < b[1]
                ):
                    continue
                gap = dist_seg_to_pad(t, p) - t["width"] * 0.5
                if gap < min_clearance - 1e-3:
                    clearance_errors.append(
                        f"[CLR-TRK-PAD] L{layer} track#{idx}({t['net']}) vs pad {p['id']}({p['net']}) gap={gap:.2f} mil"
                    )

    for layer, items in tracks_by_layer.items():
        for idx, t, b in items:
            for vi, v in enumerate(vias):
                if t["net"] == v["net"]:
                    continue
                if (
                    b[2] + min_clearance < v["x"] - v["r"]
                    or v["x"] + v["r"] + min_clearance < b[0]
                    or b[3] + min_clearance < v["y"] - v["r"]
                    or v["y"] + v["r"] + min_clearance < b[1]
                ):
                    continue
                gap = dist_point_to_seg(v["x"], v["y"], t["x1"], t["y1"], t["x2"], t["y2"]) - v["r"] - t["width"] * 0.5
                if gap < min_clearance - 1e-3:
                    clearance_errors.append(
                        f"[CLR-TRK-VIA] L{layer} track#{idx}({t['net']}) vs via#{vi}({v['net']}) gap={gap:.2f} mil"
                    )

    hole_to_hole_errors = []
    min_hole_to_hole_observed = float("inf")
    for i in range(len(vias)):
        v1 = vias[i]
        d1 = v1["drill"]
        for j in range(i + 1, len(vias)):
            v2 = vias[j]
            d2 = v2["drill"]
            center_dist = math.hypot(v1["x"] - v2["x"], v1["y"] - v2["y"])
            if hole_to_hole_min > 0.0 and d1 is not None and d2 is not None:
                drill_gap = center_dist - (d1 + d2) * 0.5
                if drill_gap < min_hole_to_hole_observed:
                    min_hole_to_hole_observed = drill_gap
                if drill_gap < hole_to_hole_min - 1e-3:
                    hole_to_hole_errors.append(
                        f"[HOLE-TO-HOLE] via#{i}({v1['net']})@({v1['x']},{v1['y']}) vs "
                        f"via#{j}({v2['net']})@({v2['x']},{v2['y']}) drill_gap={drill_gap:.2f} mil < "
                        f"{hole_to_hole_min:.1f} mil (0.30mm)"
                    )
            if v1["net"] == v2["net"]:
                continue
            gap = center_dist - v1["r"] - v2["r"]
            if gap < min_clearance - 1e-3:
                clearance_errors.append(
                    f"[CLR-VIA-VIA] via#{i}({v1['net']}) vs via#{j}({v2['net']}) gap={gap:.2f} mil"
                )
        for p in pads:
            if hole_to_hole_min > 0.0 and d1 is not None and p["is_th"] and p["hole_dia"] > 0.0:
                drill_gap = math.hypot(v1["x"] - p["x"], v1["y"] - p["y"]) - (d1 + p["hole_dia"]) * 0.5
                if drill_gap < min_hole_to_hole_observed:
                    min_hole_to_hole_observed = drill_gap
                if drill_gap < hole_to_hole_min - 1e-3:
                    hole_to_hole_errors.append(
                        f"[HOLE-TO-HOLE] via#{i}({v1['net']})@({v1['x']},{v1['y']}) vs "
                        f"TH pad {p['id']}({p['net']}) drill_gap={drill_gap:.2f} mil < "
                        f"{hole_to_hole_min:.1f} mil (0.30mm)"
                    )
            if v1["net"] == p["net"]:
                continue
            gap = dist_point_to_pad(v1["x"], v1["y"], p) - v1["r"]
            if gap < min_clearance - 1e-3:
                clearance_errors.append(
                    f"[CLR-VIA-PAD] via#{i}({v1['net']}) vs pad {p['id']}({p['net']}) gap={gap:.2f} mil"
                )

    pour_errors = []
    outlines = data.get("outline") or []
    pours = data.get("pours") or []
    inner_pours = [
        pr for pr in pours
        if isinstance(pr, dict) and int(pr.get("layer", 0) or 0) >= 15
    ]
    if inner_pours:
        if not outlines:
            pour_errors.append(
                "[POUR-20H-OUTLINE] inner-layer pours (L15+) exist but 'outline' is missing or empty for 20H check"
            )
        else:
            board_bb = select_board_bbox(outlines)
            if board_bb is None:
                pour_errors.append(
                    "[POUR-20H-OUTLINE] failed to parse any valid closed board outline polygon for 20H inner-pour check"
                )
            else:
                bxmin, bymin, bxmax, bymax = board_bb
                for pr in inner_pours:
                    pl = int(pr.get("layer", 0) or 0)
                    pname = pr.get("name") or pr.get("net") or f"L{pl}"
                    pbb = pour_bbox(pr)
                    if pbb is None:
                        pour_errors.append(
                            f"[POUR-20H-PARSE] L{pl} pour {pname} polygon could not be parsed for 20H check"
                        )
                        continue
                    pxmin, pymin, pxmax, pymax = pbb
                    inset = min(pxmin - bxmin, bxmax - pxmax, pymin - bymin, bymax - pymax)
                    if inset < pour_20h_min - 1e-3:
                        pour_errors.append(
                            f"[POUR-20H-PULLBACK] L{pl} pour {pname} inset={inset:.1f} mil < {pour_20h_min:.1f} mil (0.80mm ≈ 31.5 mil 20H rule)"
                        )

    all_errors = (
        non_oct_errors
        + right_angle_errors
        + acute_angle_errors
        + other_angle_errors
        + via_smd_errors
        + via_drill_errors
        + via_annular_errors
        + hole_to_hole_errors
        + clearance_errors
        + pour_errors
    )

    return {
        "passed": len(all_errors) == 0,
        "summary": {
            "tracks": len(tracks),
            "vias": len(vias),
            "pads": len(pads),
            "non_oct": len(non_oct_errors),
            "right_angles_85_95": len(right_angle_errors),
            "acute_angles_lt_85": len(acute_angle_errors),
            "other_angles_lt_135": len(other_angle_errors),
            "via_smd_violations": len(via_smd_errors),
            "thermal_ep_vias": len(thermal_ep_notes),
            "min_via_smd_mil": None if min_via_smd_observed == float("inf") else round(min_via_smd_observed, 2),
            "via_drill_violations": len(via_drill_errors),
            "min_via_drill_mil": None if min_via_drill_observed == float("inf") else round(min_via_drill_observed, 2),
            "via_annular_violations": len(via_annular_errors),
            "hole_to_hole_violations": len(hole_to_hole_errors),
            "min_hole_to_hole_mil": None if min_hole_to_hole_observed == float("inf") else round(min_hole_to_hole_observed, 2),
            "clearance_violations": len(clearance_errors),
            "pour_20h_violations": len(pour_errors),
            "total_errors": len(all_errors),
        },
        "errors": all_errors,
        "thermal_ep_notes": thermal_ep_notes,
    }


def main():
    parser = argparse.ArgumentParser(description="Check PCB geometry, via-in-pad, drill/annular/hole-to-hole size, and 20H pullback rules.")
    parser.add_argument("input_json", help="Path to PCB geometry JSON (mil)")
    parser.add_argument("--via-smd-min", type=float, default=VIA_SMD_MIN_MIL, help="Min via-to-SMD edge distance in mil (default: 8.0)")
    parser.add_argument("--via-drill-min", type=float, default=VIA_DRILL_MIN_MIL, help="Min via drill diameter in mil (default: 11.8 ≈ 0.30mm; 0 disables)")
    parser.add_argument("--via-annular-min", type=float, default=VIA_ANNULAR_DIFF_MIN_MIL, help="Min via (outer - drill) in mil (default: 7.8 ≈ 0.20mm; 0 disables)")
    parser.add_argument("--hole-to-hole-min", type=float, default=HOLE_TO_HOLE_MIN_MIL, help="Min hole-to-hole drill edge distance in mil, same-net included (default: 11.8 ≈ 0.30mm; 0 disables)")
    parser.add_argument("--pour-20h-min", type=float, default=POUR_20H_MIN_MIL, help="Min inner-layer (L15+) pour pullback in mil (default: 31.4 ≈ 0.80mm)")
    parser.add_argument("--clearance", type=float, default=PLANNING_CLEARANCE_MIL, help="Min foreign-net copper clearance in mil (default: 6.5)")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    args = parser.parse_args()

    with open(args.input_json, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = check_pcb_geometry(
        data,
        via_smd_min=args.via_smd_min,
        min_clearance=args.clearance,
        pour_20h_min=args.pour_20h_min,
        via_drill_min=args.via_drill_min,
        via_annular_min=args.via_annular_min,
        hole_to_hole_min=args.hole_to_hole_min,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        s = result["summary"]
        print(
            f"PCB GEOM CHECK: {'PASS' if result['passed'] else 'FAIL'} | "
            f"tracks={s['tracks']} vias={s['vias']} pads={s['pads']} | "
            f"non_oct={s['non_oct']} right90={s['right_angles_85_95']} acute={s['acute_angles_lt_85']} "
            f"other_lt135={s['other_angles_lt_135']} via_smd={s['via_smd_violations']} "
            f"(min={s['min_via_smd_mil']} mil) via_drill={s['via_drill_violations']} "
            f"(min={s['min_via_drill_mil']} mil) via_annular={s['via_annular_violations']} "
            f"h2h={s['hole_to_hole_violations']} (min={s['min_hole_to_hole_mil']} mil) "
            f"clr={s['clearance_violations']} pour20h={s['pour_20h_violations']}"
        )
        for e in result["errors"][:50]:
            print("  ERROR:", e)
        if len(result["errors"]) > 50:
            print(f"  ... ({len(result['errors']) - 50} more errors)")

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
