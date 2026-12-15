"""Tests for path normalisation and the protected set (SD-3).

Both sides of a comparison are normalised the same way, so a protected path is
found in every spelling: relative, absolute, home-relative, in another case,
with ``.`` and ``..``, and through a symbolic link (REQ-001.1).
"""

import os
import unicodedata
from pathlib import Path

import pytest
from sre_guard.model import GuardPolicy, PathPattern, PathScope
from sre_guard.paths import (
    UNKNOWN,
    ProtectedSet,
    absolute,
    cwd_spellings,
    fold,
    mentions,
    named_in_text,
    normalise,
    normalise_pattern,
    pattern_reach,
)


@pytest.fixture
def protected(policy: GuardPolicy, project: Path, home: Path) -> ProtectedSet:
    return ProtectedSet(policy.protected_paths, str(project), str(home))


def test_req_001_fold_ignores_case_and_unicode_form() -> None:
    composed = unicodedata.normalize("NFC", "Café")
    decomposed = unicodedata.normalize("NFD", "CAFÉ")
    assert fold(composed) == fold(decomposed) == "café"


def test_req_001_absolute_expands_home_and_joins_cwd() -> None:
    assert absolute("~", "/work", "/home/example") == "/home/example"
    assert absolute("~/.azure", "/work", "/home/example") == "/home/example/.azure"
    assert absolute("a/b", "/work", "/home/example") == "/work/a/b"
    assert absolute("/etc/hosts", "/work", "/home/example") == "/etc/hosts"
    assert absolute("~other/x", "/work", "/home/example") == "/work/~other/x"
    assert absolute("", "/work", "/home/example") is None
    assert absolute(f"a{UNKNOWN}b", "/work", "/home/example") is None


def test_normalise_finds_every_spelling(project: Path, home: Path) -> None:
    """Relative, absolute, ~, case, '..' and links all give one form (REQ-001.1)."""
    target = normalise(str(project / ".mcp.json"), "/", str(home))
    assert target is not None
    spellings = [
        (".mcp.json", project),
        ("./.MCP.JSON", project),
        ("src/../.mcp.json", project),
        ("../project/.mcp.json", project),
        (".mcp.json", project / "src" / ".."),
        (str(project / "docs" / ".." / ".mcp.json"), Path("/")),
    ]
    for spelling, cwd in spellings:
        assert normalise(spelling, str(cwd), str(home)) == target, spelling


def test_req_001_normalise_follows_links_and_missing_tails(project: Path, home: Path) -> None:
    """A link into a protected folder, or a file that does not exist yet, still resolves."""
    (project / "src" / "link").symlink_to(project / ".github")
    real = normalise(str(project / ".github" / "new.yml"), "/", str(home))
    assert normalise("src/link/new.yml", str(project), str(home)) == real
    assert normalise("~/.azure/missing/file", "/", str(home)) == fold(
        str((home / ".azure").resolve() / "missing" / "file")
    )


@pytest.mark.parametrize(
    ("text", "spelling", "expected"),
    [
        (".github/workflows/ci.yml", ".github", True),
        ("cd ./.github", ".github", True),
        ("--config=.mcp.json", ".mcp.json", True),
        ("'~/.azure/x'", ".azure", True),
        ("my.github.io", ".github", False),
        (".mcp.json.bak", ".mcp.json", False),
        ("tools/ci-old/x", "tools/ci", False),
        ("tools_ci", "tools/ci", False),
        ("a .mcp.json", ".mcp.json", True),
        ("x.mcp.json then .mcp.json", ".mcp.json", True),
    ],
)
def test_mentions_needs_a_whole_path(text: str, spelling: str, expected: bool) -> None:
    """A spelling counts only with no name character on either side (REQ-002.1)."""
    assert mentions(text, spelling) is expected


def test_protected_set_contains_folders_and_files(protected: ProtectedSet, project: Path) -> None:
    """A folder protects all under it; a file only itself (REQ-001.1)."""
    github = normalise(".github/workflows/ci.yml", str(project), "/")
    mcp = normalise(".mcp.json", str(project), "/")
    near = normalise(".mcp.json.bak", str(project), "/")
    assert github is not None
    assert mcp is not None
    assert near is not None
    found = protected.containing(github)
    assert found is not None
    assert found.pattern.pattern == ".github/"
    found = protected.containing(mcp)
    assert found is not None
    assert found.pattern.pattern == ".mcp.json"
    assert protected.containing(near) is None
    assert protected.containing(str(project).casefold()) is None


def test_protected_set_reports_ancestors(protected: ProtectedSet, project: Path) -> None:
    """A folder above a protected path is found as its ancestor (REQ-002.1)."""
    tools = normalise("tools", str(project), "/")
    assert tools is not None
    hooks = next(root for root in protected.roots if root.pattern.pattern == "tools/claude-hooks/")
    assert hooks.is_below(tools)
    assert not hooks.contains(tools)
    assert hooks.is_below("/")


def test_select_splits_credential_stores(protected: ProtectedSet) -> None:
    """The credential stores are the five of BR1.5, SSH's, uv's and Claude Code's (REQ-002.1)."""
    stores = {root.pattern.pattern for root in protected.select(credential_stores=True)}
    assert stores == {
        "~/.azure/",
        "~/.config/sre-lab-agent/",
        "~/.aws/credentials",
        "~/.aws/sso/cache/",
        "~/.config/gh/",
        "~/.ssh/",
        "~/.local/share/uv/credentials/",
        "~/.claude/.credentials.json",
    }
    others = protected.select(credential_stores=False)
    assert len(others) + len(stores) == len(protected.roots)


def test_req_001_spellings_cover_body_and_absolute(protected: ProtectedSet, home: Path) -> None:
    azure = next(root for root in protected.roots if root.pattern.pattern == "~/.azure/")
    assert ".azure" in azure.spellings
    assert fold(str((home / ".azure").resolve())) in azure.spellings
    uv = next(root for root in protected.roots if root.pattern.pattern == "/opt/homebrew/bin/uv")
    assert "/opt/homebrew/bin/uv" in uv.spellings
    assert "opt/homebrew/bin/uv" not in uv.spellings


def test_req_002_named_in_text_with_relative_spellings(
    protected: ProtectedSet, project: Path
) -> None:
    """From docs/evidence, the audit log's file name alone names it."""
    evidence = project / "docs" / "evidence"
    relative = cwd_spellings(protected.roots, [str(evidence)])
    assert any(spelling == "hook-audit.jsonl" for _, spelling in relative)
    found = named_in_text("open('hook-audit.jsonl', 'a')", protected.roots, relative)
    assert found is not None
    assert found.pattern.pattern == "docs/evidence/hook-audit.jsonl"
    assert named_in_text("open('hook-audit.jsonl', 'a')", protected.roots) is None
    assert named_in_text("plain words", protected.roots, relative) is None


def _pattern(protected: ProtectedSet, name: str) -> PathPattern:
    return next(root.pattern for root in protected.roots if root.pattern.pattern == name)


@pytest.mark.parametrize(
    ("glob", "name", "expected"),
    [
        ("{project}/.mcp.*", ".mcp.json", "names"),
        ("{project}/.mc?.json", ".mcp.json", "names"),
        ("{project}/.git*/config", ".git/", "names"),
        ("{project}/.git*", ".git/", "names"),
        ("{project}/.cl*/hooks/x.ts", ".claude/", "names"),
        ("{project}/.github/w*/ci.yml", ".github/", "names"),
        ("{project}/to*", "tools/ci/", "ancestor"),
        ("{project}/*.md", ".mcp.json", ""),
        ("{project}/src/*", ".mcp.json", ""),
        ("{project}/**/x", "tools/ci/", "names"),
        ("{project}/src/**/x", "tools/ci/", ""),
        ("{home}/.az*/x", "~/.azure/", "names"),
        ("{home}/.aws/cred*", "~/.aws/credentials", "names"),
        ("{home}/.aws/credentials/*", "~/.aws/credentials", ""),
    ],
)
def test_req_002_pattern_reach(
    protected: ProtectedSet, project: Path, home: Path, glob: str, name: str, expected: str
) -> None:
    """A glob that could match a protected path names it, even before the file exists."""
    pattern = normalise_pattern(glob.format(project=project, home=home))
    root = next(root for root in protected.roots if root.pattern.pattern == name)
    assert pattern_reach(pattern, root) == expected
    assert _pattern(protected, name).pattern == name


def test_req_002_normalise_pattern_resolves_the_fixed_folders(project: Path) -> None:
    (project / "src" / "link").symlink_to(project / ".github")
    pattern = normalise_pattern(f"{project}/src/link/*.yml")
    assert pattern == fold(f"{(project / '.github').resolve()}/*.yml")
    assert normalise_pattern(f"{project}/README.md") == fold(str((project / "README.md").resolve()))


def test_req_001_project_and_absolute_scopes_resolve(project: Path, home: Path) -> None:
    patterns = (
        PathPattern("src/", PathScope.PROJECT),
        PathPattern("/opt/homebrew/bin/uv", PathScope.ABSOLUTE),
    )
    built = ProtectedSet(patterns, str(project), str(home))
    assert built.roots[0].path == fold(str((project / "src").resolve()))
    # On a Mac with Homebrew the link resolves into the Cellar; elsewhere it stays as written.
    assert built.roots[1].path == fold(os.path.realpath("/opt/homebrew/bin/uv"))
    assert "/opt/homebrew/bin/uv" in built.roots[1].spellings
