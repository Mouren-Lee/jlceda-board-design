"""Shared JLCEDA Pro / EasyEDA Pro CLI client and project path helpers.

Centralizes:
  1. Executable discovery (LCEDA_PRO env -> PATH -> Windows Uninstall registry -> default path).
  2. Project path normalization for both single-file ``.eprj2`` and folder-based ``.eprj3``
     projects (accepting either the ``.eprj3`` folder or its ``.eprj3`` JSON index file).
  3. Cold-start ``doctor`` pre-warming so headless CLI calls do not hit the built-in 15 s
     ``SPAWN_OWNER_TIMEOUT`` when the Electron bridge takes ~18-25 s to initialize.
  4. Safe session cleanup that never stops a pre-existing or user-owned editor instance.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

DEFAULT_EXE = r"D:/CodeAPP/LCEDA/lceda-pro/lceda-pro.exe"


def _scan_windows_registry_exe() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None

    roots = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    binaries = ("lceda-pro.exe", "easyeda-pro.exe")
    for hive, subkey_path in roots:
        try:
            with winreg.OpenKey(hive, subkey_path) as uninstall_key:
                count = winreg.QueryInfoKey(uninstall_key)[0]
                for index in range(count):
                    try:
                        child_name = winreg.EnumKey(uninstall_key, index)
                        with winreg.OpenKey(uninstall_key, child_name) as app_key:
                            loc, _ = winreg.QueryValueEx(app_key, "InstallLocation")
                    except OSError:
                        continue
                    if not isinstance(loc, str) or not loc.strip():
                        continue
                    install_dir = Path(loc.strip().strip('"'))
                    for binary in binaries:
                        candidate = install_dir / binary
                        if candidate.is_file():
                            return str(candidate)
        except OSError:
            continue
    return None


def resolve_exe() -> str:
    """Resolve the JLCEDA Pro / EasyEDA Pro CLI executable path."""
    env_exe = os.environ.get("LCEDA_PRO")
    if env_exe:
        return env_exe
    for name in ("lceda-pro", "lceda-pro.exe", "easyeda-pro", "easyeda-pro.exe"):
        found = shutil.which(name)
        if found:
            return found
    reg_exe = _scan_windows_registry_exe()
    if reg_exe:
        return reg_exe
    return DEFAULT_EXE


def resolve_project_index(project: os.PathLike[str] | str) -> Path:
    """Resolve an ``.eprj2`` file, ``.eprj3`` index, or ``.eprj3`` folder to the index file."""
    path = Path(project).expanduser()
    if not path.exists():
        raise RuntimeError(f"project path not found: {path}")
    if path.is_dir():
        candidates = sorted(
            item
            for item in path.iterdir()
            if item.is_file() and item.suffix.lower() == ".eprj3"
        )
        if len(candidates) == 1:
            return candidates[0].resolve()
        if not candidates:
            raise RuntimeError(f"no .eprj3 index found in project directory: {path}")
        raise RuntimeError(
            f"multiple .eprj3 index files found in project directory: {path}"
        )
    if path.suffix.lower() not in (".eprj2", ".eprj3"):
        raise RuntimeError(f"unsupported project file type: {path}")
    return path.resolve()


def resolve_project_backup_target(
    project: os.PathLike[str] | str,
) -> Tuple[Path, str, Path]:
    """Return ``(backup_target, kind, index_file)`` for safe whole-project backup.

    For ``.eprj3``, whether the caller passes the folder or the ``.eprj3`` JSON
    index file, ``backup_target`` is ALWAYS the enclosing project folder
    (``kind == "directory"``), preventing 2 KB index-only partial backups.
    """
    raw = Path(project).expanduser()
    if not raw.exists():
        raise FileNotFoundError(f"project path does not exist: {raw}")
    resolved = raw.resolve()
    if resolved.is_dir():
        candidates = sorted(
            item
            for item in resolved.iterdir()
            if item.is_file() and item.suffix.lower() == ".eprj3"
        )
        index_file = candidates[0] if len(candidates) == 1 else resolved
        return resolved, "directory", index_file
    if resolved.is_file():
        if resolved.suffix.lower() == ".eprj3":
            return resolved.parent, "directory", resolved
        return resolved, "file", resolved
    raise ValueError(f"unsupported project path: {resolved}")


def run_command(exe: str, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def parse_envelope(text: Optional[str]) -> Optional[Dict[str, Any]]:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    for line in reversed(cleaned.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def extract_session(value: Any) -> Optional[str]:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict):
        for key in ("session", "sessionId", "session_id", "id"):
            candidate = value.get(key)
            if isinstance(candidate, (str, int)) and str(candidate):
                return str(candidate)
        for child in value.values():
            found = extract_session(child)
            if found:
                return found
    if isinstance(value, list):
        for child in value:
            found = extract_session(child)
            if found:
                return found
    return None


def probe_doctor(exe: str, timeout: float = 8.0) -> Tuple[bool, Dict[str, Any]]:
    try:
        proc = run_command(exe, ["doctor"], timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False, {}
    env = parse_envelope(proc.stdout) or parse_envelope(proc.stderr)
    if not env or not env.get("ok"):
        return False, {}
    val = env.get("value")
    if isinstance(val, dict):
        return bool(val.get("connected")), val
    return False, {}


def ensure_server_ready(
    exe: str,
    warmup_timeout: float = 40.0,
) -> Tuple[bool, Optional[subprocess.Popen[bytes]]]:
    """Ensure the JLCEDA Pro local bridge server is connected.

    Returns ``(spawned_by_us, popen_handle)``. If the server is already running,
    returns ``(False, None)`` without touching the existing instance. If no
    server is connected, spawns ``exe`` in the current process tree and polls
    ``doctor`` up to ``warmup_timeout`` seconds, avoiding ``open``'s hard 15 s
    ``SPAWN_OWNER_TIMEOUT``.
    """
    connected, _ = probe_doctor(exe)
    if connected:
        return False, None

    proc = subprocess.Popen(
        [exe],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + warmup_timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        connected, _ = probe_doctor(exe)
        if connected:
            return True, proc
    try:
        proc.terminate()
    except OSError:
        pass
    raise RuntimeError(
        f"lceda-pro server did not become ready within {warmup_timeout:.0f}s"
    )


def open_half_offline_session(
    exe: str,
    project: Path,
    headless: bool = True,
    timeout: float = 60.0,
    warmup_timeout: float = 40.0,
) -> Tuple[str, bool, Optional[subprocess.Popen[bytes]]]:
    """Pre-warm the bridge if needed, then open a HALF_OFFLINE session."""
    spawned_by_us, owner_proc = ensure_server_ready(exe, warmup_timeout=warmup_timeout)
    args = [
        "open",
        "--path",
        str(project.resolve()),
        "--headless",
        "true" if headless else "false",
        "--mode",
        "half_offline",
    ]
    try:
        process = run_command(exe, args, timeout=timeout)
        envelope = parse_envelope(process.stdout) or parse_envelope(process.stderr)
        if process.returncode != 0 or not envelope or not envelope.get("ok"):
            message = process.stderr.strip() or process.stdout.strip() or "open failed"
            raise RuntimeError(message)
        session = extract_session(envelope.get("value")) or extract_session(envelope)
        if not session:
            raise RuntimeError("open succeeded but no session id was returned")
        return session, spawned_by_us, owner_proc
    except Exception:
        if spawned_by_us:
            stop_spawned_server_if_idle(exe, owner_proc)
        raise


def stop_spawned_server_if_idle(
    exe: str,
    owner_proc: Optional[subprocess.Popen[bytes]] = None,
    closed_session: Optional[str] = None,
) -> None:
    """Stop a server ONLY when it was spawned by us and no other sessions remain."""
    try:
        time.sleep(0.5)
        listed = run_command(exe, ["session", "list"], timeout=10.0)
        env = parse_envelope(listed.stdout) or parse_envelope(listed.stderr)
        sessions = (env or {}).get("value")
        if isinstance(sessions, list):
            active_others = [
                item
                for item in sessions
                if isinstance(item, dict)
                and item.get("sessionId") != closed_session
                and item.get("status") != "closed"
            ]
            if active_others:
                return
        run_command(exe, ["stop"], timeout=10.0)
        time.sleep(1.2)
    except (OSError, subprocess.SubprocessError):
        pass
    if owner_proc is not None and owner_proc.poll() is None:
        try:
            owner_proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                owner_proc.terminate()
            except OSError:
                pass


def close_owned_session(
    exe: str,
    session: str,
    spawned_by_us: bool = False,
    owner_proc: Optional[subprocess.Popen[bytes]] = None,
) -> None:
    try:
        run_command(
            exe,
            ["session", "close", "--session", session, "--destroy", "true"],
            timeout=30.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if spawned_by_us:
        stop_spawned_server_if_idle(exe, owner_proc, closed_session=session)
