#!/usr/bin/env python3
"""Verify the deterministic AT32 4-layer case archive."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

CASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CASE_DIR.parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from pcb_review import review_snapshot
from rule_registry import load_registry


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_checksums() -> None:
    checksum_path = CASE_DIR / "SHA256SUMS"
    if not checksum_path.exists():
        raise AssertionError(f"missing checksum file: {checksum_path}")
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        expected, relative_path = line.split(None, 1)
        target = CASE_DIR / relative_path.strip()
        actual = sha256_file(target)
        if actual != expected:
            raise AssertionError(
                f"checksum mismatch for {relative_path.strip()}: {actual} != {expected}"
            )


def build_actual(snapshot: dict, report: dict, expected: dict) -> dict:
    geometry_summary = report["gates"]["geometry"]["summary"]
    metrics = report["advisory"]["metrics"]
    rules = {item["id"]: item for item in report["rule_results"]}
    return {
        "counts": {
            key: len(snapshot.get(key, [])) for key in expected["counts"]
        },
        "delivery_status": report["delivery_status"],
        "hard_gate_status": report["hard_gate_status"],
        "geometry": {
            key: geometry_summary[key] for key in expected["geometry"]
        },
        "offline_drc": report["gates"]["offline_drc"]["count"],
        "layout_score": {
            "score": report["gates"]["layout_score"]["score"],
            "grade": report["gates"]["layout_score"]["grade"],
        },
        "advisory": {key: metrics[key] for key in expected["advisory"]},
        "rules": {
            rule_id: {
                "status": rules[rule_id]["status"],
                "observed": rules[rule_id]["observed"],
            }
            for rule_id in expected["rules"]
        },
    }


def main() -> int:
    check_checksums()
    snapshot_path = CASE_DIR / "input" / "pcb_snapshot.json"
    expected_path = CASE_DIR / "expected" / "summary.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    input_sha256 = sha256_file(snapshot_path)
    if input_sha256 != expected["input_sha256"]:
        raise AssertionError(
            f"input sha256 mismatch: {input_sha256} != {expected['input_sha256']}"
        )

    registry, registry_path = load_registry()
    report = review_snapshot(
        snapshot,
        registry,
        registry_path,
        snapshot_path=snapshot_path,
    )
    actual = build_actual(snapshot, report, expected)
    expected_review = {
        key: expected[key]
        for key in (
            "counts",
            "delivery_status",
            "hard_gate_status",
            "geometry",
            "offline_drc",
            "layout_score",
            "advisory",
            "rules",
        )
    }
    if actual != expected_review:
        print("FAIL case_at32f407rct7_minsys", file=sys.stderr)
        print(
            json.dumps(
                {"actual": actual, "expected": expected_review},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(
        "PASS case_at32f407rct7_minsys: "
        f"components={actual['counts']['components']} "
        f"pads={actual['counts']['pads']} "
        f"tracks={actual['counts']['tracks']} "
        f"vias={actual['counts']['vias']} "
        f"delivery={actual['delivery_status']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
