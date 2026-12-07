"""Tests of tools/build/package.py (plan Step 28): the reproducible packages."""

import hashlib
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
FUNCTION_APPS = ("intake", "pipeline", "starter", "notifier")
EPOCH = int(datetime(2026, 11, 12, 23, 0, tzinfo=UTC).timestamp())
PORTABLE = b"#!/usr/bin/env python3\n"
AGENTS_FILES = [
    "agents/__init__.py",
    "agents/functions/intake/function_app.py",
    "agents/functions/notifier/function_app.py",
    "agents/functions/pipeline/function_app.py",
    "agents/functions/starter/function_app.py",
    "agents/intake/webhook.py",
    "agents/session/main.py",
]
IMPORTED_BY_THE_FUNCTION_APPS = {
    "aws-lambda-powertools",
    "azure-cosmos",
    "azure-functions",
    "azure-identity",
    "azure-keyvault-secrets",
    "azure-servicebus",
    "httpx",
    "pydantic",
    "pyjwt",
    "python-ulid",
}
"""The distributions agents/functions/ imports, directly or through the agents package."""
BLOCKED_IMPORTS = (
    "boto3",
    "botocore",
    "s3transfer",
    "moto",
    "strands",
    "bedrock_agentcore",
    "mcp",
    "anthropic",
    "agent_framework",
    "opentelemetry",
    "azure.monitor",
)
"""Modules of what a function app's requirements leave out, and of the other groups."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def app_kind(script: ModuleType, name: str) -> Any:
    return next(kind for kind in script.FUNCTION_APPS if kind.name == name)


def test_req_112_two_builds_of_the_same_sources_are_identical_and_named_after_them(
    package_script: ModuleType, small_repo: Path, fake_installer: Any, tmp_path: Path
) -> None:
    """REQ-112.1: a package is reproducible, and named after the hash of its sources.

    Two builds of the same sources give the same bytes and the same manifest. The
    source hash is the SHA-256 over "<path> <file sha256>" lines; for a function
    app it covers the app's own host.json, so a change there renames that app's
    package and no other. A code change makes a new package and removes the old
    one, and a file that is not shipped changes nothing.
    """
    intake, pipeline = app_kind(package_script, "intake"), app_kind(package_script, "pipeline")
    first = package_script.build_package(
        small_repo, tmp_path / "one", intake, fake_installer, EPOCH
    )
    second = package_script.build_package(
        small_repo, tmp_path / "two", intake, fake_installer, EPOCH
    )

    assert first.zip_path.read_bytes() == second.zip_path.read_bytes()
    assert first.manifest == second.manifest == first.manifest_path.read_text(encoding="utf-8")
    sources = sorted(
        [
            *AGENTS_FILES,
            "agents/functions/intake/host.json",
            "pyproject.toml",
            "tools/build/package.py",
            "uv.lock",
        ]
    )
    lines = [f"{name} {sha256((small_repo / name).read_bytes())}" for name in sources]
    assert first.source_hash == sha256("\n".join(lines).encode())
    assert first.zip_path.name == f"intake-{first.source_hash}.zip"

    (small_repo / "agents" / "README.md").write_text(
        "Edited, and still not shipped.\n", encoding="utf-8"
    )
    assert package_script.source_hash(small_repo, intake) == first.source_hash
    pipeline_hash = package_script.source_hash(small_repo, pipeline)
    assert pipeline_hash != first.source_hash
    (small_repo / "agents" / "functions" / "intake" / "host.json").write_text('{"version": "2.0"}')
    assert package_script.source_hash(small_repo, intake) != first.source_hash
    assert package_script.source_hash(small_repo, pipeline) == pipeline_hash

    (small_repo / "agents" / "intake" / "webhook.py").write_text("def handle(b):\n    return 400\n")
    third = package_script.build_package(
        small_repo, tmp_path / "one", intake, fake_installer, EPOCH
    )

    assert third.source_hash != first.source_hash
    assert sorted(path.name for path in (tmp_path / "one").iterdir()) == [
        f"intake-{third.source_hash}.manifest.txt",
        f"intake-{third.source_hash}.zip",
    ]


def test_req_112_function_app_package_holds_the_app_the_code_and_pinned_requirements(
    package_script: ModuleType,
    small_repo: Path,
    fake_installer: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-112.1, REQ-130.3: a function app's package is what a remote build needs, no more.

    Its own function_app.py and host.json (where its concurrency cap is) are at
    the root, beside the agents package and requirements.txt; no dependency is
    inside. Entries are sorted, all stamped with the commit time and readable by
    everyone. The script builds one package per app and the runtime's, prints
    each manifest and its hash, and builds only what --kind names; a failed
    step fails the build and leaves no half-built files.
    """
    notifier = app_kind(package_script, "notifier")
    built = package_script.build_package(
        small_repo, tmp_path / "out", notifier, fake_installer, EPOCH
    )

    with zipfile.ZipFile(built.zip_path) as archive:
        infos = archive.infolist()
        contents = {info.filename: archive.read(info) for info in infos}
    names = [info.filename for info in infos]
    assert names == [*AGENTS_FILES, "function_app.py", "host.json", "requirements.txt"]
    assert contents["function_app.py"] == b'APP = "notifier"\n'
    assert contents["host.json"] == b'{"version": "2.0", "app": "notifier"}\n'
    assert contents["requirements.txt"] == fake_installer.exported.encode()
    assert {info.date_time for info in infos} == {(2026, 11, 12, 23, 0, 0)}
    assert {(info.external_attr >> 16) & 0o777 for info in infos} == {0o644}
    assert built.manifest == "".join(f"{sha256(contents[name])}  {name}\n" for name in names)

    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    assert package_script.commit_epoch(small_repo) == EPOCH
    printed = tmp_path / "printed"
    arguments = ["--output-dir", str(printed), "--repo-root", str(small_repo)]
    assert package_script.main(arguments, install=fake_installer) == 0
    out = capsys.readouterr().out
    for name in (*FUNCTION_APPS, "runtime"):
        assert f"package: {name} manifest sha256 " in out
    assert f"notifier manifest sha256 {sha256(built.manifest.encode())}" in out
    assert sorted({path.name.split("-", 1)[0] for path in printed.iterdir()}) == sorted(
        [*FUNCTION_APPS, "runtime"]
    )

    only = tmp_path / "only"
    chosen = ["--kind", "starter", "--kind", "intake", "--output-dir", str(only)]
    assert (
        package_script.main([*chosen, "--repo-root", str(small_repo)], install=fake_installer) == 0
    )
    assert sorted({path.name.split("-", 1)[0] for path in only.iterdir()}) == ["intake", "starter"]
    with pytest.raises(SystemExit) as usage:
        package_script.main(["--kind", "functions"], install=fake_installer)
    assert usage.value.code == 2
    capsys.readouterr()

    def failing_install(root: Path, target: Path, kind: Any) -> None:
        raise package_script.PackageError("uv export failed: the lock file is out of date")

    failed = tmp_path / "failed"
    assert (
        package_script.main(
            ["--output-dir", str(failed), "--repo-root", str(small_repo)], install=failing_install
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "package: intake: uv export failed: the lock file is out of date" in error
    assert list(failed.iterdir()) == []

    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    assert package_script.commit_epoch(package_script.REPO_ROOT) > 1_700_000_000


def test_req_112_function_app_package_is_refused_when_it_could_not_run(
    package_script: ModuleType, small_repo: Path, fake_installer: Any, tmp_path: Path
) -> None:
    """REQ-112.1: a function app's package that could not start, or holds too much, is not built.

    Requirements that name an AWS-only distribution, however its name is
    spelled, or pin nothing, or are missing; a missing host.json; and a
    dependency that would shadow the app's own files, each stop the build.
    """
    intake = app_kind(package_script, "intake")

    def build(folder: str) -> None:
        package_script.build_package(small_repo, tmp_path / folder, intake, fake_installer, EPOCH)

    exported = fake_installer.exported
    assert package_script.required_distributions(exported) == {"pkg-a", "pkg-b"}

    fake_installer.exported = exported + "Strands_Agents==1.65.0 \\\n    --hash=sha256:03\n"
    with pytest.raises(package_script.PackageError, match="names strands-agents, which no functi"):
        build("a")
    fake_installer.exported = "boto3==1.44.1\nbotocore==1.44.1\n"
    with pytest.raises(package_script.PackageError, match="names boto3, botocore"):
        build("b")
    fake_installer.exported = "# nothing exported\n"
    with pytest.raises(package_script.PackageError, match=r"requirements\.txt pins no dependen"):
        build("c")

    fake_installer.exported = exported
    fake_installer.left_out.add("requirements.txt")
    with pytest.raises(package_script.PackageError, match=r"installed no requirements\.txt"):
        build("d")
    fake_installer.left_out.clear()

    fake_installer.extra["host.json"] = b"{}"
    with pytest.raises(package_script.PackageError, match=r"installs host\.json"):
        build("e")
    fake_installer.extra.clear()

    (small_repo / "agents" / "functions" / "intake" / "host.json").unlink()
    with pytest.raises(package_script.PackageError, match=r"functions/intake/host\.json is miss"):
        build("f")
    assert [path for folder in "abcdef" for path in (tmp_path / folder).glob("*.zip")] == []


def test_req_112_function_app_requirements_are_the_lock_without_what_no_app_imports(
    package_script: ModuleType,
) -> None:
    """REQ-112.1: a function app's requirements come from uv.lock, pruned of the AWS build's.

    The export takes the main dependencies only, with hashes, and prunes boto3
    and azure-monitor-opentelemetry; the runtime's adds its group and prunes
    nothing. Run on this repository's own lock file (no network: --frozen),
    it pins every distribution the function apps import and none they must
    not hold.
    """
    intake = app_kind(package_script, "intake")
    arguments = package_script.export_arguments(intake)
    assert arguments[:3] == ["export", "--frozen", "--no-default-groups"]
    assert "--group" not in arguments
    assert "--no-hashes" not in arguments
    pruned = [arguments[i + 1] for i, value in enumerate(arguments) if value == "--prune"]
    assert pruned == ["boto3", "azure-monitor-opentelemetry"]
    runtime = package_script.export_arguments(package_script.RUNTIME)
    assert runtime[runtime.index("--group") + 1] == "runtime"
    assert "--prune" not in runtime

    exported = subprocess.run(  # noqa: S603 - fixed arguments
        ["uv", *arguments],  # noqa: S607 - uv is what runs the tests
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pinned = package_script.required_distributions(exported)
    assert pinned >= IMPORTED_BY_THE_FUNCTION_APPS
    assert not pinned & (package_script.NOT_FOR_FUNCTION_APPS | {"azure-monitor-opentelemetry"})
    assert exported.count("--hash=sha256:") >= len(pinned)


@pytest.mark.parametrize("app", FUNCTION_APPS)
def test_req_112_function_app_imports_without_what_its_requirements_leave_out(app: str) -> None:
    """REQ-112.1: no function app needs a distribution its requirements leave out.

    In a fresh interpreter where boto3, botocore, moto, the agent runtime's
    group and the OpenTelemetry packages cannot be imported, the app's module
    still imports and declares its functions.
    """
    program = (
        "import importlib, sys\n"
        f"for name in {BLOCKED_IMPORTS!r}:\n"
        "    sys.modules[name] = None\n"
        f"module = importlib.import_module('agents.functions.{app}.function_app')\n"
        "print(len(module.app.get_functions()))\n"
    )
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
        [sys.executable, "-c", program], cwd=REPO_ROOT, check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr[-500:]
    assert int(done.stdout.strip().splitlines()[-1]) >= 1


def test_req_112_runtime_package_adds_its_group_its_entry_file_and_a_portable_launcher(
    package_script: ModuleType, small_repo: Path, fake_installer: Any, tmp_path: Path
) -> None:
    """REQ-112.1, LC6: the agent runtime's package carries its dependencies, built the same way.

    Its dependencies add the runtime group, as manylinux2014 wheels for arm64,
    and are inside the package, with no machine-made file: bin/ scripts,
    bytecode caches and installation records are left out, and compiled modules
    are executable. main.py, the entry file, is at the root;
    opentelemetry-instrument, which the runtime starts it with, is kept,
    executable, and names no machine's interpreter. Building it leaves a
    function app's package in the folder.
    """
    out = tmp_path / "out"
    intake = package_script.build_package(
        small_repo, out, app_kind(package_script, "intake"), fake_installer, EPOCH
    )
    runtime = package_script.build_package(
        small_repo, out, package_script.RUNTIME, fake_installer, EPOCH
    )

    assert [(kind.name, kind.groups, kind.platform) for kind in fake_installer.kinds] == [
        ("intake", (), ""),
        ("runtime", ("runtime",), "aarch64-manylinux2014"),
    ]
    assert runtime.source_hash == package_script.source_hash(small_repo)
    assert sorted(path.name for path in out.iterdir()) == [
        f"intake-{intake.source_hash}.manifest.txt",
        f"intake-{intake.source_hash}.zip",
        f"runtime-{runtime.source_hash}.manifest.txt",
        f"runtime-{runtime.source_hash}.zip",
    ]
    with zipfile.ZipFile(runtime.zip_path) as archive:
        names = archive.namelist()
        contents = {name: archive.read(name) for name in names}
        modes = {info.filename: (info.external_attr >> 16) & 0o777 for info in archive.infolist()}
    assert names == [
        *AGENTS_FILES,
        "bin/opentelemetry-instrument",
        "main.py",
        "opentelemetry/__init__.py",
        "pkg_a-1.0.dist-info/METADATA",
        "pkg_a/__init__.py",
        "pkg_a/_speed.cpython-313-aarch64-linux-gnu.so",
    ]
    launcher = contents["bin/opentelemetry-instrument"]
    assert launcher.startswith(PORTABLE + b"import sys\n")
    assert b"/Users/someone" not in launcher
    assert contents["main.py"] == (small_repo / "agents" / "session" / "main.py").read_bytes()
    executable = {"bin/opentelemetry-instrument", "pkg_a/_speed.cpython-313-aarch64-linux-gnu.so"}
    assert modes == {name: 0o755 if name in executable else 0o644 for name in names}
    assert runtime.manifest == "".join(f"{sha256(contents[name])}  {name}\n" for name in names)


def test_req_112_runtime_package_fails_without_its_launcher_or_entry_file(
    package_script: ModuleType, small_repo: Path, fake_installer: Any, tmp_path: Path
) -> None:
    """REQ-112.1: a runtime package that could not start is not built.

    uv writes a long or spaced interpreter path as a /bin/sh preamble; that is
    replaced too. A missing launcher, a missing entry file, or a dependency that
    would shadow the agents package stops the build.
    """
    body = b"import sys\nsys.exit(0)\n"
    preamble = b"#!/bin/sh\n'''exec' '/Users/some one/.venv/bin/python3' \"$0\" \"$@\"\n' '''\n"
    script = tmp_path / "launcher"
    script.write_bytes(preamble + body)
    runtime = package_script.RUNTIME
    assert package_script.content("bin/opentelemetry-instrument", script, runtime) == (
        PORTABLE + body
    )
    assert package_script.content("bin/pkg-a", script, runtime) == preamble + body

    def build(folder: str) -> None:
        package_script.build_package(small_repo, tmp_path / folder, runtime, fake_installer, EPOCH)

    fake_installer.left_out.add("bin/opentelemetry-instrument")
    with pytest.raises(package_script.PackageError, match="installed no bin/opentelemetry-instr"):
        build("a")

    fake_installer.left_out.clear()
    fake_installer.extra["agents/__init__.py"] = b"SHADOW = True\n"
    with pytest.raises(package_script.PackageError, match="package named agents"):
        build("b")

    fake_installer.extra.clear()
    (small_repo / "agents" / "session" / "main.py").unlink()
    with pytest.raises(package_script.PackageError, match=r"agents/session/main\.py is missing"):
        build("c")
