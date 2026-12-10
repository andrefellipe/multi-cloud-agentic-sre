"""Tests for the interpreter self-check and the standard-library rule (REQ-005.2)."""

import ast
import dataclasses
import sys
from pathlib import Path

import pytest
from sre_guard.selfcheck import RuntimeFacts, current_facts, problems

from tests.u2.support import GUARD_DIR


@pytest.fixture
def interpreter(home: Path) -> Path:
    """A made-up uv-managed interpreter folder under the temporary home."""
    base = home / ".local" / "share" / "uv" / "python" / "cpython-3.12.99-example-none"
    (base / "bin").mkdir(parents=True)
    (base / "lib" / "python3.12").mkdir(parents=True)
    return base


@pytest.fixture
def guard(project: Path) -> Path:
    """The guard's folder in the temporary project, apart from the home."""
    return project / "tools" / "claude-hooks"


def _facts(base: Path, guard: Path, **changes: object) -> RuntimeFacts:
    facts = RuntimeFacts(
        implementation="cpython",
        version=(3, 12),
        executable=str(base / "bin" / "python3.12"),
        prefix=str(base),
        base_prefix=str(base),
        isolated=True,
        no_site=True,
        site_loaded=False,
        path=(str(guard), str(base / "lib" / "python3.12"), str(base / "lib" / "python312.zip")),
        module_files=(
            str(base / "lib" / "python3.12" / "os.py"),
            str(guard / "sre_guard" / "x.py"),
        ),
    )
    return dataclasses.replace(facts, **changes)  # type: ignore[arg-type]


def test_req_005_2_managed_isolated_interpreter_passes(
    interpreter: Path, home: Path, guard: Path
) -> None:
    """uv-managed CPython 3.12 under -I -S, with stdlib and guard only, passes (REQ-005.2)."""
    assert problems(_facts(interpreter, guard), str(home), str(guard)) == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"implementation": "pypy"}, "not CPython 3.12"),
        ({"version": (3, 13)}, "not CPython 3.12"),
        ({"isolated": False}, "-I"),
        ({"no_site": False}, "-S"),
        ({"site_loaded": True}, "-S"),
        ({"prefix": "/home/example/venv"}, "virtual environment"),
    ],
)
def test_req_005_2_wrong_interpreter_or_flags_fail(
    interpreter: Path, home: Path, guard: Path, changes: dict[str, object], message: str
) -> None:
    """Any other interpreter or start-up blocks as guard-runtime (REQ-005.2)."""
    found = problems(_facts(interpreter, guard, **changes), str(home), str(guard))
    assert any(message in each for each in found), found


def test_req_005_2_interpreter_outside_uv_fails(home: Path, guard: Path, tmp_path: Path) -> None:
    other = tmp_path / "opt" / "cpython-3.12.99-example-none"
    (other / "bin").mkdir(parents=True)
    found = problems(_facts(other, guard), str(home), str(guard))
    assert found == ["the interpreter is not uv-managed CPython 3.12"]


def test_req_005_2_executable_and_prefix_must_agree(
    interpreter: Path, home: Path, guard: Path
) -> None:
    other = interpreter.parent / "cpython-3.12.98-example-none"
    (other / "bin").mkdir(parents=True)
    changes = {"executable": str(other / "bin" / "python3.12")}
    found = problems(_facts(interpreter, guard, **changes), str(home), str(guard))
    assert found == ["the interpreter is not uv-managed CPython 3.12"]


def test_req_005_2_other_managed_versions_fail(home: Path, guard: Path) -> None:
    base = home / ".local" / "share" / "uv" / "python" / "cpython-3.13.1-example-none"
    (base / "bin").mkdir(parents=True)
    found = problems(_facts(base, guard), str(home), str(guard))
    assert "the interpreter is not uv-managed CPython 3.12" in found


def test_req_005_2_minor_version_link_resolves(interpreter: Path, home: Path, guard: Path) -> None:
    """uv's cpython-3.12-<platform> link resolves to the patch folder (REQ-005.2)."""
    link = interpreter.parent / "cpython-3.12-example-none"
    link.symlink_to(interpreter, target_is_directory=True)
    facts = _facts(
        interpreter,
        guard,
        executable=str(link / "bin" / "python3.12"),
        prefix=str(link),
        base_prefix=str(link),
    )
    assert problems(facts, str(home), str(guard)) == []


@pytest.mark.parametrize("field", ["path", "module_files"], ids=["import-path", "loaded-module"])
@pytest.mark.parametrize("entry", ["/home/example/site-packages/x", "", "relative/x"])
def test_req_005_2_code_outside_stdlib_and_guard_fails(
    interpreter: Path, home: Path, guard: Path, field: str, entry: str
) -> None:
    """Only the standard library and the guard's folder may be importable (REQ-005.2)."""
    facts = _facts(interpreter, guard)
    facts = dataclasses.replace(facts, **{field: (*getattr(facts, field), entry)})
    found = problems(facts, str(home), str(guard))
    assert len(found) == 1, found
    assert "standard library" in found[0]


def test_req_005_2_dot_dot_cannot_escape(interpreter: Path, home: Path, guard: Path) -> None:
    """A path that leaves the stdlib folder through '..' is outside it (REQ-005.2)."""
    escape = str(interpreter / "lib" / ".." / ".." / "evil.py")
    facts = _facts(interpreter, guard, module_files=(escape,))
    assert problems(facts, str(home), str(guard)) != []


def test_req_005_2_link_into_the_stdlib_counts_as_inside(
    interpreter: Path, home: Path, guard: Path, tmp_path: Path
) -> None:
    link = tmp_path / "stdlib-link"
    link.symlink_to(interpreter / "lib", target_is_directory=True)
    facts = _facts(interpreter, guard, module_files=(str(link / "python3.12" / "os.py"),))
    assert problems(facts, str(home), str(guard)) == []


def test_req_005_2_current_facts_describe_this_interpreter() -> None:
    facts = current_facts()
    assert facts.implementation == "cpython"
    assert facts.version == (3, 12)
    assert facts.executable == sys.executable
    assert facts.site_loaded == ("site" in sys.modules)
    assert any(path.endswith(".py") for path in facts.module_files)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name} uses a relative import"
            assert node.module is not None
            names.add(node.module.split(".")[0])
    return names


def test_req_005_2_guard_imports_only_the_standard_library() -> None:
    """The guard imports nothing outside the standard library and itself (REQ-005.2)."""
    files = [GUARD_DIR / "guard.py", *sorted((GUARD_DIR / "sre_guard").glob("*.py"))]
    assert len(files) >= 10
    for path in files:
        outside = _imports(path) - set(sys.stdlib_module_names) - {"sre_guard"}
        assert not outside, f"{path.name} imports {sorted(outside)}"
