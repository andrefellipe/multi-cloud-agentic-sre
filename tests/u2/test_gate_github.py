"""Tests for tools/ci/gate_github.py: how the privileged gate reads a pull request (plan Step 29).

A fake opener stands in for GitHub (``gate_fakes.py``), so nothing reaches a
network. Each fault changes one part of an answer that is otherwise sound, and
must stop the read: the gate never judges on half of a list (REQ-007.1, SD-11).
"""

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import IncompleteRead
from typing import Any

import gate_github
import pytest
from gate_github import (
    CheckOutcome,
    CheckStatus,
    GateError,
    GitHub,
    LabelAction,
    LabelEvent,
    PullRequestFacts,
)

from tests.u2.gate_fakes import (
    AGENT,
    API,
    HEAD,
    INJECTION,
    LABEL,
    NEWER_HEAD,
    NUMBER,
    OWNER,
    REPOSITORY,
    TOKEN,
    FakeGitHub,
    changed,
    comment,
    commit_entry,
    environ,
    file_answer,
    label_event,
)

FILES = f"pulls/{NUMBER}/files"
TIMELINE = f"issues/{NUMBER}/timeline"
PULL = f"pulls/{NUMBER}"


def client(fake: FakeGitHub) -> GitHub:
    return GitHub(REPOSITORY, TOKEN, fake)


def read_facts(fake: FakeGitHub) -> PullRequestFacts:
    return gate_github.read_pull_request(client(fake), gate_github.read_request(environ()))


def read_files(fake: FakeGitHub) -> tuple[gate_github.ChangedFile, ...]:
    return gate_github.read_changed_files(client(fake), read_facts(fake))


# The job's environment -----------------------------------------------------------


def test_the_request_comes_from_the_environment_and_hides_its_token() -> None:
    """REQ-008.1: PR data reaches the gate through variables, and the token is not in a repr."""
    request = gate_github.read_request(environ())
    assert (request.repository, request.owner) == (REPOSITORY, OWNER)
    assert (request.number, request.head_sha, request.token) == (NUMBER, HEAD, TOKEN)
    assert TOKEN not in repr(request)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *[(name, None) for name in environ()],
        ("PR_NUMBER", ""),
        ("PR_NUMBER", "7; echo"),
        ("PR_NUMBER", "0"),
        ("PR_HEAD_SHA", "main"),
        ("PR_HEAD_SHA", HEAD[:12]),
        ("GITHUB_REPOSITORY", "example-owner"),
        ("GITHUB_REPOSITORY", "example-owner/example-repo/extra"),
        ("GITHUB_REPOSITORY_OWNER", "someone-else"),
    ],
)
def test_a_missing_or_malformed_variable_fails_without_its_value(
    name: str, value: str | None
) -> None:
    """REQ-008.1: the gate does not guess which pull request it judges."""
    with pytest.raises(GateError, match=name) as caught:
        gate_github.read_request(environ(**{name: value}))
    if value:
        assert value not in str(caught.value)


# The client ----------------------------------------------------------------------


def test_a_list_is_read_through_every_page() -> None:
    """REQ-007.1: 250 files come in three pages, and all of them are read in order."""
    fake = FakeGitHub(files=[changed(f"docs/{index}.md") for index in range(250)])
    files = read_files(fake)
    assert [entry.filename for entry in files] == [f"docs/{index}.md" for index in range(250)]
    urls = [request.full_url for request in fake.requests if "/files" in request.full_url]
    assert len(urls) == 3
    assert all("per_page=100" in url for url in urls)


def test_requests_are_reads_with_the_token_a_version_and_a_timeout() -> None:
    """REQ-008.1: every request is a GET to GitHub's API that cannot hang the job."""
    fake = FakeGitHub()
    read_files(fake)
    assert len(fake.requests) == 2
    for request in fake.requests:
        assert request.get_method() == "GET"
        assert request.full_url.startswith(f"{API}/repos/{REPOSITORY}/")
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        assert request.get_header("X-github-api-version") == "2022-11-28"
    assert fake.timeouts == [gate_github.TIMEOUT_SECONDS] * 2


@pytest.mark.parametrize(
    ("fault", "says"),
    [
        (500, "status 500"),
        (403, "status 403"),
        (301, "status 301"),
        (TimeoutError("timed out"), "in time"),
        (urllib.error.URLError(INJECTION), "could not be reached"),
        (ConnectionResetError(INJECTION), "could not be reached"),
        (IncompleteRead(INJECTION.encode()), "could not be reached"),
        (b"<html>", "not JSON"),
        (b"\xff\xfe\xfa", "not JSON"),
        (b"[" * 200_000, "not JSON"),
        (b'{"message": "moved"}', "not a list"),
        (b'["docs/notes.md"]', "not a list"),
    ],
)
@pytest.mark.parametrize("page", [1, 2])
def test_a_page_that_cannot_be_read_fails_the_list(
    fault: Exception | int | bytes, says: str, page: int
) -> None:
    """REQ-007.1: an error on any page stops the read, and no text of the answer is repeated."""
    fake = FakeGitHub(files=[changed(f"docs/{index}.md") for index in range(150)])
    fake.faults[f"{FILES}?page={page}"] = fault
    with pytest.raises(GateError, match=says) as caught:
        read_files(fake)
    assert "::" not in str(caught.value)
    assert "##[" not in str(caught.value)


def test_an_answer_past_the_size_limit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """REQ-008.1: the gate reads a bounded number of bytes from each answer."""
    monkeypatch.setattr(gate_github, "MAX_RESPONSE_BYTES", 10)
    with pytest.raises(GateError, match="too large"):
        read_facts(FakeGitHub())


@pytest.mark.parametrize(
    ("link", "says"),
    [
        ('<https://example.invalid/files?page=2>; rel="next"', "not on GitHub's API"),
        ('<https://api.github.com.example.invalid/x>; rel="next"', "not on GitHub's API"),
        ("nonsense", "cannot be read"),
    ],
)
def test_the_token_never_follows_a_page_link_to_another_host(link: str, says: str) -> None:
    """REQ-008.1: the next page must be on GitHub's API."""
    with pytest.raises(GateError, match=says):
        gate_github._next_page(link, "the changed files")


@pytest.mark.parametrize("link", [None, "", f'<{API}/x?page=1>; rel="prev"'])
def test_a_page_with_no_next_link_is_the_last(link: str | None) -> None:
    """REQ-007.1: paging ends only where GitHub says there is no next page."""
    assert gate_github._next_page(link, "the changed files") is None


def test_a_list_that_never_ends_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """REQ-007.1: past the page limit the read fails rather than judging what it has."""
    monkeypatch.setattr(gate_github, "MAX_PAGES", 2)
    entries = [comment() for _ in range(201)]
    with pytest.raises(GateError, match="more than 2 pages"):
        gate_github.read_label_events(client(FakeGitHub(timeline=entries)), NUMBER)
    assert gate_github.read_label_events(client(FakeGitHub(timeline=entries[:200])), NUMBER) == ()


def test_redirects_are_refused() -> None:
    """REQ-008.1: urllib would send the token on to the new address, so none is followed."""
    elsewhere = "https://example.invalid/"
    request = urllib.request.Request("https://api.github.com/repos/example/example/pulls/7")
    handler = gate_github._NoRedirect()
    assert handler.redirect_request(request, None, 302, "Found", {}, elsewhere) is None
    opener = gate_github.default_opener()
    assert isinstance(opener, urllib.request.OpenerDirector)
    redirecting = [
        each
        for each in opener.handlers  # type: ignore[attr-defined]
        if isinstance(each, urllib.request.HTTPRedirectHandler)
    ]
    assert [type(each) for each in redirecting] == [gate_github._NoRedirect]


# The pull request ----------------------------------------------------------------


def test_the_facts_of_a_pull_request() -> None:
    """REQ-007.1: the head, the author, the labels and the count come from GitHub's answer."""
    facts = read_facts(FakeGitHub(labels=[LABEL, "bug"]))
    assert (facts.number, facts.author_login, facts.head_sha) == (NUMBER, AGENT, HEAD)
    assert facts.labels == (LABEL, "bug")
    assert facts.changed_file_count == 1
    assert not facts.from_fork
    assert facts.changed_files is None  # not read yet, which is not the same as none


@pytest.mark.parametrize("repository", [None, {"full_name": "someone-else/example-repo"}])
def test_a_head_in_another_repository_is_a_fork(repository: dict[str, str] | None) -> None:
    """REQ-008.1: a fork, or one deleted since, is told from a branch of this repository."""
    head = {"ref": "x", "sha": HEAD, "repo": repository}
    assert read_facts(FakeGitHub(pull={"head": head})).from_fork


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"base": {"ref": "release"}}, "does not target main"),
        ({"head": {"sha": NEWER_HEAD, "repo": None}}, "not the commit this run is for"),
        ({"number": 8}, "not this pull request"),
        ({"labels": None}, "labels"),
        ({"labels": ["guardrail-change"]}, "labels"),
        ({"labels": [{"name": None}]}, "name"),
        ({"changed_files": "1"}, "changed_files"),
        ({"changed_files": True}, "changed_files"),
        ({"user": None}, "user"),
        ({"head": None}, "head"),
        ({"base": {}}, "ref"),
    ],
)
def test_an_unexpected_pull_request_fails(change: dict[str, Any], says: str) -> None:
    """REQ-007.1: another base, a newer head or a missing field stops the check."""
    with pytest.raises(GateError, match=says):
        read_facts(FakeGitHub(pull=change))


def test_an_answer_that_is_not_an_object_fails() -> None:
    """REQ-007.1: a list where the pull request should be is no pull request."""
    with pytest.raises(GateError, match="not this pull request"):
        read_facts(FakeGitHub(faults={PULL: b"[]"}))


# The changed files ---------------------------------------------------------------


def test_a_rename_gives_both_names() -> None:
    """REQ-007.1: a moved file is known by the name it has and the name it had."""
    files = read_files(FakeGitHub(files=[changed("docs/b.md", "renamed", "docs/a.md")]))
    assert files[0].names == ("docs/b.md", "docs/a.md")
    assert read_files(FakeGitHub())[0].names == ("docs/notes.md",)


@pytest.mark.parametrize("count", [3000, 3001])
def test_a_list_at_githubs_limit_fails(count: int) -> None:
    """REQ-007.1: GitHub lists at most 3,000 files, so a list that long may be cut."""
    listed = [changed(f"docs/{index}.md") for index in range(3000)]
    with pytest.raises(GateError, match="3000 or more"):
        read_files(FakeGitHub(files=listed, pull={"changed_files": count}))


def test_a_list_just_below_the_limit_is_read() -> None:
    """REQ-007.1: 2,999 files are read in full."""
    listed = [changed(f"docs/{index}.md") for index in range(2999)]
    assert len(read_files(FakeGitHub(files=listed))) == 2999


@pytest.mark.parametrize("count", [0, 2, -1])
def test_a_count_that_differs_fails(count: int) -> None:
    """REQ-007.1: the list must hold as many files as the pull request says it changes."""
    with pytest.raises(GateError, match="own count"):
        read_files(FakeGitHub(pull={"changed_files": count}))


@pytest.mark.parametrize(
    "entry",
    [
        {"status": "modified"},
        {"filename": None, "status": "modified"},
        {"filename": "docs/b.md"},
        {"filename": "docs/b.md", "status": "renamed"},
        {"filename": "docs/b.md", "status": "modified", "previous_filename": 1},
    ],
)
def test_a_file_entry_without_its_names_fails(entry: dict[str, Any]) -> None:
    """REQ-007.1: an entry the gate cannot read in full is not skipped."""
    with pytest.raises(GateError, match="the changed files"):
        read_files(FakeGitHub(files=[entry]))


# The label events ----------------------------------------------------------------


def test_only_label_events_are_read_from_the_timeline() -> None:
    """REQ-007.1: comments and commits are passed over; every page is read."""
    timeline = [commit_entry(), *[comment() for _ in range(120)], label_event(OWNER, 5)]
    events = gate_github.read_label_events(client(FakeGitHub(timeline=timeline)), NUMBER)
    when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert events == (LabelEvent(LabelAction.LABELED, LABEL, OWNER, when, 5005),)


def test_an_event_with_no_actor_has_no_login() -> None:
    """REQ-007.1: a deleted account's event is read, and belongs to nobody."""
    events = gate_github.read_label_events(client(FakeGitHub(timeline=[label_event(None)])), NUMBER)
    assert events[0].actor_login == ""


@pytest.mark.parametrize(
    "change",
    [
        {"label": None},
        {"label": {}},
        {"created_at": None},
        {"created_at": "yesterday"},
        {"created_at": "2026-01-02T03:04:05"},
        {"id": None},
    ],
)
def test_a_label_event_that_cannot_be_read_fails(change: dict[str, Any]) -> None:
    """REQ-007.1: a label event the gate cannot place in time is not skipped."""
    fake = FakeGitHub(timeline=[label_event(OWNER) | change])
    with pytest.raises(GateError, match="the label events"):
        gate_github.read_label_events(client(fake), NUMBER)


@pytest.mark.parametrize("arrange", [list, lambda events: events[::-1]])
def test_the_latest_event_does_not_depend_on_the_order(
    arrange: Callable[[list[LabelEvent]], list[LabelEvent]],
) -> None:
    """REQ-007.1: the newest event is found by time, then by ID, in whatever order they come."""
    entries = [
        label_event(OWNER, 1),
        label_event(AGENT, 9, event_id=6001),
        label_event(OWNER, 9, event_id=6002),
        label_event(AGENT, 30, label="bug"),
    ]
    events = gate_github.read_label_events(client(FakeGitHub(timeline=entries)), NUMBER)
    latest = gate_github.latest_label_event(tuple(arrange(list(events))), LABEL)
    assert latest is not None
    assert latest.event_id == 6002
    assert gate_github.latest_label_event(events, "absent") is None


# A file at the head commit -------------------------------------------------------


def test_a_file_is_read_as_text_at_the_head_commit() -> None:
    """REQ-008.1: the file comes through the API, at the commit, with no checkout."""
    path = ".claude/settings.json"
    fake = FakeGitHub(contents={path: '{"note": "é"}' * 20})
    assert client(fake).file_text(path, HEAD) == '{"note": "é"}' * 20
    assert fake.requests[0].full_url.endswith(f"/contents/{path}?ref={HEAD}")


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"type": "symlink"}, "not a regular file"),
        ({"path": "docs/elsewhere.json"}, "not a regular file"),
        ({"encoding": "none", "content": ""}, "no content"),
        ({"content": None}, "no content"),
        ({"content": "not base64!"}, "not UTF-8 text"),
        ({"content": "/w=="}, "not UTF-8 text"),
    ],
)
def test_an_answer_that_is_not_the_files_text_fails(change: dict[str, Any], says: str) -> None:
    """REQ-009.1: a link to a folder, another path, a file too large for the API, or bytes."""
    answer = file_answer(".claude/settings.json", "{}") | change
    fake = FakeGitHub(faults={"contents/.claude/settings.json": json.dumps(answer).encode()})
    with pytest.raises(GateError, match=says):
        client(fake).file_text(".claude/settings.json", HEAD)


def test_a_folder_and_a_missing_file_fail() -> None:
    """REQ-009.1: a path that holds no file at the head commit stops the check."""
    fake = FakeGitHub(faults={"contents/docs": b"[]"})
    with pytest.raises(GateError, match="not a regular file"):
        client(fake).file_text("docs", HEAD)
    with pytest.raises(GateError, match="status 404"):
        client(fake).file_text("docs/absent.md", HEAD)


# Results -------------------------------------------------------------------------


def test_a_result_is_a_pass_only_with_no_findings() -> None:
    """REQ-008.1: the status follows from the findings, so the two cannot disagree."""
    passed = CheckOutcome("a-check", note="nothing to do")
    failed = CheckOutcome("a-check", ("one", "two"), note="unused")
    assert passed.status is CheckStatus.PASS
    assert failed.status is CheckStatus.FAIL
    assert passed.lines() == ["a-check: pass: nothing to do"]
    assert CheckOutcome("a-check").lines() == ["a-check: pass"]
    assert failed.lines() == ["a-check: FAIL: one", "a-check: FAIL: two"]


@pytest.mark.parametrize("text", [INJECTION, "x\ny", "::add-mask::x", "a ##[error]b", "\x1b[0m"])
def test_a_result_line_cannot_carry_a_workflow_command(text: str) -> None:
    """REQ-008.1: a finding or note that could drive the runner is refused."""
    with pytest.raises(GateError):
        CheckOutcome("a-check", (text,))
    with pytest.raises(GateError):
        CheckOutcome("a-check", note=text)


def test_run_check_returns_the_status_the_job_reads(capsys: pytest.CaptureFixture[str]) -> None:
    """REQ-007.1: 0 for a pass, 1 for a finding and 2 for a check that could not be made."""

    def broken() -> CheckOutcome:
        raise GateError("the list is cut")

    def faulty() -> CheckOutcome:
        raise KeyError(INJECTION)

    assert gate_github.run_check("a-check", lambda: CheckOutcome("a-check")) == 0
    assert gate_github.run_check("a-check", lambda: CheckOutcome("a-check", ("bad",))) == 1
    assert gate_github.run_check("a-check", broken) == 2
    assert gate_github.run_check("a-check", faulty) == 2
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "a-check: pass",
        "a-check: FAIL: bad",
        "a-check: FAIL: the check could not be made: the list is cut",
        "a-check: FAIL: the check could not be made: KeyError",
    ]
    assert captured.err == ""
