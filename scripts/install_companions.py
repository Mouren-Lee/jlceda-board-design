"""Optionally install the official EasyEDA companion skills.

The script is dry-run by default. Pass --yes to download and install. Only
easyeda-cli and easyeda-format are installed by default; API and extension
development skills require explicit flags.

Usage:
    python scripts/install_companions.py [--target <skills-dir>] [--yes]
    python scripts/install_companions.py --with-api --with-extension-dev --yes
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

COMPANIONS = {
    "easyeda-cli": {
        "repo": "easyeda/easyeda-cli-skill",
        "ref": "0bbcd31e0903db6b4ca2db35129d8a68fea27bb0",
        "folder": "easyeda-cli",
        "subdir": None,
        "default": True,
    },
    "easyeda-format": {
        "repo": "easyeda/easyeda-format-skill",
        "ref": "c0ffeb4bcc03047bb32d88db9faed24e5ebcad30",
        "folder": "easyeda-format",
        "subdir": "skill_zh-cn",
        "default": True,
    },
    "easyeda-api": {
        "repo": "easyeda/easyeda-api-skill",
        "ref": "9c1ae6ade398e1b1eafda4ea9d9e2b6931ed7e43",
        "folder": "easyeda-api",
        "subdir": None,
        "default": False,
    },
    "extension-dev": {
        "repo": "easyeda/extension-dev-skill",
        "ref": "d9148cba524149d17afcbfd196fab3226a8df5da",
        "folder": "extension-dev",
        "subdir": None,
        "default": False,
    },
}


def detected_skills_dirs():
    codex_home = os.environ.get("CODEX_HOME")
    candidates = []
    if codex_home:
        candidates.append(Path(codex_home) / "skills")
    candidates.extend(
        [
            Path.home() / ".codex" / "skills",
            Path.home() / ".agents" / "skills",
            Path.home() / ".claude" / "skills",
        ]
    )
    existing = []
    seen = set()
    for candidate in candidates:
        key = str(candidate.expanduser())
        if key in seen:
            continue
        seen.add(key)
        if candidate.exists():
            existing.append(candidate)
    return existing or [candidates[0]]


def default_skills_dir():
    return detected_skills_dirs()[0]


def selected_names(args):
    names = [name for name, item in COMPANIONS.items() if item["default"]]
    if args.with_api:
        names.append("easyeda-api")
    if args.with_extension_dev:
        names.append("extension-dev")
    if args.all:
        names = list(COMPANIONS)
    result = []
    for name in names:
        if name not in result:
            result.append(name)
    return result


def safe_remove(path, root):
    root_resolved = root.resolve()
    path_resolved = path.resolve()
    if path_resolved == root_resolved or root_resolved not in path_resolved.parents:
        raise RuntimeError(f"refusing to remove path outside target: {path_resolved}")
    shutil.rmtree(path_resolved)


def download_archive(repo, ref, destination):
    url = f"https://github.com/{repo}/archive/{ref}.zip"
    request = urllib.request.Request(
        url, headers={"User-Agent": "jlceda-board-design-companion-installer"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    archive = Path(destination) / "archive.zip"
    archive.write_bytes(data)
    return archive


def extract_archive(archive, destination):
    destination = Path(destination)
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            member_path = (destination / member.filename).resolve()
            if destination.resolve() not in member_path.parents and member_path != destination.resolve():
                raise RuntimeError(f"unsafe archive member: {member.filename}")
        bundle.extractall(destination)


def find_source_root(extracted, companion):
    roots = [path for path in extracted.iterdir() if path.is_dir()]
    if len(roots) != 1:
        raise RuntimeError(f"unexpected archive layout for {companion['repo']}")
    source = roots[0]
    if companion["subdir"]:
        source = source / companion["subdir"]
    if not (source / "SKILL.md").is_file():
        raise RuntimeError(f"SKILL.md not found in {companion['repo']}")
    return source


def install_one(name, companion, target_root, force=False, install_node_deps=False):
    target = target_root / companion["folder"]
    if target.exists() and not force:
        return {
            "name": name,
            "status": "skipped",
            "path": str(target),
            "reason": "already exists; use --force to replace",
        }
    with tempfile.TemporaryDirectory(prefix="easyeda-companion-") as temp_dir:
        temp = Path(temp_dir)
        archive = download_archive(companion["repo"], companion["ref"], temp)
        extract_archive(archive, temp / "extract")
        source = find_source_root(temp / "extract", companion)
        if target.exists():
            safe_remove(target, target_root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)

    result = {
        "name": name,
        "status": "installed",
        "path": str(target),
        "repo": companion["repo"],
        "ref": companion["ref"],
    }
    if install_node_deps and name == "easyeda-format":
        npm = shutil.which("npm")
        if not npm:
            result["node_dependencies"] = "skipped: npm not found"
        else:
            process = subprocess.run(
                [npm, "install", "--no-audit", "--no-fund"],
                cwd=target,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            result["node_dependencies"] = (
                "installed" if process.returncode == 0 else "failed"
            )
            if process.returncode != 0:
                result["node_error"] = process.stderr.strip()
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Install optional official EasyEDA companion skills."
    )
    parser.add_argument(
        "--target",
        type=Path,
        default=None,
        help="Skills directory (default: first detected Codex/Agents/Claude skills directory)",
    )
    parser.add_argument(
        "--all-targets",
        action="store_true",
        help="Install into all detected existing Agent skill directories (e.g. CODEX_HOME + ~/.agents/skills)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Download and install; without this flag only print the plan",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace existing companion skill directories",
    )
    parser.add_argument(
        "--with-api",
        action="store_true",
        help="Also install easyeda-api (API reference/extension development; no bridge server)",
    )
    parser.add_argument(
        "--with-extension-dev",
        action="store_true",
        help="Also install extension-dev (for plugin development only)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Install all four official companion skills",
    )
    parser.add_argument(
        "--format-language",
        choices=("zh-cn", "en"),
        default="zh-cn",
        help="Language variant of easyeda-format (default: zh-cn)",
    )
    parser.add_argument(
        "--install-node-deps",
        action="store_true",
        help="Run npm install for easyeda-format when npm is available",
    )
    args = parser.parse_args()
    if args.format_language == "en":
        COMPANIONS["easyeda-format"]["subdir"] = "skill_en"

    if args.target is not None:
        target_roots = [args.target.expanduser().resolve()]
    elif args.all_targets:
        target_roots = [p.expanduser().resolve() for p in detected_skills_dirs()]
    else:
        target_roots = [default_skills_dir().expanduser().resolve()]

    names = selected_names(args)
    for target_root in target_roots:
        print(f"target: {target_root}")
        print("planned companion skills:")
        for name in names:
            companion = COMPANIONS[name]
            target = target_root / companion["folder"]
            state = "exists" if target.exists() else "new"
            print(
                f"  - {name}: {companion['repo']}@{companion['ref'][:12]} -> "
                f"{target} ({state})"
            )
    if not args.yes:
        print("dry-run: no files downloaded or written")
        print("re-run with --yes to apply (or add --all-targets to sync every detected agent directory)")
        return 0

    failures = 0
    for target_root in target_roots:
        target_root.mkdir(parents=True, exist_ok=True)
        for name in names:
            companion = COMPANIONS[name]
            try:
                result = install_one(
                    name,
                    companion,
                    target_root,
                    force=args.force,
                    install_node_deps=args.install_node_deps,
                )
                print(f"{result['status']}: {name} -> {result['path']}")
                if result.get("node_dependencies"):
                    print(f"  node_dependencies: {result['node_dependencies']}")
                if result.get("node_error"):
                    print(f"  node_error: {result['node_error']}")
            except (OSError, RuntimeError, urllib.error.URLError, zipfile.BadZipFile) as exc:
                failures += 1
                print(f"error: {name}: {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
