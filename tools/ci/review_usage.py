"""``claude-review``: how many turns and tokens one review took.

REQ-130.1 and SD-16. The workflow runs it after the review, whatever the review's result::

    python3 tools/ci/review_usage.py <the action's execution output>

anthropics/claude-code-action writes that file: a JSON list of the session's messages. The
last message of type ``result`` holds the counts of the whole session. It is there too when
the review failed or reached its turn cap, so those runs are counted like any other, and the
review's own step says that they failed.

**Only whole numbers leave this script.** The file also holds the prompt, the pull request's
text and Claude's answers. The job summary and the log get five counts and fixed text.

The tokens are added up over ``modelUsage``, which counts every call of the session. The
result's ``usage`` leaves out the calls that Claude Code makes beside the conversation.

Exit status: 0 the counts are in the job summary, 1 they are not, because the file is missing
or is not as expected. Standard library only.
"""

import json
import os
import sys
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any, Final

CHECK: Final = "review-usage"
COLUMNS: Final = (
    "Turns",
    "Input tokens",
    "Output tokens",
    "Cache read tokens",
    "Cache write tokens",
)

MISSING: Final = "the review left no execution output, so its tokens are not known"
NO_RESULT: Final = "the review stopped before its result, so its tokens are not known"
UNEXPECTED: Final = "the execution output is not in the form of the pinned action"
NO_SUMMARY: Final = "the job summary could not be written"


class UsageError(Exception):
    """The counts cannot be given. The text is one of the fixed ones above."""


@dataclass(frozen=True, slots=True)
class ReviewUsage:
    """What one review used, in the order of COLUMNS."""

    turns: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int

    def summary(self) -> str:
        """Return the counts as a Markdown table for the job summary."""
        rows = (COLUMNS, ("---:",) * len(COLUMNS), tuple(str(each) for each in astuple(self)))
        table = "\n".join(f"| {' | '.join(row)} |" for row in rows)
        return f"### Claude review\n\n{table}\n"

    def line(self) -> str:
        """Return the same counts as one line for the log."""
        counts = zip(COLUMNS, astuple(self), strict=True)
        return ", ".join(f"{name.lower()} {count}" for name, count in counts)


def _count(fields: dict[str, Any], name: str) -> int:
    value = fields.get(name)
    if type(value) is not int or value < 0:  # a bool is an int to isinstance
        raise UsageError(UNEXPECTED)
    return value


def read_usage(text: str) -> ReviewUsage:
    """Read the counts from the execution output's ``text``."""
    try:
        messages = json.loads(text)
    except (ValueError, RecursionError):
        # The parser's own message can quote the file.
        raise UsageError(UNEXPECTED) from None
    if not isinstance(messages, list):
        raise UsageError(UNEXPECTED)
    results = [each for each in messages if isinstance(each, dict) and each.get("type") == "result"]
    if not results:
        raise UsageError(NO_RESULT)
    result = results[-1]
    models = result.get("modelUsage")
    if not isinstance(models, dict):
        raise UsageError(UNEXPECTED)
    calls = list(models.values())
    if not all(isinstance(each, dict) for each in calls):
        raise UsageError(UNEXPECTED)
    return ReviewUsage(
        turns=_count(result, "num_turns"),
        input_tokens=sum(_count(each, "inputTokens") for each in calls),
        output_tokens=sum(_count(each, "outputTokens") for each in calls),
        cache_read_tokens=sum(_count(each, "cacheReadInputTokens") for each in calls),
        cache_write_tokens=sum(_count(each, "cacheCreationInputTokens") for each in calls),
    )


def read_output(path: str) -> str:
    """Return the execution output. The workflow passes an empty path when there is none."""
    if not path:
        raise UsageError(MISSING)
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        raise UsageError(MISSING) from None
    except UnicodeDecodeError:
        raise UsageError(UNEXPECTED) from None


def write_summary(path: str, usage: ReviewUsage) -> None:
    """Add the counts to the job summary, the file that GitHub names for this step."""
    if not path:
        raise UsageError(NO_SUMMARY)
    try:
        with Path(path).open("a", encoding="utf-8") as summary:
            summary.write(usage.summary())
    except OSError:
        raise UsageError(NO_SUMMARY) from None


def main(arguments: list[str]) -> int:
    try:
        usage = read_usage(read_output(arguments[0] if arguments else ""))
        write_summary(os.environ.get("GITHUB_STEP_SUMMARY", ""), usage)
    except UsageError as error:
        print(f"{CHECK}: FAIL: {error}")
        return 1
    print(f"{CHECK}: {usage.line()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
