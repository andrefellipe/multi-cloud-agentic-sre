"""``report-drift``: one GitHub issue says that the daily role check does not pass.

REQ-013.1, BR6.8 and SD-11. The job runs after ``read-only-role`` on the daily schedule
and on a manual run, whatever that job's result, and never for a pull request::

    python3 report_drift.py

- The check passed: the open issue labelled ``guardrail-drift`` gets a comment and is
  closed. With no open issue, nothing is written.
- Anything else, a cancelled or skipped check included: the open issue gets a comment, or
  a new issue is opened. GitHub then notifies the repository's owner as usual.

**The text is fixed.** It is built from the date, the words of ``RoleFinding`` and the
run's link. A word outside that list is left out, without being repeated anywhere, and
this job then fails after it has reported.

**The job holds ``issues: write`` and nothing else,** so it has no checkout. The workflow
fetches this file and ``gate_github.py`` from ``main`` with the GitHub CLI, side by side in
a folder of their own. So this script imports nothing else of the repository.

Exit status: 0 the issue says what the check found, 1 a word was left out, 2 the report
could not be made. The job fails on 1 and 2. Standard library only.
"""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from gate_github import (
    REPOSITORY,
    CheckOutcome,
    GateError,
    GitHub,
    Opener,
    RoleFinding,
    default_opener,
    run_check,
)

CHECK: Final = "report-drift"
LABEL: Final = "guardrail-drift"
TITLE: Final = "Daily read-only role check failed"

PASSED: Final = "success"
RESULTS: Final = (PASSED, "failure", "cancelled", "skipped")
"""Every result GitHub gives a job that another job needs."""

SERVER: Final = re.compile(r"https://[a-z0-9.-]{1,100}")
RUN_ID: Final = re.compile(r"[1-9][0-9]{0,19}")


@dataclass(frozen=True, slots=True)
class RoleCheckReport:
    """What ``read-only-role`` ended with, and the run it ended in."""

    result: str
    findings: tuple[RoleFinding, ...]
    left_out: bool
    """The check gave a word that is not a RoleFinding."""
    date: str
    run_url: str

    @property
    def passed(self) -> bool:
        return self.result == PASSED and not self.findings and not self.left_out

    def text(self) -> str:
        """The issue's or comment's text."""
        if self.passed:
            opening = f"The read-only role check passed on {self.date} (UTC)."
            return f"{opening}\n\nThe run: {self.run_url}\n"
        opening = f"The read-only role check did not pass on {self.date} (UTC)."
        if self.findings:
            detail = "Findings: " + ", ".join(f"`{finding}`" for finding in self.findings) + "."
        else:
            detail = (
                "It gave no finding, so the check could not be made. "
                f"Its job ended as `{self.result}`."
            )
        return f"{opening}\n\n{detail}\n\nThe run: {self.run_url}\n"


def read_report(environ: Mapping[str, str], date: str) -> RoleCheckReport:
    """Read the job's variables; a missing or malformed one fails the report.

    The workflow sets ``ROLE_CHECK_RESULT`` and ``ROLE_CHECK_FINDINGS`` from the job that
    this one needs. The findings are empty when the check could not be made.
    """

    def shaped(name: str, shape: re.Pattern[str]) -> str:
        found = environ.get(name, "")
        if shape.fullmatch(found) is None:
            raise GateError(f"the variable {name} is not set, or not as expected")
        return found

    result = environ.get("ROLE_CHECK_RESULT", "")
    if result not in RESULTS:
        raise GateError("the variable ROLE_CHECK_RESULT is not a job's result")
    words = set(environ.get("ROLE_CHECK_FINDINGS", "").split())
    server = shaped("GITHUB_SERVER_URL", SERVER)
    repository = shaped("GITHUB_REPOSITORY", REPOSITORY)
    return RoleCheckReport(
        result=result,
        findings=tuple(finding for finding in RoleFinding if finding in words),
        left_out=not words <= set(RoleFinding),
        date=date,
        run_url=f"{server}/{repository}/actions/runs/{shaped('GITHUB_RUN_ID', RUN_ID)}",
    )


class DriftIssues(GitHub):
    """The repository's issues labelled ``guardrail-drift``: the gate's only writes."""

    def open_numbers(self) -> list[int]:
        """Return the number of every open issue with the label, the oldest first."""
        what = "the open drift issues"
        entries = self.get_list("issues", what, labels=LABEL, state="open")
        # GitHub lists pull requests among the issues.
        return sorted(_number(entry, what) for entry in entries if "pull_request" not in entry)

    def open_issue(self, text: str) -> None:
        what = "opening the drift issue"
        fields = {"title": TITLE, "body": text, "labels": [LABEL]}
        answer = self._write("POST", "issues", what, fields)
        labels = answer.get("labels")
        # GitHub drops a label without an error when the token may not set one.
        if not isinstance(labels, list) or LABEL not in [
            label.get("name") for label in labels if isinstance(label, dict)
        ]:
            raise GateError(f"{what}: it has no {LABEL} label, so the next run cannot find it")

    def comment(self, number: int, text: str) -> None:
        what = "commenting on the drift issue"
        self._write("POST", f"issues/{number}/comments", what, {"body": text})

    def close(self, number: int) -> None:
        what = "closing the drift issue"
        fields = {"state": "closed", "state_reason": "completed"}
        answer = self._write("PATCH", f"issues/{number}", what, fields)
        if answer.get("state") != "closed":
            raise GateError(f"{what}: it is still open")

    def _write(self, method: str, path: str, what: str, fields: object) -> dict[str, Any]:
        body = json.dumps(fields).encode("utf-8")
        answer = self._send(method, self._url(path, {}), what, body)[0]
        if not isinstance(answer, dict):
            raise GateError(f"{what}: GitHub's answer is not an object")
        return answer


def _number(entry: Mapping[str, Any], what: str) -> int:
    number = entry.get("number")
    if type(number) is not int or number < 1:
        raise GateError(f"{what}: GitHub's answer has no valid number")
    return number


def judge(environ: Mapping[str, str], opener: Opener, date: str) -> CheckOutcome:
    """Make the issue say what the check ended with."""
    report = read_report(environ, date)
    token = environ.get("GITHUB_TOKEN", "")
    if not token:
        raise GateError("the variable GITHUB_TOKEN is not set")
    issues = DriftIssues(environ["GITHUB_REPOSITORY"], token, opener)
    numbers = issues.open_numbers()
    if report.passed:
        for number in numbers:
            issues.comment(number, report.text())
            issues.close(number)
        closed = "closed the drift issue" if numbers else "no drift issue is open"
        return CheckOutcome(CHECK, note=f"the role check passed; {closed}")
    if numbers:
        issues.comment(numbers[0], report.text())
    else:
        issues.open_issue(report.text())
    findings = ("the check gave a word that is not a finding, left out",)
    done = "commented on the drift issue" if numbers else "opened the drift issue"
    return CheckOutcome(
        CHECK,
        findings if report.left_out else (),
        note=f"the role check did not pass; {done}",
    )


def main() -> int:
    today = datetime.now(UTC).date().isoformat()
    return run_check(CHECK, lambda: judge(os.environ, default_opener(), today))


if __name__ == "__main__":
    raise SystemExit(main())
