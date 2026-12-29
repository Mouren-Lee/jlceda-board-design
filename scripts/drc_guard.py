"""DRC iteration guard: progress checks, project snapshots, and safe rollback."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA_ID = "jlceda-drc-guard-v1"


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for file_path in sorted(path for path in root.rglob("*") if path.is_file()):
        relative = file_path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256_file(file_path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def evaluate_drc_history(
    history: List[int],
    max_flat_attempts: int = 2,
) -> Dict[str, Any]:
    """Return the next action for a DRC count history."""
    counts = [int(value) for value in history]
    if not counts:
        raise ValueError("DRC history must not be empty")
    if any(value < 0 for value in counts):
        raise ValueError("DRC history counts must be non-negative")
    if max_flat_attempts < 1:
        raise ValueError("max_flat_attempts must be >= 1")

    current = counts[-1]
    if current == 0:
        return {
            "schema": SCHEMA_ID,
            "history": counts,
            "current": current,
            "max_flat_attempts": max_flat_attempts,
            "flat_steps": 0,
            "tripped": False,
            "reason": "drc_clean",
            "action": "none",
            "remaining_attempts": 0,
        }

    if len(counts) >= 2 and current > counts[-2]:
        return {
            "schema": SCHEMA_ID,
            "history": counts,
            "current": current,
            "max_flat_attempts": max_flat_attempts,
            "flat_steps": 1,
            "tripped": True,
            "reason": "regressed",
            "action": "restore_backup",
            "remaining_attempts": 0,
        }

    flat_steps = 0
    for index in range(len(counts) - 1, 0, -1):
        if counts[index] < counts[index - 1]:
            break
        flat_steps += 1
    tripped = flat_steps >= max_flat_attempts
    return {
        "schema": SCHEMA_ID,
        "history": counts,
        "current": current,
        "max_flat_attempts": max_flat_attempts,
        "flat_steps": flat_steps,
        "tripped": tripped,
        "reason": "no_progress" if tripped else "in_progress",
        "action": "restore_backup" if tripped else "next_fix",
        "remaining_attempts": max(0, max_flat_attempts - flat_steps),
    }


def create_project_snapshot(
    project_path: Path,
    backup_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Create a file or whole-directory snapshot before a DRC repair wave.

    Note: If ``project_path`` points to a folder-project ``.eprj3`` index file,
    this function automatically promotes the snapshot target to the enclosing
    project folder so ``sch/``, ``pcb/``, and ``panel/`` sources are never left
    unbacked.
    """
    raw_project = Path(project_path).expanduser()
    if not raw_project.exists():
        raise FileNotFoundError(f"project path does not exist: {raw_project}")
    project = raw_project.resolve()
    index_path: Optional[Path] = None
    if project.is_file() and project.suffix.lower() == ".eprj3":
        index_path = project
        project = project.parent

    backup_root = (
        Path(backup_dir).expanduser().resolve()
        if backup_dir is not None
        else project.parent / "backup"
    )
    if project.is_dir() and (backup_root == project or project in backup_root.parents):
        raise ValueError(
            f"backup_dir must be outside the .eprj3 project directory: {backup_root}"
        )
    backup_root.mkdir(parents=True, exist_ok=True)
    timestamp = _stamp()
    if project.is_file():
        destination = backup_root / f"{project.stem}_before_drc_fix_{timestamp}{project.suffix}"
        while destination.exists():
            timestamp = _stamp()
            destination = backup_root / f"{project.stem}_before_drc_fix_{timestamp}{project.suffix}"
        shutil.copy2(project, destination)
        kind = "file"
        digest = _sha256_file(destination)
        size_bytes = destination.stat().st_size
    elif project.is_dir():
        destination = backup_root / f"{project.name}_before_drc_fix_{timestamp}"
        while destination.exists():
            timestamp = _stamp()
            destination = backup_root / f"{project.name}_before_drc_fix_{timestamp}"
        shutil.copytree(project, destination)
        kind = "directory"
        digest = _tree_digest(destination)
        size_bytes = sum(
            path.stat().st_size for path in destination.rglob("*") if path.is_file()
        )
    else:
        raise ValueError(f"unsupported project path: {project}")
    manifest: Dict[str, Any] = {
        "schema": SCHEMA_ID,
        "created_at": _utc_now(),
        "project_path": str(project),
        "backup_path": str(destination),
        "kind": kind,
        "sha256": digest,
        "size_bytes": size_bytes,
    }
    if index_path is not None:
        manifest["index_path"] = str(index_path)
    return manifest


def _load_manifest(manifest: Any) -> Dict[str, Any]:
    if isinstance(manifest, dict):
        payload = manifest
    else:
        payload = json.loads(Path(manifest).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA_ID:
        raise ValueError(f"manifest schema must be {SCHEMA_ID}")
    for key in ("project_path", "backup_path", "kind", "sha256"):
        if not payload.get(key):
            raise ValueError(f"manifest missing {key}")
    return payload


def verify_project_snapshot(manifest: Any) -> Dict[str, Any]:
    """Verify that the snapshot exists and still matches its digest."""
    payload = _load_manifest(manifest)
    backup = Path(payload["backup_path"])
    if not backup.exists():
        return {
            "schema": SCHEMA_ID,
            "passed": False,
            "reason": "backup_missing",
            "backup_path": str(backup),
        }
    kind = payload["kind"]
    if kind == "file" and backup.is_file():
        actual = _sha256_file(backup)
    elif kind == "directory" and backup.is_dir():
        actual = _tree_digest(backup)
    else:
        return {
            "schema": SCHEMA_ID,
            "passed": False,
            "reason": "backup_kind_mismatch",
            "backup_path": str(backup),
        }
    passed = actual == payload["sha256"]
    return {
        "schema": SCHEMA_ID,
        "passed": passed,
        "reason": "ok" if passed else "digest_mismatch",
        "backup_path": str(backup),
        "expected_sha256": payload["sha256"],
        "actual_sha256": actual,
    }


def restore_project_snapshot(
    manifest: Any,
    confirm: bool = False,
) -> Dict[str, Any]:
    """Restore a verified snapshot, preserving the current target beside it."""
    if not confirm:
        raise ValueError("restore requires explicit confirm=True")
    payload = _load_manifest(manifest)
    verification = verify_project_snapshot(payload)
    if not verification["passed"]:
        raise RuntimeError(f"snapshot verification failed: {verification['reason']}")

    target = Path(payload["project_path"]).resolve()
    backup = Path(payload["backup_path"]).resolve()
    if target == backup:
        raise ValueError("project path and backup path must differ")
    if target.parent == Path(target.anchor):
        raise ValueError("refusing to restore a filesystem root")
    target.parent.mkdir(parents=True, exist_ok=True)
    timestamp = _stamp()
    preserved_path: Optional[Path] = None

    if payload["kind"] == "file":
        if target.exists():
            if target.is_dir():
                raise ValueError("target is a directory but snapshot is a file")
            preserved_path = target.with_name(f"{target.name}.pre_restore_{timestamp}")
            shutil.copy2(target, preserved_path)
        shutil.copy2(backup, target)
    elif payload["kind"] == "directory":
        if target.exists():
            if target.is_file():
                raise ValueError("target is a file but snapshot is a directory")
            preserved_path = target.with_name(f"{target.name}.pre_restore_{timestamp}")
            target.rename(preserved_path)
        try:
            shutil.copytree(backup, target)
        except Exception:
            if preserved_path is not None and preserved_path.exists() and not target.exists():
                preserved_path.rename(target)
            raise
    else:
        raise ValueError(f"unsupported snapshot kind: {payload['kind']}")

    return {
        "schema": SCHEMA_ID,
        "restored": True,
        "project_path": str(target),
        "backup_path": str(backup),
        "preserved_path": str(preserved_path) if preserved_path else None,
    }


def _emit(payload: Dict[str, Any], output: Optional[Path]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
        print(f"saved {output}")
    else:
        print(text)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Bounded DRC repair guard with verified project snapshots."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    evaluate_parser = subparsers.add_parser("evaluate", help="Evaluate a DRC count history")
    evaluate_parser.add_argument("--history", required=True, help="Comma-separated DRC counts")
    evaluate_parser.add_argument("--max-flat-attempts", type=int, default=2)
    evaluate_parser.add_argument("--output", type=Path, default=None)

    snapshot_parser = subparsers.add_parser("snapshot", help="Snapshot a project before repair")
    snapshot_parser.add_argument("--project", required=True, type=Path)
    snapshot_parser.add_argument("--backup-dir", type=Path, default=None)
    snapshot_parser.add_argument("--output", type=Path, default=None)

    verify_parser = subparsers.add_parser("verify", help="Verify a snapshot manifest")
    verify_parser.add_argument("--manifest", required=True, type=Path)
    verify_parser.add_argument("--output", type=Path, default=None)

    restore_parser = subparsers.add_parser("restore", help="Restore a verified snapshot")
    restore_parser.add_argument("--manifest", required=True, type=Path)
    restore_parser.add_argument("--confirm", action="store_true")
    restore_parser.add_argument("--output", type=Path, default=None)

    args = parser.parse_args()
    try:
        if args.command == "evaluate":
            values = [int(value.strip()) for value in args.history.split(",") if value.strip()]
            payload = evaluate_drc_history(values, args.max_flat_attempts)
        elif args.command == "snapshot":
            payload = create_project_snapshot(args.project, args.backup_dir)
        elif args.command == "verify":
            payload = verify_project_snapshot(args.manifest)
        elif args.command == "restore":
            payload = restore_project_snapshot(args.manifest, confirm=args.confirm)
        else:
            raise ValueError(f"unknown command: {args.command}")
        _emit(payload, args.output)
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
