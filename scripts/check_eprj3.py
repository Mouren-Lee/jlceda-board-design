"""Read-only JLCEDA Pro .eprj3 folder project auditor.

Usage:
    python scripts/check_eprj3.py <project.eprj3|project-dir> [--json] [--strict]

The .eprj3 format is a folder project: an .eprj3 JSON index plus
sch/, pcb/, and panel/ source files. This script validates the index,
cross-document references, expected source-file presence, and the
JSON-record stream in each .esch2/.epcb2/.epan2 file. It never writes to
the project.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PROFILE_KEYS = ("boards", "schematics", "sheets", "pcbs", "panels")


def iso_from_stat(path):
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_project(path):
    if path.is_dir():
        candidates = sorted(path.glob("*.eprj3"))
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise FileNotFoundError(f"no .eprj3 index found in {path}")
        raise RuntimeError(
            f"multiple .eprj3 index files found in {path}: "
            + ", ".join(item.name for item in candidates)
        )
    if path.is_file() and path.suffix.lower() == ".eprj3":
        return path
    raise FileNotFoundError(f"not an .eprj3 index or project directory: {path}")


def parse_record_line(line):
    left, separator, right = line.partition("||")
    if not separator:
        raise ValueError("missing || record separator")
    prefix = json.loads(left)
    payload_text = right[:-1] if right.endswith("|") else right
    payload = json.loads(payload_text) if payload_text.strip() else {}
    if not isinstance(prefix, dict) or not isinstance(payload, dict):
        raise ValueError("record prefix and payload must be JSON objects")
    return prefix, payload


def inspect_record_file(path, project_root, errors, warnings=None):
    if warnings is None:
        warnings = []
    if not path.is_file():
        errors.append(f"[FILE] missing source file: {path}")
        return {
            "path": str(path),
            "exists": False,
            "bytes": 0,
            "records": 0,
            "docheads": [],
            "record_types": {},
        }

    record_types = Counter()
    docheads = []
    records = 0
    current_doc_type = None
    doc_pour_ids = set()
    doc_poured_refs = []

    def flush_doc_refs():
        for line_no, parent_id in doc_poured_refs:
            if parent_id not in doc_pour_ids:
                warnings.append(
                    f"[REF_DANGLING] {path.name}:{line_no}: POURED references missing parent POUR '{parent_id}'"
                )
        doc_pour_ids.clear()
        doc_poured_refs.clear()

    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        errors.append(f"[FILE] cannot read {path}: {exc}")
        return {
            "path": str(path),
            "exists": True,
            "bytes": path.stat().st_size,
            "records": 0,
            "docheads": [],
            "record_types": {},
        }

    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            errors.append(f"[RECORD] {path}:{line_number}: empty line")
            continue
        try:
            prefix, payload = parse_record_line(line)
        except (json.JSONDecodeError, ValueError) as exc:
            errors.append(f"[RECORD] {path}:{line_number}: {exc}")
            continue
        records += 1
        record_type = str(prefix.get("type", ""))
        record_types[record_type] += 1
        if record_type == "DOCHEAD":
            if current_doc_type == "PCB":
                flush_doc_refs()
            current_doc_type = payload.get("docType")
            docheads.append(
                {
                    "docType": payload.get("docType"),
                    "uuid": payload.get("uuid"),
                    "editVersion": payload.get("editVersion"),
                }
            )
        elif current_doc_type == "PCB":
            if record_type == "POUR" and prefix.get("id"):
                doc_pour_ids.add(str(prefix["id"]))
            elif record_type == "POURED" and isinstance(prefix.get("id"), str) and prefix["id"].startswith("["):
                try:
                    arr = json.loads(prefix["id"])
                    if isinstance(arr, list) and len(arr) >= 2 and arr[1]:
                        doc_poured_refs.append((line_number, str(arr[1])))
                except json.JSONDecodeError:
                    pass

    if current_doc_type == "PCB":
        flush_doc_refs()

    if not docheads:
        errors.append(f"[RECORD] {path}: no DOCHEAD record found")

    try:
        relative = str(path.relative_to(project_root))
    except ValueError:
        relative = str(path)
    return {
        "path": str(path),
        "relative_path": relative,
        "exists": True,
        "bytes": path.stat().st_size,
        "records": records,
        "docheads": docheads,
        "record_types": dict(sorted(record_types.items())),
    }


def add_reference_errors(profile, errors):
    boards = profile.get("boards", {})
    schematics = profile.get("schematics", {})
    sheets = profile.get("sheets", {})
    pcbs = profile.get("pcbs", {})

    for uuid, schematic in schematics.items():
        if not isinstance(schematic, dict):
            errors.append(f"[PROFILE] schematic {uuid} must be an object")
            continue
        board = schematic.get("board")
        if board and board not in boards:
            errors.append(
                f"[REF] schematic {uuid} references missing board {board}"
            )

    for uuid, sheet in sheets.items():
        if not isinstance(sheet, dict):
            errors.append(f"[PROFILE] sheet {uuid} must be an object")
            continue
        schematic_uuid = sheet.get("schematic_uuid")
        if not schematic_uuid or schematic_uuid not in schematics:
            errors.append(
                f"[REF] sheet {uuid} references missing schematic {schematic_uuid}"
            )

    for uuid, pcb in pcbs.items():
        if not isinstance(pcb, dict):
            errors.append(f"[PROFILE] pcb {uuid} must be an object")
            continue
        board = pcb.get("board")
        if board and board not in boards:
            errors.append(f"[REF] pcb {uuid} references missing board {board}")


def source_paths(project_root, profile, errors):
    schematics = profile.get("schematics", {})
    sheets = profile.get("sheets", {})
    pcbs = profile.get("pcbs", {})
    panels = profile.get("panels", {})
    sources = []
    configs = []

    for schematic_uuid, schematic in schematics.items():
        if not isinstance(schematic, dict):
            continue
        name = schematic.get("name")
        if not name:
            errors.append(f"[PROFILE] schematic {schematic_uuid} has no name")
            continue
        config = project_root / "sch" / name / f"{name}.ecfg"
        configs.append(config)

    for sheet_uuid, sheet in sheets.items():
        if not isinstance(sheet, dict):
            continue
        schematic_uuid = sheet.get("schematic_uuid")
        schematic = schematics.get(schematic_uuid, {})
        schematic_name = schematic.get("name") if isinstance(schematic, dict) else None
        title = sheet.get("title")
        if not schematic_name or not title:
            errors.append(
                f"[PROFILE] sheet {sheet_uuid} lacks schematic name or page title"
            )
            continue
        sources.append(project_root / "sch" / schematic_name / f"{title}.esch2")

    for pcb_uuid, pcb in pcbs.items():
        if not isinstance(pcb, dict):
            continue
        title = pcb.get("title")
        if not title:
            errors.append(f"[PROFILE] pcb {pcb_uuid} has no title")
            continue
        sources.append(project_root / "pcb" / f"{title}.epcb2")

    for panel_uuid, panel in panels.items():
        if not isinstance(panel, dict):
            continue
        title = panel.get("title")
        if not title:
            errors.append(f"[PROFILE] panel {panel_uuid} has no title")
            continue
        sources.append(project_root / "panel" / f"{title}.epan2")

    return sources, configs


def check_project(project_path):
    errors = []
    warnings = []
    try:
        index_path = resolve_project(project_path)
    except (FileNotFoundError, RuntimeError) as exc:
        return {
            "path": str(project_path),
            "passed": False,
            "warnings": warnings,
            "errors": [f"[FILE] {exc}"],
            "sources": [],
            "configs": [],
        }

    project_root = index_path.parent
    report = {
        "path": str(index_path),
        "project_root": str(project_root),
        "size": index_path.stat().st_size,
        "mtime": iso_from_stat(index_path),
        "sha256": file_sha256(index_path),
        "passed": False,
        "warnings": warnings,
        "errors": errors,
        "profile": {},
        "sources": [],
        "configs": [],
        "geometry": {
            "readable_from_sources": True,
            "note": (
                "use scripts/export_pcb_snapshot.py for PCB geometry and "
                "scripts/check_pcb_geom.py for geometry assertions"
            ),
        },
    }

    try:
        index = json.loads(index_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"[INDEX] cannot parse {index_path}: {exc}")
        return report
    if not isinstance(index, dict):
        errors.append("[INDEX] root value must be a JSON object")
        return report

    report["index"] = {
        "name": index.get("name"),
        "format": index.get("format"),
        "created_at": index.get("created_at"),
        "updated_at": index.get("updated_at"),
        "pcb_count": index.get("pcb_count"),
        "default_sheet": index.get("default_sheet"),
    }
    if index.get("format") != "folder":
        warnings.append(
            f"[INDEX] unexpected format {index.get('format')!r}; expected 'folder'"
        )

    profile = index.get("profile")
    if not isinstance(profile, dict):
        errors.append("[PROFILE] missing profile object")
        return report
    report["profile"] = {
        key: len(profile.get(key, {}))
        for key in PROFILE_KEYS
        if isinstance(profile.get(key, {}), dict)
    }
    for key in PROFILE_KEYS:
        value = profile.get(key, {})
        if not isinstance(value, dict):
            errors.append(f"[PROFILE] '{key}' must be an object")

    add_reference_errors(profile, errors)
    sources, configs = source_paths(project_root, profile, errors)

    for source in sources:
        report["sources"].append(inspect_record_file(source, project_root, errors, warnings))
    for config in configs:
        report["configs"].append(inspect_record_file(config, project_root, errors, warnings))

    expected = {source.resolve() for source in sources}
    for source in project_root.rglob("*"):
        if not source.is_file() or source.suffix.lower() not in {".esch2", ".epcb2", ".epan2"}:
            continue
        if source.resolve() not in expected:
            warnings.append(f"[SOURCE] unreferenced source file: {source}")

    report["source_count"] = len(report["sources"])
    report["config_count"] = len(report["configs"])
    report["record_count"] = sum(item.get("records", 0) for item in report["sources"])
    report["passed"] = len(errors) == 0
    return report


def print_text(report):
    status = "PASS" if report["passed"] else "FAIL"
    profile = report.get("profile", {})
    print(
        f"EPRJ3 CHECK: {status} | project={report.get('index', {}).get('name')} "
        f"boards={profile.get('boards', 0)} "
        f"schematics={profile.get('schematics', 0)} "
        f"sheets={profile.get('sheets', 0)} "
        f"pcbs={profile.get('pcbs', 0)} "
        f"panels={profile.get('panels', 0)} "
        f"sources={report.get('source_count', 0)} "
        f"records={report.get('record_count', 0)} "
        f"warnings={len(report['warnings'])} errors={len(report['errors'])}"
    )
    print("  geometry: use export_pcb_snapshot.py + check_pcb_geom.py")
    for warning in report["warnings"]:
        print("  WARN:", warning)
    for error in report["errors"]:
        print("  ERROR:", error)


def main():
    parser = argparse.ArgumentParser(
        description="Audit a JLCEDA Pro .eprj3 folder project read-only."
    )
    parser.add_argument(
        "project",
        type=Path,
        help="Path to the .eprj3 index file or project directory",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as a failing result",
    )
    args = parser.parse_args()

    report = check_project(args.project)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_text(report)

    if not report["passed"]:
        return 1
    if args.strict and report["warnings"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
