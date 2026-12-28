"""Tests of tools/build/package.py (plan Steps 28 and 33): the reproducible packages."""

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
U1_FUNCTION_APPS = ("intake", "pipeline", "starter", "notifier")
FUNCTION_APPS = (*U1_FUNCTION_APPS, "labstop")
"""u1's four apps, and u3's lab stop job, the fifth."""
EPOCH = int(datetime(2026, 11, 12, 23, 0, tzinfo=UTC).timestamp())
IMAGES = ("session", "read-server")
AGENTS_FILES = [
    "agents/__init__.py",
    "agents/functions/intake/function_app.py",
    "agents/functions/labstop/function_app.py",
    "agents/functions/notifier/function_app.py",
    "agents/functions/pipeline/function_app.py",
    "agents/functions/starter/function_app.py",
    "agents/intake/webhook.py",
    "agents/read_server/server.py",
    "agents/session/main.py",
]
IMPORTED_BY_THE_FUNCTION_APPS = {
    "azure-cosmos",
    "azure-functions",
    "azure-identity",
    "azure-keyvault-secrets",
    "azure-monitor-opentelemetry",
    "azure-servicebus",
    "httpx",
    "pydantic",
    "pyjwt",
    "python-ulid",
    "opentelemetry-api",
    "opentelemetry-instrumentation-logging",
    "opentelemetry-sdk",
}
"""The distributions agents/functions/ imports, directly or through the agents package."""
BLOCKED_IMPORTS = ("mcp", "anthropic", "agent_framework", "uvicorn")
"""Modules of the runtime group, which a function app's requirements leave out."""
LAB_STOP_IMPORTS = ("azure.mgmt",)
"""The lab stop job's Resource Manager clients, which only its own requirements hold (u3)."""
LAB_STOP_DISTRIBUTIONS = {
    "azure-mgmt-compute",
    "azure-mgmt-containerservice",
    "azure-mgmt-core",
    "azure-mgmt-resource",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def app_kind(script: ModuleType, name: str) -> Any:
    return next(kind for kind in script.KINDS if kind.name == name)


def kinds_in(folder: Path) -> list[str]:
    """The kinds a folder holds packages of: ``read-server`` from ``read-server-<hash>``."""
    return sorted({path.name.rsplit("-", 1)[0] for path in folder.iterdir()})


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

    assert first.path.read_bytes() == second.path.read_bytes()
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
    assert first.path.name == f"intake-{first.source_hash}.zip"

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
    everyone. The script builds one package per app and the two images'
    contexts, prints each manifest and its hash, and builds only what --kind
    names; a failed step fails the build and leaves no half-built files.
    """
    notifier = app_kind(package_script, "notifier")
    built = package_script.build_package(
        small_repo, tmp_path / "out", notifier, fake_installer, EPOCH
    )

    with zipfile.ZipFile(built.path) as archive:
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
    for name in (*FUNCTION_APPS, *IMAGES):
        assert f"package: {name} manifest sha256 " in out
    assert f"notifier manifest sha256 {sha256(built.manifest.encode())}" in out
    assert kinds_in(printed) == sorted([*FUNCTION_APPS, *IMAGES])

    only = tmp_path / "only"
    chosen = ["--kind", "starter", "--kind", "intake", "--output-dir", str(only)]
    assert (
        package_script.main([*chosen, "--repo-root", str(small_repo)], install=fake_installer) == 0
    )
    assert kinds_in(only) == ["intake", "starter"]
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
    spelled, or pin nothing, or are missing, and a missing host.json, each stop
    the build.
    """
    intake = app_kind(package_script, "intake")

    def build(folder: str) -> None:
        package_script.build_package(small_repo, tmp_path / folder, intake, fake_installer, EPOCH)

    exported = fake_installer.exported
    assert package_script.required_distributions(exported) == {"pkg-a", "pkg-b"}

    fake_installer.exported = exported + "Strands_Agents==1.65.0 \\\n    --hash=sha256:03\n"
    with pytest.raises(package_script.PackageError, match="names strands-agents, which only the"):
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

    (small_repo / "agents" / "functions" / "intake" / "host.json").unlink()
    with pytest.raises(package_script.PackageError, match=r"functions/intake/host\.json is miss"):
        build("f")
    assert [path for folder in "abcdf" for path in (tmp_path / folder).glob("*.zip")] == []


def test_req_112_function_app_requirements_are_the_lock_main_dependencies(
    package_script: ModuleType,
) -> None:
    """REQ-112.1: a function app's requirements are uv.lock's main dependencies.

    The export takes the main dependencies only, with hashes, and prunes
    nothing: the apps export their telemetry with azure-monitor-opentelemetry
    (ADR-0024). Run on this repository's own lock file (no network: --frozen),
    it pins every distribution the function apps import and none they must not
    hold.
    """
    intake = app_kind(package_script, "intake")
    arguments = package_script.export_arguments(intake)
    assert arguments[:3] == ["export", "--frozen", "--no-default-groups"]
    assert "--group" not in arguments
    assert "--no-hashes" not in arguments
    assert "--prune" not in arguments
    exported = subprocess.run(  # noqa: S603 - fixed arguments
        ["uv", *arguments],  # noqa: S607 - uv is what runs the tests
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pinned = package_script.required_distributions(exported)
    assert pinned >= IMPORTED_BY_THE_FUNCTION_APPS
    assert not pinned & package_script.NEVER_PACKAGED
    assert not pinned & LAB_STOP_DISTRIBUTIONS
    assert exported.count("--hash=sha256:") >= len(pinned)
    for name in U1_FUNCTION_APPS:
        assert package_script.export_arguments(app_kind(package_script, name)) == arguments


def test_req_112_lab_stop_requirements_add_its_own_group_and_nothing_else(
    package_script: ModuleType,
) -> None:
    """REQ-112.2, REQ-131.8: the lab stop job's requirements are the main dependencies and
    its ``labstop`` group, the three Resource Manager clients pinned with their hashes; the
    agent runtime's group stays out. Run on this repository's lock (no network: --frozen)."""
    labstop = app_kind(package_script, "labstop")
    arguments = package_script.export_arguments(labstop)
    assert arguments[:3] == ["export", "--frozen", "--no-default-groups"]
    assert arguments[arguments.index("--group") + 1] == "labstop"
    assert arguments.count("--group") == 1
    assert labstop.root_files == (
        ("function_app.py", "agents/functions/labstop/function_app.py"),
        ("host.json", "agents/functions/labstop/host.json"),
    )
    exported = subprocess.run(  # noqa: S603 - fixed arguments
        ["uv", *arguments],  # noqa: S607 - uv is what runs the tests
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pinned = package_script.required_distributions(exported)
    assert pinned >= IMPORTED_BY_THE_FUNCTION_APPS | LAB_STOP_DISTRIBUTIONS
    assert not pinned & package_script.NEVER_PACKAGED
    assert not pinned & {"mcp", "anthropic", "agent-framework-core", "uvicorn"}
    assert exported.count("--hash=sha256:") >= len(pinned)


@pytest.mark.parametrize("app", FUNCTION_APPS)
def test_req_112_function_app_imports_without_what_its_requirements_leave_out(app: str) -> None:
    """REQ-112.1, REQ-112.2: no function app needs a distribution its requirements leave out.

    In a fresh interpreter where the agent runtime's group cannot be imported,
    and, for u1's four apps, nor can the lab stop job's Resource Manager clients,
    the app's module still imports and declares its functions.
    """
    blocked = BLOCKED_IMPORTS if app == "labstop" else (*BLOCKED_IMPORTS, *LAB_STOP_IMPORTS)
    program = (
        "import importlib, sys\n"
        f"for name in {blocked!r}:\n"
        "    sys.modules[name] = None\n"
        f"module = importlib.import_module('agents.functions.{app}.function_app')\n"
        "print(len(module.app.get_functions()))\n"
    )
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
        [sys.executable, "-c", program], cwd=REPO_ROOT, check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr[-500:]
    assert int(done.stdout.strip().splitlines()[-1]) >= 1


def test_req_112_image_context_holds_a_pinned_dockerfile_the_code_and_hashed_requirements(
    package_script: ModuleType, small_repo: Path, fake_installer: Any, tmp_path: Path
) -> None:
    """REQ-112.1, LC6, LC19: each image's build context is reproducible, pinned and not root.

    The hosted agent's and the read server's contexts each hold a Dockerfile,
    requirements.txt and the agents package, in a folder named after the source
    hash, which an earlier build of the same kind is replaced by. The Dockerfile
    starts from the base image pinned by digest, installs the requirements as
    binary wheels only, each hash required and nothing else, runs as a user
    that is not root, and starts the one module on its port. A context whose
    module is missing, or whose requirements name an AWS-only distribution, is
    not built.
    """
    out = tmp_path / "out"
    session_kind, read_server_kind = (app_kind(package_script, name) for name in IMAGES)
    assert (session_kind.module, session_kind.port) == ("agents.session.main", 8088)
    assert (read_server_kind.module, read_server_kind.port) == ("agents.read_server.server", 8080)

    session = package_script.build_package(small_repo, out, session_kind, fake_installer)
    again = package_script.build_package(
        small_repo, tmp_path / "again", session_kind, fake_installer
    )
    read_server = package_script.build_package(small_repo, out, read_server_kind, fake_installer)

    assert session.manifest == again.manifest
    assert session.path == out / f"session-{session.source_hash}"
    files = sorted(
        path.relative_to(session.path).as_posix()
        for path in session.path.rglob("*")
        if path.is_file()
    )
    assert files == sorted(["Dockerfile", "requirements.txt", *AGENTS_FILES])
    assert (session.path / "requirements.txt").read_text() == fake_installer.exported
    assert {(session.path / name).stat().st_mode & 0o777 for name in files} == {0o644}
    dockerfile = (session.path / "Dockerfile").read_text().splitlines()
    assert dockerfile[1:] == [
        f"FROM {package_script.BASE_IMAGE}",
        "ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1",
        "WORKDIR /app",
        "COPY requirements.txt .",
        "RUN python -m venv /venv && /venv/bin/pip install --no-cache-dir --no-deps "
        "--require-hashes --only-binary=:all: -r requirements.txt",
        "COPY agents ./agents",
        "USER 65532",
        "EXPOSE 8088",
        'CMD ["/venv/bin/python", "-m", "agents.session.main"]',
    ]
    assert package_script.BASE_IMAGE.startswith("python:3.12-slim@sha256:")
    assert len(package_script.BASE_IMAGE.rsplit(":", 1)[1]) == 64
    read_server_docker = (read_server.path / "Dockerfile").read_text()
    assert "EXPOSE 8080\n" in read_server_docker
    assert 'CMD ["/venv/bin/python", "-m", "agents.read_server.server"]' in read_server_docker
    assert session.manifest == "".join(
        f"{sha256((session.path / name).read_bytes())}  {name}\n" for name in files
    )

    (small_repo / "agents" / "intake" / "webhook.py").write_text("def handle(b):\n    return 1\n")
    newer = package_script.build_package(small_repo, out, session_kind, fake_installer)
    assert kinds_in(out) == ["read-server", "session"]
    assert sorted(path.name for path in out.iterdir() if path.name.startswith("session-")) == [
        f"session-{newer.source_hash}",
        f"session-{newer.source_hash}.manifest.txt",
    ]

    fake_installer.exported = "aws-opentelemetry-distro==0.22.0 \\\n    --hash=sha256:04\n"
    with pytest.raises(package_script.PackageError, match="names aws-opentelemetry-distro"):
        package_script.build_package(small_repo, tmp_path / "x", session_kind, fake_installer)
    fake_installer.exported = "pkg-a==1.0\n"
    (small_repo / "agents" / "read_server" / "server.py").unlink()
    with pytest.raises(package_script.PackageError, match=r"agents/read_server/server\.py is miss"):
        package_script.build_package(small_repo, tmp_path / "y", read_server_kind, fake_installer)


@pytest.mark.parametrize("name", IMAGES)
def test_req_112_image_requirements_are_the_lock_with_the_runtime_and_without_aws(
    package_script: ModuleType, name: str
) -> None:
    """REQ-112.1, REQ-107: an image's requirements are the main dependencies and the runtime group.

    Nothing is pruned. Run on this repository's own lock file (no network:
    --frozen), the export pins Agent Framework, the Anthropic SDK, the Responses
    host, mcp and uvicorn, every one with its hash, and no distribution of the
    retired AWS build. In a fresh interpreter, the image's module imports.
    """
    kind = app_kind(package_script, name)
    arguments = package_script.export_arguments(kind)
    assert arguments[arguments.index("--group") + 1] == "runtime"
    assert "--prune" not in arguments

    exported = subprocess.run(  # noqa: S603 - fixed arguments
        ["uv", *arguments],  # noqa: S607 - uv is what runs the tests
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    pinned = package_script.required_distributions(exported)
    assert pinned >= {
        "agent-framework-anthropic",
        "agent-framework-core",
        "anthropic",
        "azure-ai-agentserver-responses",
        "azure-identity",
        "mcp",
        "uvicorn",
    }
    assert not pinned & package_script.NEVER_PACKAGED
    assert exported.count("--hash=sha256:") >= len(pinned)

    program = f"import importlib\nimportlib.import_module({kind.module!r})\n"
    done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
        [sys.executable, "-c", program], cwd=REPO_ROOT, check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr[-500:]
