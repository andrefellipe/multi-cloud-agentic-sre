"""Fail the PR check unless the description fills in the methodology fields.

A pull request's description must hold:

- the ``## AI involvement`` section, with ``AI wrote:`` and ``I changed or
  rejected:`` each followed by at least three characters ("nothing" is a valid
  answer; an empty line is not);
- ``Requirements:`` followed by at least one requirement ID (``REQ-001``) or by
  ``n/a`` or ``none``.

HTML comments are ignored, so the template's own hints do not count as answers.

The body is read from the ``PR_BODY`` environment variable (set by the workflow),
so it is never interpolated into a shell command.

Usage:
    PR_BODY="$(gh pr view --json body --jq .body)" python tools/ci/check_pr_body.py

Exit status: 0 when the description passes, 1 when it does not (each problem is
printed).
"""

import os
import re
import sys

REQUIRED_SECTION = "## AI involvement"
INVOLVEMENT_LABELS = ("AI wrote:", "I changed or rejected:")
REQUIREMENTS_LABEL = "Requirements:"
NO_REQUIREMENTS = ("n/a", "none")
MINIMUM_ANSWER_LENGTH = 3


def strip_comments(body: str) -> str:
    """Return ``body`` without its HTML comments."""
    return re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)


def field(text: str, label: str) -> str | None:
    """Return what follows ``label`` on its line, or None when no line starts with it.

    The label may be a list item ("- AI wrote: ...") and may be indented.
    """
    match = re.search(
        rf"^[ \t]*(?:-[ \t]*)?{re.escape(label)}[ \t]*(.*)$", text, flags=re.MULTILINE
    )
    return match.group(1).strip() if match else None


def problems(body: str) -> list[str]:
    """Return one message for each methodology field the description leaves out."""
    text = strip_comments(body)
    found: list[str] = []

    if REQUIRED_SECTION not in text:
        found.append(f"Missing the '{REQUIRED_SECTION}' section.")
    for label in INVOLVEMENT_LABELS:
        value = field(text, label)
        if value is None:
            found.append(f"Missing '{label}' in the AI involvement section.")
        elif len(value) < MINIMUM_ANSWER_LENGTH:
            found.append(f"'{label}' is empty. Write 'nothing' if that's the honest answer.")

    requirements = field(text, REQUIREMENTS_LABEL)
    if requirements is None or not (
        re.search(r"REQ-\d{3}", requirements) or requirements.lower() in NO_REQUIREMENTS
    ):
        found.append(f"'{REQUIREMENTS_LABEL}' must list requirement IDs (REQ-001) or say n/a.")
    return found


def main() -> int:
    """Check the description in ``PR_BODY`` and return the exit status."""
    found = problems(os.environ.get("PR_BODY") or "")
    if found:
        print("PR description check failed:")
        for problem in found:
            print(f"  - {problem}")
        return 1
    print("PR description check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
