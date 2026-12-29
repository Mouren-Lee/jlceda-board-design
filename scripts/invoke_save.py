"""Invoke a JS script in a running lceda-pro session and save its stdout.

Usage:
    python invoke_save.py <session> <code_file> <out_file> [args_json] [timeout_ms]

Executable resolution order:
    1. LCEDA_PRO environment variable (if set)
    2. lceda-pro / lceda-pro.exe found in PATH
    3. Default fallback D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    from _eda_client import DEFAULT_EXE, resolve_exe
except ImportError:
    DEFAULT_EXE = r"D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe"

    def resolve_exe():
        env_exe = os.environ.get("LCEDA_PRO")
        if env_exe:
            return env_exe
        for name in ("lceda-pro", "lceda-pro.exe"):
            found = shutil.which(name)
            if found:
                return found
        return DEFAULT_EXE


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    exe = resolve_exe()
    if not os.path.isfile(exe):
        print(f"error: lceda-pro executable not found: {exe}", file=sys.stderr)
        return 2

    sid = sys.argv[1]
    code_file = sys.argv[2]
    out_file = sys.argv[3]
    args = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] else None
    timeout = sys.argv[5] if len(sys.argv) > 5 else "180000"

    cmd = [exe, "invoke", "--session", sid, "--code-file", code_file, "--timeout", timeout]
    if args:
        cmd += ["--args", args]

    p = subprocess.run(cmd, capture_output=True, timeout=int(timeout) / 1000 + 30)
    with open(out_file, "wb") as f:
        f.write(p.stdout)

    if p.stderr:
        sys.stderr.buffer.write(p.stderr)
        if not p.stderr.endswith(b"\n"):
            sys.stderr.buffer.write(b"\n")

    print("saved", out_file, len(p.stdout), "rc", p.returncode)
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
