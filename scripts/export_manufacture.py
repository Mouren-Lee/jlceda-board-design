"""Export Gerber, BOM, and Pick-and-Place files from a JLCEDA project.

The script opens an independent HALF_OFFLINE headless session by default,
requests the three File objects through the official PCB_ManufactureData API,
returns them as Base64 through invoke, and writes them without using
sys_FileSystem.saveFile.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _eda_client import (
    close_owned_session,
    open_half_offline_session,
    parse_envelope,
    resolve_exe,
    resolve_project_index as resolve_project,
    run_command,
)

SCHEMA_ID = "jlceda-manufacture-export-v1"

JS_SOURCE = r"""
const requestedBoard = (__CLI__.args && __CLI__.args.board) || null;
let projectReady = false;
const readyDeadline = Date.now() + 60000;
while (!projectReady && Date.now() < readyDeadline) {
  projectReady = await eda.dmt_Project.waitForReady(undefined, 2000);
  if (!projectReady) await new Promise((resolve) => setTimeout(resolve, 250));
}
if (!projectReady) throw new Error("Project tree did not become ready");
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || !pcbs.length) throw new Error("No PCB document found in the project");
const targetBoard = requestedBoard
  ? pcbs.find((pcb) => pcb.uuid === requestedBoard || pcb.name === requestedBoard)
  : pcbs[0];
if (!targetBoard) throw new Error(`PCB not found: ${requestedBoard}`);
const tabId = await eda.dmt_EditorControl.openDocument(targetBoard.uuid);
if (!tabId) throw new Error(`Failed to open PCB document: ${targetBoard.name || targetBoard.uuid}`);
const ready = await eda.dmt_EditorControl.waitForDocumentReady(tabId, 60000);
if (!ready) throw new Error(`PCB document did not become ready: ${targetBoard.name || targetBoard.uuid}`);

const encodeFile = async (file) => {
  if (!file) return null;
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  return {
    name: file.name || "",
    type: file.type || "",
    size: bytes.length,
    data: btoa(binary),
  };
};

const gerber = await encodeFile(await eda.pcb_ManufactureData.getGerberFile(
  "Gerber.zip",
  false,
  "mm",
  { integerNumber: 4, decimalNumber: 5 },
  {
    metallicDrillingInformation: true,
    nonMetallicDrillingInformation: true,
    drillTable: false,
    flyingProbeTestingFile: true,
  }
));
const bom = await encodeFile(
  await eda.pcb_ManufactureData.getBomFile("BOM", "csv")
);
const cpl = await encodeFile(
  await eda.pcb_ManufactureData.getPickAndPlaceFile("CPL", "csv", "mm")
);

return {
  board: {
    uuid: targetBoard.uuid,
    name: targetBoard.name,
  },
  gerber,
  bom,
  cpl,
};
"""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_filename(name: Any, fallback: str, suffix: str) -> str:
    base = Path(str(name or "")).name
    if not base or base in {".", ".."}:
        base = fallback
    if not Path(base).suffix:
        base += suffix
    return base


def _decode_file(entry: Any, fallback: str, suffix: str) -> Tuple[str, bytes]:
    if not isinstance(entry, dict) or not entry.get("data"):
        raise RuntimeError(f"manufacture API did not return {fallback}")
    try:
        raw = base64.b64decode(entry["data"], validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"invalid Base64 payload for {fallback}: {exc}") from exc
    if not raw:
        raise RuntimeError(f"empty payload for {fallback}")
    return _safe_filename(entry.get("name"), fallback, suffix), raw


def _open_project_session(
    exe: str,
    project: Path,
    headless: bool,
) -> str:
    args = [
        "open",
        "--path",
        str(project.resolve()),
        "--headless",
        "true" if headless else "false",
        "--mode",
        "half_offline",
    ]
    process = run_command(exe, args, timeout=60)
    envelope = parse_envelope(process.stdout) or parse_envelope(process.stderr)
    if process.returncode != 0 or not envelope or not envelope.get("ok"):
        message = process.stderr.strip() or process.stdout.strip() or "open failed"
        raise RuntimeError(message)
    session = extract_session(envelope.get("value")) or extract_session(envelope)
    if not session:
        raise RuntimeError("open succeeded but no session id was returned")
    return session


def _invoke_export(
    exe: str,
    session_id: str,
    timeout: int,
    board: Optional[str] = None,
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
            session_id,
            "--code-file",
            str(code_path),
            "--timeout",
            str(timeout),
        ]
        if board:
            args += ["--args", json.dumps({"board": board}, ensure_ascii=False)]
        process = run_command(exe, args, timeout=timeout / 1000.0 + 60.0)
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
    if not isinstance(value, dict):
        raise RuntimeError("manufacture API returned a non-object result")
    return value


def export_manufacture(
    project: Path,
    output_dir: Path,
    board: Optional[str] = None,
    session: Optional[str] = None,
    headless: bool = True,
    timeout: int = 240000,
    keep_session: bool = False,
) -> Dict[str, Any]:
    """Export Gerber/BOM/CPL and return a manifest dictionary."""
    project = resolve_project(project)

    exe = resolve_exe()
    if not os.path.isfile(exe):
        raise RuntimeError(f"lceda-pro executable not found: {exe}")

    owned_session = False
    spawned_by_us = False
    owner_proc = None
    session_id = session
    if not session_id:
        session_id, spawned_by_us, owner_proc = open_half_offline_session(
            exe, project, headless=headless, timeout=60
        )
        owned_session = True

    try:
        result = _invoke_export(exe, session_id, timeout, board=board)
    finally:
        if owned_session and not keep_session:
            close_owned_session(
                exe, session_id, spawned_by_us=spawned_by_us, owner_proc=owner_proc
            )

    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    decoded = {}
    for key, fallback, suffix in (
        ("gerber", "Gerber.zip", ".zip"),
        ("bom", "BOM.csv", ".csv"),
        ("cpl", "CPL.csv", ".csv"),
    ):
        filename, data = _decode_file(result.get(key), fallback, suffix)
        target = output_dir / filename
        target.write_bytes(data)
        decoded[key] = {
            "path": str(target),
            "filename": filename,
            "bytes": len(data),
            "sha256": _sha256_bytes(data),
        }

    manifest = {
        "schema": SCHEMA_ID,
        "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "project": str(project),
        "board": result.get("board") or {},
        "session": session_id,
        "mode": "HALF_OFFLINE",
        "files": decoded,
    }
    (output_dir / "manufacture_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export Gerber, BOM, and Pick-and-Place files from JLCEDA."
    )
    parser.add_argument(
        "project",
        type=Path,
        help="Path to .eprj2 file, .eprj3 index, or .eprj3 project directory",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("manufacture"))
    parser.add_argument("--board", default=None, help="PCB name or UUID for multi-PCB projects")
    parser.add_argument("--session", default=None, help="Existing half-offline CLI session")
    parser.add_argument("--visible", action="store_true", help="Open a visible editor window")
    parser.add_argument("--timeout", type=int, default=240000, help="Invoke timeout in milliseconds")
    parser.add_argument("--keep-session", action="store_true")
    args = parser.parse_args()
    try:
        manifest = export_manufacture(
            args.project,
            args.output_dir,
            board=args.board,
            session=args.session,
            headless=not args.visible,
            timeout=args.timeout,
            keep_session=args.keep_session,
        )
        print(
            f"exported gerber={manifest['files']['gerber']['filename']} "
            f"bom={manifest['files']['bom']['filename']} "
            f"cpl={manifest['files']['cpl']['filename']}"
        )
        print(f"manifest={Path(args.output_dir).expanduser().resolve() / 'manufacture_manifest.json'}")
        return 0
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
