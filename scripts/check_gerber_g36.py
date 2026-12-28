"""Parse exported Gerber ZIP (G36..G37 copper polygons) to detect dead copper islands,
single-via stubs, mixed-net shorts, and optional teardrop fillets.

Usage:
    python scripts/check_gerber_g36.py <Gerber.zip> --meta <board_meta.json>
        [--expect-teardrops] [--min-area 250] [--teardrop-max-area 800] [--min-vias 2] [--json]
    python scripts/check_gerber_g36.py <Gerber.zip> --parse-only [--json]

board_meta.json schema (units in mil):
{
  "vias": [{"net": "GND", "x": 200.0, "y": -200.0, "outer_dia": 24.0}],
  "pads": [{"id": "H1.1", "net": "GND", "layer": 12, "x": 100.0, "y": -100.0, "w": 66.9, "h": 66.9}]
}

Notes:
- Teardrop filtering is OFF by default so small single-via copper slivers are
  not silently masked. Pass --expect-teardrops only after applying teardrops in
  JLCEDA; even then, polygons must stay tightly attached to a same-net pad/via.
- Full-region %LPC*% cutouts skip completely erased dark polygons without
  requiring external polygon-clipping libraries. Native JLCEDA DRC remains the
  authority for copper-to-copper shorting between separate polygons.
"""
import argparse
import json
import math
import os
import re
import sys
import zipfile
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import check_pcb_geom

COPPER_EXT_MAP = {
    ".gtl": ("Top", 1),
    ".gbl": ("Bottom", 2),
    ".g1": ("Inner1", 15),
    ".g2": ("Inner2", 16),
    ".g3": ("Inner3", 17),
    ".g4": ("Inner4", 18),
}

TH_LAYER = 12
COORD_RE = re.compile(r"([XYIJ])([+-]?\d+)")
FS_RE = re.compile(r"%FS[LT][AI]X(\d)(\d)Y(\d)(\d)\*%")


def polygon_area(pts):
    if len(pts) < 3:
        return 0.0
    area = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def point_in_poly(px, py, pts):
    inside = False
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if ((y1 > py) != (y2 > py)) and (
            px < (x2 - x1) * (py - y1) / ((y2 - y1) + 1e-15) + x1
        ):
            inside = not inside
    return inside


def dist_point_to_seg(px, py, x1, y1, x2, y2):
    vx, vy = x2 - x1, y2 - y1
    l2 = vx * vx + vy * vy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    return math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))


def dist_point_to_poly(px, py, pts):
    if point_in_poly(px, py, pts):
        return 0.0
    best = float("inf")
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        d = dist_point_to_seg(px, py, x1, y1, x2, y2)
        if d < best:
            best = d
    return best


def dist_poly_to_pad(pts, pad):
    """Exact minimum distance between a polygon and a normalized pad shape."""
    if point_in_poly(pad["x"], pad["y"], pts):
        return 0.0
    best = float("inf")
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        d = check_pcb_geom.dist_seg_to_pad(
            {"x1": x1, "y1": y1, "x2": x2, "y2": y2}, pad
        )
        if d < best:
            best = d
            if best <= 0.0:
                return 0.0
    return best


def point_in_or_on_poly(px, py, pts, tol=0.1):
    if point_in_poly(px, py, pts):
        return True
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if dist_point_to_seg(px, py, x1, y1, x2, y2) <= tol:
            return True
    return False


def poly_bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def is_fully_cleared_by_lpc(dark_bbox, dark_pts, clear_regions_after, tol=0.1):
    if not clear_regions_after:
        return False
    n = len(dark_pts)
    cx = sum(p[0] for p in dark_pts) / n
    cy = sum(p[1] for p in dark_pts) / n
    samples = list(dark_pts)
    samples.append((cx, cy))
    for i in range(n):
        x1, y1 = dark_pts[i]
        x2, y2 = dark_pts[(i + 1) % n]
        samples.append(((x1 + x2) * 0.5, (y1 + y2) * 0.5))

    for c_bbox, c_pts in clear_regions_after:
        if (
            dark_bbox[0] < c_bbox[0] - tol
            or dark_bbox[2] > c_bbox[2] + tol
            or dark_bbox[1] < c_bbox[1] - tol
            or dark_bbox[3] > c_bbox[3] + tol
        ):
            continue
        if all(point_in_or_on_poly(px, py, c_pts, tol=tol) for px, py in samples):
            return True
    return False


def is_cleared_by_subsequent_lpc(px, py, clear_regions_after):
    for c_bbox, c_pts in clear_regions_after:
        if px < c_bbox[0] or px > c_bbox[2] or py < c_bbox[1] or py > c_bbox[3]:
            continue
        if point_in_poly(px, py, c_pts):
            return True
    return False


def is_compact_teardrop_attachment(pts, area, teardrop_max_area, hit_vias, hit_pads):
    """Return True iff polygon is a compact teardrop fillet (GUI arc crescent OR
    add_teardrops.py convex-hull Fill wrapping a circular via or through-hole pad).

    GUI arc teardrops export only the outer neck (~300..800 mil^2), whereas
    add_teardrops.py creates a convex-hull Fill covering the anchor circle +
    0.75*D taper (~700..900 mil^2 on 24 mil vias, ~3200..5000 mil^2 on 63..79 mil
    circular through-hole pads). Scaling both max_reach and allowed area by the
    contacted anchor's radius cleanly accepts both forms while still rejecting
    long single-via antenna tongues and large un-stitched copper islands.
    """
    for v in hit_vias:
        r = v["r"]
        max_reach = r + max(32.0, r * 1.75)
        max_area = max(teardrop_max_area, (math.pi + 3.8) * r * r)
        if area <= max_area and all(math.hypot(px - v["x"], py - v["y"]) <= max_reach for px, py in pts):
            return True
    for p in hit_pads:
        r = p["outer_r"]
        max_reach = r + max(32.0, r * 1.75)
        max_area = max(teardrop_max_area, (math.pi + 3.8) * r * r)
        if area <= max_area and all(math.hypot(px - p["x"], py - p["y"]) <= max_reach for px, py in pts):
            return True
    return False


def sample_arc(x0, y0, x1, y1, cx, cy, cw, steps=12):
    r = math.hypot(x0 - cx, y0 - cy)
    if r <= 1e-9:
        return [(x1, y1)]
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if cw:
        da = a0 - a1
        if da <= 0:
            da += 2 * math.pi
        if abs(x0 - x1) < 1e-6 and abs(y0 - y1) < 1e-6:
            da = 2 * math.pi
        angles = [a0 - da * k / steps for k in range(1, steps + 1)]
    else:
        da = a1 - a0
        if da <= 0:
            da += 2 * math.pi
        if abs(x0 - x1) < 1e-6 and abs(y0 - y1) < 1e-6:
            da = 2 * math.pi
        angles = [a0 + da * k / steps for k in range(1, steps + 1)]
    out = [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in angles[:-1]]
    out.append((x1, y1))
    return out


def parse_g36_regions(gerber_text):
    x_dec, y_dec = 4, 4
    unit_to_mil = 1000.0
    polarity = "D"
    in_region = False
    interp = "G01"
    cur_x, cur_y = 0.0, 0.0
    cur_poly = []
    regions = []

    for raw_line in gerber_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("%"):
            m = FS_RE.search(line)
            if m:
                x_dec = int(m.group(2))
                y_dec = int(m.group(4))
            if "%MOMM*%" in line:
                unit_to_mil = 1000.0 / 25.4
            elif "%MOIN*%" in line:
                unit_to_mil = 1000.0
            if "%LPD*%" in line:
                polarity = "D"
            elif "%LPC*%" in line:
                polarity = "C"
            continue

        for cmd in line.split("*"):
            cmd = cmd.strip()
            if not cmd or cmd.startswith("G04"):
                continue
            if "G36" in cmd:
                in_region = True
                cur_poly = []
                continue
            if "G37" in cmd:
                if in_region and len(cur_poly) >= 3:
                    regions.append((polarity, cur_poly))
                in_region = False
                cur_poly = []
                continue

            if "G01" in cmd or (cmd.startswith("G1") and not cmd.startswith("G10")):
                interp = "G01"
            elif "G02" in cmd or cmd.startswith("G2"):
                interp = "G02"
            elif "G03" in cmd or cmd.startswith("G3"):
                interp = "G03"

            coords = dict(COORD_RE.findall(cmd))
            if not coords and not ("D01" in cmd or "D02" in cmd):
                continue

            nx = int(coords["X"]) / (10 ** x_dec) * unit_to_mil if "X" in coords else cur_x
            ny = int(coords["Y"]) / (10 ** y_dec) * unit_to_mil if "Y" in coords else cur_y
            oi = int(coords["I"]) / (10 ** x_dec) * unit_to_mil if "I" in coords else 0.0
            oj = int(coords["J"]) / (10 ** y_dec) * unit_to_mil if "J" in coords else 0.0

            if "D02" in cmd:
                if in_region and len(cur_poly) >= 3:
                    regions.append((polarity, cur_poly))
                cur_poly = [(nx, ny)] if in_region else []
            elif "D01" in cmd and in_region:
                if not cur_poly:
                    cur_poly = [(cur_x, cur_y)]
                if interp in ("G02", "G03") and ("I" in coords or "J" in coords):
                    arc_pts = sample_arc(cur_x, cur_y, nx, ny, cur_x + oi, cur_y + oj, cw=(interp == "G02"))
                    cur_poly.extend(arc_pts)
                else:
                    cur_poly.append((nx, ny))

            cur_x, cur_y = nx, ny

    return regions


def load_board_meta(meta_path):
    if isinstance(meta_path, dict):
        meta = meta_path
    else:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    if not isinstance(meta, dict):
        raise ValueError("board_meta.json root must be a JSON object")
    if "vias" not in meta or "pads" not in meta:
        raise ValueError("board_meta.json must contain both 'vias' and 'pads' lists")
    if not isinstance(meta["vias"], list) or not isinstance(meta["pads"], list):
        raise ValueError("'vias' and 'pads' in board_meta.json must be lists")

    vias = []
    for v in meta["vias"]:
        r = float(v.get("outer_dia", v.get("diameter", 24.0))) / 2.0
        vias.append({"net": str(v.get("net", "")).strip(), "x": float(v["x"]), "y": float(v["y"]), "r": r})
    pads = []
    for p in meta["pads"]:
        pad = check_pcb_geom.normalize_pad(p)
        pad["net"] = str(pad.get("net", "")).strip()
        pad["outer_r"] = max(pad["w"], pad["h"]) / 2.0
        pads.append(pad)
    return vias, pads


def analyze_gerber(
    gerber_path,
    meta_path=None,
    parse_only=False,
    expect_teardrops=False,
    min_area=250.0,
    teardrop_max_area=800.0,
    min_vias=2,
):
    if not meta_path and not parse_only:
        return {
            "passed": False,
            "error": "missing --meta <board_meta.json>; pass --meta for dead-copper verification or --parse-only to inspect G36 counts only",
            "summary": {"layers_scanned": 0},
            "layers": {},
        }

    vias, pads = ([], [])
    if meta_path:
        vias, pads = load_board_meta(meta_path)

    layer_files = []
    if zipfile.is_zipfile(gerber_path):
        with zipfile.ZipFile(gerber_path, "r") as zf:
            for name in zf.namelist():
                ext = os.path.splitext(name)[1].lower()
                if ext in COPPER_EXT_MAP:
                    layer_name, layer_id = COPPER_EXT_MAP[ext]
                    text = zf.read(name).decode("utf-8", errors="ignore")
                    layer_files.append((name, layer_name, layer_id, text))
    elif os.path.isdir(gerber_path):
        for fn in sorted(os.listdir(gerber_path)):
            ext = os.path.splitext(fn)[1].lower()
            if ext in COPPER_EXT_MAP:
                layer_name, layer_id = COPPER_EXT_MAP[ext]
                with open(os.path.join(gerber_path, fn), "r", encoding="utf-8", errors="ignore") as f:
                    layer_files.append((fn, layer_name, layer_id, f.read()))
    else:
        raise FileNotFoundError(f"Gerber path must be a .zip or directory: {gerber_path}")

    if not layer_files:
        return {
            "passed": False,
            "error": f"no copper layer files (.GTL/.GBL/.G1/.G2...) found in {gerber_path}",
            "summary": {"layers_scanned": 0},
            "layers": {},
        }

    report_layers = {}
    total_islands = 0
    total_single_via = 0
    total_thermal_stubs = 0
    total_mixed_net = 0
    total_teardrops = 0
    total_lpc = 0
    total_lpc_fully_cleared = 0

    for fname, layer_name, layer_id, text in layer_files:
        regions = parse_g36_regions(text)
        dark_regions = [(seq, pts) for seq, (pol, pts) in enumerate(regions) if pol == "D"]
        clear_regions = [(seq, poly_bbox(pts), pts) for seq, (pol, pts) in enumerate(regions) if pol == "C"]
        total_lpc += len(clear_regions)

        layer_pads = [p for p in pads if p["layer"] == TH_LAYER or p["layer"] == layer_id]

        stats = {
            "file": fname,
            "layer_id": layer_id,
            "total_g36": len(dark_regions),
            "lpc_clear_regions": len(clear_regions),
            "lpc_fully_cleared": 0,
            "checked_g36": 0,
            "teardrop_fillets": 0,
            "ok_multi_via": 0,
            "single_via_copper": 0,
            "thermal_stubs": 0,
            "mixed_net_copper": 0,
            "islands": 0,
            "issues": [],
        }

        for idx, (seq, pts) in enumerate(dark_regions):
            area = polygon_area(pts)
            if area < min_area:
                continue

            b = poly_bbox(pts)
            bbox = (round(b[0], 1), round(b[1], 1), round(b[2], 1), round(b[3], 1))
            subsequent_clears = [(cb, cp) for cseq, cb, cp in clear_regions if cseq > seq]

            if is_fully_cleared_by_lpc(b, pts, subsequent_clears):
                stats["lpc_fully_cleared"] += 1
                total_lpc_fully_cleared += 1
                continue

            stats["checked_g36"] += 1
            if parse_only:
                continue

            vias_by_net = defaultdict(int)
            hit_vias = []
            for v in vias:
                if v["x"] < b[0] - v["r"] - 5 or v["x"] > b[2] + v["r"] + 5:
                    continue
                if v["y"] < b[1] - v["r"] - 5 or v["y"] > b[3] + v["r"] + 5:
                    continue
                if dist_point_to_poly(v["x"], v["y"], pts) <= v["r"] + 2.0:
                    if is_cleared_by_subsequent_lpc(v["x"], v["y"], subsequent_clears):
                        continue
                    vias_by_net[v["net"] or "__UNNAMED__"] += 1
                    hit_vias.append(v)

            pads_by_net = defaultdict(int)
            hit_pads = []
            for p in layer_pads:
                reach = p["outer_r"] + 6.0
                if p["x"] < b[0] - reach or p["x"] > b[2] + reach:
                    continue
                if p["y"] < b[1] - reach or p["y"] > b[3] + reach:
                    continue
                if dist_point_to_poly(p["x"], p["y"], pts) > reach:
                    continue
                if dist_poly_to_pad(pts, p) <= 6.0:
                    if is_cleared_by_subsequent_lpc(p["x"], p["y"], subsequent_clears):
                        continue
                    pads_by_net[p["net"] or "__UNNAMED__"] += 1
                    hit_pads.append(p)

            named_nets = {n for n in (set(vias_by_net) | set(pads_by_net)) if n != "__UNNAMED__"}
            total_via_hits = sum(vias_by_net.values())
            total_pad_hits = sum(pads_by_net.values())

            if len(named_nets) > 1:
                stats["mixed_net_copper"] += 1
                total_mixed_net += 1
                stats["issues"].append(
                    {
                        "type": "MIXED_NET_COPPER",
                        "poly_idx": idx,
                        "area_mil2": round(area, 1),
                        "nets": sorted(named_nets),
                        "vias_by_net": dict(vias_by_net),
                        "pads_by_net": dict(pads_by_net),
                        "bbox": bbox,
                    }
                )
                continue

            if (
                expect_teardrops
                and (total_via_hits > 0 or total_pad_hits > 0)
                and is_compact_teardrop_attachment(pts, area, teardrop_max_area, hit_vias, hit_pads)
            ):
                stats["teardrop_fillets"] += 1
                total_teardrops += 1
                continue

            same_net_vias = max(vias_by_net.values()) if vias_by_net else 0
            same_net_pads = max(pads_by_net.values()) if pads_by_net else 0

            if same_net_vias == 0 and same_net_pads == 0:
                stats["islands"] += 1
                total_islands += 1
                stats["issues"].append(
                    {"type": "ISLAND", "poly_idx": idx, "area_mil2": round(area, 1), "bbox": bbox}
                )
            elif same_net_vias == 0 and same_net_pads > 0:
                stats["thermal_stubs"] += 1
                total_thermal_stubs += 1
                stats["issues"].append(
                    {
                        "type": "THERMAL_STUB_0VIA",
                        "poly_idx": idx,
                        "area_mil2": round(area, 1),
                        "pads": same_net_pads,
                        "bbox": bbox,
                    }
                )
            elif same_net_vias < min_vias:
                stats["single_via_copper"] += 1
                total_single_via += 1
                stats["issues"].append(
                    {
                        "type": "SINGLE_VIA_COPPER",
                        "poly_idx": idx,
                        "area_mil2": round(area, 1),
                        "vias": same_net_vias,
                        "pads": same_net_pads,
                        "bbox": bbox,
                    }
                )
            else:
                stats["ok_multi_via"] += 1

        report_layers[layer_name] = stats

    passed = (
        True
        if parse_only
        else (
            total_islands == 0
            and total_thermal_stubs == 0
            and total_single_via == 0
            and total_mixed_net == 0
        )
    )
    return {
        "passed": passed,
        "parse_only": parse_only,
        "expect_teardrops": expect_teardrops,
        "summary": {
            "layers_scanned": len(report_layers),
            "islands": total_islands,
            "thermal_stubs": total_thermal_stubs,
            "single_via_copper": total_single_via,
            "mixed_net_copper": total_mixed_net,
            "teardrop_fillets_filtered": total_teardrops,
            "lpc_clear_regions": total_lpc,
            "lpc_fully_cleared": total_lpc_fully_cleared,
        },
        "layers": report_layers,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Analyze Gerber G36..G37 copper polygons for dead copper islands."
    )
    parser.add_argument("gerber_path", help="Path to Gerber.zip or extracted Gerber folder")
    parser.add_argument("--meta", help="Path to board_meta.json containing vias & pads (mil)")
    parser.add_argument(
        "--parse-only",
        action="store_true",
        help="Explicitly allow parsing G36 counts without --meta connectivity checks",
    )
    parser.add_argument(
        "--expect-teardrops",
        action="store_true",
        help="Enable compact teardrop fillet filtering (OFF by default to prevent hiding real single-via slivers)",
    )
    parser.add_argument("--min-area", type=float, default=250.0, help="Ignore G36 smaller than this mil^2 (default: 250)")
    parser.add_argument(
        "--teardrop-max-area",
        type=float,
        default=800.0,
        help="Max area mil^2 to classify compact attached G36 as teardrop fillet when --expect-teardrops is set (default: 800)",
    )
    parser.add_argument(
        "--min-vias",
        type=int,
        default=2,
        help="Required minimum same-net stitching vias per copper region (default: 2)",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    args = parser.parse_args()

    result = analyze_gerber(
        args.gerber_path,
        meta_path=args.meta,
        parse_only=args.parse_only,
        expect_teardrops=args.expect_teardrops,
        min_area=args.min_area,
        teardrop_max_area=args.teardrop_max_area,
        min_vias=args.min_vias,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if "error" in result:
            print("GERBER G36 CHECK: FAIL |", result["error"], file=sys.stderr)
            return 1
        s = result["summary"]
        status = "PARSE-ONLY" if result["parse_only"] else ("PASS" if result["passed"] else "FAIL")
        td_mode = "ON" if result["expect_teardrops"] else "OFF"
        print(
            f"GERBER G36 CHECK: {status} | layers={s['layers_scanned']} teardrop_filter={td_mode} "
            f"islands={s['islands']} thermal_stubs={s['thermal_stubs']} "
            f"single_via={s['single_via_copper']} mixed_net={s['mixed_net_copper']} "
            f"teardrops_filtered={s['teardrop_fillets_filtered']} "
            f"lpc_clear={s['lpc_clear_regions']} lpc_erased={s['lpc_fully_cleared']}"
        )
        for lname, st in result["layers"].items():
            print(
                f"  [{lname}] file={st['file']} g36={st['total_g36']} lpc={st['lpc_clear_regions']} "
                f"erased={st['lpc_fully_cleared']} checked={st['checked_g36']} ok={st['ok_multi_via']} "
                f"teardrops={st['teardrop_fillets']} islands={st['islands']} stubs={st['thermal_stubs']} "
                f"single_via={st['single_via_copper']} mixed_net={st['mixed_net_copper']}"
            )
            for iss in st["issues"][:10]:
                print("    ISSUE:", iss)

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
