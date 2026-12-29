"""Export a read-only PCB geometry snapshot from a JLCEDA Pro .eprj2/.eprj3 project.

Usage:
    python scripts/export_pcb_snapshot.py <project.eprj2|project.eprj3> [--session <id>]
        [--output tmp/pcb_snapshot.json] [--visible] [--timeout 180000]

The exporter opens the project through lceda-pro and invokes the read-only PCB
query APIs. It never edits or saves the project. Prefer --session when the user
already has the project open; otherwise the script opens a headless session and
closes only that session when finished.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _eda_client import (
    DEFAULT_EXE,
    close_owned_session,
    extract_session,
    open_half_offline_session,
    parse_envelope,
    resolve_exe,
    resolve_project_index as resolve_project,
    run_command,
)

JS_SOURCE = r"""
const plain = (value) => value == null ? value : JSON.parse(JSON.stringify(value));
const requestedBoard = (__CLI__.args && __CLI__.args.board) || null;
let projectReady = false;
const readyDeadline = Date.now() + 60000;
while (!projectReady && Date.now() < readyDeadline) {
  projectReady = await eda.dmt_Project.waitForReady(undefined, 2000);
  if (!projectReady) await new Promise((resolve) => setTimeout(resolve, 250));
}
if (!projectReady) {
  throw new Error("Project tree did not become ready");
}
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || !pcbs.length) {
  throw new Error("No PCB document found in the project");
}
const targetBoard = requestedBoard
  ? pcbs.find((pcb) => pcb.uuid === requestedBoard || pcb.name === requestedBoard)
  : pcbs[0];
if (!targetBoard) {
  throw new Error(`PCB not found: ${requestedBoard}`);
}
const tabId = await eda.dmt_EditorControl.openDocument(targetBoard.uuid);
if (!tabId) {
  throw new Error(`Failed to open PCB document: ${targetBoard.name || targetBoard.uuid}`);
}
const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, 60000);
if (!ready) {
  throw new Error(`PCB document did not become ready: ${targetBoard.name || targetBoard.uuid}`);
}
const pads = await eda.pcb_PrimitivePad.getAll();
const lines = await eda.pcb_PrimitiveLine.getAll();
const vias = await eda.pcb_PrimitiveVia.getAll();
const components = await eda.pcb_PrimitiveComponent.getAll();
const layers = await eda.pcb_Layer.getAllLayers();
const nets = await eda.pcb_Net.getAllNets();
const polylines = await eda.pcb_PrimitivePolyline.getAll();
let pourBorders = [], poureds = [], regions = [], fills = [], strings = [], attrs = [];
try { pourBorders = (await eda.pcb_PrimitivePour.getAll()) || []; } catch (e) {}
try { poureds = (await eda.pcb_PrimitivePoured.getAll()) || []; } catch (e) {}
try { regions = (await eda.pcb_PrimitiveRegion.getAll()) || []; } catch (e) {}
try { fills = (await eda.pcb_PrimitiveFill.getAll()) || []; } catch (e) {}
try { strings = (await eda.pcb_PrimitiveString.getAll()) || []; } catch (e) {}
try { attrs = (await eda.pcb_PrimitiveAttribute.getAll()) || []; } catch (e) {}

const estimateTextBBox = (x, y, text, fontSize, rot) => {
  const s = String(text || "");
  const h = Math.max(Number(fontSize) || 30, 10);
  const w = Math.max(s.length * h * 0.62, h * 0.5);
  const rad = ((Number(rot) || 0) * Math.PI) / 180;
  const hw = (Math.abs(Math.cos(rad)) * w + Math.abs(Math.sin(rad)) * h) * 0.5;
  const hh = (Math.abs(Math.sin(rad)) * w + Math.abs(Math.cos(rad)) * h) * 0.5;
  return [
    Math.round((x - hw) * 100) / 100,
    Math.round((y - hh) * 100) / 100,
    Math.round((x + hw) * 100) / 100,
    Math.round((y + hh) * 100) / 100,
  ];
};

const querySingleBBox = async (id, fallback) => {
  if (!id || !eda.pcb_Primitive || typeof eda.pcb_Primitive.getPrimitivesBBox !== "function") {
    return fallback;
  }
  try {
    const bb = plain(await eda.pcb_Primitive.getPrimitivesBBox([id]));
    if (bb && typeof bb.minX === "number" && typeof bb.maxX === "number") {
      return [bb.minX, bb.minY, bb.maxX, bb.maxY];
    }
    if (Array.isArray(bb) && bb.length >= 4) {
      return [Number(bb[0]), Number(bb[1]), Number(bb[2]), Number(bb[3])];
    }
  } catch (e) {}
  return fallback;
};

const silkscreenRows = [];
for (const str of (strings || [])) {
  const layer = str.getState_Layer ? str.getState_Layer() : str.layer;
  if (layer !== 3 && layer !== 4) continue;
  const id = str.getState_PrimitiveId ? str.getState_PrimitiveId() : str.primitiveId;
  const text = str.getState_Text ? str.getState_Text() : (str.text ?? "");
  if (!String(text || "").trim()) continue;
  const x = Number(str.getState_X ? str.getState_X() : (str.x ?? 0));
  const y = Number(str.getState_Y ? str.getState_Y() : (str.y ?? 0));
  const fontSize = Number(str.getState_FontSize ? str.getState_FontSize() : (str.fontSize ?? 35));
  const rot = Number(str.getState_Rotation ? str.getState_Rotation() : (str.rotation ?? 0));
  const bbox = await querySingleBBox(id, estimateTextBBox(x, y, text, fontSize, rot));
  silkscreenRows.push({
    id,
    kind: "string",
    layer,
    text,
    x,
    y,
    rotation: rot,
    font_size: fontSize,
    bbox,
  });
}
for (const attr of (attrs || [])) {
  const layer = attr.getState_Layer ? attr.getState_Layer() : attr.layer;
  if (layer !== 3 && layer !== 4) continue;
  const visible = attr.getState_Visible
    ? attr.getState_Visible()
    : (attr.getState_ValueVisible ? attr.getState_ValueVisible() : (attr.visible ?? attr.valueVisible ?? true));
  if (!visible) continue;
  const id = attr.getState_PrimitiveId ? attr.getState_PrimitiveId() : attr.primitiveId;
  const text = attr.getState_Value ? attr.getState_Value() : (attr.value ?? attr.text ?? "");
  if (!String(text || "").trim()) continue;
  const x = Number(attr.getState_X ? attr.getState_X() : (attr.x ?? 0));
  const y = Number(attr.getState_Y ? attr.getState_Y() : (attr.y ?? 0));
  const fontSize = Number(attr.getState_FontSize ? attr.getState_FontSize() : (attr.fontSize ?? 35));
  const rot = Number(attr.getState_Rotation ? attr.getState_Rotation() : (attr.rotation ?? 0));
  const parentId = attr.getState_ParentPrimitiveId
    ? attr.getState_ParentPrimitiveId()
    : (attr.parentPrimitiveId ?? null);
  const bbox = await querySingleBBox(id, estimateTextBBox(x, y, text, fontSize, rot));
  silkscreenRows.push({
    id,
    kind: "attribute",
    parent_id: parentId,
    layer,
    text,
    x,
    y,
    rotation: rot,
    font_size: fontSize,
    bbox,
  });
}

const componentRows = [];
for (const component of (components || [])) {
  let padIds = [];
  try {
    const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(
      component.getState_PrimitiveId()
    );
    padIds = (pins || []).map((pad) => pad.getState_PrimitiveId()).filter(Boolean);
  } catch (error) {
    padIds = [];
  }
  componentRows.push({
    id: component.getState_PrimitiveId(),
    designator: component.getState_Designator(),
    name: component.getState_Name(),
    layer: component.getState_Layer(),
    x: component.getState_X(),
    y: component.getState_Y(),
    rotation: component.getState_Rotation(),
    locked: component.getState_PrimitiveLock(),
    pad_ids: padIds,
  });
}

const pourFillCounts = new Map();
for (const poured of (poureds || [])) {
  let fillCount = 0;
  try {
    fillCount = poured.getState_PourFills
      ? (poured.getState_PourFills() || []).length
      : 0;
  } catch (error) {
    fillCount = 0;
  }
  const pourId = poured.getState_PourPrimitiveId
    ? poured.getState_PourPrimitiveId()
    : null;
  if (pourId) {
    pourFillCounts.set(pourId, (pourFillCounts.get(pourId) || 0) + fillCount);
  }
}

const pourRows = (pourBorders || []).map((pour) => {
  let polygon = null;
  try {
    const complexPolygon = pour.getState_ComplexPolygon
      ? pour.getState_ComplexPolygon()
      : null;
    polygon = complexPolygon && typeof complexPolygon.getSource === "function"
      ? plain(complexPolygon.getSource())
      : plain(complexPolygon);
  } catch (error) {
    polygon = null;
  }
  const pourId = pour.getState_PrimitiveId
    ? pour.getState_PrimitiveId()
    : (pour.primitiveId ?? null);
  return {
    id: pourId,
    name: pour.getState_PourName ? pour.getState_PourName() : (pour.name ?? ""),
    net: pour.getState_Net ? pour.getState_Net() : (pour.net ?? ""),
    layer: pour.getState_Layer ? pour.getState_Layer() : (pour.layer ?? null),
    polygon,
    line_width: pour.getState_LineWidth ? pour.getState_LineWidth() : null,
    pour_fill_method: pour.getState_PourFillMethod
      ? plain(pour.getState_PourFillMethod())
      : null,
    fill_count: pourId ? (pourFillCounts.get(pourId) || 0) : 0,
  };
});

return {
  schema: "jlceda-pcb-snapshot-v1",
  board: {
    uuid: targetBoard.uuid,
    name: targetBoard.name,
  },
  pads: (pads || []).map((pad) => ({
    id: pad.getState_PrimitiveId(),
    parent_id: pad.parentPrimitiveId ?? null,
    net: pad.getState_Net(),
    layer: pad.getState_Layer(),
    x: pad.getState_X(),
    y: pad.getState_Y(),
    rot: pad.getState_Rotation(),
    pad: plain(pad.getState_Pad()),
    pad_number: pad.getState_PadNumber(),
    locked: pad.getState_PrimitiveLock(),
  })),
  tracks: (lines || []).map((line) => ({
    id: line.getState_PrimitiveId(),
    net: line.getState_Net(),
    layer: line.getState_Layer(),
    x1: line.getState_StartX(),
    y1: line.getState_StartY(),
    x2: line.getState_EndX(),
    y2: line.getState_EndY(),
    width: line.getState_LineWidth(),
    locked: line.getState_PrimitiveLock(),
  })),
  vias: (vias || []).map((via) => ({
    id: via.getState_PrimitiveId(),
    net: via.getState_Net(),
    x: via.getState_X(),
    y: via.getState_Y(),
    outer_dia: via.getState_Diameter(),
    drill_dia: via.getState_HoleDiameter(),
    via_type: via.getState_ViaType(),
    locked: via.getState_PrimitiveLock(),
  })),
  components: componentRows,
  layers: (layers || []).map((layer) => plain({
    id: layer.id,
    name: layer.name,
    type: layer.type,
    layerStatus: layer.layerStatus,
    use: layer.use,
    show: layer.show,
    locked: layer.locked,
    color: layer.color,
  })),
  nets: (nets || []).map((net) => plain({
    net: net.net,
    length: net.length,
    color: net.color,
  })),
  outline: (polylines || []).filter(
    (polyline) => polyline.getState_Layer() === 11
  ).map((polyline) => ({
    id: polyline.getState_PrimitiveId(),
    layer: 11,
    polygon: plain(polyline.getState_Polygon()),
    line_width: polyline.getState_LineWidth(),
    locked: polyline.getState_PrimitiveLock(),
  })),
  pours: pourRows,
  regions: (regions || []).map((reg) => ({
    id: reg.getState_PrimitiveId ? reg.getState_PrimitiveId() : reg.primitiveId,
    name: reg.getState_Name ? reg.getState_Name() : (reg.name ?? ""),
    layer: reg.getState_Layer ? reg.getState_Layer() : reg.layer,
    rule_type: plain(reg.getState_RuleType ? reg.getState_RuleType() : reg.ruleType),
    polygon: plain(reg.getState_Polygon ? reg.getState_Polygon() : reg.polygon),
  })),
  silkscreen: silkscreenRows,
  extra_counts: {
    pours: pourRows.length,
    pour_fills: pourRows.reduce((total, pour) => total + (pour.fill_count || 0), 0),
    regions: (regions || []).length,
    teardrop_or_fills: (fills || []).length,
    silkscreen_strings: (strings || []).length,
    silkscreen_items: silkscreenRows.length,
  },
};
"""


def open_session(exe, project, headless, timeout):
    session, _, _ = open_half_offline_session(
        exe, project, headless=headless, timeout=timeout
    )
    return session


def close_session(exe, session):
    close_owned_session(exe, session, spawned_by_us=False)


def invoke_snapshot(exe, session, timeout, board=None):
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
        if board:
            args += ["--args", json.dumps({"board": board}, ensure_ascii=False)]
        process = run_command(
            exe,
            args,
            timeout=timeout / 1000.0 + 30.0,
        )
    finally:
        try:
            code_path.unlink()
        except OSError:
            pass

    envelope = parse_envelope(process.stdout) or parse_envelope(process.stderr)
    if process.returncode != 0 or not envelope or not envelope.get("ok"):
        message = process.stderr.strip() or process.stdout.strip() or "invoke failed"
        raise RuntimeError(message)
    value = envelope.get("value")
    if isinstance(value, dict) and "tracks" not in value:
        nested = value.get("result") or value.get("data")
        if isinstance(nested, dict):
            value = nested
    if not isinstance(value, dict):
        raise RuntimeError("invoke returned a non-object snapshot")
    return value


def export_snapshot(
    project,
    session=None,
    board=None,
    headless=True,
    timeout=180000,
    keep_session=False,
):
    exe = resolve_exe()
    if not os.path.isfile(exe):
        raise RuntimeError(f"lceda-pro executable not found: {exe}")
    if project is not None:
        project = resolve_project(project)
    if not session and project is None:
        raise RuntimeError("provide a project path or --session")

    owned_session = False
    spawned_by_us = False
    owner_proc = None
    if not session:
        session, spawned_by_us, owner_proc = open_half_offline_session(
            exe, project, headless=headless, timeout=60
        )
        owned_session = True

    try:
        data = invoke_snapshot(exe, session, timeout, board=board)
    finally:
        if owned_session and not keep_session:
            close_owned_session(
                exe, session, spawned_by_us=spawned_by_us, owner_proc=owner_proc
            )

    snapshot = {
        "schema": "jlceda-pcb-snapshot-v1",
        "source": {
            "project": str(project) if project else None,
            "session": session,
            "tool": "lceda-pro",
            "exported_at": datetime.now(timezone.utc).isoformat(),
        },
        "board": data.get("board", {}),
        "tracks": data.get("tracks", []),
        "vias": data.get("vias", []),
        "pads": data.get("pads", []),
        "components": data.get("components", []),
        "layers": data.get("layers", []),
        "nets": data.get("nets", []),
        "outline": data.get("outline", []),
        "pours": data.get("pours", []),
        "regions": data.get("regions", []),
        "silkscreen": data.get("silkscreen", []),
        "extra_counts": data.get("extra_counts", {}),
    }
    snapshot["counts"] = {
        key: len(snapshot[key])
        for key in (
            "tracks",
            "vias",
            "pads",
            "components",
            "layers",
            "nets",
            "outline",
            "pours",
            "regions",
            "silkscreen",
        )
    }
    return snapshot


def main():
    parser = argparse.ArgumentParser(
        description="Export a read-only PCB snapshot from a JLCEDA Pro project."
    )
    parser.add_argument(
        "project",
        nargs="?",
        type=Path,
        help="Path to .eprj2 file, .eprj3 index, or .eprj3 project directory; omit when using --session",
    )
    parser.add_argument("--session", help="Existing lceda-pro session id")
    parser.add_argument(
        "--board",
        help="PCB name or UUID when the project contains multiple PCBs",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("tmp/pcb_snapshot.json"),
        help="Output JSON path (default: tmp/pcb_snapshot.json)",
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
        snapshot = export_snapshot(
            args.project,
            session=args.session,
            board=args.board,
            headless=not args.visible,
            timeout=args.timeout,
            keep_session=args.keep_session,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        message = str(exc)
        if (
            "did not become ready" in message
            or "Server not ready" in message
            or "SERVER_SHUTTING_DOWN" in message
        ):
            message += (
                "; open JLCEDA Pro first and pass --session <session-id>, "
                "or retry with --visible"
            )
        print(f"error: {message}", file=sys.stderr)
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    counts = snapshot["counts"]
    print(
        f"saved {args.output} | components={counts['components']} "
        f"pads={counts['pads']} tracks={counts['tracks']} "
        f"vias={counts['vias']} nets={counts['nets']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
