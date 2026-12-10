"""The interpreter self-check (GC2, SD-2, REQ-005.2).

The guard trusts its own judgement only when it runs as the hook settings start
it: uv-managed CPython 3.12, with ``-I`` (isolated: no ``PYTHON*`` variables,
no user site, no script folder on the path) and ``-S`` (no ``site``), outside
any virtual environment, and with nothing on the import path or among its
loaded modules but the standard library and the guard's own folder. Anything
else blocks every call as ``guard-runtime``.

uv keeps its managed interpreters in ``~/.local/share/uv/python/``, one folder
per build, named ``cpython-3.12.<patch>-<platform>``. That folder is a protected
path (BR1.2), so the agent cannot swap the interpreter.
"""

import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

UV_PYTHON_DIR = Path(".local") / "share" / "uv" / "python"
"""uv's managed-interpreter folder, under the home directory."""

INTERPRETER_PREFIX = "cpython-3.12."


@dataclass(frozen=True, slots=True)
class RuntimeFacts:
    """What the self-check looks at, gathered once so tests can supply their own."""

    implementation: str
    version: tuple[int, int]
    executable: str
    prefix: str
    base_prefix: str
    isolated: bool
    no_site: bool
    site_loaded: bool
    path: tuple[str, ...]
    module_files: tuple[str, ...]


def current_facts() -> RuntimeFacts:
    """Return the facts of the running interpreter."""
    files = []
    for module in list(sys.modules.values()):
        location = getattr(module, "__file__", None)
        if isinstance(location, str):
            files.append(location)
    return RuntimeFacts(
        implementation=sys.implementation.name,
        version=(sys.version_info.major, sys.version_info.minor),
        executable=sys.executable,
        prefix=sys.prefix,
        base_prefix=sys.base_prefix,
        isolated=bool(sys.flags.isolated),
        no_site=bool(sys.flags.no_site),
        site_loaded="site" in sys.modules,
        path=tuple(sys.path),
        module_files=tuple(files),
    )


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _managed_folder(path: str, root: str) -> str | None:
    """Return the interpreter folder under ``root`` that holds ``path``, or None."""
    real = os.path.realpath(path)
    if not _inside(real, root):
        return None
    relative = real[len(root) :].lstrip("/")
    name = relative.split("/", 1)[0]
    return name or None


def problems(facts: RuntimeFacts, home: str, guard_dir: str) -> list[str]:
    """Return what is wrong with the runtime; an empty list means the guard may judge."""
    found: list[str] = []
    if facts.implementation != "cpython" or facts.version != (3, 12):
        found.append("the interpreter is not CPython 3.12")
    if not facts.isolated:
        found.append("the interpreter was not started with -I")
    if not facts.no_site or facts.site_loaded:
        found.append("the interpreter was not started with -S")
    if os.path.realpath(facts.prefix) != os.path.realpath(facts.base_prefix):
        found.append("the interpreter runs inside a virtual environment")
    root = os.path.realpath(os.path.join(home, UV_PYTHON_DIR))
    folders = {_managed_folder(facts.base_prefix, root), _managed_folder(facts.executable, root)}
    if len(folders) != 1 or not all(
        name is not None and name.startswith(INTERPRETER_PREFIX) for name in folders
    ):
        found.append("the interpreter is not uv-managed CPython 3.12")
        return found
    allowed = (os.path.realpath(facts.base_prefix), os.path.realpath(guard_dir))
    if not _all_inside(facts.path, allowed):
        found.append("the import path reaches outside the standard library")
    if not _all_inside(facts.module_files, allowed):
        found.append("a loaded module is not from the standard library or the guard")
    return found


def _all_inside(paths: Sequence[str], folders: Sequence[str]) -> bool:
    """Return True if every path lies in one of ``folders``, which are already resolved.

    The cheap test on the normalised text comes first; only a path that fails it
    is resolved, so links into the folders still count and the check stays fast.
    """
    for path in paths:
        if not path or not os.path.isabs(path):
            return False
        if any(_inside(os.path.normpath(path), folder) for folder in folders):
            continue
        real = os.path.realpath(path)
        if not any(_inside(real, folder) for folder in folders):
            return False
    return True
