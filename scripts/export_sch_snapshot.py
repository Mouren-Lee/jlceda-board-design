"""Export a read-only schematic graph & layout geometry snapshot from .eprj2/.eprj3.

Pairs directly with ``scripts/check_sch_graph.py`` so existing schematics can be
audited for the 6 graph invariants, text-over-wire / wire-through-body layout
collisions, and embedded hardware ERC-Plus lint checks without hand-writing a
custom exporter per project.

Usage:
    python scripts/export_sch_snapshot.py <project.eprj2|project.eprj3> [--session <id>]
        [--sheet <pageNameOrUuid>] [--output tmp/sch_snapshot.json] [--visible]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _eda_client import (
    close_owned_session,
    open_half_offline_session,
    parse_envelope,
    resolve_exe,
    resolve_project_index,
    run_command,
)

JS_SOURCE = r"""
const plain = (v) => v == null ? v : JSON.parse(JSON.stringify(v));
const requestedSheet = (__CLI__.args && __CLI__.args.sheet) || null;

let projectReady = false;
const deadline = Date.now() + 60000;
while (!projectReady && Date.now() < deadline) {
  projectReady = await eda.dmt_Project.waitForReady(undefined, 2000);
  if (!projectReady) await new Promise((r) => setTimeout(r, 250));
}
if (!projectReady) throw new Error("Project tree did not become ready");

const projInfo = await eda.dmt_Project.getCurrentProjectInfo();
const projectId = projInfo && projInfo.uuid ? projInfo.uuid : null;
let schs = [];
for (let i = 0; i < 20; i++) {
  schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  if (schs.length && schs[0].page && schs[0].page.length) break;
  await new Promise((r) => setTimeout(r, 250));
}
if (!schs.length) throw new Error("No schematic found in project");

let targetSch = schs[0];
let targetPage = targetSch.page[0];
if (requestedSheet) {
  let matched = false;
  for (const s of schs) {
    for (const p of (s.page || [])) {
      if (p.uuid === requestedSheet || p.name === requestedSheet || p.title === requestedSheet) {
        targetSch = s;
        targetPage = p;
        matched = true;
        break;
      }
    }
    if (matched) break;
  }
  if (!matched) throw new Error(`Schematic sheet not found: ${requestedSheet}`);
}

const tabId = await eda.dmt_EditorControl.openDocument(targetPage.uuid);
if (!tabId) throw new Error(`Failed to open schematic sheet: ${targetPage.name || targetPage.uuid}`);
await eda.dmt_EditorControl.waitForDocumentReady(tabId, 60000);
if (eda.sch_Document && eda.sch_Document.waitForAllDocsConsistent) {
  await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 30000 }).catch(() => {});
}

// Optional JLCEDA JSON netlist for authoritative pin->net mapping and resolved props
const netlistPinMap = new Map();
const netlistPropsByDes = new Map();
try {
  const nlFile = await eda.sch_ManufactureData.getNetlistFile("netlist", "JLCEDA");
  if (nlFile) {
    const nlText = await nlFile.text();
    const nlJson = JSON.parse(nlText);
    const compsObj = nlJson.components || nlJson;
    for (const key of Object.keys(compsObj || {})) {
      const entry = compsObj[key];
      const props = (entry && entry.props) || {};
      const des = props.Designator || entry.designator || "";
      const pinMap = (entry && entry.pinInfoMap) || {};
      if (!des) continue;
      netlistPropsByDes.set(String(des), props);
      for (const pnum of Object.keys(pinMap)) {
        const pinfo = pinMap[pnum] || {};
        netlistPinMap.set(`${des}.${pnum}`, String(pinfo.net || ""));
      }
    }
  }
} catch (e) {}

const comps = (await eda.sch_PrimitiveComponent.getAll()) || [];
const rawWires = (await eda.sch_PrimitiveWire.getAll()) || [];
const rawAttrs = (await eda.sch_PrimitiveAttribute.getAll()) || [];
let rawTexts = [];
try { rawTexts = (await eda.sch_PrimitiveText.getAll()) || []; } catch (e) {}
let rawRects = [];
try { rawRects = (await eda.sch_PrimitiveRectangle.getAll()) || []; } catch (e) {}

const estimateTextBBox = (x, y, text, fontSize, rot, alignMode) => {
  const s = String(text || "");
  const h = Math.max(Number(fontSize) || 10, 6) * 1.0;
  let wUnits = 0;
  for (const ch of s) {
    wUnits += ch.charCodeAt(0) > 127 ? 1.05 : 0.62;
  }
  const w = Math.max(wUnits * h, h * 0.5);
  // Default left-aligned text in schematic grows +X; alignMode 9 grows -X; 5 is centered
  let x0 = x, x1 = x + w;
  if (alignMode === 9) { x0 = x - w; x1 = x; }
  else if (alignMode === 5 || alignMode === 2 || alignMode === 8) { x0 = x - w * 0.5; x1 = x + w * 0.5; }
  let y0 = y - h * 0.35, y1 = y + h * 0.65;
  if (alignMode === 5) { y0 = y - h * 0.55; y1 = y + h * 0.55; }
  const normRot = ((Number(rot) || 0) % 360 + 360) % 360;
  if (normRot === 90 || normRot === 270) {
    let vx0 = x - h * 0.65, vx1 = x + h * 0.35;
    let vy0 = y, vy1 = y + w;
    if (normRot === 90) {
      if (alignMode === 9) { vy0 = y - w; vy1 = y; }
      else if (alignMode === 5 || alignMode === 2 || alignMode === 8) { vy0 = y - w * 0.5; vy1 = y + w * 0.5; }
    } else {
      vx0 = x - h * 0.35; vx1 = x + h * 0.65;
      vy0 = y - w; vy1 = y;
      if (alignMode === 9) { vy0 = y; vy1 = y + w; }
      else if (alignMode === 5 || alignMode === 2 || alignMode === 8) { vy0 = y - w * 0.5; vy1 = y + w * 0.5; }
    }
    return [
      Math.round(vx0 * 100) / 100,
      Math.round(vy0 * 100) / 100,
      Math.round(vx1 * 100) / 100,
      Math.round(vy1 * 100) / 100,
    ];
  }
  return [
    Math.round(x0 * 100) / 100,
    Math.round(y0 * 100) / 100,
    Math.round(x1 * 100) / 100,
    Math.round(y1 * 100) / 100,
  ];
};

const compById = new Map();
const componentRows = [];
const pinRows = [];
const flagRows = [];
let pageBBox = null;
let pageBBoxArea = 0;
const cleanText = value => {
  const text = String(value ?? "").trim();
  return text === "undefined" || text === "null" ? "" : text;
};

for (const c of comps) {
  const cid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : c.primitiveId;
  const ctype = String(c.getState_ComponentType ? c.getState_ComponentType() : (c.componentType || ""));
  const des = cleanText(c.getState_Designator ? c.getState_Designator() : (c.designator || ""));
  const name = cleanText(c.getState_Name ? c.getState_Name() : (c.name || ""));
  const netVal = cleanText(c.getState_Net ? c.getState_Net() : (c.net || ""));
  const cx = Number(c.getState_X ? c.getState_X() : (c.x ?? 0));
  const cy = Number(c.getState_Y ? c.getState_Y() : (c.y ?? 0));

  // Capture the drawing frame before skipping non-designator symbols.
  // The frame is the largest no-designator, no-net symbol on the page.
  if (!des && !netVal) {
    try {
      const frameBBox = await eda.sch_Primitive.getPrimitivesBBox([cid]);
      if (frameBBox && typeof frameBBox.minX === "number") {
        const candidate = [frameBBox.minX, frameBBox.minY, frameBBox.maxX, frameBBox.maxY];
        const area = (candidate[2] - candidate[0]) * (candidate[3] - candidate[1]);
        if (area > pageBBoxArea) {
          pageBBox = candidate;
          pageBBoxArea = area;
        }
      }
    } catch (e) {}
  }

  // NetFlag (Power / Ground symbol)
  if (/netflag/i.test(ctype) || (!des && netVal)) {
    let fx = cx, fy = cy;
    try {
      const fpins = (await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(cid)) || [];
      if (fpins.length > 0) {
        fx = Number(fpins[0].getState_X ? fpins[0].getState_X() : fpins[0].x);
        fy = Number(fpins[0].getState_Y ? fpins[0].getState_Y() : fpins[0].y);
      }
    } catch (e) {}
    flagRows.push({
      id: cid,
      net: netVal || name,
      x: fx,
      y: fy,
      type: /gnd|ground/i.test(netVal || name) ? "Ground" : "Power",
    });
    continue;
  }

  // Skip drawing frame symbol (no designator)
  if (!des) continue;

  compById.set(cid, des);
  let bodyBBox = null;
  const sourceGeoByNum = new Map();
  if (projectId && eda.sch_SourcePin && typeof eda.sch_SourcePin.getGeometry === "function") {
    try {
      const gRes = await eda.sch_SourcePin.getGeometry({
        projectId,
        schematicName: targetSch.name,
        pageName: targetPage.name,
        primitiveId: cid,
      });
      if (gRes && gRes.ok && Array.isArray(gRes.value)) {
        for (const gp of gRes.value) {
          sourceGeoByNum.set(String(gp.pinNumber || ""), gp);
          if (!bodyBBox && gp.bodyBBox && typeof gp.bodyBBox.minX === "number") {
            bodyBBox = [gp.bodyBBox.minX, gp.bodyBBox.minY, gp.bodyBBox.maxX, gp.bodyBBox.maxY];
          }
        }
      }
    } catch (e) {}
  }

  componentRows.push({
    id: cid,
    designator: des,
    name,
    x: cx,
    y: cy,
    body_bbox: bodyBBox,
  });

  let pins = [];
  try {
    pins = (await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(cid)) || [];
  } catch (e) {}
  for (const p of pins) {
    const pnum = String(p.getState_PinNumber ? p.getState_PinNumber() : (p.pinNumber ?? ""));
    const pname = String(p.getState_PinName ? p.getState_PinName() : (p.pinName ?? ""));
    const px = Number(p.getState_X ? p.getState_X() : p.x);
    const py = Number(p.getState_Y ? p.getState_Y() : p.y);
    const nc = Boolean(p.getState_NoConnected ? p.getState_NoConnected() : p.noConnected);
    const pnetRaw = String(p.getState_Net ? p.getState_Net() : (p.net ?? ""));
    const mappedNet = netlistPinMap.get(`${des}.${pnum}`) || pnetRaw;
    const sgeo = sourceGeoByNum.get(pnum);
    pinRows.push({
      id: `${des}.${pnum}`,
      designator: des,
      pin_number: pnum,
      pin_name: pname,
      net: mappedNet,
      x: px,
      y: py,
      nc,
      side: sgeo ? sgeo.side : null,
    });
  }
}

const rawWireRows = [];
const wireById = new Map();
for (const w of rawWires) {
  const wid = w.getState_PrimitiveId ? w.getState_PrimitiveId() : w.primitiveId;
  const net = String(w.getState_Net ? w.getState_Net() : (w.net ?? ""));
  const line = plain(w.getState_Line ? w.getState_Line() : w.line) || [];
  wireById.set(wid, net);
  rawWireRows.push({ id: wid, net, line });
}

const attrsByParent = new Map();
for (const a of rawAttrs) {
  const parentId = a.getState_ParentPrimitiveId ? a.getState_ParentPrimitiveId() : a.parentPrimitiveId;
  if (!compById.has(parentId)) continue;
  const key = String(a.getState_Key ? a.getState_Key() : (a.key ?? "")).trim();
  const val = String(a.getState_Value ? a.getState_Value() : (a.value ?? "")).trim();
  if (!key || !val || /^=\{.*\}$/.test(val)) continue;
  if (!attrsByParent.has(parentId)) attrsByParent.set(parentId, new Map());
  attrsByParent.get(parentId).set(key.toLowerCase(), val);
}

const lookupCaseInsensitive = (obj, targetKey) => {
  if (!obj || typeof obj !== "object") return "";
  if (obj[targetKey] != null && String(obj[targetKey]).trim()) return String(obj[targetKey]).trim();
  const lower = String(targetKey || "").toLowerCase();
  for (const k of Object.keys(obj)) {
    if (k.toLowerCase() === lower && obj[k] != null && String(obj[k]).trim()) {
      return String(obj[k]).trim();
    }
  }
  return "";
};

const resolveTemplateText = (rawVal, parentId, parentDes, parentComp) => {
  const m = /^=\{\s*([^}]+?)\s*\}$/.exec(rawVal);
  if (!m) return rawVal;
  const tplKey = m[1];
  const lowerKey = tplKey.toLowerCase();
  const parentAttrMap = attrsByParent.get(parentId);
  if (parentAttrMap && parentAttrMap.has(lowerKey)) {
    return parentAttrMap.get(lowerKey);
  }
  const nlProps = netlistPropsByDes.get(parentDes);
  const nlVal = lookupCaseInsensitive(nlProps, tplKey);
  if (nlVal && !/^=\{.*\}$/.test(nlVal)) {
    return nlVal;
  }
  if (parentComp && parentComp.name && !/^=\{.*\}$/.test(parentComp.name)) {
    return parentComp.name;
  }
  return rawVal;
};

const labelRows = [];
const textRows = [];
for (const a of rawAttrs) {
  const aid = a.getState_PrimitiveId ? a.getState_PrimitiveId() : a.primitiveId;
  const parentId = a.getState_ParentPrimitiveId ? a.getState_ParentPrimitiveId() : a.parentPrimitiveId;
  const key = String(a.getState_Key ? a.getState_Key() : (a.key ?? ""));
  const val = String(a.getState_Value ? a.getState_Value() : (a.value ?? "")).trim();
  const visible = Boolean(
    a.getState_ValueVisible ? a.getState_ValueVisible() : (a.valueVisible ?? a.visible ?? false)
  );
  const ax = Number(a.getState_X ? a.getState_X() : (a.x ?? 0));
  const ay = Number(a.getState_Y ? a.getState_Y() : (a.y ?? 0));
  const rot = Number(a.getState_Rotation ? a.getState_Rotation() : (a.rotation ?? 0));
  const fs = Number(a.getState_FontSize ? a.getState_FontSize() : (a.fontSize ?? 10));
  const align = Number(a.getState_AlignMode ? a.getState_AlignMode() : (a.alignMode ?? 3));

  if (wireById.has(parentId) && visible && val) {
    labelRows.push({
      id: aid,
      net: val,
      x: ax,
      y: ay,
    });
    textRows.push({
      id: aid,
      kind: "net_label",
      net: val,
      text: val,
      x: ax,
      y: ay,
      bbox: estimateTextBBox(ax, ay, val, fs, rot, align),
    });
  } else if (compById.has(parentId) && visible && val) {
    const parentDes = compById.get(parentId);
    const parentComp = componentRows.find((c) => c.id === parentId);
    const rendered = resolveTemplateText(val, parentId, parentDes, parentComp);
    const row = {
      id: aid,
      kind: "component_attr",
      parent_designator: parentDes,
      key,
      text: rendered,
      x: ax,
      y: ay,
      bbox: estimateTextBBox(ax, ay, rendered, fs, rot, align),
    };
    if (rendered !== val) row.raw_text = val;
    textRows.push(row);
  }
}

for (const t of rawTexts) {
  const tid = t.getState_PrimitiveId ? t.getState_PrimitiveId() : t.primitiveId;
  const val = String(
    t.getState_Content ? t.getState_Content() : (t.getState_Text ? t.getState_Text() : (t.content ?? t.text ?? ""))
  ).trim();
  if (!val) continue;
  const tx = Number(t.getState_X ? t.getState_X() : (t.x ?? 0));
  const ty = Number(t.getState_Y ? t.getState_Y() : (t.y ?? 0));
  const rot = Number(t.getState_Rotation ? t.getState_Rotation() : (t.rotation ?? 0));
  const fs = Number(t.getState_FontSize ? t.getState_FontSize() : (t.fontSize ?? 11));
  const align = Number(t.getState_AlignMode ? t.getState_AlignMode() : (t.alignMode ?? 3));
  textRows.push({
    id: tid,
    kind: "note_text",
    text: val,
    x: tx,
    y: ty,
    font_size: fs,
    align_mode: align,
    bbox: estimateTextBBox(tx, ty, val, fs, rot, align),
  });
}

const zoneRows = [];
for (const r of rawRects) {
  const rid = r.getState_PrimitiveId ? r.getState_PrimitiveId() : r.primitiveId;
  const rx = Number(r.getState_TopLeftX ? r.getState_TopLeftX() : (r.x ?? 0));
  const rTopY = Number(r.getState_TopLeftY ? r.getState_TopLeftY() : (r.y ?? 0));
  const rw = Number(r.getState_Width ? r.getState_Width() : (r.width ?? 0));
  const rh = Number(r.getState_Height ? r.getState_Height() : (r.height ?? 0));
  const lineType = Number(r.getState_LineType ? r.getState_LineType() : (r.lineType ?? 0));
  const fillStyle = Number(r.getState_FillStyle ? r.getState_FillStyle() : (r.fillStyle ?? 0));
  const fillColor = r.getState_FillColor ? r.getState_FillColor() : (r.fillColor ?? null);
  if (rw < 50 || rh < 30) continue;
  if (lineType !== 0 && lineType !== 1) continue;
  // Skip full-sheet outer borders that cover >= 90% of the drawing frame.
  if (pageBBoxArea > 0 && (rw * rh) >= pageBBoxArea * 0.9) continue;
  const fillStr = String(fillColor ?? "").trim();
  const isFilled = (fillStyle !== 0) || Boolean(fillStr && !/^(none|transparent|null|undefined)$/i.test(fillStr));
  const kind = lineType === 1 ? "dashed_zone" : (isFilled ? "dnp_mask" : "solid_zone");
  zoneRows.push({
    id: rid,
    kind,
    bbox: [rx, rTopY - rh, rx + rw, rTopY],
    line_type: lineType,
    color: r.getState_Color ? r.getState_Color() : (r.color ?? null),
    fill_color: fillColor,
  });
}

return {
  sheet: {
    schematic_name: targetSch.name,
    page_name: targetPage.name,
    page_uuid: targetPage.uuid,
    page_bbox: pageBBox,
    title_block_bbox: pageBBox
      ? [pageBBox[2] - 670, pageBBox[1], pageBBox[2], pageBBox[1] + 200]
      : null,
  },
  components: componentRows,
  pins: pinRows,
  raw_wires: rawWireRows,
  flags: flagRows,
  labels: labelRows,
  texts: textRows,
  zones: zoneRows,
};
"""


def _clean_coord(val: Any) -> Any:
    num = float(val)
    return int(num) if num.is_integer() else num


def _segment_orientation(x1: float, y1: float, x2: float, y2: float) -> str:
    dx = abs(x1 - x2)
    dy = abs(y1 - y2)
    if dx <= 1e-6 and dy <= 1e-6:
        return "zero"
    if dy <= 1e-6:
        return "H"
    if dx <= 1e-6:
        return "V"
    return "D"


def _is_four_tuple_coord_list(coords: List[float]) -> bool:
    """Detect flattened 4-tuple segment lists [x1,y1,x2,y2, x3,y3,x4,y4, ...] vs continuous polylines.

    JLCEDA stores a WIRE group as independent 2-point orthogonal LINE records and
    merges collinear adjacent segments within a single polyline. Any connected group
    of K >= 2 4-tuple segments therefore exhibits at least one cross-boundary pair
    (4k+2..4k+5) that is zero-length, diagonal, or collinear with an adjacent 4-tuple.
    """
    if len(coords) < 8 or len(coords) % 4 != 0:
        return False
    chunk_orients = [
        _segment_orientation(coords[i], coords[i + 1], coords[i + 2], coords[i + 3])
        for i in range(0, len(coords), 4)
    ]
    if not all(o in ("H", "V", "zero") for o in chunk_orients):
        return False
    for k in range(len(chunk_orients) - 1):
        i = 4 * k + 2
        trans_orient = _segment_orientation(
            coords[i], coords[i + 1], coords[i + 2], coords[i + 3]
        )
        if trans_orient in ("zero", "D"):
            return True
        if trans_orient == chunk_orients[k] or trans_orient == chunk_orients[k + 1]:
            return True
    return False


def expand_wire_line(wid: str, net: str, line: Any) -> List[Dict[str, Any]]:
    """Normalize any JLCEDA getState_Line() shape into clean 2-point wire segments."""
    if not isinstance(line, (list, tuple)) or not line:
        return []

    raw_segments: List[Dict[str, Any]] = []
    first = line[0]
    if isinstance(first, (int, float)):
        if len(line) < 4 or len(line) % 2 != 0:
            return []
        coords = [float(v) for v in line]
        step = 4 if _is_four_tuple_coord_list(coords) else 2
        for i in range(0, len(coords) - 3, step):
            x1, y1, x2, y2 = coords[i], coords[i + 1], coords[i + 2], coords[i + 3]
            if abs(x1 - x2) <= 1e-6 and abs(y1 - y2) <= 1e-6:
                continue
            raw_segments.append(
                {
                    "id": wid,
                    "net": net,
                    "x1": _clean_coord(x1),
                    "y1": _clean_coord(y1),
                    "x2": _clean_coord(x2),
                    "y2": _clean_coord(y2),
                }
            )
    elif isinstance(first, (list, tuple)):
        has_nested_or_quad = any(
            isinstance(sub, (list, tuple))
            and (len(sub) >= 4 or (len(sub) > 0 and isinstance(sub[0], (list, tuple))))
            for sub in line
        )
        if has_nested_or_quad:
            for sub in line:
                raw_segments.extend(expand_wire_line(wid, net, sub))
        elif len(line) >= 2 and all(
            isinstance(pt, (list, tuple)) and len(pt) == 2 for pt in line
        ):
            flat = [float(coord) for pt in line for coord in pt]
            return expand_wire_line(wid, net, flat)

    deduped: List[Dict[str, Any]] = []
    seen = set()
    for seg in raw_segments:
        p1 = (round(float(seg["x1"]), 3), round(float(seg["y1"]), 3))
        p2 = (round(float(seg["x2"]), 3), round(float(seg["y2"]), 3))
        key = (p1, p2) if p1 <= p2 else (p2, p1)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(seg)
    return deduped


def _normalize_raw_wires(data: Dict[str, Any]) -> None:
    if "raw_wires" not in data:
        return
    expanded: List[Dict[str, Any]] = []
    for item in data.pop("raw_wires") or []:
        wid = str(item.get("id") or "")
        net = str(item.get("net") or "")
        expanded.extend(expand_wire_line(wid, net, item.get("line")))
    data["wires"] = expanded


def invoke_sch_snapshot(
    exe: str,
    session: str,
    timeout: int,
    sheet: Optional[str] = None,
) -> Dict[str, Any]:
    with tempfile.NamedTemporaryFile(
        "w", suffix=".js", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(JS_SOURCE)
        code_path = Path(handle.name)
    try:
        args = [
            "invoke",
            "--session",
            session,
            "--code-file",
            str(code_path),
            "--timeout",
            str(timeout),
        ]
        if sheet:
            args += ["--args", json.dumps({"sheet": sheet}, ensure_ascii=False)]
        proc = run_command(exe, args, timeout=timeout / 1000.0 + 30.0)
    finally:
        try:
            code_path.unlink()
        except OSError:
            pass
    env = parse_envelope(proc.stdout) or parse_envelope(proc.stderr)
    if proc.returncode != 0 or not env or not env.get("ok"):
        msg = proc.stderr.strip() or proc.stdout.strip() or "invoke failed"
        raise RuntimeError(msg)
    val = env.get("value")
    if not isinstance(val, dict):
        raise RuntimeError("invoke returned a non-object schematic snapshot")
    return val


def _propagate_wire_nets(data: Dict[str, Any]) -> None:
    """Propagate resolved net names from pins/flags/labels across connected blank-net wires."""
    def qpt(x: Any, y: Any) -> Tuple[float, float]:
        return (round(float(x), 2), round(float(y), 2))

    wires: List[Dict[str, Any]] = [
        w
        for w in data.get("wires", [])
        if not (abs(float(w["x1"]) - float(w["x2"])) <= 1e-6 and abs(float(w["y1"]) - float(w["y2"])) <= 1e-6)
    ]
    data["wires"] = wires
    if not wires:
        return

    parent: Dict[int, int] = {idx: idx for idx in range(len(wires))}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    wires_at_pt: Dict[Tuple[float, float], List[int]] = defaultdict(list)
    for idx, w in enumerate(wires):
        wires_at_pt[qpt(w["x1"], w["y1"])].append(idx)
        wires_at_pt[qpt(w["x2"], w["y2"])].append(idx)

    for idxs in wires_at_pt.values():
        first = idxs[0]
        for other in idxs[1:]:
            if not wires[first].get("net") or not wires[other].get("net") or wires[first]["net"] == wires[other]["net"]:
                union(first, other)

    comp_nets: Dict[int, Counter[str]] = defaultdict(Counter)
    for idx, w in enumerate(wires):
        wnet = str(w.get("net") or "").strip()
        if wnet:
            comp_nets[find(idx)][wnet] += 2

    for item in (*data.get("labels", []), *data.get("flags", [])):
        anet = str(item.get("net") or "").strip()
        if not anet:
            continue
        pt = qpt(item["x"], item["y"])
        for widx in wires_at_pt.get(pt, ()):
            comp_nets[find(widx)][anet] += 3

    for pin in data.get("pins", []):
        if pin.get("nc"):
            continue
        pnet = str(pin.get("net") or "").strip()
        if not pnet:
            continue
        pt = qpt(pin["x"], pin["y"])
        for widx in wires_at_pt.get(pt, ()):
            comp_nets[find(widx)][pnet] += 1

    for idx, w in enumerate(wires):
        if not str(w.get("net") or "").strip():
            candidates = comp_nets.get(find(idx))
            if candidates:
                w["net"] = candidates.most_common(1)[0][0]


def export_sch_snapshot(
    project: Optional[Path],
    session: Optional[str] = None,
    sheet: Optional[str] = None,
    headless: bool = True,
    timeout: int = 180000,
    keep_session: bool = False,
) -> Dict[str, Any]:
    exe = resolve_exe()
    if not os.path.isfile(exe):
        raise RuntimeError(f"lceda-pro executable not found: {exe}")
    resolved_project = resolve_project_index(project) if project is not None else None
    if not session and resolved_project is None:
        raise RuntimeError("provide a project path or --session")

    owned = False
    spawned = False
    owner_proc = None
    if not session:
        assert resolved_project is not None
        session, spawned, owner_proc = open_half_offline_session(
            exe, resolved_project, headless=headless, timeout=60
        )
        owned = True
    try:
        data = invoke_sch_snapshot(exe, session, timeout, sheet=sheet)
    finally:
        if owned and not keep_session:
            close_owned_session(exe, session, spawned_by_us=spawned, owner_proc=owner_proc)

    _normalize_raw_wires(data)
    _propagate_wire_nets(data)

    snapshot: Dict[str, Any] = {
        "schema": "jlceda-sch-snapshot-v1",
        "source": {
            "project": str(resolved_project) if resolved_project else None,
            "session": session,
            "tool": "lceda-pro",
            "exported_at": datetime.now(timezone.utc).isoformat(),
        },
        "sheet": data.get("sheet", {}),
        "components": data.get("components", []),
        "pins": data.get("pins", []),
        "wires": data.get("wires", []),
        "flags": data.get("flags", []),
        "labels": data.get("labels", []),
        "texts": data.get("texts", []),
        "zones": data.get("zones", []),
    }
    snapshot["counts"] = {
        key: len(snapshot[key])
        for key in ("components", "pins", "wires", "flags", "labels", "texts", "zones")
    }
    return snapshot


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export a read-only schematic graph & geometry snapshot from JLCEDA Pro."
    )
    parser.add_argument(
        "project",
        nargs="?",
        type=Path,
        help="Path to .eprj2 file, .eprj3 index, or .eprj3 project directory; omit with --session",
    )
    parser.add_argument("--session", help="Existing lceda-pro session id")
    parser.add_argument("--sheet", help="Schematic page name/title or UUID")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("tmp/sch_snapshot.json"),
        help="Output JSON path (default: tmp/sch_snapshot.json)",
    )
    parser.add_argument(
        "--visible",
        action="store_true",
        help="Open a visible window instead of headless when no --session is given",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180000,
        help="Invoke timeout in milliseconds (default: 180000)",
    )
    parser.add_argument(
        "--keep-session",
        action="store_true",
        help="Keep a session opened by this script instead of closing it",
    )
    args = parser.parse_args()
    if not args.session and args.project is None:
        parser.error("project is required unless --session is used")
    try:
        snap = export_sch_snapshot(
            args.project,
            session=args.session,
            sheet=args.sheet,
            headless=not args.visible,
            timeout=args.timeout,
            keep_session=args.keep_session,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(snap, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    c = snap["counts"]
    print(
        f"saved {args.output} | components={c['components']} pins={c['pins']} "
        f"wires={c['wires']} flags={c['flags']} labels={c['labels']} texts={c['texts']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
