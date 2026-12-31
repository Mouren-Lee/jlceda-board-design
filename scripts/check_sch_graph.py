"""Offline schematic graph & geometry assertion checker (6 hard invariants).

Usage:
    python scripts/check_sch_graph.py <sch_plan.json> [--json] [--allow-cross]

Expected JSON schema (pins and wires are required):
{
  "pins": [
    {"id": "U1.1", "net": "+3V3", "x": 100, "y": 200, "nc": false}
  ],
  "wires": [
    {"net": "+3V3", "x1": 100, "y1": 200, "x2": 150, "y2": 200}
  ],
  "flags": [
    {"net": "+3V3", "x": 150, "y": 220, "type": "Power"}
  ],
  "labels": [
    {"net": "UART_TX", "x": 300, "y": 200}
  ],
  "sheet": {
    "page_bbox": [0, 0, 1655, 1170],
    "title_block_bbox": [985, 0, 1655, 200]
  },
  "zones": [
    {"id": "zone1", "bbox": [25, 800, 595, 1130]}
  ],
  "exempt_cross_nets": [["+3V3", "GND"]]
}

Note:
- JLCEDA Pro requires same-net T-junctions to split the long wire into segments
  sharing an exact endpoint; an unsplit T-junction fails here with
  [UNSPLIT-T-JUNCTION] rather than being treated as connected.
- When ``sheet.page_bbox`` / ``sheet.title_block_bbox`` are present (the live
  snapshot exporter adds them), strict layout mode also rejects components,
  texts, or wires outside the page or overlapping the title block.
- When ``zones`` are present, every component with a body BBox must be fully
  contained in at least one main partition zone rectangle (excluding
  ``dnp_mask`` overlays); otherwise strict layout mode reports ``[OUTSIDE-ZONE]``.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict

EPS = 1e-6
POWER_RAIL_RE = re.compile(r"(?i)^(\+?3v3|\+?3\.3v|\+?5v|vdd|vdda|vcc|vbus|\+?1v8|\+?2v5)$")
HIGH_VOLTAGE_RAIL_RE = re.compile(r"(?i)^(\+?(9|12|15|20|24)v|vbus_pd|vin_12v|vin_24v)$")
I2C_NET_RE = re.compile(r"(?i)(^|_)(sda|scl)\d*($|_)")
LSE_NET_RE = re.compile(r"(?i)(^|_)(pc14|pc15|osc32_in|osc32_out)($|_)")


def quant(x, y):
    return (round(float(x), 2), round(float(y), 2))


def seg_orientation(s):
    x1, y1, x2, y2 = s["x1"], s["y1"], s["x2"], s["y2"]
    if abs(y1 - y2) <= EPS and abs(x1 - x2) > EPS:
        return "H"
    if abs(x1 - x2) <= EPS and abs(y1 - y2) > EPS:
        return "V"
    if abs(x1 - x2) <= EPS and abs(y1 - y2) <= EPS:
        return "ZERO"
    return "DIAG"


def point_on_segment(px, py, s, strict_interior=False):
    x1, y1, x2, y2 = s["x1"], s["y1"], s["x2"], s["y2"]
    cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
    if abs(cross) > 1e-3:
        return False
    min_x, max_x = min(x1, x2), max(x1, x2)
    min_y, max_y = min(y1, y2), max(y1, y2)
    if px < min_x - 1e-3 or px > max_x + 1e-3 or py < min_y - 1e-3 or py > max_y + 1e-3:
        return False
    if strict_interior:
        if (abs(px - x1) <= 1e-3 and abs(py - y1) <= 1e-3) or (
            abs(px - x2) <= 1e-3 and abs(py - y2) <= 1e-3
        ):
            return False
    return True


def collinear_overlap(s, t):
    os_ = seg_orientation(s)
    ot_ = seg_orientation(t)
    if os_ != ot_ or os_ not in ("H", "V"):
        return False
    if os_ == "H":
        if abs(s["y1"] - t["y1"]) > 1e-3:
            return False
        a0, a1 = sorted((s["x1"], s["x2"]))
        b0, b1 = sorted((t["x1"], t["x2"]))
        return min(a1, b1) - max(a0, b0) > 1e-3
    if abs(s["x1"] - t["x1"]) > 1e-3:
        return False
    a0, a1 = sorted((s["y1"], s["y2"]))
    b0, b1 = sorted((t["y1"], t["y2"]))
    return min(a1, b1) - max(a0, b0) > 1e-3


def validate_schema(data):
    if not isinstance(data, dict):
        return ["[SCHEMA] root JSON must be an object"]
    errs = []
    if "pins" not in data:
        errs.append("[SCHEMA] missing required top-level key 'pins'")
    elif not isinstance(data["pins"], (list, dict)):
        errs.append("[SCHEMA] 'pins' must be a list or object")
    if "wires" not in data:
        errs.append("[SCHEMA] missing required top-level key 'wires'")
    elif not isinstance(data["wires"], list):
        errs.append("[SCHEMA] 'wires' must be a list")
    for opt in ("flags", "labels", "exempt_cross_nets", "components", "texts", "zones"):
        if opt in data and not isinstance(data[opt], list):
            errs.append(f"[SCHEMA] optional key '{opt}' must be a list")
    return errs


def _seg_intersects_aabb(seg, bbox, inset=0.0):
    """Return True if an orthogonal/general wire segment intersects AABB ``[xmin, ymin, xmax, ymax]``."""
    if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
        return False
    xmin, ymin, xmax, ymax = (
        float(bbox[0]) + inset,
        float(bbox[1]) + inset,
        float(bbox[2]) - inset,
        float(bbox[3]) - inset,
    )
    if xmax <= xmin or ymax <= ymin:
        return False
    x1, y1, x2, y2 = float(seg["x1"]), float(seg["y1"]), float(seg["x2"]), float(seg["y2"])
    if max(x1, x2) < xmin or min(x1, x2) > xmax or max(y1, y2) < ymin or min(y1, y2) > ymax:
        return False
    if abs(y1 - y2) <= 1e-3:
        return ymin <= y1 <= ymax and max(min(x1, x2), xmin) <= min(max(x1, x2), xmax)
    if abs(x1 - x2) <= 1e-3:
        return xmin <= x1 <= xmax and max(min(y1, y2), ymin) <= min(max(y1, y2), ymax)
    # Fallback Liang-Barsky clip for diagonal segments
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - xmin), (dx, xmax - x1), (-dy, y1 - ymin), (dy, ymax - y1)):
        if abs(p) <= 1e-12:
            if q < 0:
                return False
        else:
            r = q / p
            if p < 0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _valid_bbox(value):
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        return False
    try:
        xmin, ymin, xmax, ymax = (float(value[i]) for i in range(4))
    except (TypeError, ValueError):
        return False
    return xmax > xmin and ymax > ymin


def _bbox_intersects(a, b):
    if not _valid_bbox(a) or not _valid_bbox(b):
        return False
    return not (
        float(a[2]) <= float(b[0])
        or float(b[2]) <= float(a[0])
        or float(a[3]) <= float(b[1])
        or float(b[3]) <= float(a[1])
    )


def _bbox_inside(inner, outer, tol=1.0):
    if not _valid_bbox(inner) or not _valid_bbox(outer):
        return True
    return (
        float(inner[0]) >= float(outer[0]) - tol
        and float(inner[1]) >= float(outer[1]) - tol
        and float(inner[2]) <= float(outer[2]) + tol
        and float(inner[3]) <= float(outer[3]) + tol
    )


def _point_inside_bbox(x, y, bbox, tol=1.0):
    if not _valid_bbox(bbox):
        return True
    return (
        float(bbox[0]) - tol <= float(x) <= float(bbox[2]) + tol
        and float(bbox[1]) - tol <= float(y) <= float(bbox[3]) + tol
    )


def _pin_designator(pin):
    des = str(pin.get("designator") or "").strip()
    if des:
        return des
    pid = str(pin.get("id") or "").strip()
    if "." in pid:
        return pid.split(".", 1)[0].strip()
    return ""


def _check_hardware_erc(pins, components):
    """Run lightweight netlist-level embedded hardware ERC-Plus lint checks."""
    hw_warnings = []
    comp_meta = {}
    for comp in components:
        if isinstance(comp, dict) and comp.get("designator"):
            comp_meta[str(comp["designator"]).strip()] = comp

    net_designators = defaultdict(set)
    for p in pins:
        if p.get("nc"):
            continue
        net = str(p.get("net") or "").strip()
        des = _pin_designator(p)
        pname = str(p.get("pin_name") or p.get("name") or "").strip()
        pid = str(p.get("id") or "").strip()
        if net and des:
            net_designators[net].add(des)

        # 1) BOOT0 directly tied to hard power rail without 10k series resistor
        if (re.search(r"(?i)\bboot0\b", pname) or re.search(r"(?i)\.boot0$", pid)) and POWER_RAIL_RE.match(net):
            hw_warnings.append(
                f"[ERC-BOOT0-DIRECT-VDD] pin={pid or pname} is tied directly to power rail '{net}' without a 10k series resistor"
            )

        # 2) USBLC6 VBUS pin tied to >5.5V PD/high-voltage rail
        comp_name = str((comp_meta.get(des) or {}).get("name") or "")
        if "USBLC6" in comp_name.upper() and HIGH_VOLTAGE_RAIL_RE.match(net):
            hw_warnings.append(
                f"[ERC-USBLC6-HIGH-VBUS] {des} ({comp_name}) pin={pid} connected to high-voltage rail '{net}' (>5.5V max rating)"
            )

    for net, des_set in sorted(net_designators.items()):
        # 3) I2C SDA/SCL missing pull-up resistor
        if I2C_NET_RE.search(net):
            has_resistor = any(re.match(r"(?i)^r[np]?\d+$", d) for d in des_set)
            if len(des_set) >= 2 and not has_resistor:
                hw_warnings.append(
                    f"[ERC-I2C-NO-PULLUP] I2C net '{net}' connects {sorted(des_set)} without any R* pull-up resistor"
                )
        # 4) 32.768kHz LSE crystal net simultaneously routed directly to header H*/J*/P*
        if LSE_NET_RE.search(net):
            has_xtal = any(re.match(r"(?i)^(y|x)\d+$", d) for d in des_set)
            headers = sorted(d for d in des_set if re.match(r"(?i)^(h|j|p|cn)\d+$", d))
            if has_xtal and headers:
                hw_warnings.append(
                    f"[ERC-LSE-HEADER-STUB] LSE crystal net '{net}' connects crystal and header {headers} directly without 0-ohm isolation"
                )
    return hw_warnings


def check_schematic(data, allow_cross=False, strict_layout=False):
    schema_errors = validate_schema(data)
    if schema_errors:
        return {
            "passed": False,
            "summary": {
                "pins": 0,
                "wires": 0,
                "flags": 0,
                "labels": 0,
                "errors": len(schema_errors),
                "warnings": 0,
            },
            "errors": schema_errors,
            "warnings": [],
        }

    pins_raw = data["pins"]
    if isinstance(pins_raw, dict):
        pins = [{"id": k, **v} for k, v in pins_raw.items()]
    else:
        pins = list(pins_raw)
    wires = list(data["wires"])
    flags = list(data.get("flags", []))
    labels = list(data.get("labels", []))
    components = list(data.get("components", []))
    texts = list(data.get("texts", []))
    exempt_pairs = {
        tuple(sorted(pair)) for pair in data.get("exempt_cross_nets", []) if len(pair) == 2
    }

    errors = []
    warnings = []

    for idx, w in enumerate(wires):
        if seg_orientation(w) == "ZERO":
            errors.append(
                f"[WIRE-ZERO] wire#{idx} net={w.get('net')} zero-length at ({w['x1']},{w['y1']})"
            )

    # 1) Connectivity completeness per net (endpoint graph mirrors JLCEDA netlist semantics)
    adj_by_net = defaultdict(lambda: defaultdict(set))
    nodes_by_net = defaultdict(set)
    wires_by_net = defaultdict(list)
    for w in wires:
        net = w.get("net", "")
        p1 = quant(w["x1"], w["y1"])
        p2 = quant(w["x2"], w["y2"])
        adj_by_net[net][p1].add(p2)
        adj_by_net[net][p2].add(p1)
        nodes_by_net[net].add(p1)
        nodes_by_net[net].add(p2)
        wires_by_net[net].append(w)

    pin_pts_by_net = defaultdict(set)
    for p in pins:
        if p.get("nc"):
            continue
        net = p.get("net", "")
        pt = quant(p["x"], p["y"])
        pin_pts_by_net[net].add(pt)
        if pt not in nodes_by_net[net]:
            direct_anchor = any(
                quant(a["x"], a["y"]) == pt and a.get("net") == net
                for a in (flags + labels)
            )
            if not direct_anchor:
                errors.append(
                    f"[UNCONNECTED-PIN] pin={p.get('id')} net={net} at {pt} has no connected wire/flag/label"
                )

    anchor_pts_by_net = defaultdict(set)
    for a in flags + labels:
        anchor_pts_by_net[a.get("net", "")].add(quant(a["x"], a["y"]))

    for net, nodes in nodes_by_net.items():
        visited = set()
        islands = []
        for n in nodes:
            if n in visited:
                continue
            comp = set()
            stack = [n]
            while stack:
                cur = stack.pop()
                if cur in comp:
                    continue
                comp.add(cur)
                for nxt in adj_by_net[net][cur]:
                    if nxt not in comp:
                        stack.append(nxt)
            visited |= comp
            islands.append(comp)

        if len(islands) == 1:
            isl = islands[0]
            if not (isl & pin_pts_by_net[net]) and not (isl & anchor_pts_by_net[net]):
                errors.append(
                    f"[ISLAND-NO-ANCHOR] net={net} isolated wire loop/component ({len(isl)} pts) touches no pin/flag/label"
                )
        else:
            for idx, isl in enumerate(islands):
                if not (isl & anchor_pts_by_net[net]):
                    errors.append(
                        f"[ISLAND-NO-ANCHOR] net={net} island#{idx} ({len(isl)} pts) has no NetFlag/NetLabel to bridge"
                    )
        # Check duplicate same-net NetLabels on a single already-wired island
        for idx, isl in enumerate(islands):
            isl_labels = [
                lb for lb in labels
                if lb.get("net", "") == net and quant(lb["x"], lb["y"]) in isl
            ]
            if len(isl_labels) >= 2:
                msg = (
                    f"[DUPLICATE-ISLAND-LABEL] net={net} single connected wire island has "
                    f"{len(isl_labels)} redundant NetLabels at {[quant(lb['x'], lb['y']) for lb in isl_labels]}"
                )
                if strict_layout:
                    errors.append(msg)
                else:
                    warnings.append(msg)

    # 2) Short check:
    #    - foreign-net NetFlag/NetLabel overlapping at the same point
    #    - wire touching foreign/NC pin OR foreign NetFlag/NetLabel
    anchors_tagged = [("NetFlag", f) for f in flags] + [("NetLabel", l) for l in labels]
    anchor_nets_by_pt = defaultdict(set)
    for _, a in anchors_tagged:
        anchor_nets_by_pt[quant(a["x"], a["y"])].add(a.get("net", ""))
    for pt, nets in anchor_nets_by_pt.items():
        if len(nets) > 1:
            errors.append(
                f"[ANCHOR-OVERLAP-SHORT] foreign NetFlag/NetLabel nets {sorted(nets)} overlap at {pt}"
            )

    for idx, w in enumerate(wires):
        wnet = w.get("net", "")
        for p in pins:
            pnet = p.get("net", "")
            if not p.get("nc") and pnet == wnet:
                continue
            if point_on_segment(p["x"], p["y"], w, strict_interior=False):
                errors.append(
                    f"[PIN-SHORT] wire#{idx} net={wnet} touches foreign/NC pin={p.get('id')} (net={pnet}, nc={p.get('nc')}) at ({p['x']},{p['y']})"
                )
        for kind, a in anchors_tagged:
            anet = a.get("net", "")
            if anet == wnet:
                continue
            if point_on_segment(a["x"], a["y"], w, strict_interior=False):
                errors.append(
                    f"[ANCHOR-SHORT] wire#{idx} net={wnet} touches foreign {kind}(net={anet}) at ({a['x']},{a['y']})"
                )

    # 3, 4, 6) Wire-to-wire checks
    n_wires = len(wires)
    for i in range(n_wires):
        s = wires[i]
        s_net = s.get("net", "")
        s_ori = seg_orientation(s)
        for j in range(i + 1, n_wires):
            t = wires[j]
            t_net = t.get("net", "")
            if collinear_overlap(s, t):
                tag = "SAME-NET-OVERLAP" if s_net == t_net else "DIFF-NET-OVERLAP"
                errors.append(f"[{tag}] wire#{i}({s_net}) vs wire#{j}({t_net})")
                continue
            if s_net == t_net:
                continue

            for pt_x, pt_y in ((s["x1"], s["y1"]), (s["x2"], s["y2"])):
                if point_on_segment(pt_x, pt_y, t, strict_interior=False):
                    errors.append(
                        f"[VERTEX-TOUCH] wire#{i}({s_net}) endpoint ({pt_x},{pt_y}) touches wire#{j}({t_net})"
                    )
            for pt_x, pt_y in ((t["x1"], t["y1"]), (t["x2"], t["y2"])):
                if point_on_segment(pt_x, pt_y, s, strict_interior=False):
                    errors.append(
                        f"[VERTEX-TOUCH] wire#{j}({t_net}) endpoint ({pt_x},{pt_y}) touches wire#{i}({s_net})"
                    )

            t_ori = seg_orientation(t)
            if {s_ori, t_ori} == {"H", "V"}:
                h, v = (s, t) if s_ori == "H" else (t, s)
                hx0, hx1 = sorted((h["x1"], h["x2"]))
                vy0, vy1 = sorted((v["y1"], v["y2"]))
                if hx0 + 1e-3 < v["x1"] < hx1 - 1e-3 and vy0 + 1e-3 < h["y1"] < vy1 - 1e-3:
                    pair = tuple(sorted((s_net, t_net)))
                    msg = f"[ORTHO-CROSS] {h.get('net')}@y={h['y1']} x {v.get('net')}@x={v['x1']}"
                    if allow_cross or pair in exempt_pairs:
                        warnings.append(msg)
                    else:
                        errors.append(msg)

    # 5) Zero degree-1 dangling wire stubs (distinguish unsplit same-net T-junctions)
    deg_by_net = defaultdict(Counter)
    for w in wires:
        net = w.get("net", "")
        deg_by_net[net][quant(w["x1"], w["y1"])] += 1
        deg_by_net[net][quant(w["x2"], w["y2"])] += 1

    valid_terminals_by_net = defaultdict(set)
    for p in pins:
        if not p.get("nc"):
            valid_terminals_by_net[p.get("net", "")].add(quant(p["x"], p["y"]))
    for a in flags + labels:
        valid_terminals_by_net[a.get("net", "")].add(quant(a["x"], a["y"]))

    for net, deg in deg_by_net.items():
        valid_pts = valid_terminals_by_net[net]
        net_wires = wires_by_net[net]
        for pt, d in deg.items():
            if d == 1 and pt not in valid_pts:
                is_unsplit_t = any(
                    point_on_segment(pt[0], pt[1], w, strict_interior=True)
                    for w in net_wires
                )
                if is_unsplit_t:
                    errors.append(
                        f"[UNSPLIT-T-JUNCTION] net={net} endpoint {pt} lands inside another same-net wire (split long wire at T-junction for JLCEDA)"
                    )
                else:
                    errors.append(
                        f"[DANGLING-WIRE-STUB] net={net} degree-1 wire endpoint at {pt} hits no same-net pin/flag/label"
                    )

    # 7) Optional visual layout collision checks (text-over-wire, wire-through-component-body)
    own_pin_pts_by_des = defaultdict(set)
    for p in pins:
        pdes = _pin_designator(p)
        if pdes:
            own_pin_pts_by_des[pdes].add(quant(p["x"], p["y"]))

    layout_issues = []
    sheet = data.get("sheet") if isinstance(data.get("sheet"), dict) else {}
    page_bbox = sheet.get("page_bbox")
    title_block_bbox = sheet.get("title_block_bbox")
    zones = data.get("zones") if isinstance(data.get("zones"), list) else []
    zone_bboxes = [
        z.get("bbox") for z in zones
        if isinstance(z, dict)
        and z.get("kind") != "dnp_mask"
        and _valid_bbox(z.get("bbox"))
    ]

    if zone_bboxes:
        for comp in components:
            if not isinstance(comp, dict) or not _valid_bbox(comp.get("body_bbox")):
                continue
            bb = comp["body_bbox"]
            if not any(_bbox_inside(bb, zb) for zb in zone_bboxes):
                layout_issues.append(
                    f"[OUTSIDE-ZONE] component {comp.get('designator') or comp.get('id') or '?'} "
                    f"bbox={bb} is not fully inside any zone"
                )

    if _valid_bbox(page_bbox):
        for comp in components:
            if not isinstance(comp, dict) or not _valid_bbox(comp.get("body_bbox")):
                continue
            bb = comp["body_bbox"]
            if not _bbox_inside(bb, page_bbox):
                layout_issues.append(
                    f"[OUTSIDE-PAGE] component {comp.get('designator') or comp.get('id') or '?'} "
                    f"bbox={bb} outside page_bbox={page_bbox}"
                )
        for tidx, txt in enumerate(texts):
            if not isinstance(txt, dict) or not _valid_bbox(txt.get("bbox")):
                continue
            bb = txt["bbox"]
            if not _bbox_inside(bb, page_bbox):
                layout_issues.append(
                    f"[OUTSIDE-PAGE] text#{tidx}({str(txt.get('text') or '').strip()!r}) "
                    f"bbox={bb} outside page_bbox={page_bbox}"
                )
        for idx, w in enumerate(wires):
            endpoints = [(w["x1"], w["y1"]), (w["x2"], w["y2"])]
            if any(not _point_inside_bbox(x, y, page_bbox) for x, y in endpoints):
                layout_issues.append(
                    f"[OUTSIDE-PAGE] wire#{idx}(net={w.get('net')}) "
                    f"endpoints={endpoints} outside page_bbox={page_bbox}"
                )

    if _valid_bbox(title_block_bbox):
        for comp in components:
            if not isinstance(comp, dict) or not _valid_bbox(comp.get("body_bbox")):
                continue
            bb = comp["body_bbox"]
            if _bbox_intersects(bb, title_block_bbox):
                layout_issues.append(
                    f"[TITLE-BLOCK-OVERLAP] component {comp.get('designator') or comp.get('id') or '?'} "
                    f"bbox={bb} overlaps title_block_bbox={title_block_bbox}"
                )
        for tidx, txt in enumerate(texts):
            if not isinstance(txt, dict) or not _valid_bbox(txt.get("bbox")):
                continue
            bb = txt["bbox"]
            if _bbox_intersects(bb, title_block_bbox):
                layout_issues.append(
                    f"[TITLE-BLOCK-OVERLAP] text#{tidx}({str(txt.get('text') or '').strip()!r}) "
                    f"bbox={bb} overlaps title_block_bbox={title_block_bbox}"
                )
        for idx, w in enumerate(wires):
            if _seg_intersects_aabb(w, title_block_bbox, inset=0.0):
                layout_issues.append(
                    f"[TITLE-BLOCK-OVERLAP] wire#{idx}(net={w.get('net')}) "
                    f"crosses title_block_bbox={title_block_bbox}"
                )

    for fidx, flg in enumerate(flags):
        if not isinstance(flg, dict) or "x" not in flg or "y" not in flg:
            continue
        fx, fy = float(flg["x"]), float(flg["y"])
        fnet = str(flg.get("net") or "")
        ftype = str(flg.get("type") or "")
        if ftype.lower() == "ground":
            fb = [fx - 10.0, fy - 18.0, fx + 10.0, fy - 1.0]
        else:
            fb = [fx - 10.0, fy + 1.0, fx + 10.0, fy + 18.0]
        for idx, w in enumerate(wires):
            if str(w.get("net") or "") == fnet:
                continue
            if _seg_intersects_aabb(w, fb, inset=0.0):
                layout_issues.append(
                    f"[FLAG-WIRE-COLLISION] {ftype or 'NetFlag'}#{fidx}({fnet}) at ({fx},{fy}) "
                    f"overlaps foreign wire#{idx}(net={w.get('net')})"
                )
                break

    for comp in components:
        if not isinstance(comp, dict):
            continue
        bb = comp.get("body_bbox")
        if not bb:
            continue
        des = str(comp.get("designator") or comp.get("id") or "?")
        own_pts = own_pin_pts_by_des.get(des, set())
        for idx, w in enumerate(wires):
            if quant(w["x1"], w["y1"]) in own_pts or quant(w["x2"], w["y2"]) in own_pts:
                continue
            if _seg_intersects_aabb(w, bb, inset=2.5):
                msg = (
                    f"[BODY-WIRE-COLLISION] wire#{idx}(net={w.get('net')}) pierces component body "
                    f"{des} bbox={bb}"
                )
                layout_issues.append(msg)

    for tidx, txt in enumerate(texts):
        if not isinstance(txt, dict):
            continue
        bb = txt.get("bbox")
        label = str(txt.get("text") or "").strip()
        if not bb or not label:
            continue
        kind = str(txt.get("kind") or "text")
        tnet = str(txt.get("net") or "")
        if kind == "note_text":
            pad = 3.0
            padded_bb = [float(bb[0]) - pad, float(bb[1]) - pad, float(bb[2]) + pad, float(bb[3]) + pad]
            for comp in components:
                if not isinstance(comp, dict) or not _valid_bbox(comp.get("body_bbox")):
                    continue
                if _bbox_intersects(padded_bb, comp["body_bbox"]):
                    layout_issues.append(
                        f"[TEXT-BODY-COLLISION] note_text#{tidx}({label!r}) "
                        f"overlaps component {comp.get('designator') or comp.get('id') or '?'} "
                        f"bbox={comp['body_bbox']}"
                    )
                    break
            for flg in flags:
                if not isinstance(flg, dict) or "x" not in flg or "y" not in flg:
                    continue
                fx, fy = float(flg["x"]), float(flg["y"])
                ftype = str(flg.get("type") or "")
                if ftype.lower() == "ground":
                    fb = [fx - 12.0, fy - 20.0, fx + 12.0, fy]
                else:
                    fb = [fx - 12.0, fy, fx + 12.0, fy + 24.0]
                if _bbox_intersects(padded_bb, fb):
                    layout_issues.append(
                        f"[TEXT-FLAG-COLLISION] note_text#{tidx}({label!r}) "
                        f"overlaps {ftype or 'NetFlag'}({flg.get('net', '')}) at ({fx},{fy})"
                    )
                    break
            for oidx, otxt in enumerate(texts):
                if oidx == tidx or not isinstance(otxt, dict):
                    continue
                obb = otxt.get("bbox")
                olabel = str(otxt.get("text") or "").strip()
                if not _valid_bbox(obb) or not olabel:
                    continue
                # Avoid duplicate pair reporting when both are note_text
                if str(otxt.get("kind") or "") == "note_text" and oidx < tidx:
                    continue
                if _bbox_intersects(padded_bb, obb):
                    layout_issues.append(
                        f"[TEXT-TEXT-COLLISION] note_text#{tidx}({label!r}) "
                        f"overlaps {otxt.get('kind') or 'text'}#{oidx}({olabel!r})"
                    )
                    break
        elif kind == "component_attr":
            parent_des = str(txt.get("parent_designator") or "")
            for comp in components:
                if not isinstance(comp, dict) or not _valid_bbox(comp.get("body_bbox")):
                    continue
                cdes = str(comp.get("designator") or comp.get("id") or "?")
                cb = comp["body_bbox"]
                inner_cb = [float(cb[0]) + 1.5, float(cb[1]) + 1.5, float(cb[2]) - 1.5, float(cb[3]) - 1.5]
                if _valid_bbox(inner_cb) and _bbox_intersects(bb, inner_cb):
                    layout_issues.append(
                        f"[ATTR-BODY-COLLISION] attr#{tidx}({label!r}, parent={parent_des}) "
                        f"overlaps component {cdes} bbox={cb}"
                    )
                    break
            for flg in flags:
                if not isinstance(flg, dict) or "x" not in flg or "y" not in flg:
                    continue
                fx, fy = float(flg["x"]), float(flg["y"])
                ftype = str(flg.get("type") or "")
                if ftype.lower() == "ground":
                    fb = [fx - 10.0, fy - 18.0, fx + 10.0, fy]
                else:
                    fb = [fx - 10.0, fy, fx + 10.0, fy + 20.0]
                if _bbox_intersects(bb, fb):
                    layout_issues.append(
                        f"[ATTR-FLAG-COLLISION] attr#{tidx}({label!r}, parent={parent_des}) "
                        f"overlaps {ftype or 'NetFlag'}({flg.get('net', '')}) at ({fx},{fy})"
                    )
                    break
            for oidx, otxt in enumerate(texts):
                if oidx <= tidx or not isinstance(otxt, dict):
                    continue
                obb = otxt.get("bbox")
                olabel = str(otxt.get("text") or "").strip()
                if not _valid_bbox(obb) or not olabel:
                    continue
                if _bbox_intersects(bb, obb):
                    layout_issues.append(
                        f"[ATTR-TEXT-COLLISION] attr#{tidx}({label!r}, parent={parent_des}) "
                        f"overlaps {otxt.get('kind') or 'text'}#{oidx}({olabel!r})"
                    )
                    break
        elif kind == "net_label":
            for comp in components:
                if not isinstance(comp, dict) or not _valid_bbox(comp.get("body_bbox")):
                    continue
                cdes = str(comp.get("designator") or comp.get("id") or "?")
                cb = comp["body_bbox"]
                inner_cb = [float(cb[0]) + 1.0, float(cb[1]) + 1.0, float(cb[2]) - 1.0, float(cb[3]) - 1.0]
                if _valid_bbox(inner_cb) and _bbox_intersects(bb, inner_cb):
                    layout_issues.append(
                        f"[LABEL-BODY-COLLISION] net_label#{tidx}({label!r}) "
                        f"overlaps component {cdes} bbox={cb} (extend wire or hide internal label)"
                    )
                    break
            for flg in flags:
                if not isinstance(flg, dict) or "x" not in flg or "y" not in flg:
                    continue
                fx, fy = float(flg["x"]), float(flg["y"])
                ftype = str(flg.get("type") or "")
                if ftype.lower() == "ground":
                    fb = [fx - 10.0, fy - 18.0, fx + 10.0, fy]
                else:
                    fb = [fx - 10.0, fy, fx + 10.0, fy + 20.0]
                if _bbox_intersects(bb, fb):
                    layout_issues.append(
                        f"[LABEL-FLAG-COLLISION] net_label#{tidx}({label!r}) "
                        f"overlaps {ftype or 'NetFlag'}({flg.get('net', '')}) at ({fx},{fy})"
                    )
                    break
        for idx, w in enumerate(wires):
            if kind == "net_label" and tnet and tnet == str(w.get("net") or ""):
                continue
            if _seg_intersects_aabb(w, bb, inset=1.0):
                msg = (
                    f"[TEXT-WIRE-COLLISION] text#{tidx}({label!r}, parent={txt.get('parent_designator') or ''}) "
                    f"overlaps wire#{idx}(net={w.get('net')}) at bbox={bb}"
                )
                layout_issues.append(msg)
                break

    if strict_layout:
        errors.extend(layout_issues)
    else:
        warnings.extend(layout_issues)

    # 8) Embedded hardware netlist ERC-Plus static lint
    hw_warnings = _check_hardware_erc(pins, components)
    warnings.extend(hw_warnings)

    return {
        "passed": len(errors) == 0,
        "summary": {
            "pins": len(pins),
            "wires": len(wires),
            "flags": len(flags),
            "labels": len(labels),
            "components": len(components),
            "texts": len(texts),
            "layout_collisions": len(layout_issues),
            "hardware_erc_warnings": len(hw_warnings),
            "errors": len(errors),
            "warnings": len(warnings),
        },
        "errors": errors,
        "warnings": warnings,
        "layout_issues": layout_issues,
        "hardware_erc": hw_warnings,
    }


def main():
    parser = argparse.ArgumentParser(description="Check JLCEDA schematic graph invariants.")
    parser.add_argument("input_json", help="Path to schematic plan/snapshot JSON")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    parser.add_argument(
        "--allow-cross",
        action="store_true",
        help="Downgrade foreign orthogonal crossings from error to warning",
    )
    parser.add_argument(
        "--strict-layout",
        action="store_true",
        help="Promote text-wire, body-wire, and duplicate-label layout collisions to hard errors",
    )
    args = parser.parse_args()

    with open(args.input_json, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = check_schematic(
        data, allow_cross=args.allow_cross, strict_layout=args.strict_layout
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        s = result["summary"]
        print(
            f"SCH GRAPH CHECK: {'PASS' if result['passed'] else 'FAIL'} | "
            f"pins={s['pins']} wires={s['wires']} flags={s['flags']} labels={s['labels']} "
            f"errors={s['errors']} warnings={s['warnings']}"
        )
        for e in result["errors"]:
            print("  ERROR:", e)
        for w in result["warnings"]:
            print("  WARN: ", w)

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
