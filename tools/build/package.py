#!/usr/bin/env python3
"""Build the function apps' packages and the two images' build contexts reproducibly.

(``cicd-pipeline.md``; plan Steps 28 and 33.) Six, built from the same sources:

- ``intake``, ``pipeline``, ``starter`` and ``notifier``: one zip package per
  function app on Azure Functions Flex Consumption (``agents/functions/``). Each
  holds the app's ``function_app.py`` and ``host.json`` at the root, the
  repository's ``agents`` package beside them, and ``requirements.txt``. The
  dependencies are not inside: Azure installs them from ``requirements.txt`` when
  you deploy with a remote build, which is what Microsoft asks for with Python on
  Flex Consumption (``tools/deploy/functions.md``). boto3 and
  azure-monitor-opentelemetry are pruned from their requirements, with everything
  only they need;
- ``session`` and ``read-server``: the build context of a container image, the
  hosted agent's (LC6, ``python -m agents.session.main`` on port 8088) and the
  read server's (LC19, ``python -m agents.read_server.server`` on port 8080). Each
  is a folder with a ``Dockerfile``, ``requirements.txt`` and the ``agents``
  package. Its requirements add the ``runtime`` group and prune what only the AWS
  build used. The Dockerfile starts from a base image pinned by digest, installs
  the requirements as binary wheels only, every hash required, with no other
  dependency, and runs as a user that is not root. You build it in the registry
  for linux/amd64 and deploy the digest the registry reports, never a tag
  (``docs/runbooks/phase-1-skeleton.md``).

Every ``requirements.txt`` is exported from ``uv.lock`` with every version pinned
and every hash, and none may name a distribution only the AWS build used.

``make package`` runs this script. CI's python-quality job runs it on every pull
request and on ``main``, and prints the manifests; you compare yours with them
before you deploy. Nothing is uploaded.

What makes two builds of the same commit identical:

- the dependencies come from ``uv.lock`` through ``uv export``, with every hash
  required;
- a zip lists its files in sorted order, with fixed permissions and one
  timestamp, the commit time (``git log -1 --format=%ct``) or
  ``SOURCE_DATE_EPOCH``; a build context holds the same files, and the image
  built from it is identified by its digest, not by this script.

Each package is named after the hash of its sources,
``build/packages/<kind>-<source hash>.zip`` or ``build/packages/<kind>-<source
hash>/`` for a build context. The source hash covers ``agents/**/*.py``,
``pyproject.toml``, ``uv.lock`` and this file (which writes the Dockerfile), and
for a function app its ``host.json`` too. So a package's name says which sources
it was built from, and the image's tag in the registry can carry the same hash.

Beside each it writes ``<kind>-<source hash>.manifest.txt``: one line per file,
``<sha256>  <path>``. It prints each manifest, then a summary with the
manifest's own SHA-256, the line to compare. Older packages of the same kind in
the folder are removed.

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
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
SOURCE_FILES: Final = ("pyproject.toml", "tools/build/package.py", "uv.lock")
ZIP_EPOCH: Final = 315_532_800
"""1980-01-01T00:00:00Z: a zip archive cannot hold an earlier time."""
REQUIREMENTS: Final = "requirements.txt"
DOCKERFILE: Final = "Dockerfile"
PRUNED_FROM_FUNCTION_APPS: Final = ("boto3", "azure-monitor-opentelemetry")
"""Main dependencies no function app imports, left out with everything only they need.

boto3 is the AWS build's, until it is removed (plan PR 6).
"""
PRUNED_FROM_IMAGES: Final = (
    "boto3",
    "strands-agents",
    "bedrock-agentcore",
    "aws-opentelemetry-distro",
)
"""What only the AWS build used, until plan PR 6 removes it from the project."""
NEVER_PACKAGED: Final = frozenset(
    {"boto3", "botocore", "moto", "strands-agents", "bedrock-agentcore", "aws-opentelemetry-distro"}
)
"""Distributions no package's requirements may name: the build fails if one does."""
REQUIREMENT_NAME: Final = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")
BASE_IMAGE: Final = (
    "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
)
"""Python 3.12, the project's, pinned by digest: the base the gateway spike's images ran on."""
IMAGE_USER: Final = 65532
"""The images' user: not root, and with no account in the image."""


@dataclass(frozen=True)
class PackageKind:
    """What one package holds, and what its requirements leave out."""

    name: str
    groups: tuple[str, ...] = ()
    """The dependency groups added to the project's main dependencies."""
    root_files: tuple[tuple[str, str], ...] = ()
    """``(path in the package, path in the repository)`` of each file copied to the root."""
    pruned: tuple[str, ...] = ()
    """Dependencies left out of the export, with everything only they need."""
    module: str = ""
    """For a container image, the module ``python -m`` starts; empty for a zip package."""
    port: int = 0
    """For a container image, the port it serves on."""

    @property
    def image(self) -> bool:
        return bool(self.module)


def function_app(name: str) -> PackageKind:
    """The package of the function app in ``agents/functions/<name>/``."""
    folder = f"agents/functions/{name}"
    return PackageKind(
        name,
        root_files=(
            ("function_app.py", f"{folder}/function_app.py"),
            ("host.json", f"{folder}/host.json"),
        ),
        pruned=PRUNED_FROM_FUNCTION_APPS,
    )


def image(name: str, module: str, port: int) -> PackageKind:
    """The build context of the image that runs ``python -m <module>``."""
    return PackageKind(
        name, groups=("runtime",), pruned=PRUNED_FROM_IMAGES, module=module, port=port
    )


FUNCTION_APPS: Final = tuple(
    function_app(name) for name in ("intake", "pipeline", "starter", "notifier")
)
IMAGES: Final = (
    image("session", "agents.session.main", 8088),
    image("read-server", "agents.read_server.server", 8080),
)
KINDS: Final = (*FUNCTION_APPS, *IMAGES)

Installer = Callable[[Path, Path, PackageKind], None]
"""Writes a package's locked requirements in a folder: (repository root, folder, kind)."""


class PackageError(Exception):
    """A step of the build failed; the message says which."""


@dataclass(frozen=True)
class Package:
    path: Path
    """The zip, or the build context's folder."""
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
    """Write a kind's locked requirements, ``requirements.txt``, in ``target``."""
    uv = shutil.which("uv")
    if uv is None:
        raise PackageError("uv is not on PATH; install it (see README.md)")
    exported = _run([uv, *export_arguments(kind)], root)
    (target / REQUIREMENTS).write_text(exported, encoding="utf-8")


def commit_epoch(root: Path) -> int:
    """The archive's timestamp: SOURCE_DATE_EPOCH, or the time of the commit checked out."""
    configured = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if configured:
        return int(configured)
    git = shutil.which("git")
    if git is None:
        raise PackageError("git is not on PATH; set SOURCE_DATE_EPOCH instead")
    return int(_run([git, "log", "-1", "--format=%ct"], root).strip())


def required_distributions(requirements: str) -> set[str]:
    """The distributions a ``requirements.txt`` pins, by normalised name."""
    names = set()
    for line in requirements.splitlines():
        match = REQUIREMENT_NAME.match(line)
        if match:
            names.add(re.sub(r"[-_.]+", "-", match.group(1)).lower())
    return names


def _check_requirements(path: Path, kind: PackageKind) -> None:
    """Refuse requirements that are empty or name what no package may hold."""
    pinned = required_distributions(path.read_text(encoding="utf-8"))
    if not pinned:
        raise PackageError(f"the {kind.name} {REQUIREMENTS} pins no dependency")
    unwanted = sorted(pinned & NEVER_PACKAGED)
    if unwanted:
        raise PackageError(
            f"the {kind.name} {REQUIREMENTS} names {', '.join(unwanted)}, "
            "which only the AWS build used"
        )


def dockerfile(kind: PackageKind) -> str:
    """The image's Dockerfile: pinned base, hashed wheels only, not root, one module."""
    return (
        "# Written by tools/build/package.py; the folder's name is the hash of its sources.\n"
        f"FROM {BASE_IMAGE}\n"
        "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1\n"
        "WORKDIR /app\n"
        f"COPY {REQUIREMENTS} .\n"
        "RUN python -m venv /venv && /venv/bin/pip install --no-cache-dir --no-deps "
        f"--require-hashes --only-binary=:all: -r {REQUIREMENTS}\n"
        "COPY agents ./agents\n"
        f"USER {IMAGE_USER}\n"
        f"EXPOSE {kind.port}\n"
        f'CMD ["/venv/bin/python", "-m", "{kind.module}"]\n'
    )


def collect(root: Path, dependencies: Path, kind: PackageKind) -> dict[str, Path]:
    """Every file of the package, by its path in the package."""
    requirements = dependencies / REQUIREMENTS
    if not requirements.is_file():
        raise PackageError(f"the {kind.name} dependencies installed no {REQUIREMENTS}")
    _check_requirements(requirements, kind)
    entries: dict[str, Path] = {REQUIREMENTS: requirements}
    for name in source_files(root):
        if name.startswith("agents/"):
            entries[name] = root / name
    for archived, source in kind.root_files:
        if not (root / source).is_file():
            raise PackageError(f"{source} is missing")
        entries[archived] = root / source
    if kind.image:
        module = kind.module.replace(".", "/") + ".py"
        if not (root / module).is_file():
            raise PackageError(f"{module} is missing")
        docker = dependencies / DOCKERFILE
        docker.write_text(dockerfile(kind), encoding="utf-8")
        entries[DOCKERFILE] = docker
    return entries


def write_zip(entries: dict[str, Path], zip_path: Path, epoch: int) -> None:
    """Write the archive with sorted entries, fixed permissions and one timestamp."""
    stamp = time.gmtime(max(epoch, ZIP_EPOCH))[:6]
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.create_system = 3
            info.external_attr = (0o100000 | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, entries[name].read_bytes(), compresslevel=9)


def write_context(entries: dict[str, Path], folder: Path) -> None:
    """Write a build context: the same files, readable by everyone, in a new folder."""
    shutil.rmtree(folder, ignore_errors=True)
    for name in sorted(entries):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(entries[name].read_bytes())
        path.chmod(0o644)


def build_package(
    root: Path,
    output_dir: Path,
    kind: PackageKind,
    install: Installer = uv_installer,
    epoch: int | None = None,
) -> Package:
    """Build ``<kind>-<source hash>.zip``, or the build context ``<kind>-<source hash>/``,
    and its manifest, in ``output_dir``."""
    digest = source_hash(root, kind)
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = output_dir / f".staging-{kind.name}-{digest[:12]}"
    shutil.rmtree(staging, ignore_errors=True)
    dependencies = staging / "python"
    dependencies.mkdir(parents=True)
    try:
        install(root, dependencies, kind)
        entries = collect(root, dependencies, kind)
        if kind.image:
            path = output_dir / f"{kind.name}-{digest}"
            write_context(entries, path)
        else:
            path = output_dir / f"{kind.name}-{digest}.zip"
            write_zip(entries, path, epoch if epoch is not None else commit_epoch(root))
        manifest = "".join(f"{file_sha256(entries[name])}  {name}\n" for name in sorted(entries))
        manifest_path = output_dir / f"{kind.name}-{digest}.manifest.txt"
        manifest_path.write_text(manifest, encoding="utf-8")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    for old in output_dir.glob(f"{kind.name}-*"):
        if old in (path, manifest_path):
            continue
        if old.is_dir():
            shutil.rmtree(old)
        else:
            old.unlink()
    return Package(path, manifest_path, digest, manifest, len(entries))


def main(argv: Sequence[str] | None = None, *, install: Installer = uv_installer) -> int:
    """Build the packages and print their manifests; return the exit status."""
    by_name = {kind.name: kind for kind in KINDS}
    parser = argparse.ArgumentParser(
        description="Build the function apps' packages and the images' contexts reproducibly."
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
            f"package: {package.path.name}: {package.file_count} files\n"
            f"package: source hash   {package.source_hash}\n"
            f"package: {kind.name} manifest sha256 {manifest_sha256}  (compare this line with CI's)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
