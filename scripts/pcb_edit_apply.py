# -*- coding: utf-8 -*-
"""Apply geometric route edits to a PCB snapshot, verify offline, emit EDA push JS.

Input 1: snapshot JSON produced by ``export_pcb_snapshot.py``.
Input 2: either a manual edits JSON or a router plan JSON.

Manual edits JSON schema (coordinates in mil):
{
  "del_lines": [{"net": "PA2", "layer": 2, "sx": 890, "sy": -995, "ex": 775, "ey": -1110}],
  "del_vias":  [{"net": "PA6", "x": 755, "y": -1100}],
  "add_lines": [{"net": "+3V3", "layer": 1, "sx": 690, "sy": -935, "ex": 690, "ey": -790, "w": 10}],
  "add_vias":  [{"net": "PA6", "x": 755, "y": -1100, "hole": 8, "dia": 16}],
  "replace_nets": ["PA6"]
}

Router plan JSON schema (from ``pcb_multilayer_router.py``):
{"replace_nets": ["PA8"], "tracks": [...], "vias": [...]}

Usage:
  python pcb_edit_apply.py snapshot.json edits.json
      [--out-snapshot updated_snapshot.json] [--out-js push_edits.js]
      [--pcb-uuid <uuid>] [--replace-nets NET1,NET2]
      [--clearance 6.0] [--tol 0.6]

``replace_nets`` rips up all existing tracks/vias of the listed nets before
adding the plan.  The emitted JS performs: delete by primitiveId -> wait
800 ms -> verify the deleted ids are gone -> create new vias/lines -> rebuild
pours -> wait -> save.  The wait is mandatory: deleting and immediately
creating same-net segments in one sweep lets LCEDA auto-merge old and new
geometry (stale segments with new ids).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcb_offline_drc


def snap_routes(snapshot):
    lines = [dict(t) for t in snapshot.get("tracks", [])]
    vias = [dict(v) for v in snapshot.get("vias", [])]
    return lines, vias


def match_line(lines, e, tol=0.6):
    for t in lines:
        if t["net"] != e["net"] or t["layer"] != e["layer"]:
            continue
        if (abs(t["x1"] - e["sx"]) <= tol and abs(t["y1"] - e["sy"]) <= tol and
            abs(t["x2"] - e["ex"]) <= tol and abs(t["y2"] - e["ey"]) <= tol):
            return t
        if (abs(t["x1"] - e["ex"]) <= tol and abs(t["y1"] - e["ey"]) <= tol and
            abs(t["x2"] - e["sx"]) <= tol and abs(t["y2"] - e["sy"]) <= tol):
            return t
    return None


def match_via(vias, e, tol=0.6):
    for v in vias:
        if v["net"] == e["net"] and abs(v["x"] - e["x"]) <= tol and abs(v["y"] - e["y"]) <= tol:
            return v
    return None


def key(v):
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


def normalize_inputs(edits, cli_replace_nets):
    del_lines = list(edits.get("del_lines", []))
    del_vias = list(edits.get("del_vias", []))
    add_lines = list(edits.get("add_lines", []))
    add_vias = list(edits.get("add_vias", []))
    replace_nets = list(edits.get("replace_nets", []))
    if "tracks" in edits:
        add_lines.extend(edits.get("tracks", []))
    if "vias" in edits:
        add_vias.extend(edits.get("vias", []))
    if cli_replace_nets:
        replace_nets.extend(x.strip() for x in cli_replace_nets.split(",") if x.strip())
    seen_nets, unique_nets = set(), []
    for net in replace_nets:
        if net not in seen_nets:
            seen_nets.add(net)
            unique_nets.append(net)
    return del_lines, del_vias, add_lines, add_vias, unique_nets


def dedupe_vias(add_vias, existing_vias, tol=0.6):
    seen = set()
    for v in existing_vias:
        seen.add((v["net"], round(v["x"] * 2), round(v["y"] * 2)))
    out = []
    for e in add_vias:
        k = (e["net"], round(e["x"] * 2), round(e["y"] * 2))
        if k in seen:
            print("WARN: skip duplicate via:", e)
            continue
        seen.add(k)
        out.append(e)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("snapshot")
    ap.add_argument("edits")
    ap.add_argument("--out-snapshot", default=None)
    ap.add_argument("--out-js", default=None)
    ap.add_argument("--pcb-uuid", default=None, help="target PCB document UUID (defaults to snapshot board.uuid)")
    ap.add_argument("--replace-nets", default="", help="comma-separated nets to rip up before adding plan geometry")
    ap.add_argument("--clearance", type=float, default=6.0)
    ap.add_argument("--tol", type=float, default=0.6)
    ap.add_argument("--no-check", action="store_true")
    a = ap.parse_args()

    snap = json.load(open(a.snapshot, encoding="utf-8"))
    edits = json.load(open(a.edits, encoding="utf-8"))
    lines, vias = snap_routes(snap)
    del_line_reqs, del_via_reqs, add_lines, add_vias, replace_nets = normalize_inputs(
        edits, a.replace_nets
    )
    pcb_uuid = a.pcb_uuid or (snap.get("board") or {}).get("uuid")
    if a.out_js and not pcb_uuid:
        raise SystemExit("error: --pcb-uuid is required when the snapshot has no board.uuid")

    del_line_ids, del_via_ids, warns = [], [], []
    for net in replace_nets:
        for t in [t for t in lines if t["net"] == net]:
            del_line_ids.append(t["id"])
            lines.remove(t)
        for v in [v for v in vias if v["net"] == net]:
            del_via_ids.append(v["id"])
            vias.remove(v)
    for e in del_line_reqs:
        t = match_line(lines, e, a.tol)
        if t is None:
            warns.append("del_line not found: %s" % e)
        else:
            if t["id"] not in del_line_ids:
                del_line_ids.append(t["id"])
                lines.remove(t)
    for e in del_via_reqs:
        v = match_via(vias, e, a.tol)
        if v is None:
            warns.append("del_via not found: %s" % e)
        else:
            if v["id"] not in del_via_ids:
                del_via_ids.append(v["id"])
                vias.remove(v)
    add_vias = dedupe_vias(add_vias, vias, a.tol)
    for e in add_lines:
        t = dict(id="NEW", net=e["net"], layer=e["layer"], x1=e["sx"], y1=e["sy"],
                 x2=e["ex"], y2=e["ey"], width=e.get("w", 8.0))
        lines.append(t)
    for e in add_vias:
        v = dict(id="NEWV", net=e["net"], x=e["x"], y=e["y"],
                 outer_dia=e.get("dia", 16.0), drill_dia=e.get("hole", 8.0))
        vias.append(v)

    for w in warns:
        print("WARN:", w)

    new_snap = dict(snap)
    new_snap["tracks"] = lines
    new_snap["vias"] = vias
    if a.out_snapshot:
        json.dump(new_snap, open(a.out_snapshot, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    if not a.no_check:
        before = pcb_offline_drc.check(snap, a.clearance)
        after = pcb_offline_drc.check(new_snap, a.clearance)
        sb, sa = {key(v) for v in before}, {key(v) for v in after}
        print("offline violations: before=%d after=%d resolved=%d introduced=%d" % (len(before), len(after), len(sb - sa), len(sa - sb)))
        for k in sorted(sb - sa):
            print("  -", k)
        for k in sorted(sa - sb):
            print("  +", k)

    js = "const out={delL:0,delV:0,addL:0,addV:0};\n"
    js += "const PCB_UUID=" + json.dumps(pcb_uuid or "") + ";\n"
    js += "const delLineIds=" + json.dumps(del_line_ids) + ";\n"
    js += "const delViaIds=" + json.dumps(del_via_ids) + ";\n"
    js += "const addLines=" + json.dumps(add_lines, ensure_ascii=False) + ";\n"
    js += "const addVias=" + json.dumps(add_vias, ensure_ascii=False) + ";\n"
    js += """const pcbTab = await eda.dmt_EditorControl.openDocument(PCB_UUID);
await new Promise(r=>setTimeout(r,700));
await eda.dmt_EditorControl.activateDocument(pcbTab);
for (const id of delLineIds){ try{ await eda.pcb_PrimitiveLine.delete(id); out.delL++; }catch(e){} }
for (const id of delViaIds){ try{ await eda.pcb_PrimitiveVia.delete(id); out.delV++; }catch(e){} }
await new Promise(r=>setTimeout(r,800));
let remainLines = (await eda.pcb_PrimitiveLine.getAll()).filter(l => delLineIds.includes(l.primitiveId)).map(l => l.primitiveId);
let remainVias = (await eda.pcb_PrimitiveVia.getAll()).filter(v => delViaIds.includes(v.primitiveId)).map(v => v.primitiveId);
if (remainLines.length || remainVias.length) {
  for (const id of remainLines){ try{ await eda.pcb_PrimitiveLine.delete(id); }catch(e){} }
  for (const id of remainVias){ try{ await eda.pcb_PrimitiveVia.delete(id); }catch(e){} }
  await new Promise(r=>setTimeout(r,800));
  remainLines = (await eda.pcb_PrimitiveLine.getAll()).filter(l => delLineIds.includes(l.primitiveId)).map(l => l.primitiveId);
  remainVias = (await eda.pcb_PrimitiveVia.getAll()).filter(v => delViaIds.includes(v.primitiveId)).map(v => v.primitiveId);
  if (remainLines.length || remainVias.length) {
    throw new Error('delete did not settle: lines=' + remainLines.length + ' vias=' + remainVias.length);
  }
}
for (const v of addVias){ const r=await eda.pcb_PrimitiveVia.create(v.net,v.x,v.y,v.hole,v.dia); if(r) out.addV++; }
for (const t of addLines){ const r=await eda.pcb_PrimitiveLine.create(t.net,t.layer,t.sx,t.sy,t.ex,t.ey,t.w,false); if(r) out.addL++; }
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
await new Promise(r=>setTimeout(r,800));
out.saved=await eda.pcb_Document.save();
return out;
"""
    if a.out_js:
        open(a.out_js, "w", encoding="utf-8").write(js)
    print("edits: replace_nets=%s del_lines=%d del_vias=%d add_lines=%d add_vias=%d" % (
        replace_nets or "[]", len(del_line_ids), len(del_via_ids), len(add_lines), len(add_vias)
    ))
    if a.out_js:
        print("wrote", a.out_js)


if __name__ == "__main__":
    main()
