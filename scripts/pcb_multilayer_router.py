# -*- coding: utf-8 -*-
"""Multi-terminal / single-pad multi-layer A* router for LCEDA Pro snapshots.

Input: snapshot JSON produced by scripts/export_pcb_snapshot.py.

Two modes:
  net : rip up the listed nets and re-route all their pads into one tree.
        --nets "PA8:8:1,2,16:8:16;PB15:8:1,2,16:8:16"
        (name:track_width:layers:via_hole:via_dia, semicolon separated; nets
         routed in the given order, earlier nets are obstacles for later ones)
  pad : connect ONE pad to the rest of its existing net.
        --net +3V3 --pad U1.24 --width 10 --layers 1,2,16 --hole 8 --dia 16
        optional --exclude-via x,y (ignore that same-net via in the target tree)

Other options: --step 2.0 --clearance 6.5 --margin 20 --max-exp 8000000
Output: plan JSON
  {"replace_nets":["NET"], "tracks":[{net,layer,sx,sy,ex,ey,w}],
   "vias":[{net,x,y,hole,dia}]}
  (with duplicate vias removed by (net, x, y)).

The ``replace_nets`` list lets ``pcb_edit_apply.py`` rip up old tracks/vias of
the routed nets before pushing the new plan.  ``--mode pad`` leaves it empty.

Notes:
  - packs pads/obstacles with edge clearance = clearance + half width;
  - via placement avoids all other-net copper on all layers, pad drill holes
    (ROUND), and penalizes via-in-pad (+400) so the router prefers off-pad vias;
  - A* tracks incoming direction and only allows 45-degree turns, so track
    corners satisfy the >=135-degree interior-angle invariant;
  - layer changes are allowed only at cells where a through via is legal.
"""
import argparse
import array
import heapq
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
NO_DIR = len(DIRS)
STATE_DIRS = len(DIRS) + 1


def pad_bbox(p):
    shape = p["pad"][0]
    if shape == "POLYGON":
        nums = [v for v in p["pad"][1] if isinstance(v, (int, float))]
        xs, ys = nums[0::2], nums[1::2]
        return min(xs), min(ys), max(xs), max(ys)
    w, h = float(p["pad"][1]), float(p["pad"][2])
    if p.get("layer") == 12 and w < 10:
        w = h = max(w, h, 63.0)
    if abs((float(p.get("rot") or 0) % 180.0) - 90.0) < 1.0:
        w, h = h, w
    return p["x"] - w / 2, p["y"] - h / 2, p["x"] + w / 2, p["y"] + h / 2


def parse_board(snapshot):
    # outline polygon: {"polygon": ["R", x0, y0, x1, y1, 0, corner]}
    pts = snapshot.get("outline", [])
    x0 = y0 = 0.0
    x1 = y1 = 0.0
    try:
        poly = pts[0]["polygon"]["polygon"]
        if poly and poly[0] == "R":
            x0, y0, x1, y1 = float(poly[1]), float(poly[2]), float(poly[3]), float(poly[4])
    except Exception:
        pass
    if x1 <= x0 or y1 <= y0:
        # fallback: bounding box of pads
        xs = [p["x"] for p in snapshot.get("pads", [])]
        ys = [p["y"] for p in snapshot.get("pads", [])]
        x0, x1 = min(xs or [0]), max(xs or [1000])
        y0, y1 = min(ys or [-1000]), max(ys or [0])
    return x0, y0, x1, y1


class Router:
    def __init__(self, snapshot, step=2.0, clearance=6.5, margin=20.0, max_exp=8000000):
        self.snap = snapshot
        self.step = float(step)
        self.clr = float(clearance)
        self.margin = float(margin)
        self.max_exp = max_exp
        self.x0, self.y0, self.x1, self.y1 = parse_board(snapshot)
        self.W = self.x1 - self.x0
        self.H = self.y1 - self.y0
        self.GW = int(self.W / self.step) + 1
        self.GH = int(self.H / self.step) + 1
        self.CELLS = self.GW * self.GH
        self.tracks = [dict(t) for t in snapshot.get("tracks", [])]
        self.vias = [dict(v) for v in snapshot.get("vias", [])]
        self.pads = snapshot.get("pads", [])
        self.pad_owner = {}
        for c in snapshot.get("components", []):
            for pid in c.get("pad_ids", []):
                self.pad_owner[pid] = c.get("designator")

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
        gx0 = max(0, int((min(sx, ex) - r - self.x0) / st))
        gx1 = min(GW - 1, int((max(sx, ex) + r - self.x0) / st) + 1)
        gy0 = max(0, int((-(max(sy, ey) + r) + self.y0) / st))
        gy1 = min(GH - 1, int((-(min(sy, ey) - r) + self.y0) / st) + 1)
        r2 = r * r
        for gy in range(gy0, gy1 + 1):
            yy = self.y0 - gy * st
            row = gy * GW
            for gx in range(gx0, gx1 + 1):
                xx = self.x0 + gx * st
                t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((xx - sx) * dx + (yy - sy) * dy) / l2))
                if (xx - (sx + t * dx)) ** 2 + (yy - (sy + t * dy)) ** 2 <= r2:
                    arr[row + gx] = 1

    def mark_rect(self, arr, xmin, ymin, xmax, ymax, infl):
        st = self.step
        GW, GH = self.GW, self.GH
        gx0 = max(0, int((xmin - infl - self.x0) / st))
        gx1 = min(GW - 1, int((xmax + infl - self.x0) / st) + 1)
        gy0 = max(0, int((-(ymax + infl) + self.y0) / st))
        gy1 = min(GH - 1, int((-(ymin - infl) + self.y0) / st) + 1)
        for gy in range(gy0, gy1 + 1):
            yy = self.y0 - gy * st
            row = gy * GW
            for gx in range(gx0, gx1 + 1):
                xx = self.x0 + gx * st
                dx = max(xmin - xx, 0.0, xx - xmax)
                dy = max(ymin - yy, 0.0, yy - ymax)
                if dx * dx + dy * dy <= infl * infl:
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

    def pad_cells(self, p, layers):
        out = []
        xmin, ymin, xmax, ymax = pad_bbox(p)
        st = self.step
        gx0 = max(0, int(math.ceil((xmin - self.x0) / st)))
        gx1 = min(self.GW - 1, int(math.floor((xmax - self.x0) / st)))
        gy0 = max(0, int(math.ceil((ymax - self.y0) / st)) if False else int(math.ceil((-ymax + self.y0) / st)))
        gy1 = min(self.GH - 1, int(math.floor((-ymin + self.y0) / st)))
        for gy in range(gy0, gy1 + 1):
            for gx in range(gx0, gx1 + 1):
                x, y = self.to_xy(gx, gy)
                if xmin <= x <= xmax and ymin <= y <= ymax:
                    for L in layers:
                        if p["layer"] == 12 or p["layer"] == L:
                            out.append((L, gy * self.GW + gx))
        return out

    # ---------- obstacle maps ----------
    def build_maps(self, net, width, layers, via_dia, via_hole):
        st, CLR, M = self.step, self.clr, self.margin
        GW, GH, CELLS = self.GW, self.GH, self.CELLS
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
        for p in self.pads:
            if p["net"] == net:
                continue
            xmin, ymin, xmax, ymax = pad_bbox(p)
            for L in layers:
                if p["layer"] == 12 or p["layer"] == L:
                    self.mark_rect(blocked[L], xmin, ymin, xmax, ymax, width / 2 + CLR)
        for t in self.tracks:
            if t["net"] == net or t["layer"] not in blocked:
                continue
            self.mark_seg(blocked[t["layer"]], t["x1"], t["y1"], t["x2"], t["y2"], width / 2 + t["width"] / 2 + CLR)
        for v in self.vias:
            if v["net"] == net:
                continue
            for L in layers:
                self.mark_disc(blocked[L], v["x"], v["y"], width / 2 + v["outer_dia"] / 2 + CLR)
        # via legality
        vr = via_dia / 2
        vblk = bytearray(CELLS)
        for gy in range(GH):
            yy = self.y0 - gy * st
            row = gy * GW
            if yy > self.y0 - (M + 10) or yy < self.y0 - self.H + (M + 10):
                vblk[row:row + GW] = b"\x01" * GW
            else:
                for gx in range(0, min(GW, int(math.ceil((M + 10) / st)))):
                    vblk[row + gx] = 1
                for gx in range(max(0, int(math.floor((self.W - M - 10) / st))), GW):
                    vblk[row + gx] = 1
        for p in self.pads:
            xmin, ymin, xmax, ymax = pad_bbox(p)
            if p["layer"] == 12:
                if p["net"] == net:
                    continue
                self.mark_rect(vblk, xmin, ymin, xmax, ymax, vr + CLR)
            else:
                # 过孔离任何 SMD 焊盘边缘 >= 8 mil（阻焊桥硬规则），同网也不豁免
                self.mark_rect(vblk, xmin, ymin, xmax, ymax, vr + max(CLR, 8.0))
        for t in self.tracks:
            if t["net"] == net:
                continue
            self.mark_seg(vblk, t["x1"], t["y1"], t["x2"], t["y2"], vr + t["width"] / 2 + CLR)
        for v in self.vias:
            if v["net"] == net:
                continue
            self.mark_disc(vblk, v["x"], v["y"], vr + v["outer_dia"] / 2 + CLR)
        for p in self.pads:
            hole = p.get("hole")
            if hole:
                try:
                    if hole[0] == "ROUND":
                        self.mark_disc(vblk, p["x"], p["y"], float(hole[1]) / 2.0 + via_hole / 2.0 + 2.0)
                except Exception:
                    pass
        via_ok = bytearray(CELLS)
        for i in range(CELLS):
            if not vblk[i] and all(not blocked[L][i] for L in layers):
                via_ok[i] = 1
        return blocked, via_ok

    # ---------- A* ----------
    def astar(self, start_layer, start_cell, tree, blocked, via_ok, layers, pads_net, via_dia):
        GW, CELLS = self.GW, self.CELLS
        li_map = {L: i for i, L in enumerate(layers)}
        nL = len(layers)
        N = nL * CELLS * STATE_DIRS
        INF = 1 << 30
        dist = array.array("i", [INF]) * N
        parent = array.array("i", [-1]) * N
        sid0 = (li_map[start_layer] * CELLS + start_cell) * STATE_DIRS + NO_DIR
        dist[sid0] = 0
        sgx, sgy = divmod(start_cell, GW)
        best = None
        for (tl, tix) in tree:
            tgy, tgx = divmod(tix, GW)
            d = abs(tgx - sgx) + abs(tgy - sgy)
            if best is None or d < best[0]:
                best = (d, tgx, tgy)
        tgx, tgy = (best[1], best[2]) if best else (sgx, sgy)

        def h(ix):
            gy, gx = divmod(ix, GW)
            dx = abs(gx - tgx); dy = abs(gy - tgy)
            return 10 * max(dx, dy) + 4 * min(dx, dy)

        pq = [(h(start_cell), 0, sid0)]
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
            for ndir, (dx, dy) in enumerate(DIRS):
                if dir_idx != NO_DIR:
                    diff = abs(((ndir - dir_idx + 4) % 8) - 4)
                    if diff > 1:
                        continue
                nx = gx + dx; ny = gy + dy
                if nx < 0 or nx >= self.GW or ny < 0 or ny >= self.GH:
                    continue
                nix = ny * GW + nx
                if arr[nix]:
                    continue
                if dx and dy and (arr[gy * GW + nx] or arr[ny * GW + gx]):
                    continue
                step_cost = 10 if dx == 0 or dy == 0 else 14
                if dir_idx != NO_DIR and ndir != dir_idx:
                    step_cost += 2
                ng = g + step_cost
                nid = (base_i + nix) * STATE_DIRS + ndir
                if ng < dist[nid]:
                    dist[nid] = ng
                    parent[nid] = sid
                    heappush(pq, (ng + h(nix), ng, nid))
            if via_ok[ix]:
                vpen = 0
                wx, wy = self.to_xy(gx, gy)
                for pp in pads_net:
                    if pp["layer"] == 12:
                        continue
                    b = pad_bbox(pp)
                    if b[0] <= wx <= b[2] and b[1] <= wy <= b[3]:
                        vpen = 400
                        break
                for lj in range(nL):
                    if lj == li:
                        continue
                    if blocked[layers[lj]][ix]:
                        continue
                    nid = (lj * CELLS + ix) * STATE_DIRS + NO_DIR
                    ng = g + 36 + vpen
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
        runs = []; curL = None; run = []
        tracks = []; vias = []
        for L, ix in states:
            if curL is None:
                curL = L; run = [ix]
            elif L != curL:
                runs.append((curL, run))
                gx, gy = ix % GW, ix // GW
                x, y = self.to_xy(gx, gy)
                vias.append(dict(net=net, x=x, y=y, hole=via_hole, dia=via_dia))
                curL = L; run = [ix]
            else:
                run.append(ix)
        runs.append((curL, run))
        for L, run in runs:
            pts = [self.to_xy(ix % GW, ix // GW) for ix in run]
            simp = [pts[0]]
            for i in range(1, len(pts) - 1):
                ax, ay = simp[-1]; bx, by = pts[i]; cx, cy = pts[i + 1]
                if (bx - ax) * (cy - by) != (by - ay) * (cx - bx):
                    simp.append((bx, by))
            if len(pts) > 1:
                simp.append(pts[-1])
            for a, b in zip(simp, simp[1:]):
                if a != b:
                    tracks.append(dict(net=net, layer=L, sx=a[0], sy=a[1], ex=b[0], ey=b[1], w=width))
        return tracks, vias

    # ---------- modes ----------
    def route_net_full(self, net, width, layers, via_hole, via_dia):
        """Rip up `net` tracks/vias (ignored as obstacles) and route its pads."""
        keep_t = [t for t in self.tracks if t["net"] != net]
        keep_v = [v for v in self.vias if v["net"] != net]
        self.tracks, self.vias = keep_t, keep_v
        blocked, via_ok = self.build_maps(net, width, layers, via_dia, via_hole)
        pads_net = [p for p in self.pads if p["net"] == net]
        if not pads_net:
            raise RuntimeError("no pads for net " + net)
        tree = set(self.pad_cells(pads_net[0], layers))
        unconnected = list(pads_net[1:])
        all_tracks, all_vias = [], []
        while unconnected:
            best = None
            for pi, p in enumerate(unconnected):
                for (L, ix) in self.pad_cells(p, layers):
                    gy, gx = divmod(ix, self.GW)
                    for (tl, tix) in tree:
                        tgy, tgx = divmod(tix, self.GW)
                        d = abs(tgx - gx) + abs(tgy - gy)
                        if best is None or d < best[0]:
                            best = (d, pi, p, L, ix)
            _, pi, p, sL, six = best
            found, parent, exp, _ = self.astar(sL, six, tree, blocked, via_ok, layers, pads_net, via_dia)
            if found is None:
                raise RuntimeError("route failed %s pad %s.%s exp=%d" % (net, p.get("d", "?"), p.get("pad_number", "?"), exp))
            tr, vi = self.path_to_routes(net, found, parent, layers, width, via_hole, via_dia)
            all_tracks.extend(tr)
            all_vias.extend(vi)
            c = found
            while c != -1:
                li, ix = divmod(c // STATE_DIRS, self.CELLS)
                tree.add((layers[li], ix))
                c = parent[c]
            unconnected.pop(pi)
        for t in all_tracks:
            self.tracks.append(dict(id="NEW", net=net, layer=t["layer"], x1=t["sx"], y1=t["sy"], x2=t["ex"], y2=t["ey"], width=t["w"]))
        for v in all_vias:
            self.vias.append(dict(id="NEWV", net=net, x=v["x"], y=v["y"], outer_dia=v["dia"], drill_dia=v["hole"]))
        return all_tracks, all_vias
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
        for p in pads_net:
            if p is start_pad:
                continue
            for c in self.pad_cells(p, layers):
                tree.add(c)
        need_t, need_v = [], []
        for t in self.tracks:
            if t["net"] != net or t["layer"] not in layers:
                continue
            x1, y1, x2, y2 = t["x1"], t["y1"], t["x2"], t["y2"]
            n = max(2, int(math.hypot(x2 - x1, y2 - y1)))
            for i in range(n + 1):
                gx, gy = self.to_grid(x1 + (x2 - x1) * i / n, y1 + (y2 - y1) * i / n)
                if 0 <= gx < self.GW and 0 <= gy < self.GH:
                    tree.add((t["layer"], gy * self.GW + gx))
        for v in self.vias:
            if v["net"] != net:
                continue
            if exclude_via and math.hypot(v["x"] - exclude_via[0], v["y"] - exclude_via[1]) < 2.0:
                continue
            gx, gy = self.to_grid(v["x"], v["y"])
            for L in layers:
                tree.add((L, gy * self.GW + gx))
        sc = self.pad_cells(start_pad, layers)
        if not sc:
            raise RuntimeError("no start grid in pad")
        sL, six = sc[0]
        found, parent, exp, _ = self.astar(sL, six, tree, blocked, via_ok, layers, pads_net, via_dia)
        if found is None:
            raise RuntimeError("route failed exp=%d" % exp)
        return self.path_to_routes(net, found, parent, layers, width, via_hole, via_dia)


def dedupe_vias(vias):
    seen, out = set(), []
    for v in vias:
        k = (v["net"], round(v["x"] * 2), round(v["y"] * 2))
        if k in seen:
            continue
        seen.add(k)
        out.append(v)
    return out


def parse_nets_arg(s):
    nets = []
    for part in s.split(";"):
        part = part.strip()
        if not part:
            continue
        name, width, layers, hole, dia = part.split(":")
        nets.append((name, float(width), [int(x) for x in layers.split(",")], float(hole), float(dia)))
    return nets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot")
    ap.add_argument("--mode", choices=["net", "pad"], default="net")
    ap.add_argument("--nets", default="", help='net:width:layers:hole:dia;... e.g. "PA8:8:1,2,16:8:16;PB15:8:1,2,16:8:16"')
    ap.add_argument("--net", default="")
    ap.add_argument("--pad", default="", help="D.N e.g. U1.24")
    ap.add_argument("--width", type=float, default=8.0)
    ap.add_argument("--layers", default="1,2,16")
    ap.add_argument("--hole", type=float, default=8.0)
    ap.add_argument("--dia", type=float, default=16.0)
    ap.add_argument("--exclude-via", default="")
    ap.add_argument("--step", type=float, default=2.0)
    ap.add_argument("--clearance", type=float, default=6.5)
    ap.add_argument("--margin", type=float, default=20.0)
    ap.add_argument("--max-exp", type=int, default=8000000)
    ap.add_argument("--out", default="pcb_route_plan.json")
    a = ap.parse_args()

    snap = json.load(open(a.snapshot, encoding="utf-8"))
    r = Router(snap, step=a.step, clearance=a.clearance, margin=a.margin, max_exp=a.max_exp)
    all_tracks, all_vias = [], []
    routed_nets = []
    if a.mode == "net":
        for (net, width, layers, hole, dia) in parse_nets_arg(a.nets):
            print("[route net]", net, "width", width, "layers", layers)
            tr, vi = r.route_net_full(net, width, layers, hole, dia)
            all_tracks.extend(tr); all_vias.extend(vi)
            routed_nets.append(net)
            print("  tracks=%d vias=%d" % (len(tr), len(vi)))
    else:
        excl = None
        if a.exclude_via:
            ex, ey = a.exclude_via.split(",")
            excl = (float(ex), float(ey))
        layers = [int(x) for x in a.layers.split(",")]
        pd, pn = a.pad.split(".")
        tr, vi = r.route_pad_to_net(a.net, pd, pn, a.width, layers, a.hole, a.dia, excl)
        all_tracks.extend(tr); all_vias.extend(vi)
        print("[route pad] %s.%s -> net %s: tracks=%d vias=%d" % (pd, pn, a.net, len(tr), len(vi)))

    all_vias = dedupe_vias(all_vias)
    if a.mode == "pad":
        existing = {
            (v["net"], round(v["x"] * 2), round(v["y"] * 2))
            for v in snap.get("vias", [])
        }
        all_vias = [
            v for v in all_vias
            if (v["net"], round(v["x"] * 2), round(v["y"] * 2)) not in existing
        ]
    plan = {"replace_nets": routed_nets, "tracks": all_tracks, "vias": all_vias}
    json.dump(plan, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("plan written:", a.out, "replace_nets", routed_nets, "tracks", len(all_tracks), "vias", len(all_vias))


if __name__ == "__main__":
    main()


