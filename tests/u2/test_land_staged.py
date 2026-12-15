"""Tests for tools/claude-hooks/land-staged.sh, the staging flow's script (plan Step 50, SD-13).

Each test builds a temporary Git repository with a commit on ``main`` and a pull
request's branch that holds staged files under ``guardrail-staging/``, then runs
the repository's script in it. Git reads no configuration of yours: the home is
temporary and the system file is off. Every name and file content is made up.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.u2.support import GUARD_DIR

SCRIPT = GUARD_DIR / "land-staged.sh"
STAGING = "guardrail-staging"
CHANGE = {"tools/ci/check.py": "NEW = 2\n"}
"""One staged change to a file that exists."""


def _git() -> str:
    git = shutil.which("git")
    assert git is not None
    return git


def _git_env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": f"{Path(_git()).parent}:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Example Author",
        "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": "Example Author",
        "GIT_COMMITTER_EMAIL": "author@example.invalid",
    }


class Repo:
    """A temporary repository on a pull request's branch, with files staged."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.env = _git_env(self.home)
        self.root = tmp_path / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("README.md", "example readme\n")
        self.write("tools/ci/check.py", "OLD = 1\n")
        self.commit("first")
        self.git("checkout", "-q", "-b", "feat/example-change")

    def git(self, *args: str) -> str:
        done = subprocess.run(  # noqa: S603 - git with the test's own arguments
            [_git(), *args],
            capture_output=True,
            text=True,
            cwd=self.root,
            env=self.env,
            timeout=30,
            check=True,
        )
        return done.stdout

    def write(self, relative: str, text: str, mode: int = 0o644) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
        path.chmod(mode)
        return path

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def stage(self, files: dict[str, str]) -> None:
        """Commit files under the staging folder, each at the path it will land at."""
        for relative, text in files.items():
            self.write(f"{STAGING}/{relative}", text)
        self.commit("stage")

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").strip()

    def run(
        self, *args: str, extra: dict[str, str] | None = None, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - the script with the test's own arguments
            ["/bin/bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            cwd=cwd or self.root,
            env={**self.env, **(extra or {})},
            timeout=30,
            check=False,
        )


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def _refused(repo: Repo, done: subprocess.CompletedProcess[str], message: str, head: str) -> None:
    """The script stopped with its one line, and changed nothing at all."""
    assert done.returncode == 1, done.stdout + done.stderr
    assert f"land-staged: {message}" in done.stderr
    assert repo.head() == head
    assert repo.git("status", "--porcelain", "--untracked-files=all") == ""


def test_req_007_4_staged_files_land_in_place_and_nothing_is_committed(repo: Repo) -> None:
    """Each staged file lands at its path, the folder goes, Git's index holds the change,
    and nothing is committed (REQ-007.4, W12 step 3).
    """
    repo.stage({"tools/ci/check.py": "NEW = 2\n", ".github/CODEOWNERS": "* @example-owner\n"})
    repo.write(f"{STAGING}/tools/claude-hooks/new tool.sh", "#!/bin/sh\nexit 0\n", mode=0o755)
    repo.commit("stage a script")
    head = repo.head()
    done = repo.run()
    assert done.returncode == 0, done.stderr
    assert "landed 3 file(s); nothing is committed" in done.stdout
    assert "git diff --cached" in done.stdout
    assert repo.head() == head
    assert (repo.root / "tools/ci/check.py").read_text("utf-8") == "NEW = 2\n"
    assert (repo.root / ".github/CODEOWNERS").read_text("utf-8") == "* @example-owner\n"
    assert os.access(repo.root / "tools/claude-hooks/new tool.sh", os.X_OK)
    assert not (repo.root / STAGING).exists()
    fields = repo.git("diff", "--cached", "--name-status", "--no-renames", "-z").split("\0")
    changes = set(zip(fields[0:-1:2], fields[1::2], strict=True))
    assert changes == {
        ("A", ".github/CODEOWNERS"),
        ("A", "tools/claude-hooks/new tool.sh"),
        ("M", "tools/ci/check.py"),
        ("D", f"{STAGING}/.github/CODEOWNERS"),
        ("D", f"{STAGING}/tools/claude-hooks/new tool.sh"),
        ("D", f"{STAGING}/tools/ci/check.py"),
    }
    assert repo.git("status", "--porcelain", "--untracked-files=all").strip() != ""


INSIDE_CLAUDE_CODE = "land-staged: this runs from your own terminal, not inside Claude Code\n"


@pytest.mark.parametrize("value", ["1", "example"])
def test_req_007_4_inside_claude_code_it_refuses(repo: Repo, value: str) -> None:
    """It is the owner's tool: with CLAUDECODE set it lands nothing, and says so in one
    line, so the agent cannot use it to write a protected path (REQ-007.4).
    """
    repo.stage({"tools/claude-hooks/guard-policy.toml": "# changed\n"})
    head = repo.head()
    done = repo.run(extra={"CLAUDECODE": value})
    _refused(repo, done, "this runs from your own terminal, not inside Claude Code", head)
    assert (done.stdout, done.stderr) == ("", INSIDE_CLAUDE_CODE)
    assert (repo.root / STAGING / "tools/claude-hooks/guard-policy.toml").is_file()
    assert not (repo.root / "tools/claude-hooks/guard-policy.toml").exists()


def test_req_007_4_inside_claude_code_it_refuses_before_any_other_check(repo: Repo) -> None:
    """The refusal comes first, with arguments given and outside a checkout (REQ-007.4)."""
    for done in (
        repo.run("--force", extra={"CLAUDECODE": "1"}),
        repo.run(extra={"CLAUDECODE": "1"}, cwd=repo.home),
    ):
        assert done.returncode == 1
        assert (done.stdout, done.stderr) == ("", INSIDE_CLAUDE_CODE)


def test_req_007_4_an_empty_claudecode_is_not_claude_code(repo: Repo) -> None:
    """Claude Code sets CLAUDECODE to 1; an empty value is no session, as in start-claude.sh."""
    repo.stage(CHANGE)
    done = repo.run(extra={"CLAUDECODE": ""})
    assert done.returncode == 0, done.stderr


def test_req_007_4_on_main_it_refuses(repo: Repo) -> None:
    """It runs only on a pull request's branch, never on main."""
    repo.stage(CHANGE)
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--ff-only", "feat/example-change")
    _refused(repo, repo.run(), "this is main", repo.head())


def test_req_007_4_on_a_detached_head_it_refuses(repo: Repo) -> None:
    repo.stage(CHANGE)
    repo.git("checkout", "-q", "--detach")
    _refused(repo, repo.run(), "HEAD is not on a branch", repo.head())


def test_req_007_4_with_nothing_staged_it_stops(repo: Repo) -> None:
    """No staging folder, or one that holds no file, stops it."""
    head = repo.head()
    _refused(repo, repo.run(), "nothing staged: there is no guardrail-staging/ folder", head)
    (repo.root / STAGING / "empty").mkdir(parents=True)
    _refused(repo, repo.run(), "nothing staged: guardrail-staging/ holds no file", head)


def test_req_007_4_with_changes_of_its_own_it_refuses(repo: Repo) -> None:
    """Uncommitted changes stop it, so the change it shows is the staged files alone."""
    repo.stage(CHANGE)
    head = repo.head()
    repo.write("README.md", "edited\n")
    done = repo.run()
    assert done.returncode == 1
    assert "land-staged: the checkout has changes of its own" in done.stderr
    assert repo.head() == head
    assert (repo.root / "tools/ci/check.py").read_text("utf-8") == "OLD = 1\n"
    assert (repo.root / STAGING).is_dir()


def test_req_007_4_a_link_inside_the_staging_folder_is_refused(repo: Repo) -> None:
    """A symbolic link under the staging folder could point anywhere, so nothing lands."""
    outside = repo.tmp / "outside"
    outside.mkdir()
    repo.stage(CHANGE)
    (repo.root / STAGING / "docs").mkdir()
    (repo.root / STAGING / "docs" / "notes.md").symlink_to(outside / "secret.txt")
    repo.commit("stage a link")
    _refused(repo, repo.run(), "the staging folder holds something other than files", repo.head())
    assert (repo.root / "tools/ci/check.py").read_text("utf-8") == "OLD = 1\n"
    assert list(outside.iterdir()) == []


def test_req_007_4_a_staging_folder_that_is_a_link_is_refused(repo: Repo) -> None:
    elsewhere = repo.tmp / "elsewhere"
    (elsewhere / "tools" / "ci").mkdir(parents=True)
    (elsewhere / "tools" / "ci" / "check.py").write_text("NEW = 2\n", "utf-8")
    (repo.root / STAGING).symlink_to(elsewhere, target_is_directory=True)
    repo.commit("stage through a link")
    _refused(repo, repo.run(), "guardrail-staging is a symbolic link", repo.head())


def test_req_007_4_a_link_on_the_way_to_a_target_is_refused(repo: Repo) -> None:
    """A folder in the repository that is a link out of it cannot carry a staged file out."""
    outside = repo.tmp / "outside"
    outside.mkdir()
    (repo.root / "docs").symlink_to(outside, target_is_directory=True)
    repo.commit("a link")
    repo.stage({"docs/notes.md": "example\n", **CHANGE})
    _refused(repo, repo.run(), "a symbolic link stands on the way to docs/notes.md", repo.head())
    assert list(outside.iterdir()) == []
    assert (repo.root / "tools/ci/check.py").read_text("utf-8") == "OLD = 1\n"


def test_req_007_4_a_target_that_is_a_link_is_refused(repo: Repo) -> None:
    outside = repo.tmp / "outside.txt"
    outside.write_text("untouched\n", "utf-8")
    (repo.root / "NOTICE").symlink_to(outside)
    repo.commit("a link")
    repo.stage({"NOTICE": "replaced\n"})
    _refused(repo, repo.run(), "the target is a symbolic link: NOTICE", repo.head())
    assert outside.read_text("utf-8") == "untouched\n"


def test_req_007_4_a_file_where_a_folder_must_be_is_refused(repo: Repo) -> None:
    repo.stage({"README.md/extra": "example\n"})
    _refused(
        repo, repo.run(), "a file stands where a folder must be for README.md/extra", repo.head()
    )


def test_req_007_4_a_target_that_is_a_folder_is_refused(repo: Repo) -> None:
    repo.stage({"tools/ci": "example\n"})
    _refused(repo, repo.run(), "the target is a folder: tools/ci", repo.head())


def test_req_007_4_it_takes_no_arguments(repo: Repo) -> None:
    repo.stage(CHANGE)
    _refused(repo, repo.run("../elsewhere"), "it takes no arguments", repo.head())


def test_req_007_4_outside_a_git_checkout_it_refuses(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    done = subprocess.run(  # noqa: S603 - the script with the test's own paths
        ["/bin/bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        cwd=folder,
        env=_git_env(tmp_path),
        timeout=30,
        check=False,
    )
    assert done.returncode == 1
    assert "land-staged: this is not inside a Git checkout" in done.stderr


ESCAPING = [
    ("../outside.txt", "a staged path leaves its folder"),
    ("docs/../../outside.txt", "a staged path leaves its folder"),
    ("./docs/notes.md", "a staged path leaves its folder"),
    ("docs//notes.md", "a staged path leaves its folder"),
    ("/etc/example", "a staged path is absolute"),
    ("", "a staged file has an empty path"),
    (".git/config", "a staged file would land in a .git folder"),
    ("sub/.GIT/hooks/post-checkout", "a staged file would land in a .git folder"),
    ("Guardrail-Staging/x", "a staged file would land in the staging folder"),
]


@pytest.mark.parametrize(("relative", "message"), ESCAPING, ids=[r or "empty" for r, _ in ESCAPING])
def test_req_007_4_a_path_that_leaves_the_repository_is_refused(
    tmp_path: Path, relative: str, message: str
) -> None:
    """The path check refuses "..", absolute paths, .git and the staging folder itself.

    find never yields such a path from a real folder, so the check is run on its own,
    in bash, with the script sourced (REQ-007.4).
    """
    program = 'source "$1" && ls_check_relative "$2" && echo accepted'
    done = subprocess.run(  # noqa: S603 - bash with the test's own arguments
        ["/bin/bash", "-c", program, "bash", str(SCRIPT), relative],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=_git_env(tmp_path),
        timeout=30,
        check=False,
    )
    assert done.returncode == 1
    assert done.stdout == ""
    assert f"land-staged: {message}" in done.stderr


@pytest.mark.parametrize("relative", [".github/CODEOWNERS", "tools/ci/a b.py", ".gitignore"])
def test_req_007_4_an_ordinary_path_is_accepted(tmp_path: Path, relative: str) -> None:
    program = 'source "$1" && ls_check_relative "$2" && echo accepted'
    done = subprocess.run(  # noqa: S603 - bash with the test's own arguments
        ["/bin/bash", "-c", program, "bash", str(SCRIPT), relative],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=_git_env(tmp_path),
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stdout) == (0, "accepted\n"), done.stderr


def test_req_007_4_the_script_is_executable() -> None:
    assert os.access(SCRIPT, os.X_OK)
