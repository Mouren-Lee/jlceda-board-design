"""Live JLCEDA Pro / EasyEDA Pro end-to-end read-only regression smoke runner.

Run this script after upgrading the JLCEDA Pro desktop client (or editing CLI/API
helpers) against one or more local ``.eprj2`` / ``.eprj3`` test projects.

What it verifies in ONE shared headless ``HALF_OFFLINE`` session per project:
  1. ``doctor`` bridge pre-warming, client/bridge version match, and cold-start timing.
  2. Read-only project structure audit (``check_eprj2.py`` or ``check_eprj3.py``) and
     pre-run content SHA-256 fingerprint locking.
  3. Session-level ``mode query --session <id> == HALF_OFFLINE``.
  4. Runtime API surface probe: editor version, 2L/4L DRC rule presence, ``SCH_Source*``
     read latency (``sch_SourcePin.getGeometry``), and native teardrop API detection.
  5. Schematic snapshot export (``export_sch_snapshot.py``) + 6-invariant, layout
     collision, and hardware ERC-Plus check (``check_sch_graph.py``).
  6. PCB geometry + silkscreen snapshot export (``export_pcb_snapshot.py``) + second-call
     tab-reuse readiness check.
  7. Live native DRC & ratline check (``check_pcb_drc_ratlines.js``).
  8. Manufacturing export (``Gerber.zip``, ``BOM.csv``, ``CPL.csv`` via
     ``export_manufacture.py``, skippable with ``--skip-manufacture``) + full-evidence
     ``pcb_review.py`` JSON & standalone HTML report generation.
  9. Session teardown, idle spawned-server cleanup, and post-run project SHA-256
     immutability assertion (proving 100% read-only execution).

Note:
  Named ``run_live_smoke.py`` (not ``test_*.py``) so ``unittest discover`` in
  headless CI without JLCEDA Pro installed stays purely offline.

Usage:
  python tests/run_live_smoke.py <project.eprj2|project_eprj3_dir> [...]
      [--output-dir tmp/live_smoke] [--skip-manufacture] [--expect-teardrops]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _eda_client
import check_eprj2
import check_eprj3
import check_sch_graph
import export_manufacture
import export_pcb_snapshot
import export_sch_snapshot
import pcb_review
import rule_registry

SCHEMA_ID = "jlceda-live-smoke-v1"

API_PROBE_JS = r"""
let ready = false;
const deadline = Date.now() + 45000;
while (!ready && Date.now() < deadline) {
  ready = await eda.dmt_Project.waitForReady(undefined, 2000);
  if (!ready) await new Promise((r) => setTimeout(r, 250));
}
if (!ready) throw new Error("Project tree did not become ready during API probe");

const info = await eda.dmt_Project.getCurrentProjectInfo();
const projectId = info && info.uuid ? info.uuid : null;
const cfgs = (await eda.pcb_Drc.getAllRuleConfigurations()) || [];
const ruleNames = cfgs.map((c) => c && c.name).filter(Boolean);
const has4LRule = ruleNames.some((n) => /Multiple Layers/i.test(n));
const has2LRule = ruleNames.some((n) => /2\s*Layers|Two\s*Layers|Single.*Double|Double/i.test(n));

const teardropApis = [];
for (const nsKey of Object.keys(eda || {})) {
  if (!/^(pcb|dmt|sys)_/i.test(nsKey)) continue;
  const ns = eda[nsKey];
  if (/teardrop/i.test(nsKey)) teardropApis.push(nsKey);
  if (!ns) continue;
  const proto = Object.getPrototypeOf(ns) || {};
  for (const fn of new Set([...Object.keys(ns), ...Object.getOwnPropertyNames(proto)])) {
    if (/teardrop/i.test(fn) && typeof ns[fn] === "function") {
      teardropApis.push(`${nsKey}.${fn}`);
    }
  }
}

let sourcePinProbe = { tested: false };
const schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
if (projectId && schs.length && schs[0].page && schs[0].page.length) {
  const sch0 = schs[0];
  const page0 = sch0.page[0];
  const tab = await eda.dmt_EditorControl.openDocument(page0.uuid);
  if (tab) await eda.dmt_EditorControl.waitForDocumentReady(tab, 30000);
  const comps = (await eda.sch_PrimitiveComponent.getAll()) || [];
  const target = comps.find((c) => (c.getState_Designator ? c.getState_Designator() : c.designator)) || comps[0];
  if (target && eda.sch_SourcePin && typeof eda.sch_SourcePin.getGeometry === "function") {
    const pid = target.getState_PrimitiveId ? target.getState_PrimitiveId() : target.primitiveId;
    const t0 = Date.now();
    const res = await eda.sch_SourcePin.getGeometry({
      projectId,
      schematicName: sch0.name,
      pageName: page0.name,
      primitiveId: pid,
    });
    sourcePinProbe = {
      tested: true,
      ms: Date.now() - t0,
      ok: Boolean(res && res.ok),
      pin_count: res && res.ok && Array.isArray(res.value) ? res.value.length : 0,
      has_body_bbox: Boolean(
        res && res.ok && Array.isArray(res.value) && res.value[0] && res.value[0].bodyBBox
      ),
    };
  }
}

return {
  editor_version: eda.sys_Environment.getEditorCurrentVersion(),
  is_client: eda.sys_Environment.isClient(),
  is_half_offline: eda.sys_Environment.isHalfOfflineMode(),
  drc_rule_count: ruleNames.length,
  has_2l_drc_rule: has2LRule,
  has_4l_drc_rule: has4LRule,
  native_teardrop_apis: teardropApis.sort(),
  source_pin_geometry: sourcePinProbe,
};
"""


def compute_project_content_digest(project: Path) -> Dict[str, Any]:
    """Compute a deterministic content-only SHA-256 digest of an .eprj2 file or .eprj3 tree."""
    target, kind, index_file = _eda_client.resolve_project_backup_target(project)
    hasher = hashlib.sha256()
    if kind == "file":
        with target.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return {
            "kind": "file",
            "target": str(target),
            "index": str(index_file),
            "file_count": 1,
            "total_bytes": target.stat().st_size,
            "sha256": hasher.hexdigest(),
        }

    files = sorted(p for p in target.rglob("*") if p.is_file())
    total_bytes = 0
    for file_path in files:
        rel = file_path.relative_to(target).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        file_hash = hashlib.sha256()
        with file_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                file_hash.update(chunk)
        total_bytes += file_path.stat().st_size
        hasher.update(file_hash.hexdigest().encode("ascii"))
        hasher.update(b"\0")
    return {
        "kind": "directory",
        "target": str(target),
        "index": str(index_file),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "sha256": hasher.hexdigest(),
    }


def _invoke_js_file(exe: str, session: str, js_path: Path, timeout_ms: int = 180000) -> Dict[str, Any]:
    proc = _eda_client.run_command(
        exe,
        [
            "invoke",
            "--session",
            session,
            "--code-file",
            str(js_path),
            "--timeout",
            str(timeout_ms),
        ],
        timeout=timeout_ms / 1000.0 + 30.0,
    )
    env = _eda_client.parse_envelope(proc.stdout) or _eda_client.parse_envelope(proc.stderr)
    if proc.returncode != 0 or not env or not env.get("ok"):
        msg = proc.stderr.strip() or proc.stdout.strip() or f"invoke failed for {js_path.name}"
        raise RuntimeError(msg)
    return env


def _invoke_inline_js(exe: str, session: str, js_source: str, timeout_ms: int = 120000) -> Dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(js_source)
        temp_path = Path(handle.name)
    try:
        return _invoke_js_file(exe, session, temp_path, timeout_ms=timeout_ms)
    finally:
        try:
            temp_path.unlink()
        except OSError:
            pass


def _query_session_mode(exe: str, session: str) -> str:
    proc = _eda_client.run_command(
        exe, ["mode", "query", "--session", session], timeout=15.0
    )
    env = _eda_client.parse_envelope(proc.stdout) or _eda_client.parse_envelope(proc.stderr)
    if proc.returncode != 0 or not env or not env.get("ok"):
        raise RuntimeError("mode query --session failed")
    val = env.get("value") or {}
    return str(val.get("mode") or "")


def run_project_smoke(
    exe: str,
    project: Path,
    work_dir: Path,
    skip_manufacture: bool = False,
    expect_teardrops: bool = False,
    visible: bool = False,
    timeout_ms: int = 180000,
) -> Dict[str, Any]:
    t_start = time.monotonic()
    index_path = _eda_client.resolve_project_index(project)
    is_eprj3 = index_path.suffix.lower() == ".eprj3"
    fmt = "eprj3" if is_eprj3 else "eprj2"
    stem = index_path.stem
    slug = stem if stem.lower().endswith(f"_{fmt}") else f"{stem}_{fmt}"
    proj_out = work_dir / slug
    proj_out.mkdir(parents=True, exist_ok=True)

    # Gate 1 & 2: Pre-run content fingerprint + project structure audit
    digest_before = compute_project_content_digest(project)
    structure_audit = (
        check_eprj3.check_project(index_path)
        if is_eprj3
        else check_eprj2.check_project(index_path, scan_backup=False)
    )
    if not structure_audit.get("passed"):
        raise RuntimeError(
            f"structure audit failed for {index_path}: {structure_audit.get('errors')}"
        )

    # Gate 3: Open HALF_OFFLINE session (with automatic doctor warmup)
    t_open = time.monotonic()
    session, spawned_by_us, owner_proc = _eda_client.open_half_offline_session(
        exe, index_path, headless=not visible, timeout=60.0
    )
    open_ms = round((time.monotonic() - t_open) * 1000)
    _, doctor_info = _eda_client.probe_doctor(exe)

    try:
        mode = _query_session_mode(exe, session)
        if mode != "HALF_OFFLINE":
            raise RuntimeError(f"expected session mode HALF_OFFLINE, got {mode!r}")

        # Gate 4: API surface & SCH_SourcePin.getGeometry probe
        probe_env = _invoke_inline_js(exe, session, API_PROBE_JS, timeout_ms=timeout_ms)
        api_probe = probe_env.get("value") or {}
        if not (api_probe.get("has_2l_drc_rule") and api_probe.get("has_4l_drc_rule")):
            raise RuntimeError(f"missing expected 2L/4L DRC rule presets: {api_probe}")

        # Gate 5: Schematic snapshot export + graph/layout/ERC-Plus check
        sch_snap_path = proj_out / "sch_snapshot.json"
        sch_snap = export_sch_snapshot.export_sch_snapshot(
            index_path, session=session, timeout=timeout_ms
        )
        sch_snap_path.write_text(
            json.dumps(sch_snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        sch_check = check_sch_graph.check_schematic(sch_snap, allow_cross=True)

        # Gate 6: PCB geometry & silkscreen snapshot export + tab-reuse check
        pcb_snap_path = proj_out / "pcb_snapshot.json"
        t_pcb1 = time.monotonic()
        pcb_snap = export_pcb_snapshot.export_snapshot(
            index_path, session=session, timeout=timeout_ms
        )
        pcb_first_ms = round((time.monotonic() - t_pcb1) * 1000)
        t_pcb2 = time.monotonic()
        pcb_snap_reuse = export_pcb_snapshot.export_snapshot(
            index_path, session=session, timeout=timeout_ms
        )
        pcb_reuse_ms = round((time.monotonic() - t_pcb2) * 1000)
        if pcb_snap["counts"]["pads"] != pcb_snap_reuse["counts"]["pads"]:
            raise RuntimeError("PCB snapshot pad count changed across session reuse")
        pcb_snap_path.write_text(
            json.dumps(pcb_snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # Gate 7: Live native DRC & ratline check
        native_drc_path = proj_out / "native_drc.json"
        native_drc_env = _invoke_js_file(
            exe,
            session,
            SCRIPTS_DIR / "check_pcb_drc_ratlines.js",
            timeout_ms=timeout_ms,
        )
        native_drc_path.write_text(
            json.dumps(native_drc_env, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # Gate 8: Optional manufacturing export + full-evidence pcb_review report
        gerber_zip_path: Optional[Path] = None
        manufacture_summary: Optional[Dict[str, Any]] = None
        if not skip_manufacture:
            mfg_dir = proj_out / "manufacture"
            manifest = export_manufacture.export_manufacture(
                index_path,
                output_dir=mfg_dir,
                session=session,
                timeout=max(timeout_ms, 240000),
            )
            gerber_zip_path = Path(manifest["files"]["gerber"]["path"])
            manufacture_summary = {
                key: {
                    "filename": entry["filename"],
                    "bytes": entry["bytes"],
                    "sha256": entry["sha256"],
                }
                for key, entry in manifest["files"].items()
            }

        registry, registry_path = rule_registry.load_registry()
        review_report = pcb_review.review_snapshot(
            pcb_snap,
            registry,
            registry_path,
            snapshot_path=pcb_snap_path,
            title=f"Live Smoke Review - {slug}",
            native_drc_path=native_drc_path,
            gerber_path=gerber_zip_path,
            expect_teardrops=expect_teardrops,
        )
        review_json_path = proj_out / "pcb_review.json"
        review_html_path = proj_out / "pcb_review.html"
        review_json_path.write_text(
            json.dumps(review_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        review_html_path.write_text(
            pcb_review.render_html_report(pcb_snap, review_report, title=review_report["title"]),
            encoding="utf-8",
        )
    finally:
        _eda_client.close_owned_session(
            exe, session, spawned_by_us=spawned_by_us, owner_proc=owner_proc
        )

    # Gate 9: Post-run content SHA-256 immutability assertion
    digest_after = compute_project_content_digest(project)
    immutable = digest_before["sha256"] == digest_after["sha256"]
    if not immutable:
        raise RuntimeError(
            f"READ-ONLY VIOLATION: project content hash changed! "
            f"before={digest_before['sha256']} after={digest_after['sha256']}"
        )

    native_val = native_drc_env.get("value") or {}
    return {
        "project": str(index_path),
        "format": "eprj3" if is_eprj3 else "eprj2",
        "passed": True,
        "duration_ms": round((time.monotonic() - t_start) * 1000),
        "session_open_ms": open_ms,
        "spawned_temporary_server": spawned_by_us,
        "mode": mode,
        "immutability": {
            "verified": immutable,
            "sha256": digest_after["sha256"],
            "file_count": digest_after["file_count"],
            "total_bytes": digest_after["total_bytes"],
        },
        "structure_audit": {
            "passed": structure_audit["passed"],
            "warnings": len(structure_audit.get("warnings", [])),
            "errors": len(structure_audit.get("errors", [])),
        },
        "doctor": doctor_info,
        "api_probe": api_probe,
        "schematic": {
            "counts": sch_snap["counts"],
            "graph_errors": sch_check["summary"]["errors"],
            "layout_collisions": sch_check["summary"]["layout_collisions"],
            "hardware_erc_warnings": sch_check["summary"]["hardware_erc_warnings"],
        },
        "pcb": {
            "counts": pcb_snap["counts"],
            "first_export_ms": pcb_first_ms,
            "reuse_export_ms": pcb_reuse_ms,
            "native_drc_total": native_val.get("drcTotal"),
            "native_ratlines_total": native_val.get("ratTotal"),
            "native_rule_name": native_val.get("ruleName"),
            "detected_copper_layers": native_val.get("detectedCopperLayers"),
        },
        "manufacture": manufacture_summary,
        "review": {
            "delivery_status": review_report["delivery_status"],
            "hard_gate_status": review_report["hard_gate_status"],
            "summary": review_report["summary"],
            "json_report": str(review_json_path),
            "html_report": str(review_html_path),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run end-to-end live read-only regression smoke checks against JLCEDA Pro."
    )
    parser.add_argument(
        "projects",
        nargs="+",
        type=Path,
        help="One or more .eprj2 files or .eprj3 folders/index files to test (read-only)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "tmp" / "live_smoke",
        help="Directory for exported snapshots, manufacture files, and reports (default: tmp/live_smoke)",
    )
    parser.add_argument(
        "--skip-manufacture",
        action="store_true",
        help="Skip Gerber/BOM/CPL export (faster quick probe)",
    )
    parser.add_argument(
        "--expect-teardrops",
        action="store_true",
        help="Pass --expect-teardrops to Gerber G36 dead-copper review",
    )
    parser.add_argument(
        "--visible",
        action="store_true",
        help="Open visible JLCEDA window instead of headless session",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180000,
        help="Per-invoke timeout in milliseconds (default: 180000)",
    )
    args = parser.parse_args()

    exe = _eda_client.resolve_exe()
    if not os.path.isfile(exe):
        print(f"error: lceda-pro executable not found: {exe}", file=sys.stderr)
        return 2

    out_dir = args.output_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    results: List[Dict[str, Any]] = []
    failures = 0
    for proj in args.projects:
        print(f"[LIVE SMOKE] testing {proj} ...")
        try:
            res = run_project_smoke(
                exe,
                proj,
                work_dir=out_dir,
                skip_manufacture=args.skip_manufacture,
                expect_teardrops=args.expect_teardrops,
                visible=args.visible,
                timeout_ms=args.timeout,
            )
            results.append(res)
            probe = res["api_probe"]
            td_apis = probe.get("native_teardrop_apis") or []
            if td_apis:
                print(f"  [NOTICE] NEW_NATIVE_TEARDROP_API_DETECTED: {td_apis}")
            print(
                f"  PASS {Path(res['project']).name} ({res['format']}) in {res['duration_ms']}ms | "
                f"version={probe.get('editor_version')} "
                f"pinGeo={probe.get('source_pin_geometry', {}).get('ms')}ms "
                f"schErr={res['schematic']['graph_errors']} "
                f"pcbReuse={res['pcb']['reuse_export_ms']}ms "
                f"nativeDRC={res['pcb']['native_drc_total']} "
                f"ratlines={res['pcb']['native_ratlines_total']} "
                f"review={res['review']['delivery_status']} "
                f"sha256_immutable={res['immutability']['verified']}"
            )
        except Exception as exc:
            failures += 1
            err_entry = {"project": str(proj), "passed": False, "error": str(exc)}
            results.append(err_entry)
            print(f"  FAIL {proj}: {exc}", file=sys.stderr)

    summary_payload = {
        "schema": SCHEMA_ID,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "executable": exe,
        "passed": failures == 0,
        "project_count": len(args.projects),
        "failure_count": failures,
        "results": results,
    }
    summary_path = out_dir / "live_smoke_summary.json"
    summary_path.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"saved {summary_path}")
    if failures:
        return 1
    print(f"ALL {len(results)} LIVE SMOKE PROJECT(S) PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
