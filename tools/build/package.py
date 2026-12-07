#!/usr/bin/env python3
"""Build the function apps' and the agent runtime's packages reproducibly (``cicd-pipeline.md``).

Five packages, built from the same sources:

- ``intake``, ``pipeline``, ``starter`` and ``notifier``: one per function app
  on Azure Functions Flex Consumption (plan Step 28; ``agents/functions/``). Each
  holds the app's ``function_app.py`` and ``host.json`` at the root, the
  repository's ``agents`` package beside them, and ``requirements.txt``. The
  dependencies are not inside: Azure installs them from ``requirements.txt`` when
  you deploy with a remote build, which is what Microsoft asks for with Python on
  Flex Consumption (``tools/deploy/functions.md``). ``requirements.txt`` is
  exported from ``uv.lock`` with every version pinned and every hash, and only
  for what the function apps import: boto3 and azure-monitor-opentelemetry are
  pruned from it, with everything only they need;
- ``runtime``: the agent runtime, still in the shape the AWS build ran it in, as
  code for Python 3.13 on arm64 with its dependencies inside: the ``runtime``
  dependency group as ``manylinux2014`` wheels, ``agents/session/main.py`` copied
  to the root as ``main.py``, and the ``opentelemetry-instrument`` script kept.
  The port of the session (plan PR 5) replaces it with a container image pinned
  by digest.

``make package`` runs this script. CI's python-quality job runs it on every pull
request and on ``main``, and prints the manifests; you compare yours with them
before you deploy. Nothing is uploaded.

What makes two builds of the same commit identical:

- the dependencies come from ``uv.lock`` through ``uv export``, with every hash
  required; the runtime's are installed as binary wheels only, never built from
  source;
- the archive lists its files in sorted order, with fixed permissions and one
  timestamp, the commit time (``git log -1 --format=%ct``) or ``SOURCE_DATE_EPOCH``;
- what depends on the machine that installs is left out: ``bin/`` scripts with
  their interpreter paths (the runtime's one script is kept, its first line
  made ``#!/usr/bin/env python3``), bytecode caches, uv's ``.lock`` file, and
  each wheel's installation records (``RECORD``, ``INSTALLER``, ``REQUESTED``,
  ``direct_url.json``).

Each package is named after the hash of its sources,
``build/packages/<kind>-<source hash>.zip``. The source hash covers
``agents/**/*.py``, ``pyproject.toml``, ``uv.lock`` and this file, and for a
function app its ``host.json`` too. So a package's name says which sources it was
built from, and a deployment can refuse a package of other sources.

Beside each zip it writes ``<kind>-<source hash>.manifest.txt``: one line per
file, ``<sha256>  <path>``. It prints each manifest, then a summary with the
manifest's own SHA-256, the line to compare. Older packages in the folder are
removed.

Usage:
    uv run python tools/build/package.py [--kind NAME ...] [--output-dir DIR]

Exit status: 0 when every package is built, 1 when a step fails, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
PYTHON_VERSION: Final = "3.13"
"""The runtime package's Python. The function apps' is set on the app itself, in Terraform."""
SOURCE_FILES: Final = ("pyproject.toml", "tools/build/package.py", "uv.lock")
LEFT_OUT_RECORDS: Final = frozenset({"RECORD", "INSTALLER", "REQUESTED", "direct_url.json"})
ZIP_EPOCH: Final = 315_532_800
"""1980-01-01T00:00:00Z: a zip archive cannot hold an earlier time."""
PORTABLE_SHEBANG: Final = b"#!/usr/bin/env python3"
REQUIREMENTS: Final = "requirements.txt"
PRUNED_FROM_FUNCTION_APPS: Final = ("boto3", "azure-monitor-opentelemetry")
"""Main dependencies no function app imports, left out with everything only they need.

boto3 is the AWS build's, until it is removed (plan PR 6). azure-monitor-opentelemetry
comes back with the telemetry port (plan PR 5).
"""
NOT_FOR_FUNCTION_APPS: Final = frozenset(
    {"boto3", "botocore", "moto", "strands-agents", "bedrock-agentcore"}
)
"""Distributions a function app's requirements must never name: the build fails if one does."""
REQUIREMENT_NAME: Final = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")


@dataclass(frozen=True)
class PackageKind:
    """What one package holds, and how its dependencies reach where it runs."""

    name: str
    groups: tuple[str, ...] = ()
    """The dependency groups added to the project's main dependencies."""
    platform: str = ""
    """The platform the installed wheels are for. Empty when nothing is installed."""
    root_files: tuple[tuple[str, str], ...] = ()
    """``(path in the archive, path in the repository)`` of each file copied to the root."""
    scripts: tuple[str, ...] = ()
    """``bin/`` scripts kept, with a portable first line."""
    remote_build: bool = False
    """The package carries ``requirements.txt``, not the dependencies: Azure installs them."""
    pruned: tuple[str, ...] = ()
    """Dependencies left out of the export, with everything only they need."""


def function_app(name: str) -> PackageKind:
    """The package of the function app in ``agents/functions/<name>/``."""
    folder = f"agents/functions/{name}"
    return PackageKind(
        name,
        root_files=(
            ("function_app.py", f"{folder}/function_app.py"),
            ("host.json", f"{folder}/host.json"),
        ),
        remote_build=True,
        pruned=PRUNED_FROM_FUNCTION_APPS,
    )


FUNCTION_APPS: Final = tuple(
    function_app(name) for name in ("intake", "pipeline", "starter", "notifier")
)
RUNTIME: Final = PackageKind(
    "runtime",
    groups=("runtime",),
    platform="aarch64-manylinux2014",
    root_files=(("main.py", "agents/session/main.py"),),
    scripts=("bin/opentelemetry-instrument",),
)
KINDS: Final = (*FUNCTION_APPS, RUNTIME)

Installer = Callable[[Path, Path, PackageKind], None]
"""Puts a package's locked dependencies in a folder: (repository root, target folder, kind).

For a kind with ``remote_build`` that is one file, ``requirements.txt``; for any
other it is the installed packages themselves.
"""


class PackageError(Exception):
    """A step of the build failed; the message says which."""


@dataclass(frozen=True)
class Package:
    zip_path: Path
    manifest_path: Path
    source_hash: str
    manifest: str
    file_count: int


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_files(root: Path, kind: PackageKind | None = None) -> list[str]:
    """The files a package is built from, as repository-relative paths, sorted.

    Every package is built from the ``agents`` package, the project file, the
    lock file and this script. A kind adds the files it copies to the root that
    are not Python, such as a function app's ``host.json``.
    """
    files = {
        path.relative_to(root).as_posix()
        for path in (root / "agents").rglob("*.py")
        if path.is_file()
    }
    files.update(SOURCE_FILES)
    if kind is not None:
        files.update(source for _, source in kind.root_files)
    return sorted(files)


def source_hash(root: Path, kind: PackageKind | None = None) -> str:
    """The SHA-256 over ``<path> <file sha256>`` lines, one per source file, joined by newlines."""
    names = source_files(root, kind)
    missing = [name for name in names if not (root / name).is_file()]
    if missing:
        raise PackageError(f"{', '.join(missing)} is missing")
    lines = [f"{name} {file_sha256(root / name)}" for name in names]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _run(command: Sequence[str], root: Path) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, uv found on PATH
            list(command), cwd=root, check=True, capture_output=True, text=True
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip().splitlines()[-1:] or ["no output"]
        raise PackageError(f"{Path(command[0]).name} {command[1]} failed: {detail[0]}") from error
    return done.stdout


def export_arguments(kind: PackageKind) -> list[str]:
    """The ``uv export`` arguments for a kind's locked dependencies, hashes included."""
    groups = [argument for group in kind.groups for argument in ("--group", group)]
    pruned = [argument for name in kind.pruned for argument in ("--prune", name)]
    return [
        "export",
        "--frozen",
        "--no-default-groups",
        *groups,
        *pruned,
        "--no-emit-project",
        "--no-header",
        "--no-annotate",
        "--format",
        "requirements.txt",
    ]


def uv_installer(root: Path, target: Path, kind: PackageKind) -> None:
    """Put a kind's locked dependencies in ``target``.

    For a remote build that is ``requirements.txt`` alone. Otherwise the
    dependencies are installed there, as arm64 wheels only.
    """
    uv = shutil.which("uv")
    if uv is None:
        raise PackageError("uv is not on PATH; install it (see README.md)")
    exported = _run([uv, *export_arguments(kind)], root)
    if kind.remote_build:
        (target / REQUIREMENTS).write_text(exported, encoding="utf-8")
        return
    requirements = target.parent / REQUIREMENTS
    requirements.write_text(exported, encoding="utf-8")
    _run(
        [
            uv,
            "pip",
            "install",
            "--target",
            str(target),
            "--python-version",
            PYTHON_VERSION,
            "--python-platform",
            kind.platform,
            "--only-binary",
            ":all:",
            "--no-deps",
            "--require-hashes",
            "--link-mode",
            "copy",
            "-r",
            str(requirements),
        ],
        root,
    )


def commit_epoch(root: Path) -> int:
    """The archive's timestamp: SOURCE_DATE_EPOCH, or the time of the commit checked out."""
    configured = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if configured:
        return int(configured)
    git = shutil.which("git")
    if git is None:
        raise PackageError("git is not on PATH; set SOURCE_DATE_EPOCH instead")
    return int(_run([git, "log", "-1", "--format=%ct"], root).strip())


def _left_out(relative: PurePosixPath, kind: PackageKind) -> bool:
    parts = relative.parts
    if relative.as_posix() in kind.scripts:
        return False
    if parts[0] in ("bin", ".lock") or "__pycache__" in parts or relative.suffix == ".pyc":
        return True
    return len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1] in LEFT_OUT_RECORDS


def required_distributions(requirements: str) -> set[str]:
    """The distributions a ``requirements.txt`` pins, by normalised name."""
    names = set()
    for line in requirements.splitlines():
        match = REQUIREMENT_NAME.match(line)
        if match:
            names.add(re.sub(r"[-_.]+", "-", match.group(1)).lower())
    return names


def _check_requirements(path: Path, kind: PackageKind) -> None:
    """Refuse a function app's requirements that are empty or name what it must not hold."""
    pinned = required_distributions(path.read_text(encoding="utf-8"))
    if not pinned:
        raise PackageError(f"the {kind.name} {REQUIREMENTS} pins no dependency")
    unwanted = sorted(pinned & NOT_FOR_FUNCTION_APPS)
    if unwanted:
        raise PackageError(
            f"the {kind.name} {REQUIREMENTS} names {', '.join(unwanted)}, "
            "which no function app may depend on"
        )


def collect(root: Path, dependencies: Path, kind: PackageKind) -> dict[str, Path]:
    """Every file of the package, by its path in the archive."""
    entries: dict[str, Path] = {}
    for path in sorted(dependencies.rglob("*")):
        relative = PurePosixPath(path.relative_to(dependencies).as_posix())
        if path.is_file() and not _left_out(relative, kind):
            entries[relative.as_posix()] = path
    if any(name.split("/", 1)[0] == "agents" for name in entries):
        raise PackageError("a dependency installs a package named agents, which the code needs")
    needed = (*kind.scripts, REQUIREMENTS) if kind.remote_build else kind.scripts
    missing = [name for name in needed if name not in entries]
    if missing:
        raise PackageError(f"the {kind.name} dependencies installed no {', '.join(missing)}")
    if kind.remote_build:
        _check_requirements(entries[REQUIREMENTS], kind)
    for name in source_files(root):
        if name.startswith("agents/"):
            entries[name] = root / name
    for archived, source in kind.root_files:
        if not (root / source).is_file():
            raise PackageError(f"{source} is missing")
        if archived in entries:
            raise PackageError(f"a dependency installs {archived}, which the package needs")
        entries[archived] = root / source
    return entries


def content(name: str, path: Path, kind: PackageKind) -> bytes:
    """A file's bytes in the archive: a kept script gets a portable first line.

    uv starts a script with ``#!<interpreter>``, or, when that path is long or has
    a space, with a three-line ``/bin/sh`` preamble that names it. Either way the
    interpreter's path is the installing machine's, so it is replaced.
    """
    data = path.read_bytes()
    if name not in kind.scripts:
        return data
    lines = data.split(b"\n")
    if lines[0] == b"#!/bin/sh" and len(lines) > 2 and lines[1].startswith(b"'''exec'"):
        lines = lines[3:]
    elif lines[0].startswith(b"#!"):
        lines = lines[1:]
    return b"\n".join([PORTABLE_SHEBANG, *lines])


def write_zip(entries: dict[str, Path], zip_path: Path, epoch: int, kind: PackageKind) -> None:
    """Write the archive with sorted entries, fixed permissions and one timestamp."""
    stamp = time.gmtime(max(epoch, ZIP_EPOCH))[:6]
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.create_system = 3
            executable = ".so" in PurePosixPath(name).suffixes or name in kind.scripts
            info.external_attr = (0o100000 | (0o755 if executable else 0o644)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content(name, entries[name], kind), compresslevel=9)


def build_package(
    root: Path,
    output_dir: Path,
    kind: PackageKind,
    install: Installer = uv_installer,
    epoch: int | None = None,
) -> Package:
    """Build ``<kind>-<source hash>.zip`` and its manifest in ``output_dir``."""
    digest = source_hash(root, kind)
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = output_dir / f".staging-{kind.name}-{digest[:12]}"
    shutil.rmtree(staging, ignore_errors=True)
    dependencies = staging / "python"
    dependencies.mkdir(parents=True)
    try:
        install(root, dependencies, kind)
        entries = collect(root, dependencies, kind)
        zip_path = output_dir / f"{kind.name}-{digest}.zip"
        write_zip(entries, zip_path, epoch if epoch is not None else commit_epoch(root), kind)
        manifest = "".join(
            f"{hashlib.sha256(content(name, entries[name], kind)).hexdigest()}  {name}\n"
            for name in sorted(entries)
        )
        manifest_path = output_dir / f"{kind.name}-{digest}.manifest.txt"
        manifest_path.write_text(manifest, encoding="utf-8")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    for old in output_dir.glob(f"{kind.name}-*"):
        if old not in (zip_path, manifest_path):
            old.unlink()
    return Package(zip_path, manifest_path, digest, manifest, len(entries))


def main(argv: Sequence[str] | None = None, *, install: Installer = uv_installer) -> int:
    """Build the packages and print their manifests; return the exit status."""
    by_name = {kind.name: kind for kind in KINDS}
    parser = argparse.ArgumentParser(
        description="Build the function apps' and the agent runtime's packages reproducibly."
    )
    parser.add_argument(
        "--kind",
        action="append",
        choices=sorted(by_name),
        help="build only this package; give it again for another (default: every package)",
    )
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "build" / "packages")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    chosen = [kind for kind in KINDS if not args.kind or kind.name in args.kind]
    for kind in chosen:
        try:
            package = build_package(args.repo_root, args.output_dir, kind, install)
        except (PackageError, OSError, ValueError) as error:
            print(f"package: {kind.name}: {error}", file=sys.stderr)
            return 1
        manifest_sha256 = hashlib.sha256(package.manifest.encode("utf-8")).hexdigest()
        print(package.manifest, end="")
        print(
            f"package: {package.zip_path.name}: {package.file_count} files\n"
            f"package: source hash   {package.source_hash}\n"
            f"package: {kind.name} manifest sha256 {manifest_sha256}  (compare this line with CI's)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
