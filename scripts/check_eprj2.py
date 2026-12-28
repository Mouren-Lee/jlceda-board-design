"""Read-only JLCEDA Pro .eprj2 project structure auditor.

Usage:
    python scripts/check_eprj2.py <project.eprj2> [--json] [--strict]

The .eprj2 format is a SQLite database. This script audits database integrity,
project branches, the latest project structure, document references, history
metadata, and nearby .epro2 backups. It never writes to the project file.

The design payload is stored in history_data.dataStr and is not exposed as a
plain design JSON by the current schema. Full PCB geometry and layout scoring
therefore require an .epro2 backup or a supported EDA export.

For .eprj3 folder projects use scripts/check_eprj3.py instead.
"""
import argparse
import base64
import binascii
import hashlib
import json
import re
import sqlite3
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

REQUIRED_TABLES = ("projects", "branches", "project_structures", "history_data")
STRUCTURE_KEYS = ("boards", "schematics", "sheets", "pcbs", "panels", "blockSymbols")


def iso_from_ms(value):
    try:
        return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def iso_from_stat(path):
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def table_exists(connection, name):
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def parse_json_object(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def payload_kind(value):
    if not isinstance(value, str) or not value:
        return "empty"
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return "invalid-base64"
    if raw.lstrip()[:1] in (b"{", b"["):
        return "plain-json"
    return "opaque-binary"


def summarize_history(connection):
    total = connection.execute("SELECT COUNT(*) FROM history_data").fetchone()[0]
    nonempty = connection.execute(
        "SELECT COUNT(*) FROM history_data WHERE dataStr IS NOT NULL AND dataStr != ''"
    ).fetchone()[0]
    kinds = {}
    rows = connection.execute(
        "SELECT dataStr FROM history_data WHERE dataStr IS NOT NULL AND dataStr != '' LIMIT 20"
    ).fetchall()
    for row in rows:
        kind = payload_kind(row[0])
        kinds[kind] = kinds.get(kind, 0) + 1
    if not kinds:
        payload_format = "none"
    elif set(kinds) == {"plain-json"}:
        payload_format = "plain-json"
    elif "plain-json" not in kinds:
        payload_format = "opaque-binary"
    else:
        payload_format = "mixed"
    return {
        "history_rows": total,
        "nonempty_payloads": nonempty,
        "payload_format": payload_format,
        "payload_sample": kinds,
    }


def inspect_backup(path, project_mtime):
    item = {
        "path": str(path),
        "size": path.stat().st_size,
        "mtime": iso_from_stat(path),
        "stale_vs_project": path.stat().st_mtime < project_mtime,
        "zip_valid": zipfile.is_zipfile(path),
        "has_project_json": False,
        "epru_files": [],
    }
    if item["zip_valid"]:
        try:
            with zipfile.ZipFile(path, "r") as archive:
                names = archive.namelist()
                item["has_project_json"] = "project2.json" in names
                item["epru_files"] = [
                    name for name in names if name.lower().endswith(".epru")
                ]
        except (OSError, zipfile.BadZipFile):
            item["zip_valid"] = False
    return item


def scan_backups(project_path):
    candidates = []
    project_mtime = project_path.stat().st_mtime
    for backup in project_path.parent.rglob("*.epro2"):
        if backup.is_file():
            candidates.append(inspect_backup(backup, project_mtime))
    candidates.sort(key=lambda item: item["path"], reverse=True)
    candidates.sort(key=lambda item: item["mtime"] or "", reverse=True)
    return {
        "candidates": candidates,
        "latest": candidates[0] if candidates else None,
        "stale": candidates[0]["stale_vs_project"] if candidates else None,
    }


def add_reference_errors(structure, errors):
    boards = structure.get("boards", {})
    schematics = structure.get("schematics", {})
    sheets = structure.get("sheets", {})
    pcbs = structure.get("pcbs", {})

    for uuid, schematic in schematics.items():
        board = schematic.get("board")
        if board and board not in boards:
            errors.append(
                f"[REF] schematic {uuid} references missing board {board}"
            )

    for uuid, sheet in sheets.items():
        schematic_uuid = sheet.get("schematic_uuid")
        if not schematic_uuid or schematic_uuid not in schematics:
            errors.append(
                f"[REF] sheet {uuid} references missing schematic {schematic_uuid}"
            )

    for uuid, pcb in pcbs.items():
        board = pcb.get("board")
        if board and board not in boards:
            errors.append(f"[REF] pcb {uuid} references missing board {board}")


def document_summary(structure):
    documents = {}
    for key in STRUCTURE_KEYS:
        value = structure.get(key, {})
        if key == "blockSymbols":
            documents[key] = {
                "count": len(value) if isinstance(value, dict) else 0
            }
            continue
        items = []
        if isinstance(value, dict):
            for uuid, item in value.items():
                if not isinstance(item, dict):
                    item = {}
                row = {"uuid": item.get("uuid", uuid)}
                for field in ("title", "name", "board", "schematic_uuid", "updateTime"):
                    if field in item:
                        row[field] = item[field]
                if "updateTime" in item:
                    row["update_time"] = iso_from_ms(item["updateTime"])
                items.append(row)
        documents[key] = {"count": len(items), "items": items}
    return documents


def check_project(project_path, scan_backup=True):
    errors = []
    warnings = []
    if project_path.suffix.lower() == ".eprj3":
        return {
            "path": str(project_path),
            "passed": False,
            "warnings": warnings,
            "errors": [
                "[FORMAT] .eprj3 is a folder project; use scripts/check_eprj3.py"
            ],
        }
    if not project_path.is_file():
        return {
            "path": str(project_path),
            "size": None,
            "mtime": None,
            "sha256": None,
            "passed": False,
            "warnings": warnings,
            "errors": [f"[FILE] project file not found: {project_path}"],
            "geometry": {
                "readable_from_eprj2": False,
                "note": (
                    "history_data.dataStr is not exposed as plain design JSON; "
                    "use an .epro2 backup or a supported EDA export for PCB geometry checks"
                ),
            },
        }

    report = {
        "path": str(project_path),
        "size": project_path.stat().st_size,
        "mtime": iso_from_stat(project_path),
        "sha256": file_sha256(project_path),
        "passed": False,
        "warnings": warnings,
        "errors": errors,
        "geometry": {
            "readable_from_eprj2": False,
            "note": (
                "history_data.dataStr is not exposed as plain design JSON; "
                "use an .epro2 backup or a supported EDA export for PCB geometry checks"
            ),
        },
    }

    try:
        uri = project_path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
    except sqlite3.Error as exc:
        errors.append(f"[SQLITE] cannot open project read-only: {exc}")
        return report

    try:
        quick_check = connection.execute("PRAGMA quick_check").fetchone()[0]
        report["quick_check"] = quick_check
        if quick_check != "ok":
            errors.append(f"[SQLITE] quick_check failed: {quick_check}")

        missing_tables = [
            name for name in REQUIRED_TABLES if not table_exists(connection, name)
        ]
        if missing_tables:
            errors.append(
                "[SCHEMA] missing required tables: " + ", ".join(missing_tables)
            )
            return report

        version_row = (
            connection.execute(
                "SELECT value FROM db_versions WHERE key='sqlite' LIMIT 1"
            ).fetchone()
            if table_exists(connection, "db_versions")
            else None
        )
        report["schema"] = {
            "sqlite_format": version_row[0] if version_row else None,
            "tables_present": {
                name: table_exists(connection, name) for name in REQUIRED_TABLES
            },
        }

        projects = connection.execute("SELECT * FROM projects").fetchall()
        if not projects:
            errors.append("[PROJECT] projects table is empty")
            return report
        if len(projects) > 1:
            warnings.append(f"[PROJECT] projects table has {len(projects)} rows")
        project = projects[0]
        project_uuid = project["uuid"]
        branch_uuid = project["branch_uuid"]
        report["project"] = {
            "uuid": project_uuid,
            "name": project["name"],
            "updated_at": project["updated_at"],
            "branch_uuid": branch_uuid,
            "project_table_boards": parse_json_object(project["boards"])
            if isinstance(project["boards"], str)
            else project["boards"],
            "project_table_pcb_count": project["pcb_count"],
        }

        branches = connection.execute("SELECT * FROM branches").fetchall()
        branch = next((row for row in branches if row["uuid"] == branch_uuid), None)
        if branch is None:
            errors.append(f"[BRANCH] current branch not found: {branch_uuid}")
        else:
            report["branch"] = {
                "uuid": branch["uuid"],
                "name": branch["name"],
                "history_uuid": branch["history_uuid"],
                "row_count": len(branches),
            }

        structure_row = connection.execute(
            """
            SELECT id, project_uuid, branch_uuid, structure
            FROM project_structures
            WHERE branch_uuid = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (branch_uuid,),
        ).fetchone()
        if structure_row is None:
            errors.append(
                f"[STRUCTURE] no project structure found for branch {branch_uuid}"
            )
        else:
            structure = parse_json_object(structure_row["structure"])
            if structure is None:
                errors.append(
                    f"[STRUCTURE] latest structure id={structure_row['id']} is not a JSON object"
                )
            else:
                structure_valid = True
                for key in STRUCTURE_KEYS:
                    value = structure.get(key, {})
                    if not isinstance(value, dict):
                        errors.append(f"[STRUCTURE] '{key}' must be an object")
                        structure_valid = False
                if structure_valid:
                    add_reference_errors(structure, errors)
                documents = document_summary(structure)
                report["structure"] = {
                    "row_id": structure_row["id"],
                    "project_uuid": structure_row["project_uuid"],
                    "counts": {
                        key: documents[key]["count"]
                        for key in ("boards", "schematics", "sheets", "pcbs", "panels")
                    },
                    "documents": documents,
                }

        history = summarize_history(connection)
        branch_history_table = (
            f"project_history_{branch_uuid}"
            if isinstance(branch_uuid, str)
            and re.fullmatch(r"[0-9a-fA-F]+", branch_uuid)
            else None
        )
        history["branch_history_rows"] = (
            connection.execute(
                f'SELECT COUNT(*) FROM "{branch_history_table}"'
            ).fetchone()[0]
            if branch_history_table and table_exists(connection, branch_history_table)
            else None
        )
        if history["branch_history_rows"] is None:
            warnings.append(
                f"[HISTORY] branch history table not found: {branch_history_table}"
            )
        report["history"] = history
        report["images"] = {
            "count": connection.execute(
                "SELECT COUNT(*) FROM project_images"
            ).fetchone()[0]
        }

        if scan_backup:
            backups = scan_backups(project_path)
            report["backups"] = backups
            if backups["latest"] is None:
                warnings.append(
                    "[BACKUP] no .epro2 backup found under the project directory"
                )
            elif backups["stale"]:
                warnings.append(
                    "[BACKUP] latest .epro2 backup is older than the .eprj2 project"
                )
            elif not backups["latest"]["zip_valid"] or not backups["latest"]["epru_files"]:
                warnings.append(
                    "[BACKUP] latest .epro2 backup is not a valid EDA archive"
                )
    except sqlite3.Error as exc:
        errors.append(f"[SQLITE] query failed: {exc}")
    finally:
        connection.close()

    report["passed"] = len(errors) == 0
    return report


def print_text(report):
    status = "PASS" if report["passed"] else "FAIL"
    project = report.get("project", {})
    structure = report.get("structure", {})
    history = report.get("history", {})
    backups = report.get("backups", {})
    backup_latest = backups.get("latest") if isinstance(backups, dict) else None
    print(
        f"EPRJ2 CHECK: {status} | project={project.get('name')} "
        f"branch={report.get('branch', {}).get('name')} "
        f"boards={structure.get('counts', {}).get('boards', 0)} "
        f"schematics={structure.get('counts', {}).get('schematics', 0)} "
        f"sheets={structure.get('counts', {}).get('sheets', 0)} "
        f"pcbs={structure.get('counts', {}).get('pcbs', 0)} "
        f"history={history.get('history_rows', 0)} "
        f"backup={backup_latest.get('path') if backup_latest else None} "
        f"stale={backups.get('stale') if isinstance(backups, dict) else None} "
        f"warnings={len(report['warnings'])} errors={len(report['errors'])}"
    )
    print("  geometry: unavailable from .eprj2 history_data; use .epro2 or EDA export")
    for warning in report["warnings"]:
        print("  WARN:", warning)
    for error in report["errors"]:
        print("  ERROR:", error)


def main():
    parser = argparse.ArgumentParser(
        description="Audit a JLCEDA Pro .eprj2 SQLite project read-only."
    )
    parser.add_argument("project", type=Path, help="Path to the .eprj2 project file")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    parser.add_argument(
        "--strict", action="store_true", help="Treat warnings as a failing result"
    )
    parser.add_argument(
        "--no-backup-scan",
        action="store_true",
        help="Skip scanning the project directory for .epro2 backups",
    )
    args = parser.parse_args()

    report = check_project(args.project, scan_backup=not args.no_backup_scan)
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
