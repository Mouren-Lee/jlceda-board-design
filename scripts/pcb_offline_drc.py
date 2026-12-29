# -*- coding: utf-8 -*-
"""Offline geometric DRC-lite checker + DRC violation clustering for LCEDA Pro.

Input: snapshot JSON produced by scripts/export_pcb_snapshot.py
  {tracks:[{id,net,layer,x1,y1,x2,y2,width}], vias:[{id,net,x,y,outer_dia}],
   pads:[{id,net,layer,x,y,rot,pad:[...],pad_number}]}

Usage:
  python pcb_offline_drc.py snapshot.json [--clearance 6.0]
      [--clusters] [--json out.json] [--top 60]

Notes:
  - clearance is edge-to-edge in mil (default 6.0 mil ~= 0.152 mm, matching
    JLC multilayer 1oz). Pass 6.5 for extra grid-quantization margin.
  - Ignores same-net clearance pairs (except coincident same-net vias, which
    are reported as VV_DUP), track-track on different layers, and pads not on
    the track layer (through-hole pads layer == 12 touch all copper layers).
  - Fast pre-check before running the EDA's own DRC; does not model holes,
    slots, solder mask, or board-edge rules. Standard pads reuse exact rotated
    pad distance from check_pcb_geom.py; POLYGON pads use AABB bounds.
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import check_pcb_geom
from rule_registry import get_threshold

DEFAULT_CLEARANCE_MIL = float(get_threshold("offline_drc_clearance_mil", 6.0))


def is_polygon_pad(p):
    return isinstance(p.get("pad"), list) and len(p["pad"]) >= 2 and p["pad"][0] == "POLYGON"


def polygon_pad_bbox(p):
    nums = [v for v in p["pad"][1] if isinstance(v, (int, float))]
    xs, ys = nums[0::2], nums[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def pt_seg(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def seg_seg(ax1, ay1, ax2, ay2, bx1, by1, bx2, by2):
    def cross(x1, y1, x2, y2, x3, y3):
        return (x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1)
    d1 = cross(ax1, ay1, ax2, ay2, bx1, by1)
    d2 = cross(ax1, ay1, ax2, ay2, bx2, by2)
    d3 = cross(bx1, by1, bx2, by2, ax1, ay1)
    d4 = cross(bx1, by1, bx2, by2, ax2, ay2)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return 0.0
    return min(pt_seg(ax1, ay1, bx1, by1, bx2, by2), pt_seg(ax2, ay2, bx1, by1, bx2, by2),
               pt_seg(bx1, by1, ax1, ay1, ax2, ay2), pt_seg(bx2, by2, ax1, ay1, ax2, ay2))


def seg_rect(sx, sy, ex, ey, xmin, ymin, xmax, ymax):
    if (xmin <= sx <= xmax and ymin <= sy <= ymax) or (xmin <= ex <= xmax and ymin <= ey <= ymax):
        return 0.0
    edges = [(xmin, ymin, xmax, ymin), (xmax, ymin, xmax, ymax),
             (xmax, ymax, xmin, ymax), (xmin, ymax, xmin, ymin)]
    return min(seg_seg(sx, sy, ex, ey, e[0], e[1], e[2], e[3]) for e in edges)


def pad_dist_seg(p, npad, sx, sy, ex, ey):
    if npad is None:
        xmin, ymin, xmax, ymax = polygon_pad_bbox(p)
        return seg_rect(sx, sy, ex, ey, xmin, ymin, xmax, ymax)
    return check_pcb_geom.dist_seg_to_pad({"x1": sx, "y1": sy, "x2": ex, "y2": ey}, npad)


def pad_dist_pt(p, npad, x, y):
    if npad is None:
        xmin, ymin, xmax, ymax = polygon_pad_bbox(p)
        dx = max(xmin - x, 0.0, x - xmax)
        dy = max(ymin - y, 0.0, y - ymax)
        return math.hypot(dx, dy)
    return check_pcb_geom.dist_point_to_pad(x, y, npad)


def check(snapshot, clr=DEFAULT_CLEARANCE_MIL):
    tracks = snapshot.get("tracks", [])
    vias = snapshot.get("vias", [])
    pads = snapshot.get("pads", [])
    norm_pads = [None if is_polygon_pad(p) else check_pcb_geom.normalize_pad(p) for p in pads]
    poly_extents = []
    for p, npad in zip(pads, norm_pads):
        if npad is not None:
            poly_extents.append((npad["aabb_hw"], npad["aabb_hh"]))
        else:
            xmin, ymin, xmax, ymax = polygon_pad_bbox(p)
            px, py = float(p.get("x", 0.0)), float(p.get("y", 0.0))
            poly_extents.append((max( abs(xmin - px), abs(xmax - px) ), max( abs(ymin - py), abs(ymax - py) )))
    viol = []
    for i in range(len(tracks)):
        a = tracks[i]
        aw = float(a.get("width", 8.0))
        axmin, axmax = min(a["x1"], a["x2"]), max(a["x1"], a["x2"])
        aymin, aymax = min(a["y1"], a["y2"]), max(a["y1"], a["y2"])
        for j in range(i + 1, len(tracks)):
            b = tracks[j]
            if a["net"] == b["net"] or a["layer"] != b["layer"]:
                continue
            bw = float(b.get("width", 8.0))
            tt_margin = (aw + bw) * 0.5 + clr + 1.0
            if (axmax + tt_margin < min(b["x1"], b["x2"]) or axmin - tt_margin > max(b["x1"], b["x2"]) or
                aymax + tt_margin < min(b["y1"], b["y2"]) or aymin - tt_margin > max(b["y1"], b["y2"])):
                continue
            g = seg_seg(a["x1"], a["y1"], a["x2"], a["y2"], b["x1"], b["y1"], b["x2"], b["y2"]) - aw / 2 - bw / 2
            if g < clr - 1e-6:
                viol.append(dict(type="TT", gap=round(g, 2), net1=a["net"], net2=b["net"], layer=a["layer"],
                                 id1=a["id"], id2=b["id"], pos=[(a["x1"] + a["x2"]) / 2, (a["y1"] + a["y2"]) / 2]))
    for a in tracks:
        aw = float(a.get("width", 8.0))
        axmin, axmax = min(a["x1"], a["x2"]), max(a["x1"], a["x2"])
        aymin, aymax = min(a["y1"], a["y2"]), max(a["y1"], a["y2"])
        for v in vias:
            if a["net"] == v["net"]:
                continue
            vd = float(v.get("outer_dia", 24.0))
            tv_margin = (aw + vd) * 0.5 + clr + 1.0
            if (axmax + tv_margin < v["x"] or axmin - tv_margin > v["x"] or
                aymax + tv_margin < v["y"] or aymin - tv_margin > v["y"]):
                continue
            g = pt_seg(v["x"], v["y"], a["x1"], a["y1"], a["x2"], a["y2"]) - aw / 2 - vd / 2
            if g < clr - 1e-6:
                viol.append(dict(type="TV", gap=round(g, 2), net1=a["net"], net2=v["net"], layer=a["layer"],
                                 id1=a["id"], id2=v["id"], pos=[v["x"], v["y"]]))
    for a in tracks:
        axmin, axmax = min(a["x1"], a["x2"]), max(a["x1"], a["x2"])
        aymin, aymax = min(a["y1"], a["y2"]), max(a["y1"], a["y2"])
        margin = float(a.get("width", 8.0)) * 0.5 + clr + 4.0
        for p, npad, (hw, hh) in zip(pads, norm_pads, poly_extents):
            if a["net"] == p["net"]:
                continue
            if not (p["layer"] == 12 or p["layer"] == a["layer"]):
                continue
            if (axmax + margin < p["x"] - hw or axmin - margin > p["x"] + hw or
                aymax + margin < p["y"] - hh or aymin - margin > p["y"] + hh):
                continue
            g = pad_dist_seg(p, npad, a["x1"], a["y1"], a["x2"], a["y2"]) - float(a.get("width", 8.0)) / 2
            if g < clr - 1e-6:
                viol.append(dict(type="TP", gap=round(g, 2), net1=a["net"], net2=p["net"], layer=a["layer"],
                                 id1=a["id"], id2=p["id"], pos=[p["x"], p["y"]]))
    for i in range(len(vias)):
        for j in range(i + 1, len(vias)):
            a, b = vias[i], vias[j]
            if a["net"] == b["net"]:
                d = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
                if d < 0.2:
                    viol.append(dict(type="VV_DUP", gap=round(d, 2), net1=a["net"], net2=b["net"], layer=0,
                                     id1=a["id"], id2=b["id"], pos=[a["x"], a["y"]]))
                continue
            g = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) - a["outer_dia"] / 2 - b["outer_dia"] / 2
            if g < clr - 1e-6:
                viol.append(dict(type="VV", gap=round(g, 2), net1=a["net"], net2=b["net"], layer=0,
                                 id1=a["id"], id2=b["id"], pos=[a["x"], a["y"]]))
    for v in vias:
        for p, npad in zip(pads, norm_pads):
            if v["net"] == p["net"]:
                continue
            g = pad_dist_pt(p, npad, v["x"], v["y"]) - v["outer_dia"] / 2
            if g < clr - 1e-6:
                viol.append(dict(type="VP", gap=round(g, 2), net1=v["net"], net2=p["net"], layer=0,
                                 id1=v["id"], id2=p["id"], pos=[v["x"], v["y"]]))
    return viol


def cluster(viol):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for v in viol:
        find(v["id1"])
        find(v["id2"])
        union(v["id1"], v["id2"])
    groups = {}
    for v in viol:
        groups.setdefault(find(v["id1"]), []).append(v)
    return list(groups.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot")
    ap.add_argument("--clearance", type=float, default=DEFAULT_CLEARANCE_MIL, help="edge clearance in mil (conservative; JLC 0.152 mm ~= 5.984 mil)")
    ap.add_argument("--clusters", action="store_true")
    ap.add_argument("--top", type=int, default=60)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    snap = json.load(open(a.snapshot, encoding="utf-8"))
    viol = check(snap, a.clearance)
    if a.json:
        json.dump({"clearance": a.clearance, "count": len(viol), "violations": viol},
                  open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    from collections import Counter
    print("offline DRC (clearance=%.2f mil): %d violations" % (a.clearance, len(viol)))
    print("by type:", dict(Counter(v["type"] for v in viol)))
    if a.clusters and viol:
        cls = cluster(viol)
        print("clusters: %d" % len(cls))
        for i, g in enumerate(sorted(cls, key=lambda g: -len(g)), 1):
            nets = sorted({n for v in g for n in (v["net1"], v["net2"])})
            print("  C%d: %d viol nets=%s pos=%s" % (i, len(g), nets, [v["pos"] for v in g[:3]]))
    else:
        for v in viol[:a.top]:
            print("  %s gap=%.2f %s<->%s L%s pos=%s" % (v["type"], v["gap"], v["net1"], v["net2"], v["layer"], v["pos"]))


if __name__ == "__main__":
    main()


