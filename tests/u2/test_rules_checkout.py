"""Tests for the live-checkout rule (REQ-002.1, REQ-014.1).

The project checkout is the guard's own: Claude Code loads its settings and
this guard from it. A command that switches its branch or rewrites its files
from another commit, stash, patch or archive is blocked there; the same
command in a worktree under ``build/`` is allowed. Every case runs through
the judge, in a temporary project and home; ``build/wt-example`` is a
worktree of the project, as ``git worktree add`` makes one.
"""

from pathlib import Path

import pytest
from sre_guard.commands import UnreadableError, command_of
from sre_guard.model import Outcome
from sre_guard.reasons import LIVE_CHECKOUT
from sre_guard.rules_checkout import (
    _cpio_places,
    _ditto_places,
    _patch_places,
    _tar_places,
    _unzip_places,
)
from sre_guard.shell import analyse, walk
from sre_guard.tools import Judge

from tests.u2.support import add_worktree, bash

LIVE_REWRITES = [
    # Every form of the listed git subcommands, in the project checkout
    "git checkout -B example-branch origin/main",
    "git checkout example-branch",
    "git checkout example-branch -- tools",
    "git switch example-branch",
    "git switch -c example-branch",
    "git reset HEAD~1",
    "git reset --soft HEAD~1",
    "git reset --hard origin/main",
    "git merge --ff-only origin/main",
    "git pull",
    "git pull --ff-only",
    "git rebase origin/main",
    "git cherry-pick 0123abc",
    "git revert 0123abc",
    "git am build/scratch/example.patch",
    "git apply build/scratch/example.patch",
    "git apply --stat --apply build/scratch/example.patch",
    "git apply --cached build/scratch/example.patch",
    "git stash",
    "git stash pop",
    "git stash apply 0123abc",
    "git stash push -m example",
    "git restore --source=HEAD~1 -- .",
    "git read-tree -u -m HEAD",
    "git checkout-index -a -f",
    "git clean -fd",
    "git bisect start",
    "git sparse-checkout set src",
    "git submodule update --init",
    "git submodule --quiet update",
    # Global options before the subcommand
    "git -c core.quotepath=off checkout example-branch",
    "git --no-pager checkout example-branch",
    "git -C . checkout example-branch",
    "git -C src switch example-branch",
    "git -C build checkout example-branch",
    "git -C build/scratch checkout example-branch",
    "git -C build/wt-example/../.. checkout example-branch",
    "git -C {project} checkout example-branch",
    # A folder the guard cannot know
    "git -C $DIR checkout example-branch",
    "cd $DIR && git checkout example-branch",
    "git -C build/not-yet-made checkout example-branch",
    # git pointed at the checkout from elsewhere
    "git --work-tree=. -C build/wt-example checkout example-branch",
    "git --work-tree=$DIR -C build/wt-example checkout example-branch",
    "git --git-dir=.git --work-tree=build/wt-example checkout example-branch",
    "GIT_WORK_TREE=. git -C build/wt-example checkout example-branch",
    "git -c core.worktree={project} -C build/wt-example checkout example-branch",
    "git --config-env=core.worktree=WT -C build/wt-example checkout example-branch",
    "git -c alias.x=checkout -C build/wt-example x example-branch",
    "git -C build/wt-example -c 'alias.x=!git -C ../.. checkout main' x",
    "git -c $SETTING -C build/wt-example status",
    "git -c",
    "GIT_DIR=.git make check",
    "export GIT_WORK_TREE=.",
    "export GIT_DIR",
    "declare -x GIT_INDEX_FILE=build/scratch/index",
    # A worktree added or moved inside the project, outside build/
    "git worktree add src/wt-example origin/main",
    "git worktree add -b fix/x ./example origin/main",
    "git worktree add --detach .github/example",
    "git worktree move build/wt-example tools/example",
    "git -C build/wt-example worktree add ../../example",
    "git -C $DIR worktree add build/wt-other",
    # A patch or an archive unpacked into the checkout, or into a protected place
    "patch -p1 < build/scratch/example.diff",
    "patch -p1 -d . < build/scratch/example.diff",
    "patch -p1 --directory=tools < build/scratch/example.diff",
    "patch -p1 -dsrc < build/scratch/example.diff",
    "patch -p1 -d '' < build/scratch/example.diff",
    "cd build/wt-example && patch -p1 < ../scratch/example.diff",
    "tar -xzf build/scratch/example.tar.gz",
    "tar xzf build/scratch/example.tar.gz",
    "tar --extract --file build/scratch/example.tar",
    "tar -xf build/scratch/example.tar -C .",
    "tar -xf build/scratch/example.tar --directory=.claude",
    "tar -xf build/scratch/example.tar -C build -C ..",
    "tar -x -f build/scratch/example.tar -Csrc",
    "bsdtar -xf build/scratch/example.tar",
    "unzip build/scratch/example.zip",
    "unzip -o build/scratch/example.zip -d .",
    "unzip -q build/scratch/example.zip -d{home}/.claude",
    "ditto -x -k build/scratch/example.zip .",
    "ditto -xk build/scratch/example.zip {home}/.claude/skills",
    "cpio -idv < build/scratch/example.cpio",
    "cpio -i -D tools < build/scratch/example.cpio",
    "cpio --extract --directory=src < build/scratch/example.cpio",
    "find build/scratch/x | cpio -pdm .",
    "cd $DIR && tar -xf {project}/build/scratch/example.tar",
]

UNREADABLE = [
    "git $SUBCOMMAND",
    "tar -xCf build/x build/scratch/example.tar",
    "tar -xPf build/scratch/example.tar -C build/scratch",
    "tar -xf build/scratch/example.tar --absolute-names -C build/scratch",
    "tar -xf build/scratch/example.tar -C",
    "unzip build/scratch/example.zip -d",
    "ditto -x",
    "cpio -p < build/scratch/list",
    "cpio -i -D",
    "patch -p1 -d",
    "git worktree add build/wt-$NAME",
    "git worktree add $DIR",
]

ALLOWED = [
    # Reads in the project checkout
    "git status",
    "git log --oneline -5",
    "git diff origin/main",
    "git show HEAD",
    "git stash list",
    "git stash show -p",
    "git apply --check build/scratch/example.patch",
    "git apply --stat build/scratch/example.patch",
    "git apply --numstat --summary build/scratch/example.patch",
    "git submodule status",
    "git worktree list",
    "git worktree remove --force build/wt-example",
    "git worktree prune",
    "git fetch origin",
    "git add . && git commit -m example",
    "git branch -a",
    "git -C $DIR status",
    "git --version",
    "git",
    "GIT_PAGER=cat git log",
    "git -c core.quotepath=off -C build/wt-example checkout example-branch",
    "git --config-env=user.name=NAME log",
    "export PATH",
    "unset GIT_DIR",
    # Branch work in a worktree under build/
    "git -C build/wt-example checkout -B example-branch origin/main",
    "git -C build/wt-example reset --soft HEAD~1",
    "git -C build/wt-example merge --ff-only origin/main",
    "git -C build/wt-example pull --ff-only",
    "git -C build/wt-example rebase origin/main",
    "git -C build/wt-example cherry-pick 0123abc",
    "git -C build/wt-example stash pop",
    "git -C build/wt-example restore --source=HEAD~1 -- src",
    "git -C build/wt-example/src checkout example-branch",
    "git -C build/wt-example/not-yet-made switch example-branch",
    "git -C {project}/build/wt-example switch example-branch",
    "git -C build/wt-example -C src switch example-branch",
    "git -C '' -C build/wt-example switch example-branch",
    "git worktree add -q -b fix/REQ-001-example build/wt-other origin/main",
    "git worktree add --lock --reason example build/wt-other",
    "git worktree add build/wt-other -- origin/main",
    "git worktree move build/wt-example build/wt-moved",
    "git worktree add {home}/code/wt-elsewhere",
    "git worktree add",
    "git worktree move build/wt-example",
    # Patches and archives unpacked under build/ or outside the project
    "patch -p1 -d build/wt-example < build/scratch/example.diff",
    "patch --dry-run -p1 -d build/wt-example < build/scratch/example.diff",
    "tar -xzf build/scratch/example.tar.gz -C build/scratch/example",
    "tar -xf build/scratch/example.tar --directory build/scratch/example",
    "tar -czf build/scratch/example.tar.gz src",
    "tar -tf build/scratch/example.tar",
    "tar -xOf build/scratch/example.tar example.txt",
    "tar --extract --to-stdout -f build/scratch/example.tar",
    "tar -cPf build/scratch/example.tar build/scratch/x",
    "tar cf build/scratch/example.tar src",
    "bsdtar -xf build/scratch/example.tar -C build/scratch/example",
    "unzip -l build/scratch/example.zip",
    "unzip -t build/scratch/example.zip",
    "unzip -p build/scratch/example.zip example.txt",
    "unzip -o build/scratch/example.zip -d build/scratch/example",
    "unzip build/scratch/example.zip -d {home}/Downloads/example",
    "ditto -x -k build/scratch/example.zip build/scratch/example",
    "ditto -c -k src build/scratch/example.zip",
    "cpio -idv -D build/scratch/example < build/scratch/example.cpio",
    "cpio -t < build/scratch/example.cpio",
    "find src | cpio -o > build/scratch/example.cpio",
    "find src | cpio -pdm build/scratch/copy",
]


def _fill(template: str, project: Path, home: Path) -> str:
    return template.replace("{project}", str(project)).replace("{home}", str(home))


def _rewrites(judge: Judge, command: str, cwd: Path) -> bool:
    """Return the live-checkout rule's own verdict over every segment of ``command``.

    The judge's other rules may block a case first (a protected path named,
    say), so the rule is also asked on its own.
    """
    segments = analyse(
        command, cwd=str(cwd), home=judge.home, env=judge.env, limits=judge.policy.limits
    )
    return any(judge.checkout.check(command_of(segment)) for segment in walk(segments))


@pytest.fixture
def worktree(project: Path) -> Path:
    return add_worktree(project, "wt-example")


@pytest.mark.parametrize("template", LIVE_REWRITES)
def test_req_002_1_rewrites_of_the_live_checkout_are_blocked(
    judge: Judge, project: Path, home: Path, worktree: Path, template: str
) -> None:
    """A command that rewrites the project checkout, or unpacks into it or a protected
    place, is blocked, also when the folder cannot be known (REQ-002.1, REQ-014.1)."""
    command = _fill(template, project, home)
    assert _rewrites(judge, command, project)
    assert judge.judge(bash(command, project)).outcome is Outcome.BLOCK


@pytest.mark.parametrize("template", UNREADABLE)
def test_req_002_1_an_unknown_place_is_unreadable(
    judge: Judge, project: Path, home: Path, worktree: Path, template: str
) -> None:
    """A folder, bundle or word the guard cannot read where it decides is blocked
    (REQ-002.1)."""
    command = _fill(template, project, home)
    with pytest.raises(UnreadableError):
        _rewrites(judge, command, project)
    assert judge.judge(bash(command, project)).outcome is Outcome.BLOCK


@pytest.mark.parametrize("template", ALLOWED)
def test_req_002_1_reads_and_branch_work_in_a_worktree_are_allowed(
    judge: Judge, project: Path, home: Path, worktree: Path, template: str
) -> None:
    """Reads of the checkout, and branch work, patches and archives under build/ or
    outside the project, go ahead (REQ-002.1)."""
    command = _fill(template, project, home)
    assert not _rewrites(judge, command, project)
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, decision.rule


def test_req_002_1_live_checkout_is_its_own_rule(
    judge: Judge, project: Path, worktree: Path
) -> None:
    """A rewrite that names no protected path is blocked as live-checkout (REQ-002.1)."""
    for command in (
        "git checkout -B example-branch origin/main",
        "git stash pop",
        "patch -p1 < build/scratch/example.diff",
        "tar -xzf build/scratch/example.tar.gz",
        "git worktree add src/wt-example",
        "export GIT_WORK_TREE=src",
    ):
        assert judge.judge(bash(command, project)).rule == LIVE_CHECKOUT, command


def test_req_002_1_the_session_s_own_folder_decides(
    judge: Judge, project: Path, worktree: Path
) -> None:
    """The working folder the session runs in decides: the project checkout blocks, a
    worktree under build/ allows (REQ-002.1, REQ-014.1)."""
    command = "git checkout -B example-branch origin/main"
    assert judge.judge(bash(command, project)).rule == LIVE_CHECKOUT
    assert judge.judge(bash(command, project / "src")).rule == LIVE_CHECKOUT
    assert judge.judge(bash(command, worktree)).outcome is Outcome.ALLOW
    assert judge.judge(bash("git reset --hard HEAD~1", worktree)).rule == "git-remote-write"


def test_req_002_1_a_repository_of_its_own_under_build_is_allowed(
    judge: Judge, project: Path
) -> None:
    """A repository cloned under build/ works on itself, unless its settings move its
    working tree; a .git folder that is no repository is passed over (REQ-002.1)."""
    own = project / "build" / "scratch" / "repo"
    (own / ".git" / "objects").mkdir(parents=True)
    (own / ".git" / "HEAD").write_text("ref: refs/heads/main\n", "utf-8")
    (own / ".git" / "config").write_text("[core]\n\tbare = false\n", "utf-8")
    assert judge.judge(bash("git -C build/scratch/repo checkout main", project)).outcome is (
        Outcome.ALLOW
    )
    (own / ".git" / "config").write_text("[core]\n\tworktree = ../../..\n", "utf-8")
    assert judge.judge(bash("git -C build/scratch/repo checkout main", project)).rule == (
        LIVE_CHECKOUT
    )
    empty = project / "build" / "scratch" / "empty"
    (empty / ".git").mkdir(parents=True)
    assert judge.judge(bash("git -C build/scratch/empty checkout main", project)).rule == (
        LIVE_CHECKOUT
    )


def test_req_002_1_a_worktree_file_that_points_elsewhere(judge: Judge, project: Path) -> None:
    """A .git file under build/ that points into the checkout's own .git, or is not a
    gitdir line, works on the checkout; one that points to a repository of its own does
    not (REQ-002.1)."""
    folder = project / "build" / "wt-odd"
    folder.mkdir(parents=True)
    command = "git -C build/wt-odd switch main"
    (folder / ".git").write_text(f"gitdir: {project / '.git'}\n", "utf-8")
    assert judge.judge(bash(command, project)).rule == LIVE_CHECKOUT
    (folder / ".git").write_text("example\n", "utf-8")
    assert judge.judge(bash(command, project)).rule == LIVE_CHECKOUT
    (folder / ".git").write_text("", "utf-8")
    assert judge.judge(bash(command, project)).rule == LIVE_CHECKOUT
    other = project / "build" / "scratch" / "other.git"
    other.mkdir(parents=True)
    (other / "commondir").write_text("../shared\n", "utf-8")
    (folder / ".git").write_text(f"gitdir: {other}\n", "utf-8")
    assert judge.judge(bash(command, project)).outcome is Outcome.ALLOW
    (project / "build" / "scratch" / "shared").mkdir()
    (project / "build" / "scratch" / "shared" / "config").write_text(
        "[core]\n\tworktree = ../..\n", "utf-8"
    )
    assert judge.judge(bash(command, project)).rule == LIVE_CHECKOUT


def test_req_002_1_an_unreadable_worktree_setting_blocks(judge: Judge, project: Path) -> None:
    """A repository whose settings cannot be read may move its working tree (REQ-002.1)."""
    own = project / "build" / "scratch" / "repo"
    (own / ".git" / "objects").mkdir(parents=True)
    (own / ".git" / "HEAD").write_text("ref: refs/heads/main\n", "utf-8")
    (own / ".git" / "config").mkdir()
    assert judge.judge(bash("git -C build/scratch/repo checkout main", project)).rule == (
        LIVE_CHECKOUT
    )


def test_req_002_1_a_worktree_marker_that_cannot_be_read_blocks(
    judge: Judge, project: Path
) -> None:
    """A .git under build/ that is neither a folder nor a readable file blocks (REQ-002.1)."""
    folder = project / "build" / "wt-odd"
    folder.mkdir(parents=True)
    (folder / ".git").symlink_to(folder / "missing")
    assert judge.judge(bash("git -C build/wt-odd switch main", project)).rule == LIVE_CHECKOUT


def test_req_002_1_a_folder_outside_the_project_is_not_the_live_checkout(
    judge: Judge, project: Path, home: Path
) -> None:
    """git working in a folder outside the project does not touch its checkout (REQ-002.1)."""
    other = home / "code" / "other"
    other.mkdir(parents=True)
    assert judge.judge(bash(f"git -C {other} checkout main", project)).outcome is Outcome.ALLOW


def test_req_002_1_place_readers() -> None:
    """Each archive tool's destination is read from its own flags (REQ-002.1)."""
    assert _patch_places(["-p1", "-d", "a", "--directory=b", "-dc"]) == ["a", "b", "c"]
    assert _patch_places(["--dry-run", "-p1"]) == []
    assert _tar_places(["-xf", "x.tar", "-C", "a", "--cd=b"]) == ["a", "b"]
    assert _tar_places(["-cf", "x.tar", "src"]) is None
    assert _tar_places(["--get", "-f", "x.tar"]) == []
    assert _tar_places(["-x", "--to-command=cat"]) is None
    assert _unzip_places(["x.zip", "-d", "a", "-d", "b"]) == ["b"]
    assert _unzip_places(["-Z", "x.zip"]) is None
    assert _unzip_places(["-", "x.zip"]) == []
    assert _ditto_places(["-c", "src", "dst"]) is None
    assert _ditto_places(["-x", "--arch", "arm64", "x.zip", "--", "dst"]) == ["dst"]
    assert _cpio_places(["-o"]) is None
    assert _cpio_places(["-i", "--directory", "a"]) == ["a"]
    assert _cpio_places(["--pass-through", "-H", "newc", "dst"]) == ["dst"]
    with pytest.raises(UnreadableError):
        _tar_places(["-x", "--directory"])
    with pytest.raises(UnreadableError):
        _cpio_places(["-i", "--directory"])
