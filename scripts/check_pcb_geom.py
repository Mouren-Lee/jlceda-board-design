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
import sys
from collections import defaultdict

TH_LAYER = 12
ANGLE_MIN_DEG = 134.5
OCT_TOL_MIL = 0.1
CENTER_EXEMPT_MIL = 1.5
TJUNC_TOL_MIL = 0.15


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
    }


def normalize_via(raw):
    outer = float(raw.get("outer_dia", raw.get("diameter", 24.0)))
    return {
        "net": raw.get("net", ""),
        "x": float(raw["x"]),
        "y": float(raw["y"]),
        "r": outer / 2.0,
    }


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


def check_pcb_geometry(data, via_smd_min=8.0, min_clearance=6.5):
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
                "min_via_smd_mil": None,
                "clearance_violations": 0,
                "total_errors": len(schema_errors),
            },
            "errors": schema_errors,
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
    for vi, v in enumerate(vias):
        for p in smd_pads:
            if abs(v["x"] - p["x"]) > p["aabb_hw"] + v["r"] + via_smd_min + 2.0:
                continue
            if abs(v["y"] - p["y"]) > p["aabb_hh"] + v["r"] + via_smd_min + 2.0:
                continue
            edge_dist = dist_point_to_pad(v["x"], v["y"], p) - v["r"]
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

    for i in range(len(vias)):
        v1 = vias[i]
        for j in range(i + 1, len(vias)):
            v2 = vias[j]
            if v1["net"] == v2["net"]:
                continue
            gap = math.hypot(v1["x"] - v2["x"], v1["y"] - v2["y"]) - v1["r"] - v2["r"]
            if gap < min_clearance - 1e-3:
                clearance_errors.append(
                    f"[CLR-VIA-VIA] via#{i}({v1['net']}) vs via#{j}({v2['net']}) gap={gap:.2f} mil"
                )
        for p in pads:
            if v1["net"] == p["net"]:
                continue
            gap = dist_point_to_pad(v1["x"], v1["y"], p) - v1["r"]
            if gap < min_clearance - 1e-3:
                clearance_errors.append(
                    f"[CLR-VIA-PAD] via#{i}({v1['net']}) vs pad {p['id']}({p['net']}) gap={gap:.2f} mil"
                )

    all_errors = (
        non_oct_errors
        + right_angle_errors
        + acute_angle_errors
        + other_angle_errors
        + via_smd_errors
        + clearance_errors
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
            "min_via_smd_mil": None if min_via_smd_observed == float("inf") else round(min_via_smd_observed, 2),
            "clearance_violations": len(clearance_errors),
            "total_errors": len(all_errors),
        },
        "errors": all_errors,
    }


def main():
    parser = argparse.ArgumentParser(description="Check PCB 5-invariant geometry rules.")
    parser.add_argument("input_json", help="Path to PCB geometry JSON (mil)")
    parser.add_argument("--via-smd-min", type=float, default=8.0, help="Min via-to-SMD edge distance in mil (default: 8.0)")
    parser.add_argument("--clearance", type=float, default=6.5, help="Min foreign-net copper clearance in mil (default: 6.5)")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    args = parser.parse_args()

    with open(args.input_json, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = check_pcb_geometry(data, via_smd_min=args.via_smd_min, min_clearance=args.clearance)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        s = result["summary"]
        print(
            f"PCB GEOM CHECK: {'PASS' if result['passed'] else 'FAIL'} | "
            f"tracks={s['tracks']} vias={s['vias']} pads={s['pads']} | "
            f"non_oct={s['non_oct']} right90={s['right_angles_85_95']} acute={s['acute_angles_lt_85']} "
            f"other_lt135={s['other_angles_lt_135']} via_smd={s['via_smd_violations']} "
            f"(min={s['min_via_smd_mil']} mil) clr={s['clearance_violations']}"
        )
        for e in result["errors"][:50]:
            print("  ERROR:", e)
        if len(result["errors"]) > 50:
            print(f"  ... ({len(result['errors']) - 50} more errors)")

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
