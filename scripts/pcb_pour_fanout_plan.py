# -*- coding: utf-8 -*-
"""Stage 6 offline planner for 2/4-layer power/GND pours and compliant SMD fanout vias.

Input: snapshot JSON produced by ``scripts/export_pcb_snapshot.py``.

What it solves:
  1. Generates 20H-compliant inner-layer copper pours (L15 GND, L16 power,
     default pullback 36 mil >= 31.4 mil) and outer-layer GND pours (L1/L2,
     default pullback 16 mil), preserving board outline corner radius.
  2. Finds every SMD pad on plane nets (e.g. +3V3 on 4L, GND on 2L/4L) whose
     connected copper cluster does not yet reach a via or through-hole pad.
  3. Plans short octilinear (>= 135 deg) fanout tracks with adaptive widths
     (default 10 -> 8 -> 6 mil for 0.5 mm fine-pitch pins) and legal fanout vias
     (default 20/12 mil, free >= 0.30 mm drill, strictly >= 8.0 mil solder-mask
     bridge from ALL SMD pads including same-net, strictly inside the inner pour
     boundary), reusing a nearby same-net via when reachable within ~36 mil.
  4. Runs dual-gate offline verification (pcb_offline_drc + check_pcb_geom
     including 20H, via-SMD bridge, drill/annular, and angle invariants) before
     emitting a push-ready JS script for ``scripts/invoke_save.py``.

Usage:
  python scripts/pcb_pour_fanout_plan.py tmp/pcb_snapshot.json ^
      --out-plan tmp/stage6_plan.json ^
      --out-snapshot tmp/pcb_after_stage6.json ^
      --out-js tmp/push_stage6.js
"""
import argparse
from collections import defaultdict
import hashlib
import heapq
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import check_pcb_geom
import pcb_multilayer_router as router_mod
import pcb_offline_drc

POWER_NET_PRIORITY_RE = re.compile(
    r"(?i)^(\+?3v3|3\.3v|vcc_?3v3|vdd_?3v3|\+?vcc|\+?vdd|\+?5v|vcc_?5v)$"
)


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_copper_layer_count(snapshot):
    enabled = []
    for layer in snapshot.get("layers") or []:
        if not isinstance(layer, dict):
            continue
        if layer.get("type") == "SIGNAL" and int(layer.get("layerStatus", 1)) == 1:
            try:
                enabled.append(int(layer["id"]))
            except (TypeError, ValueError):
                pass
    if enabled:
        return 4 if any(lid >= 15 for lid in enabled) else 2
    for t in snapshot.get("tracks") or []:
        if int(t.get("layer", 1)) >= 15:
            return 4
    for p in snapshot.get("pours") or []:
        if int(p.get("layer", 1)) >= 15:
            return 4
    return 2


def detect_power_net(snapshot, gnd_net):
    counts = defaultdict(int)
    for p in snapshot.get("pads") or []:
        net = str(p.get("net") or "").strip()
        if not net or net == gnd_net:
            continue
        if POWER_NET_PRIORITY_RE.match(net):
            counts[net] += 1
    if not counts:
        return ""
    for preferred in ("+3V3", "3V3", "VCC_3V3", "3.3V", "VDD", "VCC"):
        if preferred in counts:
            return preferred
    return max(counts.items(), key=lambda kv: kv[1])[0]


def select_outline_raw_and_bbox(outlines):
    best_raw = None
    best_bb = None
    best_area = 0.0
    for item in outlines or []:
        raw_poly = item.get("polygon", item) if isinstance(item, dict) else item
        bb = check_pcb_geom.polygon_bbox(raw_poly)
        if bb is None:
            continue
        area = (bb[2] - bb[0]) * (bb[3] - bb[1])
        if area > best_area:
            best_area = area
            best_bb = bb
            best_raw = raw_poly
    return best_raw, best_bb


def build_inset_rect_polygon(raw_outline, bbox, pullback):
    """Build JLCEDA ['R', x0, y0, W, H, 0, R] polygon inset by `pullback` mil."""
    d = float(pullback)
    if (
        isinstance(raw_outline, list)
        and len(raw_outline) >= 5
        and isinstance(raw_outline[0], str)
        and raw_outline[0].strip().upper() == "R"
    ):
        x0 = float(raw_outline[1])
        y0 = float(raw_outline[2])
        w = float(raw_outline[3])
        h = float(raw_outline[4])
        rot = float(raw_outline[5]) if len(raw_outline) >= 6 else 0.0
        corner_r = float(raw_outline[6]) if len(raw_outline) >= 7 else 0.0
        if abs(rot) < 1e-3 and w > 2.0 * d + 10.0 and h > 2.0 * d + 10.0:
            return [
                "R",
                round(x0 + d, 2),
                round(y0 - d, 2),
                round(w - 2.0 * d, 2),
                round(h - 2.0 * d, 2),
                0,
                round(max(0.0, corner_r - d), 2),
            ]
    bxmin, bymin, bxmax, bymax = bbox
    pw = (bxmax - bxmin) - 2.0 * d
    ph = (bymax - bymin) - 2.0 * d
    if pw <= 10.0 or ph <= 10.0:
        raise ValueError(
            f"board outline too small for pullback {d} mil (board {bxmax - bxmin:.1f}x{bymax - bymin:.1f} mil)"
        )
    return [
        "R",
        round(bxmin + d, 2),
        round(bymax - d, 2),
        round(pw, 2),
        round(ph, 2),
        0,
        0,
    ]


def build_pours_spec(snapshot, layer_count, gnd_net, power_net, outer_pullback, inner_pullback):
    raw_outline, bbox = select_outline_raw_and_bbox(snapshot.get("outline") or [])
    if bbox is None:
        raise ValueError("snapshot has no valid board outline; cannot compute 20H-compliant pour polygons")
    outer_poly = build_inset_rect_polygon(raw_outline, bbox, outer_pullback)
    pours = []
    if layer_count >= 4:
        inner_poly = build_inset_rect_polygon(raw_outline, bbox, inner_pullback)
        if gnd_net:
            pours.append({
                "name": f"Inner1_{gnd_net}",
                "net": gnd_net,
                "layer": 15,
                "polygon": inner_poly,
                "fill_method": "solid",
                "preserve_silos": False,
                "priority": 0,
                "line_width": 10.0,
            })
        l16_net = power_net or gnd_net
        if l16_net:
            pours.append({
                "name": f"Inner2_{l16_net}",
                "net": l16_net,
                "layer": 16,
                "polygon": inner_poly,
                "fill_method": "solid",
                "preserve_silos": False,
                "priority": 0,
                "line_width": 10.0,
            })
        if gnd_net:
            pours.append({
                "name": f"Top_{gnd_net}",
                "net": gnd_net,
                "layer": 1,
                "polygon": outer_poly,
                "fill_method": "solid",
                "preserve_silos": False,
                "priority": 1,
                "line_width": 10.0,
            })
            pours.append({
                "name": f"Bot_{gnd_net}",
                "net": gnd_net,
                "layer": 2,
                "polygon": outer_poly,
                "fill_method": "solid",
                "preserve_silos": False,
                "priority": 1,
                "line_width": 10.0,
            })
    else:
        if gnd_net:
            pours.append({
                "name": f"Bot_{gnd_net}",
                "net": gnd_net,
                "layer": 2,
                "polygon": outer_poly,
                "fill_method": "solid",
                "preserve_silos": False,
                "priority": 0,
                "line_width": 10.0,
            })
            pours.append({
                "name": f"Top_{gnd_net}",
                "net": gnd_net,
                "layer": 1,
                "polygon": outer_poly,
                "fill_method": "solid",
                "preserve_silos": False,
                "priority": 1,
                "line_width": 10.0,
            })
    return pours, bbox


class _UnionFind:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def find_unconnected_smd_clusters(pads, norm_pads, tracks, vias, net, anchor_layers=()):
    """Return unconnected SMD pad clusters (grouped by existing same-net copper) for `net`.

    Each cluster is a list of indices into `pads` (all SMD pads in one copper island
    that has neither a via nor a through-hole pad nor a pad on `anchor_layers`).
    """
    pad_indices = [i for i, p in enumerate(pads) if p.get("net") == net]
    net_vias = [v for v in vias if v.get("net") == net]
    net_tracks = [t for t in tracks if t.get("net") == net]

    n_pads = len(pad_indices)
    n_vias = len(net_vias)
    n_tracks = len(net_tracks)
    total = n_pads + n_vias + n_tracks
    if n_pads == 0:
        return []

    uf = _UnionFind(total)
    tol = 1.6

    # Connect tracks to tracks (same layer, shared or touching endpoints)
    for i in range(n_tracks):
        t1 = net_tracks[i]
        l1 = int(t1["layer"])
        for j in range(i + 1, n_tracks):
            t2 = net_tracks[j]
            if int(t2["layer"]) != l1:
                continue
            d = check_pcb_geom.dist_seg_to_seg(t1, t2)
            if d <= max(tol, (float(t1.get("width", 8.0)) + float(t2.get("width", 8.0))) * 0.25):
                uf.union(n_pads + n_vias + i, n_pads + n_vias + j)

    # Connect vias to tracks and pads
    for vi, v in enumerate(net_vias):
        vx, vy = float(v["x"]), float(v["y"])
        vr = float(v.get("outer_dia", 24.0)) * 0.5
        v_node = n_pads + vi
        for ti, t in enumerate(net_tracks):
            d = check_pcb_geom.dist_point_to_seg(vx, vy, t["x1"], t["y1"], t["x2"], t["y2"])
            if d <= vr + float(t.get("width", 8.0)) * 0.5 + 0.5:
                uf.union(v_node, n_pads + n_vias + ti)
        for pi_local, pi_global in enumerate(pad_indices):
            npad = norm_pads[pi_global]
            if check_pcb_geom.dist_point_to_pad(vx, vy, npad) <= vr + 0.5:
                uf.union(v_node, pi_local)

    # Connect pads to tracks and overlapping pads
    for pi_local, pi_global in enumerate(pad_indices):
        npad = norm_pads[pi_global]
        p_layer = int(npad["layer"])
        for ti, t in enumerate(net_tracks):
            if npad["is_th"] or int(t["layer"]) == p_layer:
                d = check_pcb_geom.dist_seg_to_pad(t, npad)
                if d <= float(t.get("width", 8.0)) * 0.5 + 0.5:
                    uf.union(pi_local, n_pads + n_vias + ti)

    # Identify anchored components (have a via, a TH pad, or a pad already on anchor_layers)
    anchored_roots = set()
    for vi in range(n_vias):
        anchored_roots.add(uf.find(n_pads + vi))
    for pi_local, pi_global in enumerate(pad_indices):
        npad = norm_pads[pi_global]
        if npad["is_th"] or int(npad["layer"]) in anchor_layers:
            anchored_roots.add(uf.find(pi_local))

    clusters_by_root = defaultdict(list)
    for pi_local, pi_global in enumerate(pad_indices):
        npad = norm_pads[pi_global]
        if npad["is_th"] or int(npad["layer"]) in anchor_layers:
            continue
        root = uf.find(pi_local)
        if root not in anchored_roots:
            clusters_by_root[root].append(pi_global)

    # Deterministic order: sort clusters by top-leftmost pad coordinate
    clusters = list(clusters_by_root.values())
    clusters.sort(
        key=lambda cl: (
            min(int(pads[i].get("layer", 1)) for i in cl),
            round(min(float(pads[i]["x"]) for i in cl), 1),
            round(-max(float(pads[i]["y"]) for i in cl), 1),
        )
    )
    return clusters


def _rasterize_same_net_state(router, net, layer, blocked_layer, unconnected_pad_indices=None):
    """Build same-net track cells, vertex ray directions, and anchored target cells on `layer`."""
    same_cells = set()
    same_dirs = defaultdict(set)
    center_cells = set()
    reuse_via_cells = set()
    snap_tol = router.step * 0.5 + 1e-6
    unconn_set = set(unconnected_pad_indices or ())

    for pi, p in enumerate(router.pads):
        if p.get("net") != net:
            continue
        for L, ix in router.pad_center_cells(p, [layer], {layer: blocked_layer}):
            center_cells.add(ix)
            if int(p.get("layer", 1)) == 12 or pi not in unconn_set:
                reuse_via_cells.add(ix)

    for v in router.vias:
        if v.get("net") != net:
            continue
        gx, gy = router.to_grid(v["x"], v["y"])
        if 0 <= gx < router.GW and 0 <= gy < router.GH:
            ix = gy * router.GW + gx
            center_cells.add(ix)
            reuse_via_cells.add(ix)

    for t in router.tracks:
        if t.get("net") != net or int(t.get("layer", 0)) != layer:
            continue
        x1, y1, x2, y2 = float(t["x1"]), float(t["y1"]), float(t["x2"]), float(t["y2"])
        d_fwd = router_mod.oct_dir_of_vec(x2 - x1, y2 - y1)
        if d_fwd is None:
            continue
        d_rev = (d_fwd + 4) % 8
        gx1, gy1 = router.to_grid(x1, y1)
        gx2, gy2 = router.to_grid(x2, y2)
        if 0 <= gx1 < router.GW and 0 <= gy1 < router.GH:
            wx1, wy1 = router.to_xy(gx1, gy1)
            if math.hypot(wx1 - x1, wy1 - y1) <= snap_tol:
                same_dirs[gy1 * router.GW + gx1].add(d_fwd)
        if 0 <= gx2 < router.GW and 0 <= gy2 < router.GH:
            wx2, wy2 = router.to_xy(gx2, gy2)
            if math.hypot(wx2 - x2, wy2 - y2) <= snap_tol:
                same_dirs[gy2 * router.GW + gx2].add(d_rev)
        steps = max(1, int(math.hypot(x2 - x1, y2 - y1) / router.step))
        prev_ix = None
        for k in range(steps + 1):
            xx = x1 + (x2 - x1) * k / steps
            yy = y1 + (y2 - y1) * k / steps
            gx, gy = router.to_grid(xx, yy)
            if 0 <= gx < router.GW and 0 <= gy < router.GH:
                ix = gy * router.GW + gx
                same_cells.add(ix)
                if prev_ix is not None and prev_ix != ix:
                    ddx = (ix % router.GW) - (prev_ix % router.GW)
                    ddy = (ix // router.GW) - (prev_ix // router.GW)
                    step_d = router_mod.DIR_MAP.get((ddx, ddy))
                    if step_d is not None:
                        same_dirs[prev_ix].add(step_d)
                        same_dirs[ix].add((step_d + 4) % 8)
                prev_ix = ix

    return same_cells, same_dirs, center_cells, reuse_via_cells


def _dijkstra_fanout_single_layer(
    router,
    layer,
    start_cells,
    blocked_layer,
    new_via_ok,
    reuse_via_cells,
    same_cells,
    same_dirs,
    center_cells,
    max_cost,
    new_via_penalty,
    max_exp=300000,
):
    """Single-layer octilinear Dijkstra from cluster SMD pad centers to nearest legal via."""
    GW, CELLS = router.GW, router.CELLS
    STATE_DIRS = router_mod.STATE_DIRS
    NO_DIR = router_mod.NO_DIR
    DIRS = router_mod.DIRS

    dist = {}
    parent = {}
    pq = []

    for sc in start_cells:
        if sc in reuse_via_cells:
            return None, parent, "already_on_via"
        sid0 = sc * STATE_DIRS + NO_DIR
        dist[sid0] = 0
        parent[sid0] = -1
        heapq.heappush(pq, (0, sid0))

    best_goal = None  # (effective_cost, kind, sid)
    exp = 0
    heappush, heappop = heapq.heappush, heapq.heappop

    while pq and exp < max_exp:
        g, sid = heappop(pq)
        if best_goal is not None and g >= best_goal[0]:
            break
        if g > max_cost:
            break
        if g > dist.get(sid, 1 << 30):
            continue
        exp += 1
        ix, dir_idx = divmod(sid, STATE_DIRS)

        # Check goal 1: landing on an existing same-net via / TH pad center
        if dir_idx != NO_DIR and ix in reuse_via_cells:
            if best_goal is None or g < best_goal[0]:
                best_goal = (g, "reuse_via", sid)
            continue

        # Check goal 2: dropping a new legal via at a clean non-track cell
        if dir_idx != NO_DIR and new_via_ok[ix] and ix not in same_cells and ix not in center_cells:
            eff = g + new_via_penalty
            if best_goal is None or eff < best_goal[0]:
                best_goal = (eff, "new_via", sid)

        gy, gx = divmod(ix, GW)
        cur_existing = same_dirs.get(ix, ())
        cur_is_center = ix in center_cells

        for ndir, (dx, dy) in enumerate(DIRS):
            if dir_idx != NO_DIR:
                diff = abs(((ndir - dir_idx + 4) % 8) - 4)
                if diff > 1:
                    continue
            elif not router_mod.can_add_ray_at_cell(ndir, cur_existing, cur_is_center):
                continue

            nx, ny = gx + dx, gy + dy
            if nx < 0 or nx >= GW or ny < 0 or ny >= router.GH:
                continue
            nix = ny * GW + nx
            if blocked_layer[nix]:
                continue
            if dx and dy:
                c1, c2 = gy * GW + nx, ny * GW + gx
                if blocked_layer[c1] or blocked_layer[c2]:
                    continue
                if c1 in same_cells and c2 in same_cells:
                    continue

            if nix in same_cells:
                # Only allow entering an existing same-net cell cleanly (preferably a reuse via)
                opp = (ndir + 4) % 8
                if not router_mod.can_add_ray_at_cell(opp, same_dirs.get(nix, ()), nix in center_cells):
                    continue
                if nix not in reuse_via_cells:
                    continue

            step_cost = 10 if (dx == 0 or dy == 0) else 14
            # Discourage 45-deg diagonal exit directly out of a pad center (RT-32)
            if dx and dy and ((dir_idx == NO_DIR and cur_is_center) or nix in center_cells):
                step_cost += 80
            if dir_idx != NO_DIR and ndir != dir_idx:
                step_cost += 2

            ng = g + step_cost
            if ng > max_cost:
                continue
            if best_goal is not None and ng >= best_goal[0]:
                continue
            nid = nix * STATE_DIRS + ndir
            if ng < dist.get(nid, 1 << 30):
                dist[nid] = ng
                parent[nid] = sid
                heappush(pq, (ng, nid))

    return best_goal, parent, None


def _reconstruct_single_layer_tracks(router, net, layer, width, goal_sid, parent):
    STATE_DIRS = router_mod.STATE_DIRS
    GW = router.GW
    cells = []
    cur = goal_sid
    while cur != -1:
        cells.append(cur // STATE_DIRS)
        cur = parent.get(cur, -1)
    cells.reverse()
    pts = [router.to_xy(ix % GW, ix // GW) for ix in cells]
    simp = [pts[0]]
    for i in range(1, len(pts) - 1):
        ax, ay = simp[-1]
        bx, by = pts[i]
        cx, cy = pts[i + 1]
        if (bx - ax) * (cy - by) != (by - ay) * (cx - bx):
            simp.append((bx, by))
    if len(pts) > 1:
        simp.append(pts[-1])
    tracks = []
    for a, b in zip(simp, simp[1:]):
        if a != b:
            tracks.append({
                "net": net,
                "layer": layer,
                "sx": a[0],
                "sy": a[1],
                "ex": b[0],
                "ey": b[1],
                "w": width,
            })
    step_records = []
    for ix0, ix1 in zip(cells, cells[1:]):
        dx = (ix1 % GW) - (ix0 % GW)
        dy = (ix1 // GW) - (ix0 // GW)
        d_idx = router_mod.DIR_MAP.get((dx, dy))
        if d_idx is not None:
            step_records.append((ix0, ix1, d_idx))
    return tracks, cells, step_records


def plan_plane_fanouts(
    router,
    target_nets,
    widths,
    via_hole,
    via_dia,
    inner_pour_bbox,
    outer_pour_bbox,
    layer_count,
    gnd_net,
    max_stub_mil=220.0,
    share_via_radius=36.0,
):
    """Plan compliant fanout vias & short octilinear stubs for unconnected SMD clusters."""
    add_lines = []
    add_vias = []
    unconnected_reports = []
    stats = {}

    vr = via_dia * 0.5
    new_via_penalty = int(round((share_via_radius / router.step) * 10.0))
    max_cost = int(round((max_stub_mil / router.step) * 10.0)) + 100

    for net in target_nets:
        # On 2L boards, L2 is the main GND pour so only L1 SMD pads strictly need vias;
        # on 4L boards, both L1 and L2 SMD pads fan out to L15/L16.
        anchor_layers = (2,) if (layer_count == 2 and net == gnd_net) else ()
        clusters = find_unconnected_smd_clusters(
            router.pads, router.norm_pads, router.tracks, router.vias, net, anchor_layers=anchor_layers
        )
        net_stat = {
            "clusters_total": len(clusters),
            "clusters_fanned_out": 0,
            "vias_added": 0,
            "vias_reused": 0,
            "tracks_added": 0,
            "failed_clusters": 0,
        }
        stats[net] = net_stat
        if not clusters:
            continue

        # Target pour box that new vias must stay inside
        pour_bb = inner_pour_bbox if layer_count >= 4 else outer_pour_bbox
        vxmin = pour_bb[0] + vr + 2.0
        vymin = pour_bb[1] + vr + 2.0
        vxmax = pour_bb[2] - vr - 2.0
        vymax = pour_bb[3] - vr - 2.0

        unconn_all = {pi for cl in clusters for pi in cl}
        # Group clusters by layer so we reuse obstacle maps per (layer, width)
        by_layer = defaultdict(list)
        for cl in clusters:
            cl_layer = int(router.pads[cl[0]].get("layer", 1))
            by_layer[cl_layer].append(cl)

        for layer, layer_clusters in by_layer.items():
            # Cache obstacle maps per width for this (net, layer)
            maps_by_width = {}
            same_cells_base = None
            same_dirs_base = None
            center_cells_base = None
            reuse_via_cells_base = None

            def get_maps(width):
                nonlocal same_cells_base, same_dirs_base, center_cells_base, reuse_via_cells_base
                if width not in maps_by_width:
                    blocked, via_ok = router.build_maps(net, width, [layer], via_dia, via_hole)
                    blk_L = blocked[layer]
                    new_vok = bytearray(via_ok)
                    # Constrain new vias strictly inside the target pour rectangle
                    for gy in range(router.GH):
                        yy = router.y0 - gy * router.step
                        row = gy * router.GW
                        if yy < vymin or yy > vymax:
                            new_vok[row:row + router.GW] = b"\x00" * router.GW
                        else:
                            for gx in range(router.GW):
                                xx = router.x0 + gx * router.step
                                if xx < vxmin or xx > vxmax:
                                    new_vok[row + gx] = 0
                    # Forbid dropping a new via too close to ANY existing via (enforce >= 0.30 mm hole-to-hole wall!)
                    h2h_min = check_pcb_geom.HOLE_TO_HOLE_MIN_MIL + 0.5
                    for v in router.vias:
                        v_drill = float(v.get("drill_dia", v.get("hole", via_hole)) or via_hole)
                        v_min_center = max(via_dia + 2.0, (via_hole + v_drill) * 0.5 + h2h_min)
                        _clear_disc(router, new_vok, float(v["x"]), float(v["y"]), v_min_center)
                    for npad in router.norm_pads:
                        if npad["is_th"] and npad.get("hole_dia", 0.0) > 0.0:
                            p_min_center = (via_hole + float(npad["hole_dia"])) * 0.5 + h2h_min
                            _clear_disc(router, new_vok, npad["x"], npad["y"], p_min_center)
                    for t in router.tracks:
                        if t.get("net") == net and int(t.get("layer", 0)) == layer:
                            _clear_seg(router, new_vok, t["x1"], t["y1"], t["x2"], t["y2"], vr + float(t.get("width", 8.0)) * 0.5 + 1.5)
                    maps_by_width[width] = (blk_L, new_vok)
                    if same_cells_base is None:
                        same_cells_base, same_dirs_base, center_cells_base, reuse_via_cells_base = (
                            _rasterize_same_net_state(router, net, layer, blk_L, unconnected_pad_indices=unconn_all)
                        )
                return maps_by_width[width]

            for cl in layer_clusters:
                chosen = None
                for width in widths:
                    blk_L, new_vok = get_maps(width)
                    start_cells = []
                    for pi in cl:
                        for _, ix in router.pad_center_cells(router.pads[pi], [layer], {layer: blk_L}):
                            if ix not in start_cells:
                                start_cells.append(ix)
                    if not start_cells:
                        continue
                    goal, parent, special = _dijkstra_fanout_single_layer(
                        router=router,
                        layer=layer,
                        start_cells=start_cells,
                        blocked_layer=blk_L,
                        new_via_ok=new_vok,
                        reuse_via_cells=reuse_via_cells_base,
                        same_cells=same_cells_base,
                        same_dirs=same_dirs_base,
                        center_cells=center_cells_base,
                        max_cost=max_cost,
                        new_via_penalty=new_via_penalty,
                    )
                    if special == "already_on_via":
                        chosen = ("already_on_via", width, None, None)
                        break
                    if goal is not None:
                        chosen = (goal, width, parent, blk_L)
                        break

                if chosen is None:
                    net_stat["failed_clusters"] += 1
                    p0 = router.pads[cl[0]]
                    des = p0.get("d") or router.pad_owner.get(p0.get("id"), "?")
                    blockers = router.find_nearby_blocking_nets(p0, net, [layer], radius=90.0)
                    unconnected_reports.append({
                        "net": net,
                        "layer": layer,
                        "pads": [
                            f"{router.pads[pi].get('d') or router.pad_owner.get(router.pads[pi].get('id'), '?')}.{router.pads[pi].get('pad_number', '?')}"
                            for pi in cl
                        ],
                        "x": round(float(p0["x"]), 2),
                        "y": round(float(p0["y"]), 2),
                        "nearby_blocking_nets": blockers,
                    })
                    continue

                if chosen[0] == "already_on_via":
                    net_stat["clusters_fanned_out"] += 1
                    net_stat["vias_reused"] += 1
                    continue

                goal, width, parent, _ = chosen
                _, kind, goal_sid = goal
                tracks, path_cells, step_records = _reconstruct_single_layer_tracks(
                    router, net, layer, width, goal_sid, parent
                )
                end_ix = path_cells[-1]
                vx, vy = router.to_xy(end_ix % router.GW, end_ix // router.GW)

                if kind == "new_via":
                    via_obj = {"net": net, "x": vx, "y": vy, "hole": via_hole, "dia": via_dia}
                    add_vias.append(via_obj)
                    router.vias.append({
                        "id": "NEWV",
                        "net": net,
                        "x": vx,
                        "y": vy,
                        "outer_dia": via_dia,
                        "drill_dia": via_hole,
                    })
                    net_stat["vias_added"] += 1
                    center_cells_base.add(end_ix)
                    reuse_via_cells_base.add(end_ix)
                    h2h_rad = max(via_dia + 2.0, via_hole + check_pcb_geom.HOLE_TO_HOLE_MIN_MIL + 0.5)
                    for _, (_, nvok) in maps_by_width.items():
                        _clear_disc(router, nvok, vx, vy, h2h_rad)
                else:
                    net_stat["vias_reused"] += 1

                for t in tracks:
                    add_lines.append(t)
                    router.tracks.append({
                        "id": "NEW",
                        "net": net,
                        "layer": layer,
                        "x1": t["sx"],
                        "y1": t["sy"],
                        "x2": t["ex"],
                        "y2": t["ey"],
                        "width": t["w"],
                    })
                    for _, (_, nvok) in maps_by_width.items():
                        _clear_seg(router, nvok, t["sx"], t["sy"], t["ex"], t["ey"], vr + width * 0.5 + 1.5)
                net_stat["tracks_added"] += len(tracks)
                net_stat["clusters_fanned_out"] += 1

                for ix0, ix1, d_idx in step_records:
                    same_cells_base.add(ix0)
                    same_cells_base.add(ix1)
                    same_dirs_base[ix0].add(d_idx)
                    same_dirs_base[ix1].add((d_idx + 4) % 8)
                # Newly anchored cluster pads can now also serve as same-layer anchors for nearby pads
                for pi in cl:
                    for _, pix in router.pad_center_cells(router.pads[pi], [layer], {layer: maps_by_width[width][0]}):
                        reuse_via_cells_base.add(pix)

    return add_lines, add_vias, stats, unconnected_reports


def _clear_disc(router, arr, x, y, r):
    st = router.step
    GW, GH = router.GW, router.GH
    r2 = r * r
    gx0 = max(0, int((x - r - router.x0) / st))
    gx1 = min(GW - 1, int((x + r - router.x0) / st) + 1)
    gy0 = max(0, int((-(y + r) + router.y0) / st))
    gy1 = min(GH - 1, int((-(y - r) + router.y0) / st) + 1)
    for gy in range(gy0, gy1 + 1):
        yy = router.y0 - gy * st
        row = gy * GW
        for gx in range(gx0, gx1 + 1):
            xx = router.x0 + gx * st
            if (xx - x) ** 2 + (yy - y) ** 2 <= r2:
                arr[row + gx] = 0


def _clear_seg(router, arr, sx, sy, ex, ey, r):
    st = router.step
    GW, GH = router.GW, router.GH
    dx, dy = ex - sx, ey - sy
    l2 = dx * dx + dy * dy
    r2 = r * r
    gx0 = max(0, int((min(sx, ex) - r - router.x0) / st))
    gx1 = min(GW - 1, int((max(sx, ex) + r - router.x0) / st) + 1)
    gy0 = max(0, int((-(max(sy, ey) + r) + router.y0) / st))
    gy1 = min(GH - 1, int((-(min(sy, ey) - r) + router.y0) / st) + 1)
    for gy in range(gy0, gy1 + 1):
        yy = router.y0 - gy * st
        row = gy * GW
        for gx in range(gx0, gx1 + 1):
            xx = router.x0 + gx * st
            if l2 == 0.0:
                t = 0.0
            else:
                t = ((xx - sx) * dx + (yy - sy) * dy) / l2
                t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
            if (xx - (sx + t * dx)) ** 2 + (yy - (sy + t * dy)) ** 2 <= r2:
                arr[row + gx] = 0


def _drc_key(v):
    pos = v.get("pos") or [0.0, 0.0]
    return (
        v["type"],
        round(v["gap"], 1),
        str(v["net1"]),
        str(v["net2"]),
        int(v.get("layer", 0)),
        round(pos[0], 1),
        round(pos[1], 1),
    )


def emit_stage6_js(pcb_uuid, del_pour_ids, add_vias, add_lines, add_pours):
    js = "const out={delPour:0,addV:0,addL:0,addPour:0,rebuilt:false,saved:false};\n"
    js += "const PCB_UUID=" + json.dumps(pcb_uuid or "") + ";\n"
    js += "const delPourIds=" + json.dumps(del_pour_ids) + ";\n"
    js += "const addVias=" + json.dumps(add_vias, ensure_ascii=False) + ";\n"
    js += "const addLines=" + json.dumps(add_lines, ensure_ascii=False) + ";\n"
    js += "const addPours=" + json.dumps(add_pours, ensure_ascii=False) + ";\n"
    js += """const pcbTab = await eda.dmt_EditorControl.openDocument(PCB_UUID);
await new Promise(r => setTimeout(r, 700));
await eda.dmt_EditorControl.activateDocument(pcbTab);
for (const id of delPourIds) {
  try { await eda.pcb_PrimitivePour.delete(id); out.delPour++; } catch (e) {}
}
if (delPourIds.length) {
  await new Promise(r => setTimeout(r, 600));
}
for (const v of addVias) {
  const r = await eda.pcb_PrimitiveVia.create(v.net, v.x, v.y, v.hole, v.dia);
  if (r) out.addV++;
}
for (const t of addLines) {
  const r = await eda.pcb_PrimitiveLine.create(t.net, t.layer, t.sx, t.sy, t.ex, t.ey, t.w, false);
  if (r) out.addL++;
}
for (const p of addPours) {
  const poly = eda.pcb_MathPolygon.createPolygon(p.polygon);
  const r = await eda.pcb_PrimitivePour.create(
    p.net,
    p.layer,
    poly,
    p.fill_method || 'solid',
    Boolean(p.preserve_silos),
    p.name || '',
    p.priority,
    p.line_width || 10,
    false
  );
  if (r) out.addPour++;
}
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
out.rebuilt = true;
await new Promise(r => setTimeout(r, 1200));
out.saved = await eda.pcb_Document.save();
return out;
"""
    return js


def main():
    ap = argparse.ArgumentParser(description="Stage 6 offline planner for 2/4-layer pours and compliant SMD fanout vias")
    ap.add_argument("snapshot", help="PCB snapshot JSON exported by scripts/export_pcb_snapshot.py")
    ap.add_argument("--layers", default="auto", choices=["auto", "2", "4"], help="copper layer count (default: auto)")
    ap.add_argument("--gnd-net", default="GND", help="ground plane net name (default: GND)")
    ap.add_argument("--power-net", default="auto", help="4-layer inner power plane net (default: auto; '' disables)")
    ap.add_argument("--extra-plane-nets", default="", help="comma-separated additional nets to fan out")
    ap.add_argument("--widths", default="10,8,6", help="adaptive fanout track widths in mil, tried in order (default: 10,8,6)")
    ap.add_argument("--hole", type=float, default=12.0, help="fanout via drill diameter in mil (default: 12.0)")
    ap.add_argument("--dia", type=float, default=20.0, help="fanout via outer diameter in mil (default: 20.0)")
    ap.add_argument("--clearance", type=float, default=6.5, help="fanout planning clearance in mil (default: 6.5)")
    ap.add_argument("--drc-clearance", type=float, default=6.0, help="offline DRC verification clearance in mil (default: 6.0)")
    ap.add_argument("--via-smd-min", type=float, default=check_pcb_geom.VIA_SMD_MIN_MIL, help="min via-to-SMD bridge in mil (default: 8.0)")
    ap.add_argument("--outer-pullback", type=float, default=16.0, help="outer L1/L2 pour pullback from board edge in mil (default: 16.0)")
    ap.add_argument("--inner-pullback", type=float, default=36.0, help="inner L15/L16 20H pour pullback in mil (default: 36.0 >= 31.4)")
    ap.add_argument("--max-stub", type=float, default=220.0, help="max fanout stub length in mil (default: 220.0)")
    ap.add_argument("--share-via-radius", type=float, default=36.0, help="prefer reusing existing same-net via within this distance in mil (default: 36.0)")
    ap.add_argument("--step", type=float, default=2.0, help="grid step in mil (default: 2.0)")
    ap.add_argument("--no-pours", action="store_true", help="skip generating copper pours")
    ap.add_argument("--no-fanout", action="store_true", help="skip generating SMD fanout vias/tracks")
    ap.add_argument("--keep-existing-pours", action="store_true", help="do not delete existing pours on target layers")
    ap.add_argument("--allow-micro-via", action="store_true", help="allow <0.30 mm paid micro-vias")
    ap.add_argument("--pcb-uuid", default=None, help="target PCB document UUID (defaults to snapshot board.uuid)")
    ap.add_argument("--out-plan", default=None, help="write Stage 6 JSON plan")
    ap.add_argument("--out-snapshot", default=None, help="write updated snapshot JSON")
    ap.add_argument("--out-js", default=None, help="write EDA push JS script")
    ap.add_argument("--allow-regressions", action="store_true", help="write --out-js even if dual-gate detects regressions")
    args = ap.parse_args()

    # Validate via dimensions up front
    router_mod.validate_routing_target(
        args.gnd_net or "GND",
        width=16.0,
        hole=args.hole,
        dia=args.dia,
        allow_critical=True,
        allow_micro_via=args.allow_micro_via,
    )

    widths = [float(x.strip()) for x in args.widths.split(",") if x.strip()]
    if not widths:
        raise SystemExit("error: --widths must contain at least one positive number")

    snap_sha = _file_sha256(args.snapshot)
    with open(args.snapshot, encoding="utf-8") as fh:
        snap = json.load(fh)

    layer_count = detect_copper_layer_count(snap) if args.layers == "auto" else int(args.layers)
    gnd_net = args.gnd_net.strip()
    if args.power_net == "auto":
        power_net = detect_power_net(snap, gnd_net) if layer_count >= 4 else ""
    else:
        power_net = args.power_net.strip()

    pcb_uuid = args.pcb_uuid or (snap.get("board") or {}).get("uuid")
    if args.out_js and not pcb_uuid:
        raise SystemExit("error: --pcb-uuid is required when snapshot has no board.uuid")

    if layer_count >= 4 and args.inner_pullback < check_pcb_geom.POUR_20H_MIN_MIL:
        raise SystemExit(
            f"error: --inner-pullback {args.inner_pullback} mil < 20H floor {check_pcb_geom.POUR_20H_MIN_MIL} mil"
        )

    pours_spec, board_bbox = build_pours_spec(
        snap, layer_count, gnd_net, power_net, args.outer_pullback, args.inner_pullback
    )
    add_pours = [] if args.no_pours else pours_spec

    inner_pour_bbox = (
        board_bbox[0] + args.inner_pullback,
        board_bbox[1] + args.inner_pullback,
        board_bbox[2] - args.inner_pullback,
        board_bbox[3] - args.inner_pullback,
    )
    outer_pour_bbox = (
        board_bbox[0] + args.outer_pullback,
        board_bbox[1] + args.outer_pullback,
        board_bbox[2] - args.outer_pullback,
        board_bbox[3] - args.outer_pullback,
    )

    # Order: fan out power_net first (4L L16 has no outer pour), then gnd_net, then extras
    target_nets = []
    if layer_count >= 4 and power_net:
        target_nets.append(power_net)
    if gnd_net and gnd_net not in target_nets:
        target_nets.append(gnd_net)
    for extra in (x.strip() for x in args.extra_plane_nets.split(",") if x.strip()):
        if extra not in target_nets:
            target_nets.append(extra)

    add_lines, add_vias, stats, unconnected_reports = [], [], {}, []
    if not args.no_fanout and target_nets:
        router = router_mod.Router(
            snap,
            step=args.step,
            clearance=args.clearance,
            margin=args.outer_pullback,
            via_smd_min=args.via_smd_min,
        )
        add_lines, add_vias, stats, unconnected_reports = plan_plane_fanouts(
            router=router,
            target_nets=target_nets,
            widths=widths,
            via_hole=args.hole,
            via_dia=args.dia,
            inner_pour_bbox=inner_pour_bbox,
            outer_pour_bbox=outer_pour_bbox,
            layer_count=layer_count,
            gnd_net=gnd_net,
            max_stub_mil=args.max_stub,
            share_via_radius=args.share_via_radius,
        )

    target_pour_layers = {p["layer"] for p in add_pours}
    del_pour_ids = []
    kept_pours = []
    for existing in snap.get("pours") or []:
        if not args.keep_existing_pours and existing.get("layer") in target_pour_layers and existing.get("id"):
            del_pour_ids.append(existing["id"])
        else:
            kept_pours.append(dict(existing))

    new_snap = dict(snap)
    new_snap["tracks"] = [dict(t) for t in snap.get("tracks") or []] + [
        {
            "id": "NEW",
            "net": t["net"],
            "layer": t["layer"],
            "x1": t["sx"],
            "y1": t["sy"],
            "x2": t["ex"],
            "y2": t["ey"],
            "width": t["w"],
        }
        for t in add_lines
    ]
    new_snap["vias"] = [dict(v) for v in snap.get("vias") or []] + [
        {
            "id": "NEWV",
            "net": v["net"],
            "x": v["x"],
            "y": v["y"],
            "outer_dia": v["dia"],
            "drill_dia": v["hole"],
        }
        for v in add_vias
    ]
    new_snap["pours"] = kept_pours + [
        {
            "id": "NEWPOUR",
            "name": p["name"],
            "net": p["net"],
            "layer": p["layer"],
            "polygon": p["polygon"],
            "line_width": p["line_width"],
            "pour_fill_method": p["fill_method"],
            "fill_count": 1,
        }
        for p in add_pours
    ]

    if args.out_snapshot:
        with open(args.out_snapshot, "w", encoding="utf-8") as fh:
            json.dump(new_snap, fh, ensure_ascii=False, indent=1)

    # Dual-gate offline verification
    before_drc = pcb_offline_drc.check(snap, args.drc_clearance)
    after_drc = pcb_offline_drc.check(new_snap, args.drc_clearance)
    sb, sa = {_drc_key(v) for v in before_drc}, {_drc_key(v) for v in after_drc}
    intro_drc = sorted(sa - sb)

    eff_drill_min = 0.0 if args.allow_micro_via else check_pcb_geom.VIA_DRILL_MIN_MIL
    eff_annular_min = 4.0 if args.allow_micro_via else check_pcb_geom.VIA_ANNULAR_DIFF_MIN_MIL
    g_before = check_pcb_geom.check_pcb_geometry(
        snap,
        via_smd_min=args.via_smd_min,
        min_clearance=max(args.drc_clearance, check_pcb_geom.FINAL_CLEARANCE_MIL),
        pour_20h_min=check_pcb_geom.POUR_20H_MIN_MIL,
        via_drill_min=eff_drill_min,
        via_annular_min=eff_annular_min,
    )
    g_after = check_pcb_geom.check_pcb_geometry(
        new_snap,
        via_smd_min=args.via_smd_min,
        min_clearance=max(args.drc_clearance, check_pcb_geom.FINAL_CLEARANCE_MIL),
        pour_20h_min=check_pcb_geom.POUR_20H_MIN_MIL,
        via_drill_min=eff_drill_min,
        via_annular_min=eff_annular_min,
    )
    sb_g, sa_g = g_before["summary"], g_after["summary"]
    before_err_set = set(g_before["errors"])
    new_geom_errs = [ge for ge in g_after["errors"] if ge not in before_err_set]
    geom_regressed = (
        sa_g["total_errors"] > sb_g["total_errors"]
        or sa_g["pour_20h_violations"] > 0
        or bool(new_geom_errs)
    )

    print(
        f"stage6 plan: layers={layer_count} gnd={gnd_net or '-'} power={power_net or '-'} "
        f"pours={len(add_pours)} del_pours={len(del_pour_ids)} add_vias={len(add_vias)} add_lines={len(add_lines)}"
    )
    for net_name, st in stats.items():
        print(
            f"  net {net_name}: clusters={st['clusters_total']} fanned_out={st['clusters_fanned_out']} "
            f"new_vias={st['vias_added']} reused_vias={st['vias_reused']} tracks={st['tracks_added']} "
            f"failed={st['failed_clusters']}"
        )
    if unconnected_reports:
        print(f"  WARN: {len(unconnected_reports)} cluster(s) could not find a legal fanout slot:")
        for item in unconnected_reports:
            print(
                f"    - {item['net']} L{item['layer']} {item['pads']} at ({item['x']}, {item['y']}) "
                f"nearby_blocking_nets={item['nearby_blocking_nets']}"
            )
    print(
        f"offline violations: before={len(before_drc)} after={len(after_drc)} introduced={len(intro_drc)}"
    )
    for k in intro_drc[:20]:
        print("  +", k)
    print(
        "geom check: before=%d -> after=%d (90deg=%d acute=%d non_oct=%d via_smd=%d drill=%d ann=%d h2h=%d clr=%d pour20h=%d)"
        % (
            sb_g["total_errors"], sa_g["total_errors"],
            sa_g["right_angles_85_95"], sa_g["acute_angles_lt_85"], sa_g["non_oct"],
            sa_g["via_smd_violations"], sa_g["via_drill_violations"], sa_g["via_annular_violations"],
            sa_g["hole_to_hole_violations"], sa_g["clearance_violations"], sa_g["pour_20h_violations"],
        )
    )

    plan_doc = {
        "schema": "jlceda-stage6-pour-fanout-v1",
        "source_snapshot_sha256": snap_sha,
        "layer_count": layer_count,
        "gnd_net": gnd_net,
        "power_net": power_net,
        "del_pour_ids": del_pour_ids,
        "add_pours": add_pours,
        "add_vias": add_vias,
        "add_lines": add_lines,
        "stats": stats,
        "unconnected_clusters": unconnected_reports,
        "verification": {
            "introduced_drc": len(intro_drc),
            "new_geom_errors": len(new_geom_errs),
            "pour_20h_violations": sa_g["pour_20h_violations"],
        },
    }
    if args.out_plan:
        with open(args.out_plan, "w", encoding="utf-8") as fh:
            json.dump(plan_doc, fh, ensure_ascii=False, indent=2)

    if (intro_drc or geom_regressed) and not args.allow_regressions:
        for ge in new_geom_errs[:25]:
            print("  +GEOM:", ge)
        raise SystemExit(
            f"BLOCKED: Stage 6 plan introduced regressions (introduced_drc={len(intro_drc)}, "
            f"new_geom_errors={len(new_geom_errs)}, pour_20h={sa_g['pour_20h_violations']})"
        )

    if args.out_js:
        js = emit_stage6_js(pcb_uuid, del_pour_ids, add_vias, add_lines, add_pours)
        with open(args.out_js, "w", encoding="utf-8") as fh:
            fh.write(js)
        print("wrote", args.out_js)


if __name__ == "__main__":
    main()
