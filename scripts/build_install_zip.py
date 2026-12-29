"""Build the installable skill archive under output/ with a SHA-256 sidecar.

Usage:
    python scripts/build_install_zip.py [--version X.Y.Z] [--output PATH]

The archive contains a single top-level folder ``jlceda-board-design/`` with
the skill entry point, references, rules, scripts, tests, and documentation.
Development-only folders and caches are excluded, and zip timestamps are fixed
so identical source trees produce identical archives.
"""
import argparse
import hashlib
import os
import re
import sys
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_ROOT = "jlceda-board-design"
VERSION_FILE = "VERSION"
FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)
VERSION_PATTERN = re.compile(r"v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)")

INCLUDE_ENTRIES = (
    ".gitignore",
    "ACCEPTANCE.md",
    "AGENTS.md",
    "README.md",
    "SKILL.md",
    VERSION_FILE,
    "cases",
    "docs",
    "references",
    "rules",
    "scripts",
    "tests",
)

EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".jlceda_tmp"}
EXCLUDED_FILES = {".DS_Store", "Thumbs.db"}
EXCLUDED_SUFFIXES = (".pyc", ".pyo")


def normalize_version(value):
    """Return a bare SemVer string, accepting an optional leading ``v``."""
    match = VERSION_PATTERN.fullmatch(value.strip())
    if not match:
        raise ValueError(f"invalid version {value!r}; expected X.Y.Z")
    return match.group(1)


def read_version(repo_root=REPO_ROOT):
    """Read and validate the repository VERSION file."""
    version_path = os.path.join(repo_root, VERSION_FILE)
    with open(version_path, encoding="utf-8") as handle:
        return normalize_version(handle.read())


def default_output_path(version, repo_root=REPO_ROOT):
    """Return the versioned install archive path."""
    return os.path.join(
        repo_root, "output", f"jlceda-board-design-v{normalize_version(version)}.zip"
    )


def iter_install_files(repo_root=REPO_ROOT):
    """Yield repo-relative POSIX paths for files that belong in the archive."""
    for entry in INCLUDE_ENTRIES:
        path = os.path.join(repo_root, entry)
        if os.path.isfile(path):
            yield entry
            continue
        if not os.path.isdir(path):
            continue
        for current, dir_names, file_names in os.walk(path):
            dir_names[:] = sorted(name for name in dir_names if name not in EXCLUDED_DIRS)
            for name in sorted(file_names):
                if name in EXCLUDED_FILES or name.endswith(EXCLUDED_SUFFIXES):
                    continue
                absolute = os.path.join(current, name)
                relative = os.path.relpath(absolute, repo_root)
                yield relative.replace(os.sep, "/")


def build_archive(output_path, repo_root=REPO_ROOT):
    """Write the deterministic archive and return its SHA-256 hex digest."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    files = sorted(iter_install_files(repo_root))
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative in files:
            source = os.path.join(repo_root, relative)
            info = zipfile.ZipInfo(
                posixpath_join(ARCHIVE_ROOT, relative), date_time=FIXED_DATE_TIME
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(source, "rb") as handle:
                archive.writestr(info, handle.read())
    with open(output_path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def posixpath_join(root, relative):
    return f"{root}/{relative}" if relative else root


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the JLCEDA board design install archive")
    parser.add_argument("--version", help="release version (default: VERSION file)")
    parser.add_argument("--output", help="output zip path (default: output/<name>-v<version>.zip)")
    args = parser.parse_args(argv)

    try:
        version = normalize_version(args.version) if args.version else read_version()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    if args.output:
        output_path = os.path.abspath(args.output)
    else:
        output_path = default_output_path(version)

    digest = build_archive(output_path)
    checksum_path = output_path + ".sha256"
    with open(checksum_path, "w", encoding="ascii", newline="\n") as handle:
        handle.write(f"{digest}  {os.path.basename(output_path)}\n")

    print(f"archive: {output_path}")
    print(f"version: {version}")
    print(f"files: {sum(1 for _ in iter_install_files(REPO_ROOT))}")
    print(f"bytes: {os.path.getsize(output_path)}")
    print(f"sha256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
