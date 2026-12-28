"""Run all three offline competition test cases."""
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES = (
    "case_usb_ttl_232_485.py",
    "case_stm32f103c8t6_minsys.py",
    "case_at32f407rct7_minsys.py",
)


def main():
    failures = []
    for case in CASES:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).with_name(case))],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        output = (process.stdout or "").strip()
        if output:
            print(output)
        if process.returncode != 0:
            failures.append(case)
            error = (process.stderr or "").strip()
            if error:
                print(error, file=sys.stderr)
    if failures:
        print(f"FAILED CASES: {', '.join(failures)}", file=sys.stderr)
        return 1
    print(f"ALL {len(CASES)} TEST CASES PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
