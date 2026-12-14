"""Tests for tools/ci/report_drift.py, the daily role check's issue (plan Step 35).

``FakeIssues`` stands in for GitHub: it keeps a few issues, answers the four requests the
script may send, and fails the test on any other. Nothing reaches a network.
"""

import io
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import Message
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import report_drift
from gate_github import CheckOutcome, CheckStatus, GateError, RoleFinding, run_check

from tests.u2.gate_fakes import API, INJECTION, REPOSITORY, REPOSITORY_PATH, TOKEN, FakeResponse

DATE = "2026-01-02"
RUN_URL = f"https://github.com/{REPOSITORY}/actions/runs/4242"
PASS_TEXT = f"The read-only role check passed on {DATE} (UTC).\n\nThe run: {RUN_URL}\n"


def issue(number: int, **changes: Any) -> dict[str, Any]:
    """An open issue with the label, as GitHub lists it."""
    labels = [{"name": report_drift.LABEL}]
    return {"number": number, "state": "open", "title": INJECTION, "labels": labels, **changes}


@dataclass
class FakeIssues:
    """The repository's issues. ``sent`` records each write as (method, path, fields)."""

    issues: list[dict[str, Any]] = field(default_factory=list)
    drops_labels: bool = False
    stays_open: bool = False
    refuses: str = ""
    """The method that GitHub refuses with a status of 403."""
    sent: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)

    def open(
        self, fullurl: urllib.request.Request, data: None = None, timeout: float | None = None
    ) -> FakeResponse:
        assert data is None
        assert timeout is not None
        assert fullurl.get_header("Authorization") == f"Bearer {TOKEN}"
        method, parts = fullurl.get_method(), urlsplit(fullurl.full_url)
        assert fullurl.full_url.startswith(API + REPOSITORY_PATH)
        path = parts.path.removeprefix(REPOSITORY_PATH)
        if method == self.refuses:
            body = io.BytesIO(INJECTION.encode())
            raise urllib.error.HTTPError(fullurl.full_url, 403, INJECTION, Message(), body)
        if method == "GET":
            assert path == "issues"
            query = parse_qs(parts.query)
            assert (query["labels"], query["state"]) == ([report_drift.LABEL], ["open"])
            return FakeResponse(json.dumps(self.issues).encode())
        assert isinstance(fullurl.data, bytes)
        assert fullurl.get_header("Content-type") == "application/json"
        fields = json.loads(fullurl.data)
        self.sent.append((method, path, fields))
        return FakeResponse(json.dumps(self._written(method, path, fields)).encode())

    def _written(self, method: str, path: str, fields: dict[str, Any]) -> dict[str, Any]:
        if (method, path) == ("POST", "issues"):
            names = [] if self.drops_labels else fields["labels"]
            return issue(8, labels=[{"name": name} for name in names])
        number = int(path.split("/")[1])
        assert number in [each["number"] for each in self.issues]
        if (method, path) == ("POST", f"issues/{number}/comments"):
            return {"id": 1, "body": fields["body"]}
        assert (method, path) == ("PATCH", f"issues/{number}")
        return issue(number, state="open" if self.stays_open else fields["state"])


def variables(result: str = "failure", findings: str = "", **changes: str) -> dict[str, str]:
    """The variables report-drift's step has."""
    return {
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "4242",
        "GITHUB_TOKEN": TOKEN,
        "ROLE_CHECK_RESULT": result,
        "ROLE_CHECK_FINDINGS": findings,
        **changes,
    }


def report(github: FakeIssues, *given: str, **changes: str) -> CheckOutcome:
    return report_drift.judge(variables(*given, **changes), github, DATE)


def test_a_failed_check_opens_the_one_issue() -> None:
    """REQ-013.1: the issue holds the date, the findings and the run's link, and no more."""
    github = FakeIssues()
    outcome = report(github, "failure", "group-member other-role")
    assert outcome.status is CheckStatus.PASS
    assert outcome.note == "the role check did not pass; opened the drift issue"
    text = (
        f"The read-only role check did not pass on {DATE} (UTC).\n\n"
        f"Findings: `other-role`, `group-member`.\n\nThe run: {RUN_URL}\n"
    )
    fields = {
        "title": "Daily read-only role check failed",
        "body": text,
        "labels": ["guardrail-drift"],
    }
    assert github.sent == [("POST", "issues", fields)]


def test_a_second_failure_comments_on_the_open_issue() -> None:
    """REQ-013.1: there is one issue, the oldest; a labelled pull request is not one."""
    github = FakeIssues([issue(12), issue(9), issue(3, pull_request={"url": "x"})])
    outcome = report(github, "failure", "directory-role")
    assert outcome.note == "the role check did not pass; commented on the drift issue"
    ((method, path, fields),) = github.sent
    assert (method, path) == ("POST", "issues/9/comments")
    assert "Findings: `directory-role`." in fields["body"]


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
def test_a_check_that_ended_without_a_finding_is_reported(result: str) -> None:
    """REQ-013.1: a cancelled or skipped check, or one that could not be made, is no pass."""
    github = FakeIssues()
    report(github, result)
    body = github.sent[0][2]["body"]
    assert f"the check could not be made. Its job ended as `{result}`." in body


def test_a_pass_closes_the_issue_with_a_comment() -> None:
    """REQ-013.1: the first run that passes ends the alarm."""
    github = FakeIssues([issue(9)])
    outcome = report(github, "success")
    assert outcome.note == "the role check passed; closed the drift issue"
    assert github.sent == [
        ("POST", "issues/9/comments", {"body": PASS_TEXT}),
        ("PATCH", "issues/9", {"state": "closed", "state_reason": "completed"}),
    ]


def test_a_pass_with_no_open_issue_writes_nothing() -> None:
    """REQ-013.1: an ordinary day leaves no trace in the issues."""
    github = FakeIssues([issue(3, pull_request={"url": "x"})])
    assert report(github, "success").note == "the role check passed; no drift issue is open"
    assert github.sent == []


@pytest.mark.parametrize("result", ["success", "failure"])
def test_a_word_outside_the_vocabulary_is_never_repeated(
    result: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-013.1: it is left out of the issue and the log, and the job fails after reporting."""
    github = FakeIssues()
    findings = f"other-role OTHER-ROLE {INJECTION}"
    assert run_check(report_drift.CHECK, lambda: report(github, result, findings)) == 1
    body = github.sent[0][2]["body"]
    assert "Findings: `other-role`.\n" in body
    printed = capsys.readouterr().out
    for text in (body, printed):
        assert "::" not in text
        assert "##[" not in text
        assert "OTHER-ROLE" not in text
    assert printed == "report-drift: FAIL: the check gave a word that is not a finding, left out\n"


def test_findings_never_pass_whatever_the_result() -> None:
    """REQ-013.1: a result of success with a finding beside it does not close the issue."""
    github = FakeIssues([issue(9)])
    report(github, "success", " ".join(RoleFinding))
    ((method, path, fields),) = github.sent
    assert (method, path) == ("POST", "issues/9/comments")
    assert all(f"`{finding}`" in fields["body"] for finding in RoleFinding)


@pytest.mark.parametrize(
    "changes",
    [
        {"ROLE_CHECK_RESULT": ""},
        {"ROLE_CHECK_RESULT": "neutral"},
        {"GITHUB_TOKEN": ""},
        {"GITHUB_REPOSITORY": "../x"},
        {"GITHUB_SERVER_URL": "https://example.invalid/x"},
        {"GITHUB_RUN_ID": "7/../x"},
    ],
)
def test_a_missing_or_odd_variable_stops_the_report(changes: dict[str, str]) -> None:
    """REQ-013.1: nothing is written from a value that is not what the runner gives."""
    github = FakeIssues()
    with pytest.raises(GateError):
        report(github, **changes)
    assert github.sent == []


@pytest.mark.parametrize(
    ("github", "result", "message"),
    [
        (FakeIssues(refuses="GET"), "success", "the open drift issues: GitHub answered with"),
        (FakeIssues(refuses="POST"), "failure", "opening the drift issue: GitHub answered with"),
        (FakeIssues([issue(9)], refuses="PATCH"), "success", "closing the drift issue: GitHub"),
        (FakeIssues(drops_labels=True), "failure", "it has no guardrail-drift label"),
        (FakeIssues([issue(9)], stays_open=True), "success", "it is still open"),
        (FakeIssues([issue(0)]), "failure", "no valid number"),
    ],
)
def test_a_report_that_does_not_land_fails_the_job(
    github: FakeIssues, result: str, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-013.1: a write that GitHub refuses or half makes is loud, and echoes nothing."""
    assert run_check(report_drift.CHECK, lambda: report(github, result)) == 2
    printed = capsys.readouterr().out
    assert message in printed
    assert "::" not in printed
