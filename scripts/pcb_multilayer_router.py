# -*- coding: utf-8 -*-
"""Multi-terminal / single-pad multi-layer A* router for LCEDA Pro snapshots.

Input: snapshot JSON produced by scripts/export_pcb_snapshot.py.

Two modes:
  net : rip up the listed ordinary signal nets and re-route all their pads into one tree.
        --nets "PA8:8:1,2:12:24;PB15:8:1,2:12:24"
        (name:track_width:layers:via_hole:via_dia, semicolon separated; nets
         routed in the given order, earlier nets are obstacles for later ones)
  pad : connect ONE pad to the rest of its existing net.
        --net PA6 --pad U1.16 --width 8 --layers 1,2 --hole 12 --dia 24
        optional --exclude-via x,y (ignore that same-net via in the target tree)

Safety & DFM guardrails:
  - Defaults to outer layers (1,2) and JLCPCB free standard via 24/12 mil
    (0.6/0.3 mm, hole=12, dia=24) to avoid inner power-plane fragmentation
    and <0.3mm small-drill surcharges (--allow-micro-via overrides hole<11.8).
    Supports any even-layer stack: inner signal layers are allowed via explicit
    --layers/--nets ids; inner layers cost more, and layers named as planes
    (GND/PWR/VCC/VDD/...) cost the most so power/ground planes stay intact.
  - Blocks crystal nets (OSC*/XTAL*/PC14/PC15), differential pairs
    (USB_DP/DM, CANH/L, RS485*), and thin (<15 mil) main power rails by default
    (--allow-critical-nets overrides).
  - Enforces >= 8.0 mil via-to-SMD solder-mask bridge on ALL SMD pads
    (including same-net pads: zero unplugged Via-in-Pad!).
  - Enforces strict >= 135-degree octilinear turns AND >= 135-degree multi-branch
    joins (branches only split >=3 ways at round pad/via centers, eliminating
    90-degree T-junctions and 45-degree acute acid traps).
"""
import argparse
import array
from collections import defaultdict
import hashlib
import heapq
import json
import math
import os
import re
import sys


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import check_pcb_geom

DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
DIR_MAP = {d: i for i, d in enumerate(DIRS)}
NO_DIR = len(DIRS)
STATE_DIRS = len(DIRS) + 1

CRITICAL_CRYSTAL_RE = re.compile(
    r"(?i)(^|_)(osc(in|out|32)?|xtal\d*|xin|xout|hse|lse|rtc_?xtal)($|_|\d)|^pc1[45]($|_)"
)
CRITICAL_DIFF_RE = re.compile(
    r"(?i)(usb_?d[pm+\-]|^d[pm+\-]$|(^|_)(dp|dm)($|_)|can\d*_?[hl]|rs485_?[ab+\-]|485_?[ab+\-]|eth_?[tr]x[pn+\-]|lvds)"
)
MAIN_POWER_RE = re.compile(
    r"(?i)^([apds]?gnd\d*|gnd_[a-z0-9_]+|[a-z0-9_]+_gnd|vss[a-z0-9_]*|vbus\d*|vcc[a-z0-9_]*|vdd[a-z0-9_]*|"
    r"vbat|vref[+\-a-z0-9_]*|vin|vout|vsys|avdd|dvdd|avcc|pvdd|pwr_?[a-z0-9_]*|"
    r"[+\-]?\d+([._]\d+)?v\d*[a-z]*|[+\-]?v\d+([._]\d+)?[a-z]*)$"
)
PLANE_LAYER_RE = re.compile(r"(?i)(gnd|agnd|pgnd|dgnd|vss|pwr|power|vcc|vdd|vbus|3v3|5v)")


def validate_routing_target(net, width, hole, dia, allow_critical=False, allow_micro_via=False):
    if hole <= 0.0 or dia <= hole:
        raise ValueError(
            f"net {net}: invalid via dimensions hole={hole} mil, dia={dia} mil (outer dia must exceed drill hole; "
            f"note --nets order is net:width:layers:hole:dia, e.g. 12:24)"
        )
    if not allow_micro_via:
        if hole < check_pcb_geom.VIA_DRILL_MIN_MIL - 1e-3:
            raise ValueError(
                f"net {net}: via hole {hole} mil (< {check_pcb_geom.VIA_DRILL_MIN_MIL} mil ≈ 0.30 mm) "
                f"triggers JLCPCB small-drill surcharge; use 12:24 or 12:20 (or pass --allow-micro-via)"
            )
        if (dia - hole) < check_pcb_geom.VIA_ANNULAR_DIFF_MIN_MIL - 1e-3:
            raise ValueError(
                f"net {net}: via outer-drill ({dia}-{hole}={dia - hole:.2f} mil) < "
                f"{check_pcb_geom.VIA_ANNULAR_DIFF_MIN_MIL} mil (0.20 mm / 3.9 mil annular ring); use 12:20 or 12:24"
            )
    elif (dia - hole) < 4.0 - 1e-3:
        raise ValueError(
            f"net {net}: micro-via outer-drill ({dia}-{hole}={dia - hole:.2f} mil) < 4.0 mil minimum annular ring"
        )
    if allow_critical:
        return
    if CRITICAL_CRYSTAL_RE.search(net):
        raise ValueError(
            f"net {net} is a crystal oscillator net: must be routed 100% on L1 same-layer with 0 vias "
            f"(pass --allow-critical-nets only if intentional)"
        )
    if CRITICAL_DIFF_RE.search(net):
        raise ValueError(
            f"net {net} is a differential pair net: must be routed as a coupled symmetric pair on L1 "
            f"with NO_POURS, not single-ended A* (--allow-critical-nets overrides)"
        )
    if MAIN_POWER_RE.match(net) and width < 15.0:
        raise ValueError(
            f"net {net} is a primary power/ground rail: width {width} mil < 15 mil is too thin; "
            f"use copper pours or >= 16~25 mil power width (--allow-critical-nets overrides)"
        )


def oct_dir_of_vec(dx, dy):
    if abs(dx) <= 1e-6 and abs(dy) <= 1e-6:
        return None
    sx = 0 if abs(dx) <= 0.12 else (1 if dx > 0 else -1)
    sy = 0 if abs(dy) <= 0.12 else (1 if dy > 0 else -1)
    # Note: grid gy increases as world y decreases!
    return DIR_MAP.get((sx, -sy))


def join_angle_ok(ray_dir, existing_dirs):
    """Return True iff ray_dir leaving a vertex forms >= 135 deg with every existing ray."""
    for ed in existing_dirs:
        diff = abs(((ray_dir - ed + 4) % 8) - 4)
        if diff < 3:
            return False
    return True


def can_add_ray_at_cell(ray_dir, existing_dirs, is_center):
    """Check whether adding `ray_dir` at a cell satisfies check_pcb_geom angle rules.

    check_pcb_geom only exempts pad/via centers when total degree >= 3 (i.e. len(existing_dirs) >= 2).
    When len(existing_dirs) == 1, adding one more ray creates a 2-branch vertex (deg=2), which must
    still satisfy >= 135 deg even on a pad/via center!
    """
    if not existing_dirs:
        return True
    if ray_dir in existing_dirs:
        return False
    if is_center and len(existing_dirs) >= 2:
        return True
    return join_angle_ok(ray_dir, existing_dirs)


def parse_board(snapshot):
    bb = check_pcb_geom.select_board_bbox(snapshot.get("outline") or [])
    if bb is not None:
        bxmin, bymin, bxmax, bymax = bb
        return bxmin, bymax, bxmax - bxmin, bymax - bymin
    xs = [p["x"] for p in snapshot.get("pads", [])]
    ys = [p["y"] for p in snapshot.get("pads", [])]
    xmin, xmax = min(xs or [0.0]), max(xs or [1000.0])
    ymin, ymax = min(ys or [-1000.0]), max(ys or [0.0])
    return xmin, ymax, max(xmax - xmin, 100.0), max(ymax - ymin, 100.0)


class Router:
    def __init__(self, snapshot, step=2.0, clearance=6.5, margin=20.0, max_exp=8000000, via_smd_min=8.0):
        self.snap = snapshot
        self.step = float(step)
        self.clr = float(clearance)
        self.margin = float(margin)
        self.max_exp = max_exp
        self.via_smd_min = float(via_smd_min)
        self.x0, self.y0, self.W, self.H = parse_board(snapshot)
        # Note: ["R", x0, y0, W, H, ...] in LCEDA has top-left (x0, y0) and positive W, H extending to -H
        self.GW = int(self.W / self.step) + 1
        self.GH = int(self.H / self.step) + 1
        self.CELLS = self.GW * self.GH
        self.tracks = [dict(t) for t in snapshot.get("tracks", [])]
        self.vias = [dict(v) for v in snapshot.get("vias", [])]
        self.pads = snapshot.get("pads", [])
        self.norm_pads = [check_pcb_geom.normalize_pad(p) for p in self.pads]
        self.pad_owner = {}
        for c in snapshot.get("components", []):
            for pid in c.get("pad_ids", []):
                self.pad_owner[pid] = c.get("designator")
        self.layer_penalties = self._build_layer_penalties(snapshot)

    def _build_layer_penalties(self, snapshot):
        penalties = {}
        for layer in snapshot.get("layers") or []:
            if not isinstance(layer, dict):
                continue
            if layer.get("type") != "SIGNAL" or int(layer.get("layerStatus", 1)) != 1:
                continue
            try:
                lid = int(layer.get("id"))
            except (TypeError, ValueError):
                continue
            name = str(layer.get("name") or "")
            if lid in (1, 2):
                penalties[lid] = 38
            elif PLANE_LAYER_RE.search(name):
                penalties[lid] = 75
            else:
                penalties[lid] = 55
        return penalties

    def layer_penalty(self, layer):
        if layer in self.layer_penalties:
            return self.layer_penalties[layer]
        return 55 if int(layer) >= 15 else 38

    # ---------- geometry ----------
    def to_grid(self, x, y):
        return int(round((x - self.x0) / self.step)), int(round(-(y - self.y0) / self.step))

    def to_xy(self, gx, gy):
        return self.x0 + gx * self.step, self.y0 - gy * self.step

    def mark_seg(self, arr, sx, sy, ex, ey, r):
        st = self.step
        GW, GH = self.GW, self.GH
        dx, dy = ex - sx, ey - sy
        l2 = dx * dx + dy * dy
        gy0 = max(0, int((-(max(sy, ey) + r) + self.y0) / st))
        gy1 = min(GH - 1, int((-(min(sy, ey) - r) + self.y0) / st) + 1)
        r2 = r * r
        abs_gx_min = max(0, int((min(sx, ex) - r - self.x0) / st))
        abs_gx_max = min(GW - 1, int((max(sx, ex) + r - self.x0) / st) + 1)
        use_row_band = abs(dy) > 1e-6 and (abs_gx_max - abs_gx_min) > 16
        inv_dy = (1.0 / dy) if use_row_band else 0.0
        half_band = (r * math.hypot(dx, dy) / abs(dy) + st) if use_row_band else 0.0
        x0, y0 = self.x0, self.y0
        for gy in range(gy0, gy1 + 1):
            yy = y0 - gy * st
            row = gy * GW
            if use_row_band:
                xc = sx + (yy - sy) * dx * inv_dy
                gx0 = max(abs_gx_min, int((xc - half_band - x0) / st))
                gx1 = min(abs_gx_max, int((xc + half_band - x0) / st) + 1)
            else:
                gx0, gx1 = abs_gx_min, abs_gx_max
            for gx in range(gx0, gx1 + 1):
                xx = x0 + gx * st
                if l2 == 0.0:
                    t = 0.0
                else:
                    t = ((xx - sx) * dx + (yy - sy) * dy) / l2
                    if t < 0.0:
                        t = 0.0
                    elif t > 1.0:
                        t = 1.0
                ddx = xx - (sx + t * dx)
                ddy = yy - (sy + t * dy)
                if ddx * ddx + ddy * ddy <= r2:
                    arr[row + gx] = 1

    def mark_pad(self, arr, npad, infl):
        if npad["shape"] == "CIRCLE":
            self.mark_disc(arr, npad["x"], npad["y"], npad["radius"] + infl)
            return
        st = self.step
        GW, GH = self.GW, self.GH
        px, py = npad["x"], npad["y"]
        xmin = px - npad["aabb_hw"] - infl
        xmax = px + npad["aabb_hw"] + infl
        ymin = py - npad["aabb_hh"] - infl
        ymax = py + npad["aabb_hh"] + infl
        x0, y0 = self.x0, self.y0
        gx0 = max(0, int((xmin - x0) / st))
        gx1 = min(GW - 1, int((xmax - x0) / st) + 1)
        gy0 = max(0, int((-ymax + y0) / st))
        gy1 = min(GH - 1, int((-ymin + y0) / st) + 1)
        rot_mod = npad["rot"] % 180.0
        if npad["shape"] in ("RECT", "OVAL") and (rot_mod <= 1e-3 or abs(rot_mod - 180.0) <= 1e-3 or abs(rot_mod - 90.0) <= 1e-3):
            hw, hh = npad["aabb_hw"], npad["aabb_hh"]
            if npad["shape"] == "OVAL":
                if hw >= hh:
                    rad = hh + infl
                    c = hw - hh
                    rad2 = rad * rad
                    for gy in range(gy0, gy1 + 1):
                        ddy = abs((y0 - gy * st) - py)
                        ddy2 = ddy * ddy
                        if ddy2 > rad2:
                            continue
                        row = gy * GW
                        for gx in range(gx0, gx1 + 1):
                            ddx = abs((x0 + gx * st) - px) - c
                            if ddx < 0.0:
                                ddx = 0.0
                            if ddx * ddx + ddy2 <= rad2:
                                arr[row + gx] = 1
                else:
                    rad = hw + infl
                    c = hh - hw
                    rad2 = rad * rad
                    for gy in range(gy0, gy1 + 1):
                        ddy = abs((y0 - gy * st) - py) - c
                        if ddy < 0.0:
                            ddy = 0.0
                        ddy2 = ddy * ddy
                        if ddy2 > rad2:
                            continue
                        row = gy * GW
                        for gx in range(gx0, gx1 + 1):
                            ddx = abs((x0 + gx * st) - px)
                            if ddx * ddx + ddy2 <= rad2:
                                arr[row + gx] = 1
                return
            infl2 = infl * infl
            for gy in range(gy0, gy1 + 1):
                ddy = abs((y0 - gy * st) - py) - hh
                if ddy < 0.0:
                    ddy = 0.0
                ddy2 = ddy * ddy
                if ddy2 > infl2:
                    continue
                row = gy * GW
                for gx in range(gx0, gx1 + 1):
                    ddx = abs((x0 + gx * st) - px) - hw
                    if ddx < 0.0:
                        ddx = 0.0
                    if ddx * ddx + ddy2 <= infl2:
                        arr[row + gx] = 1
            return
        for gy in range(gy0, gy1 + 1):
            yy = y0 - gy * st
            row = gy * GW
            for gx in range(gx0, gx1 + 1):
                xx = x0 + gx * st
                if check_pcb_geom.dist_point_to_pad(xx, yy, npad) <= infl:
                    arr[row + gx] = 1

    def mark_disc(self, arr, x, y, r):
        st = self.step
        GW, GH = self.GW, self.GH
        r2 = r * r
        gx0 = max(0, int((x - r - self.x0) / st))
        gx1 = min(GW - 1, int((x + r - self.x0) / st) + 1)
        gy0 = max(0, int((-(y + r) + self.y0) / st))
        gy1 = min(GH - 1, int((-(y - r) + self.y0) / st) + 1)
        for gy in range(gy0, gy1 + 1):
            yy = self.y0 - gy * st
            row = gy * GW
            for gx in range(gx0, gx1 + 1):
                xx = self.x0 + gx * st
                if (xx - x) ** 2 + (yy - y) ** 2 <= r2:
                    arr[row + gx] = 1

    def pad_center_cells(self, p, layers, blocked):
        """Anchor pad strictly to the grid cell closest to its true center (within <=1.5 mil)."""
        gx, gy = self.to_grid(p["x"], p["y"])
        candidates = []
        for dy in (0, -1, 1):
            for dx in (0, -1, 1):
                nx, ny = gx + dx, gy + dy
                if not (0 <= nx < self.GW and 0 <= ny < self.GH):
                    continue
                wx, wy = self.to_xy(nx, ny)
                dist_c = math.hypot(wx - p["x"], wy - p["y"])
                if dist_c <= 1.49:
                    candidates.append((dist_c, nx, ny))
        candidates.sort(key=lambda t: t[0])
        if not candidates and 0 <= gx < self.GW and 0 <= gy < self.GH:
            candidates.append((0.0, gx, gy))
        out = []
        for L in layers:
            if not (p["layer"] == 12 or p["layer"] == L):
                continue
            chosen = None
            for _, nx, ny in candidates:
                ix = ny * self.GW + nx
                if not blocked[L][ix]:
                    chosen = ix
                    break
            if chosen is None and candidates:
                _, nx, ny = candidates[0]
                chosen = ny * self.GW + nx
                blocked[L][chosen] = 0
            if chosen is not None:
                out.append((L, chosen))
        return out

    # ---------- obstacle maps ----------
    def build_maps(self, net, width, layers, via_dia, via_hole):
        st, CLR, M = self.step, self.clr, self.margin
        GW, GH, CELLS = self.GW, self.GH, self.CELLS
        margin_guard = 0.25  # guard against diagonal grid discretization
        blocked = {L: bytearray(CELLS) for L in layers}
        for gy in range(GH):
            yy = self.y0 - gy * st
            row = gy * GW
            if yy > self.y0 - M or yy < self.y0 - self.H + M:
                for L in layers:
                    blocked[L][row:row + GW] = b"\x01" * GW
            else:
                for L in layers:
                    a = blocked[L]
                    for gx in range(0, min(GW, int(math.ceil(M / st)))):
                        a[row + gx] = 1
                    for gx in range(max(0, int(math.floor((self.W - M) / st))), GW):
                        a[row + gx] = 1
        for npad in self.norm_pads:
            if npad["net"] == net:
                continue
            for L in layers:
                if npad["is_th"] or npad["layer"] == L:
                    self.mark_pad(blocked[L], npad, width / 2.0 + CLR + margin_guard)
        for t in self.tracks:
            if t["net"] == net or t["layer"] not in blocked:
                continue
            self.mark_seg(
                blocked[t["layer"]], t["x1"], t["y1"], t["x2"], t["y2"],
                width / 2.0 + t["width"] / 2.0 + CLR + margin_guard
            )
        for v in self.vias:
            if v["net"] == net:
                continue
            for L in layers:
                self.mark_disc(blocked[L], v["x"], v["y"], width / 2.0 + v["outer_dia"] / 2.0 + CLR + margin_guard)

        # via legality: strictly enforce >= via_smd_min (8.0 mil) from ALL SMD pads (same-net included!)
        vr = via_dia / 2.0
        vblk = bytearray(CELLS)
        inner_m = max(M + 12.0, 34.0)
        for gy in range(GH):
            yy = self.y0 - gy * st
            row = gy * GW
            if yy > self.y0 - inner_m or yy < self.y0 - self.H + inner_m:
                vblk[row:row + GW] = b"\x01" * GW
            else:
                for gx in range(0, min(GW, int(math.ceil(inner_m / st)))):
                    vblk[row + gx] = 1
                for gx in range(max(0, int(math.floor((self.W - inner_m) / st))), GW):
                    vblk[row + gx] = 1
        for npad in self.norm_pads:
            if npad["is_th"]:
                if npad["net"] == net:
                    # Also do not drill a via right on top of a through-hole pad!
                    self.mark_disc(vblk, npad["x"], npad["y"], max(npad["w"], npad["h"]) / 2.0 + vr + 2.0)
                else:
                    self.mark_pad(vblk, npad, vr + CLR + margin_guard)
            else:
                self.mark_pad(vblk, npad, vr + max(CLR, self.via_smd_min) + margin_guard)
        for t in self.tracks:
            if t["net"] == net:
                continue
            self.mark_seg(vblk, t["x1"], t["y1"], t["x2"], t["y2"], vr + t["width"] / 2.0 + CLR + margin_guard)
        h2h_min = check_pcb_geom.HOLE_TO_HOLE_MIN_MIL + 0.5
        for v in self.vias:
            v_drill = float(v.get("drill_dia", v.get("hole", via_hole)) or via_hole)
            h2h_rad = (via_hole + v_drill) * 0.5 + h2h_min
            if v["net"] == net:
                # Prevent punching a new via within < 0.30 mm drill-wall clearance of an existing same-net via
                self.mark_disc(vblk, v["x"], v["y"], max(vr + v["outer_dia"] / 2.0 + 1.0, h2h_rad))
            else:
                self.mark_disc(vblk, v["x"], v["y"], max(vr + v["outer_dia"] / 2.0 + CLR + margin_guard, h2h_rad))
        for p in self.pads:
            hole = p.get("hole")
            if hole:
                try:
                    if hole[0] == "ROUND" and float(hole[1]) > 0:
                        self.mark_disc(vblk, p["x"], p["y"], float(hole[1]) / 2.0 + via_hole / 2.0 + h2h_min)
                except Exception:
                    pass
        via_ok = bytearray(CELLS)
        for i in range(CELLS):
            if not vblk[i] and all(not blocked[L][i] for L in layers):
                via_ok[i] = 1
        return blocked, via_ok

    # ---------- A* ----------
    def astar(self, start_cells, tree, center_cells, tree_dirs, blocked, via_ok, layers):
        GW, CELLS = self.GW, self.CELLS
        li_map = {L: i for i, L in enumerate(layers)}
        nL = len(layers)
        N = nL * CELLS * STATE_DIRS
        INF = 1 << 30
        dist = array.array("i", [INF]) * N
        parent = array.array("i", [-1]) * N

        if not start_cells:
            return None, parent, 0, layers
        sL0, sc0 = start_cells[0]
        sgx, sgy = sc0 % GW, sc0 // GW
        best = None
        for (_, tix) in tree:
            tgy, tgx = divmod(tix, GW)
            d = abs(tgx - sgx) + abs(tgy - sgy)
            if best is None or d < best[0]:
                best = (d, tgx, tgy)
        tgx, tgy = (best[1], best[2]) if best else (sgx, sgy)

        def h(ix):
            gy, gx = divmod(ix, GW)
            dx = abs(gx - tgx)
            dy = abs(gy - tgy)
            return 10 * max(dx, dy) + 4 * min(dx, dy)

        pq = []
        for sL, sc in start_cells:
            if (sL, sc) in tree:
                sid0 = (li_map[sL] * CELLS + sc) * STATE_DIRS + NO_DIR
                dist[sid0] = 0
                return sid0, parent, 0, layers
            sid0 = (li_map[sL] * CELLS + sc) * STATE_DIRS + NO_DIR
            dist[sid0] = 0
            heapq.heappush(pq, (h(sc), 0, sid0))

        heappush, heappop = heapq.heappush, heapq.heappop
        found = None
        exp = 0
        while pq and exp < self.max_exp:
            _, g, sid = heappop(pq)
            if g > dist[sid]:
                continue
            dir_idx = sid % STATE_DIRS
            li, ix = divmod(sid // STATE_DIRS, CELLS)
            L = layers[li]
            if (L, ix) in tree:
                found = sid
                break
            exp += 1
            gy, gx = divmod(ix, GW)
            arr = blocked[L]
            base_i = li * CELLS
            cur_existing = tree_dirs.get((L, ix), ())
            cur_is_center = (L, ix) in center_cells
            for ndir, (dx, dy) in enumerate(DIRS):
                if dir_idx != NO_DIR:
                    diff = abs(((ndir - dir_idx + 4) % 8) - 4)
                    if diff > 1:
                        continue
                elif not can_add_ray_at_cell(ndir, cur_existing, cur_is_center):
                    continue
                nx = gx + dx
                ny = gy + dy
                if nx < 0 or nx >= self.GW or ny < 0 or ny >= self.GH:
                    continue
                nix = ny * GW + nx
                if arr[nix]:
                    continue
                if dx and dy:
                    c1, c2 = gy * GW + nx, ny * GW + gx
                    if arr[c1] or arr[c2]:
                        continue
                    # Prevent same-layer diagonal X-crossing over an existing branch of the same net
                    if (L, c1) in tree and (L, c2) in tree:
                        continue
                if (L, nix) in tree:
                    opp = (ndir + 4) % 8
                    t_dirs = tree_dirs.get((L, nix), ())
                    if not can_add_ray_at_cell(opp, t_dirs, (L, nix) in center_cells):
                        continue
                step_cost = 10 if dx == 0 or dy == 0 else 14
                # Strongly discourage 45-degree diagonal corner exit/entry directly at pad centers (RT-32)
                if dx and dy and ((dir_idx == NO_DIR and cur_is_center) or (L, nix) in center_cells):
                    step_cost += 80
                if dir_idx != NO_DIR and ndir != dir_idx:
                    step_cost += 2
                ng = g + step_cost
                nid = (base_i + nix) * STATE_DIRS + ndir
                if ng < dist[nid]:
                    dist[nid] = ng
                    parent[nid] = sid
                    heappush(pq, (ng + h(nix), ng, nid))
            if via_ok[ix]:
                for lj in range(nL):
                    if lj == li:
                        continue
                    target_L = layers[lj]
                    if blocked[target_L][ix]:
                        continue
                    # Disallow landing a via directly onto a mid-track cell of target_L unless angle/center safe
                    if (target_L, ix) in tree and (target_L, ix) not in center_cells and len(tree_dirs.get((target_L, ix), ())) >= 2:
                        # A via creates a circular pad at ix, making ix a valid round center!
                        pass
                    layer_pen = self.layer_penalty(target_L)
                    nid = (lj * CELLS + ix) * STATE_DIRS + NO_DIR
                    ng = g + layer_pen
                    if ng < dist[nid]:
                        dist[nid] = ng
                        parent[nid] = sid
                        heappush(pq, (ng + h(ix), ng, nid))
        return found, parent, exp, layers

    def path_to_routes(self, net, found, parent, layers, width, via_hole, via_dia):
        CELLS = self.CELLS
        GW = self.GW
        path = []
        c = found
        while c != -1:
            path.append(c)
            c = parent[c]
        path.reverse()
        states = []
        for sid in path:
            li, ix = divmod(sid // STATE_DIRS, CELLS)
            states.append((layers[li], ix))
        runs = []
        curL = None
        run = []
        tracks = []
        vias = []
        via_cells = set()
        step_records = []
        for L, ix in states:
            if curL is None:
                curL = L
                run = [ix]
            elif L != curL:
                runs.append((curL, run))
                gx, gy = ix % GW, ix // GW
                x, y = self.to_xy(gx, gy)
                vias.append(dict(net=net, x=x, y=y, hole=via_hole, dia=via_dia))
                via_cells.add(ix)
                curL = L
                run = [ix]
            else:
                if not run or run[-1] != ix:
                    if run:
                        ix0 = run[-1]
                        dx = (ix % GW) - (ix0 % GW)
                        dy = (ix // GW) - (ix0 // GW)
                        d_idx = DIR_MAP.get((dx, dy))
                        if d_idx is not None:
                            step_records.append((L, ix0, ix, d_idx))
                    run.append(ix)
        if curL is not None:
            runs.append((curL, run))
        for L, run in runs:
            pts = [self.to_xy(ix % GW, ix // GW) for ix in run]
            simp = [pts[0]]
            for i in range(1, len(pts) - 1):
                ax, ay = simp[-1]
                bx, by = pts[i]
                cx, cy = pts[i + 1]
                if (bx - ax) * (cy - by) != (by - ay) * (cx - bx):
                    simp.append((bx, by))
            if len(pts) > 1:
                simp.append(pts[-1])
            for a, b in zip(simp, simp[1:]):
                if a != b:
                    tracks.append(dict(net=net, layer=L, sx=a[0], sy=a[1], ex=b[0], ey=b[1], w=width))
        return tracks, vias, step_records, via_cells

    # ---------- modes ----------
    def _attempt_tree_order(self, root_idx, fixed_order, pad_anchors, pads_net, blocked, via_ok, layers, net, width, via_hole, via_dia):
        center_cells = set()
        for cells in pad_anchors:
            center_cells.update(cells)
        tree = set(pad_anchors[root_idx])
        tree_dirs = defaultdict(set)
        unconnected = list(fixed_order) if fixed_order is not None else [i for i in range(len(pads_net)) if i != root_idx]
        all_tracks, all_vias = [], []
        while unconnected:
            if fixed_order is not None:
                idx_pos, pi = 0, unconnected[0]
            else:
                best = None
                for pos_i, cand_pi in enumerate(unconnected):
                    for (L, ix) in pad_anchors[cand_pi]:
                        gy, gx = divmod(ix, self.GW)
                        for (_, tix) in tree:
                            tgy, tgx = divmod(tix, self.GW)
                            d = abs(tgx - gx) + abs(tgy - gy)
                            if best is None or d < best[0]:
                                best = (d, pos_i, cand_pi)
                _, idx_pos, pi = best
            p = pads_net[pi]
            found, parent, exp, _ = self.astar(
                pad_anchors[pi], tree, center_cells, tree_dirs, blocked, via_ok, layers
            )
            if found is None:
                des = p.get("d") or self.pad_owner.get(p.get("id"), "?")
                blockers = self.find_nearby_blocking_nets(p, net, layers, radius=110.0)
                blocker_msg = f" nearby_blocking_nets={blockers}" if blockers else ""
                return None, None, (exp, f"pad {des}.{p.get('pad_number', '?')} exp={exp}{blocker_msg}")
            tr, vi, steps, vcells = self.path_to_routes(net, found, parent, layers, width, via_hole, via_dia)
            all_tracks.extend(tr)
            all_vias.extend(vi)
            for vc in vcells:
                for L in layers:
                    center_cells.add((L, vc))
                    tree.add((L, vc))
            for L, ix0, ix1, d_idx in steps:
                tree.add((L, ix0))
                tree.add((L, ix1))
                tree_dirs[(L, ix0)].add(d_idx)
                tree_dirs[(L, ix1)].add((d_idx + 4) % 8)
            tree.update(pad_anchors[pi])
            unconnected.pop(idx_pos)
        return all_tracks, all_vias, None

    def find_nearby_blocking_nets(self, pad, net, layers, radius=110.0, limit=8):
        """Return nearest foreign signal nets around a blocked pad to guide cluster expansion."""
        px, py = float(pad["x"]), float(pad["y"])
        layer_set = set(layers)
        best_dist = {}
        for t in self.tracks:
            tnet = str(t.get("net") or "")
            if not tnet or tnet == net or t.get("layer") not in layer_set:
                continue
            if MAIN_POWER_RE.match(tnet) or CRITICAL_CRYSTAL_RE.search(tnet) or CRITICAL_DIFF_RE.search(tnet):
                continue
            d = check_pcb_geom.dist_point_to_seg(px, py, t["x1"], t["y1"], t["x2"], t["y2"])
            if d <= radius and (tnet not in best_dist or d < best_dist[tnet]):
                best_dist[tnet] = d
        for v in self.vias:
            vnet = str(v.get("net") or "")
            if not vnet or vnet == net:
                continue
            if MAIN_POWER_RE.match(vnet) or CRITICAL_CRYSTAL_RE.search(vnet) or CRITICAL_DIFF_RE.search(vnet):
                continue
            d = math.hypot(px - float(v["x"]), py - float(v["y"]))
            if d <= radius and (vnet not in best_dist or d < best_dist[vnet]):
                best_dist[vnet] = d
        return [n for n, _ in sorted(best_dist.items(), key=lambda kv: kv[1])[:limit]]

    def route_net_full(self, net, width, layers, via_hole, via_dia):
        """Rip up `net` tracks/vias and route all its pads with 135-deg & via-SMD guarantees."""
        self.tracks = [t for t in self.tracks if t["net"] != net]
        self.vias = [v for v in self.vias if v["net"] != net]
        blocked, via_ok = self.build_maps(net, width, layers, via_dia, via_hole)
        pads_net = [p for p in self.pads if p["net"] == net]
        if not pads_net:
            raise RuntimeError("no pads for net " + net)

        pad_anchors = [self.pad_center_cells(p, layers, blocked) for p in pads_net]
        attempts = [(0, None)]
        n_pads = len(pads_net)
        if n_pads == 2:
            # Check reverse direction too so we always pinpoint whichever endpoint is trapped
            attempts.append((1, None))
        elif n_pads >= 3:
            for r_i in range(1, min(n_pads, 5)):
                attempts.append((r_i, None))
            if n_pads == 3:
                # Explicitly cover farthest-pair-first orders when greedy nearest-first blocks the 3rd pad
                attempts.extend([(0, [2, 1]), (1, [2, 0]), (2, [0, 1])])

        all_tracks = all_vias = None
        best_err = None  # (exp, msg) — keep smallest exp so we pinpoint the truly boxed-in pad
        for root_idx, fixed_order in attempts:
            tr, vi, err = self._attempt_tree_order(
                root_idx, fixed_order, pad_anchors, pads_net, blocked, via_ok, layers, net, width, via_hole, via_dia
            )
            if err is None:
                all_tracks, all_vias = tr, vi
                break
            if best_err is None or err[0] < best_err[0]:
                best_err = err
            if n_pads == 2 and best_err[0] < 5000:
                break
        if all_tracks is None:
            last_err = best_err[1] if best_err is not None else "unknown"
            raise RuntimeError(
                f"route failed {net} ({last_err}) after {len(attempts)} pad-order attempt(s); "
                f"check tight board/obstacle spacing or neck-down track width"
            )

        for t in all_tracks:
            self.tracks.append(dict(id="NEW", net=net, layer=t["layer"], x1=t["sx"], y1=t["sy"], x2=t["ex"], y2=t["ey"], width=t["w"]))
        for v in all_vias:
            self.vias.append(dict(id="NEWV", net=net, x=v["x"], y=v["y"], outer_dia=v["dia"], drill_dia=v["hole"]))
        return all_tracks, all_vias

    def route_nets_batch(self, net_specs, max_rounds=6):
        """Rip up ALL listed nets up front, then route with automatic rip-up & reroute reordering.

        Unlike sequential single-net rip-up (where old tracks of later nets block earlier nets),
        this clears the entire cluster before Round 1 and promotes any failing net to the front
        of the queue on subsequent rounds (up to ``max_rounds`` unique orders).
        """
        target_nets = {spec[0] for spec in net_specs}
        base_tracks = [dict(t) for t in self.tracks if t["net"] not in target_nets]
        base_vias = [dict(v) for v in self.vias if v["net"] not in target_nets]

        def _net_span(net_name):
            ps = [p for p in self.pads if p["net"] == net_name]
            if len(ps) < 2:
                return 0.0
            xs = [float(p["x"]) for p in ps]
            ys = [float(p["y"]) for p in ps]
            return (max(xs) - min(xs)) + (max(ys) - min(ys))

        spec_by_name = {spec[0]: spec for spec in net_specs}
        initial_order = [spec[0] for spec in net_specs]
        # Candidate fallback orders if promote-to-front repeats
        fallback_orders = [
            sorted(initial_order, key=_net_span),                  # shortest-span first
            sorted(initial_order, key=_net_span, reverse=True),    # longest-span first
            list(reversed(initial_order)),
        ]

        tried = set()
        queue_order = list(initial_order)
        last_err = ""
        rounds_budget = max(1, int(max_rounds))
        for round_idx in range(1, rounds_budget + 1):
            order_key = tuple(queue_order)
            if order_key in tried:
                next_order = next((o for o in fallback_orders if tuple(o) not in tried), None)
                if next_order is None:
                    break
                queue_order = list(next_order)
                order_key = tuple(queue_order)
            tried.add(order_key)

            self.tracks = [dict(t) for t in base_tracks]
            self.vias = [dict(v) for v in base_vias]
            round_tracks, round_vias = [], []
            failed_net = None
            for net_name in queue_order:
                net, width, layers, hole, dia = spec_by_name[net_name]
                try:
                    tr, vi = self.route_net_full(net, width, layers, hole, dia)
                    round_tracks.extend(tr)
                    round_vias.extend(vi)
                except RuntimeError as exc:
                    failed_net = net_name
                    last_err = f"round {round_idx} order={queue_order}: {exc}"
                    break
            if failed_net is None:
                return round_tracks, round_vias, list(queue_order), round_idx
            # Promote the failing net to the front for the next rip-up & reroute round
            queue_order = [failed_net] + [n for n in queue_order if n != failed_net]

        self.tracks = base_tracks
        self.vias = base_vias
        raise RuntimeError(
            f"batch route failed after {len(tried)} order attempt(s); last error: {last_err}. "
            f"Hints: (1) add listed nearby_blocking_nets (including inner-belly tracks under unexposed LQFP) "
            f"into --nets as one cluster; (2) use compact 20/12 via (12:20) & 6 mil neck-down; "
            f"(3) allow inner power layer 16 for <=3-5 low-speed GPIOs "
            f"(JLCEDA 4L ids: 1=Top, 15=Inner1_GND[no-route], 16=Inner2_PWR, 2=Bottom); "
            f"(4) if still blocked, stop and ask user to shift local passives."
        )

    def route_pad_to_net(self, net, pad_d, pad_n, width, layers, via_hole, via_dia, exclude_via=None):
        blocked, via_ok = self.build_maps(net, width, layers, via_dia, via_hole)
        pads_net = [p for p in self.pads if p["net"] == net]
        start_pad = None
        for p in pads_net:
            des = p.get("d") or self.pad_owner.get(p.get("id"), "")
            if str(des) == str(pad_d) and str(p.get("pad_number", "")) == str(pad_n):
                start_pad = p
        if start_pad is None:
            raise RuntimeError("pad not found: %s.%s" % (pad_d, pad_n))

        tree = set()
        center_cells = set()
        tree_dirs = defaultdict(set)
        for p in pads_net:
            p_cells = self.pad_center_cells(p, layers, blocked)
            center_cells.update(p_cells)
            if p is not start_pad:
                tree.update(p_cells)

        snap_tol = self.step * 0.5 + 1e-6
        for t in self.tracks:
            if t["net"] != net or t["layer"] not in layers:
                continue
            x1, y1, x2, y2 = t["x1"], t["y1"], t["x2"], t["y2"]
            d_fwd = oct_dir_of_vec(x2 - x1, y2 - y1)
            d_rev = None if d_fwd is None else (d_fwd + 4) % 8
            seg_len = math.hypot(x2 - x1, y2 - y1)
            n = max(2, int(round(seg_len / max(self.step * 0.25, 0.25))))
            pts_ix = []
            for i in range(n + 1):
                px = x1 + (x2 - x1) * i / n
                py = y1 + (y2 - y1) * i / n
                gx, gy = self.to_grid(px, py)
                wx, wy = self.to_xy(gx, gy)
                if 0 <= gx < self.GW and 0 <= gy < self.GH and abs(wx - px) <= snap_tol and abs(wy - py) <= snap_tol:
                    ix = gy * self.GW + gx
                    if not pts_ix or pts_ix[-1] != ix:
                        pts_ix.append(ix)
            for idx_k, ix in enumerate(pts_ix):
                tree.add((t["layer"], ix))
                if d_fwd is not None:
                    if idx_k < len(pts_ix) - 1:
                        tree_dirs[(t["layer"], ix)].add(d_fwd)
                    if idx_k > 0:
                        tree_dirs[(t["layer"], ix)].add(d_rev)

        for v in self.vias:
            if v["net"] != net:
                continue
            if exclude_via and math.hypot(v["x"] - exclude_via[0], v["y"] - exclude_via[1]) < 2.0:
                continue
            gx, gy = self.to_grid(v["x"], v["y"])
            if 0 <= gx < self.GW and 0 <= gy < self.GH:
                ix = gy * self.GW + gx
                for L in layers:
                    tree.add((L, ix))
                    center_cells.add((L, ix))

        sc = self.pad_center_cells(start_pad, layers, blocked)
        if not sc:
            raise RuntimeError("no start grid in pad")
        found, parent, exp, _ = self.astar(sc, tree, center_cells, tree_dirs, blocked, via_ok, layers)
        if found is None:
            raise RuntimeError("route failed exp=%d" % exp)
        tr, vi, _, _ = self.path_to_routes(net, found, parent, layers, width, via_hole, via_dia)
        return tr, vi


def dedupe_vias(vias, tol=0.6):
    placed, out = [], []
    for v in vias:
        vnet, vx, vy = str(v.get("net", "")), float(v["x"]), float(v["y"])
        if any(pnet == vnet and math.hypot(px - vx, py - vy) <= tol for pnet, px, py in placed):
            continue
        placed.append((vnet, vx, vy))
        out.append(v)
    return out


def parse_nets_arg(s):
    nets = []
    for part in s.split(";"):
        part = part.strip()
        if not part:
            continue
        items = part.split(":")
        if len(items) == 3:
            name, width, layers = items
            hole, dia = 12.0, 24.0
        else:
            name, width, layers, hole, dia = items
        nets.append((name, float(width), [int(x) for x in layers.split(",")], float(hole), float(dia)))
    return nets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot")
    ap.add_argument("--mode", choices=["net", "pad"], default="net")
    ap.add_argument("--nets", default="", help='net:width:layers[:hole:dia];... e.g. "PA8:8:1,2:12:24;PB15:8:1,2:12:24"')
    ap.add_argument("--net", default="")
    ap.add_argument("--pad", default="", help="D.N e.g. U1.16")
    ap.add_argument("--width", type=float, default=8.0)
    ap.add_argument("--layers", default="1,2", help="allowed routing layers, comma-separated copper ids (default: 1,2; 6-layer signal example: 1,2,16)")
    ap.add_argument("--hole", type=float, default=12.0, help="via drill diameter in mil (default: 12.0 = 0.3mm free standard)")
    ap.add_argument("--dia", type=float, default=24.0, help="via outer diameter in mil (default: 24.0 = 0.6mm free standard)")
    ap.add_argument("--exclude-via", default="")
    ap.add_argument("--step", type=float, default=2.0)
    ap.add_argument("--clearance", type=float, default=6.5)
    ap.add_argument("--via-smd-min", type=float, default=8.0)
    ap.add_argument("--margin", type=float, default=20.0)
    ap.add_argument("--max-exp", type=int, default=8000000)
    ap.add_argument("--reroute-rounds", type=int, default=6, help="max rip-up & reroute net-order attempts in --mode net (default: 6)")
    ap.add_argument("--allow-critical-nets", action="store_true", help="override protection for crystal/differential/thin-power nets")
    ap.add_argument("--allow-micro-via", action="store_true", help="allow via drill < 12 mil (0.3mm) paid special process")
    ap.add_argument("--out", default="pcb_route_plan.json")
    a = ap.parse_args()

    snapshot_sha256 = _file_sha256(a.snapshot)
    snap = json.load(open(a.snapshot, encoding="utf-8"))
    r = Router(
        snap, step=a.step, clearance=a.clearance, margin=a.margin,
        max_exp=a.max_exp, via_smd_min=a.via_smd_min
    )
    all_tracks, all_vias = [], []
    routed_nets = []
    routed_order = []
    if a.mode == "net":
        net_specs = parse_nets_arg(a.nets)
        for (net, width, layers, hole, dia) in net_specs:
            validate_routing_target(net, width, hole, dia, a.allow_critical_nets, a.allow_micro_via)
        if len(net_specs) > 1:
            print("[route batch]", [s[0] for s in net_specs], f"max_rounds={a.reroute_rounds}")
            all_tracks, all_vias, routed_order, used_round = r.route_nets_batch(
                net_specs, max_rounds=a.reroute_rounds
            )
            routed_nets = [s[0] for s in net_specs]
            print(f"  batch OK on round {used_round} order={routed_order} tracks={len(all_tracks)} vias={len(all_vias)}")
        elif len(net_specs) == 1:
            net, width, layers, hole, dia = net_specs[0]
            print("[route net]", net, "width", width, "layers", layers, "via", f"{dia}/{hole}")
            tr, vi = r.route_net_full(net, width, layers, hole, dia)
            all_tracks.extend(tr)
            all_vias.extend(vi)
            routed_nets.append(net)
            routed_order.append(net)
            print("  tracks=%d vias=%d" % (len(tr), len(vi)))
    else:
        validate_routing_target(a.net, a.width, a.hole, a.dia, a.allow_critical_nets, a.allow_micro_via)
        excl = None
        if a.exclude_via:
            ex, ey = a.exclude_via.split(",")
            excl = (float(ex), float(ey))
        layers = [int(x) for x in a.layers.split(",")]
        pd, pn = a.pad.split(".")
        tr, vi = r.route_pad_to_net(a.net, pd, pn, a.width, layers, a.hole, a.dia, excl)
        all_tracks.extend(tr)
        all_vias.extend(vi)
        print("[route pad] %s.%s -> net %s: tracks=%d vias=%d" % (pd, pn, a.net, len(tr), len(vi)))

    all_vias = dedupe_vias(all_vias)
    if a.mode == "pad":
        existing = [
            (str(v.get("net", "")), float(v["x"]), float(v["y"]))
            for v in snap.get("vias", [])
        ]
        all_vias = [
            v for v in all_vias
            if not any(
                pnet == str(v.get("net", "")) and math.hypot(px - float(v["x"]), py - float(v["y"])) <= 0.6
                for pnet, px, py in existing
            )
        ]
    plan = {
        "source_snapshot_sha256": snapshot_sha256,
        "replace_nets": routed_nets,
        "routed_order": routed_order,
        "tracks": all_tracks,
        "vias": all_vias,
    }
    if a.allow_micro_via:
        plan["allow_micro_via"] = True
    json.dump(plan, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("plan written:", a.out, "replace_nets", routed_nets, "tracks", len(all_tracks), "vias", len(all_vias))


if __name__ == "__main__":
    main()
