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
  "exempt_cross_nets": [["+3V3", "GND"]]
}

Note:
- JLCEDA Pro requires same-net T-junctions to split the long wire into segments
  sharing an exact endpoint; an unsplit T-junction fails here with
  [UNSPLIT-T-JUNCTION] rather than being treated as connected.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict

EPS = 1e-6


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
    for opt in ("flags", "labels", "exempt_cross_nets"):
        if opt in data and not isinstance(data[opt], list):
            errs.append(f"[SCHEMA] optional key '{opt}' must be a list")
    return errs


def check_schematic(data, allow_cross=False):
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

    return {
        "passed": len(errors) == 0,
        "summary": {
            "pins": len(pins),
            "wires": len(wires),
            "flags": len(flags),
            "labels": len(labels),
            "errors": len(errors),
            "warnings": len(warnings),
        },
        "errors": errors,
        "warnings": warnings,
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
    args = parser.parse_args()

    with open(args.input_json, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = check_schematic(data, allow_cross=args.allow_cross)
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
