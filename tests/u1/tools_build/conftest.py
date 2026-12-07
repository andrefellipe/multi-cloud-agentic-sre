"""Fixtures for the tests of tools/build/package.py (plan Step 28).

The tests build from a small repository in a temporary folder, with an installer
that leaves what the real one does. For a function app that is one file,
``requirements.txt``, as ``uv export`` writes it. For the agent runtime it is
what ``uv pip install --target`` leaves: package code, a compiled module, wheel
metadata and installation records, ``bin/`` scripts with their interpreter
paths, a bytecode cache, uv's ``.lock`` file and ``opentelemetry-instrument``.
No test reaches the network; CI's ``make package`` step runs the real installer.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BUILD_TOOLS = REPO_ROOT / "tools" / "build"
FUNCTION_APPS = ("intake", "pipeline", "starter", "notifier")

EXPORTED = (
    "pkg-a==1.0 \\\n"
    "    --hash=sha256:0000000000000000000000000000000000000000000000000000000000000001\n"
    "pkg-b==2.1 ; python_full_version < '3.13' \\\n"
    "    --hash=sha256:0000000000000000000000000000000000000000000000000000000000000002\n"
)
INSTALLED = {
    "pkg_a/__init__.py": b"VALUE = 1\n",
    "pkg_a/_speed.cpython-313-aarch64-linux-gnu.so": b"\x7fELF not really",
    "pkg_a-1.0.dist-info/METADATA": b"Metadata-Version: 2.4\nName: pkg-a\nVersion: 1.0\n",
    "pkg_a-1.0.dist-info/RECORD": b"pkg_a/__init__.py,sha256=x,10\n",
    "pkg_a-1.0.dist-info/INSTALLER": b"uv\n",
    "pkg_a-1.0.dist-info/REQUESTED": b"",
    "pkg_a-1.0.dist-info/direct_url.json": b"{}",
    "bin/pkg-a": b"#!/Users/someone/project/.venv/bin/python\nimport pkg_a\n",
    "pkg_a/__pycache__/__init__.cpython-313.pyc": b"\x00\x01",
    ".lock": b"",
    "bin/opentelemetry-instrument": (
        b"#!/Users/someone/project/.venv/bin/python3\n"
        b"import sys\n"
        b"from opentelemetry.instrumentation.auto_instrumentation import run\n"
        b"sys.exit(run())\n"
    ),
    "opentelemetry/__init__.py": b"",
}


class FakeInstaller:
    """Leaves what putting a package's dependencies in a folder leaves, and keeps what it was asked.

    ``exported`` is the ``requirements.txt`` a function app gets; ``extra`` adds
    files to what is left and ``left_out`` removes some, for either kind.
    """

    def __init__(self) -> None:
        self.kinds: list[Any] = []
        self.exported = EXPORTED
        self.extra: dict[str, bytes] = {}
        self.left_out: set[str] = set()

    def __call__(self, root: Path, target: Path, kind: Any) -> None:
        self.kinds.append(kind)
        if kind.remote_build:
            files = {"requirements.txt": self.exported.encode()}
        else:
            files = dict(INSTALLED)
        files.update(self.extra)
        for name, content in files.items():
            if name in self.left_out:
                continue
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


@pytest.fixture(scope="session")
def package_script() -> ModuleType:
    """tools/build/package.py, loaded from its path: tools/build/ is a script folder."""
    path = BUILD_TOOLS / "package.py"
    spec = importlib.util.spec_from_file_location("build_package_script", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def fake_installer() -> FakeInstaller:
    return FakeInstaller()


@pytest.fixture
def small_repo(tmp_path: Path) -> Path:
    """A repository with the files the packages are built from."""
    root = tmp_path / "repo"
    files = {
        "agents/__init__.py": '"""Agents."""\n',
        "agents/intake/webhook.py": "def handle(body):\n    return 202\n",
        "agents/session/main.py": "from agents.session.app import serve\n\nserve()\n",
        "agents/README.md": "Not shipped: only Python files are.\n",
        "pyproject.toml": '[project]\nname = "x"\n',
        "uv.lock": "version = 1\n",
        "tools/build/package.py": "# the build script\n",
    }
    for app in FUNCTION_APPS:
        files[f"agents/functions/{app}/function_app.py"] = f'APP = "{app}"\n'
        files[f"agents/functions/{app}/host.json"] = f'{{"version": "2.0", "app": "{app}"}}\n'
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root
