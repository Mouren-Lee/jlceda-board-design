"""Invoke a JS script in a running lceda-pro session and save the raw output.

Usage:
    python invoke_save.py <session> <code_file> <out_file> [args_json] [timeout_ms]

The executable is taken from the LCEDA_PRO environment variable if set,
otherwise D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe.
"""
import os
import subprocess
import sys

EXE = os.environ.get("LCEDA_PRO", r"D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe")


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    sid = sys.argv[1]
    code_file = sys.argv[2]
    out_file = sys.argv[3]
    args = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] else None
    timeout = sys.argv[5] if len(sys.argv) > 5 else "180000"
    cmd = [EXE, "invoke", "--session", sid, "--code-file", code_file, "--timeout", timeout]
    if args:
        cmd += ["--args", args]
    p = subprocess.run(cmd, capture_output=True, timeout=int(timeout) / 1000 + 30)
    data = p.stdout if p.stdout else p.stderr
    with open(out_file, "wb") as f:
        f.write(data)
    print("saved", out_file, len(data), "rc", p.returncode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
