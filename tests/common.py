"""Shared helpers for the offline runnable test cases."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def run_script(script_name, *args):
    command = [sys.executable, str(SCRIPTS / script_name), *map(str, args)]
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_json_script(script_name, *args):
    process = run_script(script_name, *args)
    text = (process.stdout or "").strip()
    if not text:
        raise AssertionError(
            f"{script_name} produced no JSON output; stderr={process.stderr.strip()}"
        )
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"{script_name} output is not JSON: {exc}; stdout={text[:500]}"
        ) from exc
    return process.returncode, payload


def run_geom(snapshot_path):
    return run_json_script(
        "check_pcb_geom.py",
        snapshot_path,
        "--via-smd-min",
        "8.0",
        "--clearance",
        "6.0",
        "--json",
    )


def run_offline_drc(snapshot_path, clearance=6.0):
    with tempfile.TemporaryDirectory(prefix="jlceda-test-") as temp_dir:
        output = Path(temp_dir) / "offline_drc.json"
        process = run_script(
            "pcb_offline_drc.py",
            snapshot_path,
            "--clearance",
            str(clearance),
            "--json",
            output,
        )
        if process.returncode != 0:
            raise AssertionError(
                f"pcb_offline_drc.py failed: {process.stderr.strip() or process.stdout.strip()}"
            )
        return json.loads(output.read_text(encoding="utf-8"))


def run_score(snapshot_path):
    return run_json_script("score_pcb_layout.py", snapshot_path, "--json")


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))
