"""Fixtures for the tests of tools/build/package.py (plan Steps 28 and 33).

The tests build from a small repository in a temporary folder, with an installer
that leaves what the real one does: one file, ``requirements.txt``, as ``uv
export`` writes it, for a function app and for an image alike. No test reaches
the network; CI's ``make package`` step runs the real export.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BUILD_TOOLS = REPO_ROOT / "tools" / "build"
FUNCTION_APPS = ("intake", "pipeline", "starter", "notifier", "labstop")
"""u1's four apps, and u3's lab stop job, the fifth."""

EXPORTED = (
    "pkg-a==1.0 \\\n"
    "    --hash=sha256:0000000000000000000000000000000000000000000000000000000000000001\n"
    "pkg-b==2.1 ; python_full_version < '3.13' \\\n"
    "    --hash=sha256:0000000000000000000000000000000000000000000000000000000000000002\n"
)


class FakeInstaller:
    """Leaves what writing a package's requirements leaves, and keeps what it was asked.

    ``exported`` is the ``requirements.txt`` every kind gets; ``left_out`` holds
    the file back.
    """

    def __init__(self) -> None:
        self.kinds: list[Any] = []
        self.exported = EXPORTED
        self.left_out: set[str] = set()

    def __call__(self, root: Path, target: Path, kind: Any) -> None:
        self.kinds.append(kind)
        if "requirements.txt" not in self.left_out:
            (target / "requirements.txt").write_text(self.exported, encoding="utf-8")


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
        "agents/read_server/server.py": "def main():\n    pass\n",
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
