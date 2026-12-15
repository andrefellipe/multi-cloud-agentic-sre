"""Tests for tools/ci/gate_paths.py, the guardrail-paths check (plan Step 31).

``main``'s checkout is a small tree under ``tmp_path`` with the repository's own
guard policy in it. GitHub is the fake of ``gate_fakes.py``. The cases are those of
REQ-007.1: the owner's label passes; the agent's label, no label and a label taken
off all fail; and a list that may be cut is never judged.
"""

from pathlib import Path
from typing import Any

import gate_paths
import pytest
from gate_github import CheckStatus, GateError, PullRequestFacts

from tests.u2.gate_fakes import (
    AGENT,
    HEAD,
    INJECTION,
    LABEL,
    NEWER_HEAD,
    NUMBER,
    OWNER,
    FakeGitHub,
    changed,
    comment,
    environ,
    label_event,
)
from tests.u2.support import PROJECT_FILES, REPO_ROOT, make_tree

GUARD_FILE = "tools/claude-hooks/guard.py"


@pytest.fixture
def base(tmp_path: Path, policy_text: str) -> Path:
    """``main``'s checkout, as the gate's job has it."""
    root = make_tree(tmp_path / "checkout", PROJECT_FILES)
    (root / gate_paths.POLICY).write_text(policy_text, encoding="utf-8")
    return root


def judge(fake: FakeGitHub, root: Path) -> tuple[CheckStatus, str]:
    """Run the check against the fake, and return its status and its printed lines."""
    outcome = gate_paths.judge(environ(), fake, root)
    return outcome.status, "\n".join(outcome.lines())


def labelled(*events: dict[str, Any], **parts: Any) -> FakeGitHub:
    """A pull request that changes the guard and carries the label, with these events."""
    return FakeGitHub(
        files=[changed(GUARD_FILE)], labels=[LABEL], timeline=[comment(), *events], **parts
    )


# Protected paths -----------------------------------------------------------------


@pytest.mark.parametrize(
    "names",
    [
        ["docs/notes.md"],
        ["docs/runbooks/notes.md", "infra/azure/permanent/main.tf", "src/app.py"],
        ["docs/.github/notes.md", "tools/cicd/x.py", "tools/claude-hooks-old/guard.py"],
        ["~/.claude/settings.json", ".claude.md", "docs/claude/settings.json"],
    ],
)
def test_no_protected_path_passes_without_a_label(names: list[str], base: Path) -> None:
    """REQ-007.1: a pull request that leaves the protected paths alone needs no label."""
    status, text = judge(FakeGitHub(files=[changed(name) for name in names]), base)
    assert status is CheckStatus.PASS
    assert text == "guardrail-paths: pass: no protected path changes"


@pytest.mark.parametrize(
    ("name", "pattern"),
    [
        (".mcp.json", ".mcp.json"),
        (".claude/settings.json", ".claude/"),
        (".claude/skills/aidlc/SKILL.md", ".claude/"),
        (".claude/hooks/aidlc-audit.ts", ".claude/"),
        (".github/workflows/guardrail-gate.yml", ".github/"),
        (GUARD_FILE, "tools/claude-hooks/"),
        ("tools/ci/gate_paths.py", "tools/ci/"),
        ("docs/evidence/hook-audit.jsonl", "docs/evidence/hook-audit.jsonl"),
        ("infra/azure/permanent/coding_agent_role.tf", "coding_agent_role.tf"),
        (".GitHub/Workflows/new.yml", ".github/"),
        ("TOOLS/CI/NEW.PY", "tools/ci/"),
        ("tools", "tools/ci/"),
        (".claude", ".claude/"),
        ("tools/ci", "tools/ci/"),
    ],
)
def test_a_protected_change_without_the_label_fails(name: str, pattern: str, base: Path) -> None:
    """REQ-007.1: any spelling of a protected path, or a folder above it, needs the label."""
    status, text = judge(FakeGitHub(files=[changed("docs/notes.md"), changed(name)]), base)
    assert status is CheckStatus.FAIL
    assert f"{pattern} is protected and changes" in text
    assert "label is not on the pull request" in text


def test_every_protected_path_touched_is_named(base: Path) -> None:
    """REQ-007.1: the result names each protected path once, by the policy's pattern."""
    files = [changed(GUARD_FILE), changed("tools/ci/a.py"), changed("tools/ci/b.py")]
    _, text = judge(FakeGitHub(files=files), base)
    assert len(text.splitlines()) == 2
    assert "tools/claude-hooks/ is protected" in text
    assert "tools/ci/ is protected" in text


@pytest.mark.parametrize(
    "entry",
    [
        changed("docs/guard.py", "renamed", GUARD_FILE),
        changed(GUARD_FILE, "renamed", "docs/guard.py"),
        changed(GUARD_FILE, "removed"),
        changed(GUARD_FILE, "added"),
        changed("docs/guard.py", "copied", GUARD_FILE),
    ],
    ids=["moved out", "moved in", "deleted", "added", "copied"],
)
def test_both_names_count_whatever_the_status(entry: dict[str, Any], base: Path) -> None:
    """REQ-007.1: moving a guard file away, or deleting it, needs the label too."""
    status, text = judge(FakeGitHub(files=[entry]), base)
    assert status is CheckStatus.FAIL
    assert "tools/claude-hooks/ is protected" in text


def test_a_link_to_a_protected_path_counts(base: Path) -> None:
    """REQ-007.1: where main keeps a protected file behind a link, its target is protected."""
    (base / ".mcp.json").unlink()
    (base / ".mcp.json").symlink_to("docs/servers.json")
    for name in (".mcp.json", "docs/servers.json"):
        assert judge(FakeGitHub(files=[changed(name)]), base)[0] is CheckStatus.FAIL


def test_a_protected_file_on_a_later_page_counts(base: Path) -> None:
    """REQ-007.1: the 201st file is checked like the first."""
    files = [*[changed(f"docs/{index}.md") for index in range(200)], changed(GUARD_FILE)]
    assert judge(FakeGitHub(files=files), base)[0] is CheckStatus.FAIL


# The owner's label ---------------------------------------------------------------


def test_the_owners_label_passes(base: Path) -> None:
    """REQ-007.1: a protected change passes with the label the repository owner added."""
    status, text = judge(labelled(label_event(OWNER)), base)
    assert status is CheckStatus.PASS
    assert text.endswith("the repository owner's guardrail-change label covers tools/claude-hooks/")


@pytest.mark.parametrize(
    "events",
    [
        [label_event(AGENT, 1)],
        [label_event(None, 1)],
        [label_event(OWNER, 1), label_event(AGENT, 3)],
        [
            label_event(OWNER, 1),
            label_event(AGENT, 2, action="unlabeled"),
            label_event(AGENT, 3),
        ],
        [label_event(AGENT, 3), label_event(OWNER, 1)],
    ],
    ids=["agent", "nobody", "agent after owner", "agent put it back", "newest listed first"],
)
def test_a_label_someone_else_added_last_fails(events: list[dict[str, Any]], base: Path) -> None:
    """REQ-007.1: only the newest labeled event counts, and it must be the owner's."""
    status, text = judge(labelled(*events), base)
    assert status is CheckStatus.FAIL
    assert "was not added by the repository owner" in text
    assert AGENT not in text


def test_the_owner_labelling_after_the_agent_passes(base: Path) -> None:
    """REQ-007.1: the owner takes the agent's label off and adds it again."""
    events = [
        label_event(AGENT, 1),
        label_event(OWNER, 2, action="unlabeled"),
        label_event(OWNER, 3),
    ]
    assert judge(labelled(*events), base)[0] is CheckStatus.PASS


def test_a_label_taken_off_fails(base: Path) -> None:
    """REQ-007.1: the owner's labeled event does not outlive the label."""
    fake = labelled(label_event(OWNER, 1), label_event(OWNER, 2, action="unlabeled"))
    fake.labels = []
    status, text = judge(fake, base)
    assert status is CheckStatus.FAIL
    assert "label is not on the pull request" in text


@pytest.mark.parametrize(
    "events",
    [
        [],
        [label_event(OWNER, 1, label="bug")],
        [label_event(OWNER, 1), label_event(OWNER, 2, action="unlabeled")],
    ],
    ids=["no event", "another label's event", "the newest event took it off"],
)
def test_a_label_with_no_labeled_event_fails(events: list[dict[str, Any]], base: Path) -> None:
    """REQ-007.1: a label the gate cannot trace to the owner does not count."""
    status, text = judge(labelled(*events), base)
    assert status is CheckStatus.FAIL
    assert "no labeled event was found" in text


def test_the_owners_event_on_a_later_page_counts(base: Path) -> None:
    """REQ-007.1: the events are read to the last page before the newest is chosen."""
    events = [label_event(OWNER, 1), *[comment() for _ in range(150)], label_event(AGENT, 9)]
    assert judge(labelled(*events), base)[0] is CheckStatus.FAIL


# The staging folder --------------------------------------------------------------


@pytest.mark.parametrize(
    "entry",
    [
        changed("guardrail-staging/tools/ci/new.py", "added"),
        changed("guardrail-staging", "added"),
        changed("Guardrail-Staging/x", "added"),
        changed("guardrail-staging/x", "renamed", "docs/x"),
    ],
)
def test_a_staged_file_fails_even_with_the_owners_label(entry: dict[str, Any], base: Path) -> None:
    """REQ-007.1, REQ-007.4: staged copies must be landed before the merge (SD-13)."""
    fake = labelled(label_event(OWNER))
    fake.files.append(entry)
    status, text = judge(fake, base)
    assert status is CheckStatus.FAIL
    assert text == (
        "guardrail-paths: FAIL: the pull request still holds guardrail-staging/; "
        "land the staged files first"
    )


@pytest.mark.parametrize(
    "entry",
    [
        changed("guardrail-staging/x", "removed"),
        changed("docs/x", "renamed", "guardrail-staging/x"),
        changed("docs/guardrail-staging/x", "added"),
    ],
)
def test_a_file_that_left_the_staging_folder_passes(entry: dict[str, Any], base: Path) -> None:
    """REQ-007.4: once landed, the staging folder no longer holds the pull request back."""
    assert judge(FakeGitHub(files=[entry]), base)[0] is CheckStatus.PASS


# Failing closed ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fake", "says"),
    [
        (FakeGitHub(files=[changed(f"docs/{n}.md") for n in range(3000)]), "3000 or more"),
        (FakeGitHub(pull={"changed_files": 2}), "own count"),
        (FakeGitHub(faults={f"pulls/{NUMBER}/files": 502}), "status 502"),
        (FakeGitHub(faults={f"issues/{NUMBER}/timeline": TimeoutError()}), "in time"),
        (FakeGitHub(faults={f"pulls/{NUMBER}": 404}), "status 404"),
        (FakeGitHub(files=[changed("docs/../tools/ci/x")]), "not a path in the repository"),
        (FakeGitHub(files=[changed("/etc/x")]), "not a path in the repository"),
        (FakeGitHub(files=[changed("")]), "not a path in the repository"),
        (FakeGitHub(files=[changed("docs/\x00x")]), "cannot be compared"),
    ],
    ids=["limit", "count", "page", "events", "no PR", "dots", "absolute", "empty", "NUL"],
)
def test_what_cannot_be_read_in_full_is_not_judged(fake: FakeGitHub, says: str, base: Path) -> None:
    """REQ-007.1: a cut list, a failed page or an odd name stops the check."""
    with pytest.raises(GateError, match=says):
        gate_paths.judge(environ(), fake, base)


@pytest.mark.parametrize(
    "change",
    [
        {"head": {"sha": NEWER_HEAD, "repo": None}},
        {"changed_files": 5},
        {"labels": []},
        {"base": {"ref": "release"}},
    ],
    ids=["a push", "more files", "the label taken off", "another base"],
)
def test_a_change_while_the_gate_reads_stops_it(change: dict[str, Any], base: Path) -> None:
    """REQ-007.1: files of one commit are never judged with the labels of another moment."""
    fake = labelled(label_event(OWNER), on_files_read=change)
    with pytest.raises(GateError):
        gate_paths.judge(environ(), fake, base)


def test_facts_without_their_files_are_not_judged(base: Path) -> None:
    """REQ-007.1: a list that was not read is not an empty list."""
    facts = PullRequestFacts(NUMBER, AGENT, HEAD, False, 0, ())
    with pytest.raises(GateError, match="were not read"):
        gate_paths.check_paths(facts, gate_paths.load_protected(base), OWNER, base)


@pytest.mark.parametrize("text", [None, "not = [toml", "policyVersion = 1\n"])
def test_a_policy_that_cannot_be_read_stops_the_check(text: str | None, base: Path) -> None:
    """REQ-007.1: with no policy on main the gate does not guess what is protected."""
    path = base / gate_paths.POLICY
    path.unlink() if text is None else path.write_text(text, encoding="utf-8")
    with pytest.raises(GateError, match="cannot be read"):
        gate_paths.judge(environ(), FakeGitHub(), base)


def test_a_policy_that_protects_nothing_stops_the_check(base: Path, policy_text: str) -> None:
    """REQ-007.1: a policy with no path in the repository would let everything pass."""
    lines = [line for line in policy_text.splitlines() if 'scope = "project"' not in line]
    (base / gate_paths.POLICY).write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(GateError, match="protects no path"):
        gate_paths.judge(environ(), FakeGitHub(), base)


# The script ----------------------------------------------------------------------


def test_the_gate_protects_its_own_files() -> None:
    """REQ-007.1: the repository's policy covers the gate's workflow, scripts and policy."""
    protected = gate_paths.load_protected(REPO_ROOT)
    names = (
        ".github/workflows/guardrail-gate.yml",
        "tools/ci/gate_github.py",
        "tools/ci/gate_paths.py",
        "tools/ci/gate_settings.py",
        "tools/ci/check_pr_body.py",
        gate_paths.POLICY,
        ".claude/settings.json",
    )
    for name in names:
        assert protected.containing(gate_paths._in_checkout(name, REPO_ROOT)) is not None


@pytest.mark.parametrize(
    ("fake", "status"),
    [
        (FakeGitHub(), 0),
        (FakeGitHub(files=[changed(f"tools/ci/{INJECTION}")]), 1),
        (FakeGitHub(files=[changed(f"docs/{INJECTION}")], labels=[INJECTION]), 0),
        (FakeGitHub(pull={"user": {"login": INJECTION}, "changed_files": 9}), 2),
    ],
    ids=["pass", "finding", "pass with hostile names", "not made"],
)
def test_main_reports_without_any_text_of_the_pull_request(
    fake: FakeGitHub,
    status: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-007.1, REQ-008.1: the exit status decides the job, and no workflow command gets out."""
    for name, value in environ().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(gate_paths, "default_opener", lambda: fake)
    assert gate_paths.main() == status
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "::" not in captured.out
    assert "##[" not in captured.out
    assert all(line.startswith("guardrail-paths: ") for line in captured.out.splitlines())
