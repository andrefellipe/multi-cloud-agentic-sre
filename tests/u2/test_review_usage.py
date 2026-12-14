"""Tests for tools/ci/review_usage.py, the review's turns and tokens (plan Step 44).

The execution outputs here have the shape that the pinned action writes: the list of
the session's messages, with the counts in the last message of type ``result``. The
names and the numbers are made up. Every text in them carries a marker, because none
of that text may reach the job summary or the log.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import review_usage
from review_usage import MISSING, NO_RESULT, NO_SUMMARY, UNEXPECTED, ReviewUsage, main, read_usage

from tests.u2.gate_fakes import INJECTION
from tests.u2.support import REPO_ROOT

MARKER = "text-of-the-pull-request"
TEXT = f"{MARKER} {INJECTION}"

CALLS = {
    "inputTokens": 1200,
    "outputTokens": 340,
    "cacheReadInputTokens": 56000,
    "cacheCreationInputTokens": 7800,
}
SUMMARY = """\
### Claude review

| Turns | Input tokens | Output tokens | Cache read tokens | Cache write tokens |
| ---: | ---: | ---: | ---: | ---: |
| 6 | 1200 | 340 | 56000 | 7800 |
"""
LINE = (
    "review-usage: turns 6, input tokens 1200, output tokens 340, "
    "cache read tokens 56000, cache write tokens 7800\n"
)


def result(**changes: Any) -> dict[str, Any]:
    """The message that ends a session, with ``changes`` made."""
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 6,
        "result": TEXT,
        # The conversation alone, so lower than modelUsage.
        "usage": {"input_tokens": 1100, "output_tokens": 300, "service_tier": TEXT},
        "modelUsage": {"claude-example": {**CALLS, "costUSD": 0.25, "provider": TEXT}},
        "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": TEXT}}],
        **changes,
    }


def output(*results: object) -> str:
    """An execution output: the prompt, an answer and then ``results``."""
    messages: list[object] = [
        {"type": "system", "subtype": "init", "cwd": TEXT},
        {"type": "user", "message": {"role": "user", "content": TEXT}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": TEXT}]}},
    ]
    return json.dumps([*messages, *results], indent=2)


@pytest.fixture
def summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The job summary that GitHub gives the step, empty at the start."""
    path = tmp_path / "summary.md"
    path.touch()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return path


def written(tmp_path: Path, text: str) -> str:
    """Write an execution output and return its path."""
    path = tmp_path / "output.json"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_a_review_leaves_its_turns_and_tokens(
    summary: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-130.1: the job summary shows the turns and the four token counts, and the log too."""
    assert main([written(tmp_path, output(result()))]) == 0
    assert summary.read_text(encoding="utf-8") == SUMMARY
    assert capsys.readouterr().out == LINE


@pytest.mark.parametrize("subtype", ["error_max_turns", "error_during_execution"])
def test_a_review_that_failed_is_counted_too(
    subtype: str, summary: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-130.1: a failed review or one at its turn cap was paid for, so its counts are shown.

    The review's own step fails the job, so this step does not need to.
    """
    failed = result(subtype=subtype, is_error=True, errors=[TEXT])
    del failed["result"]
    assert main([written(tmp_path, output(failed))]) == 0
    assert summary.read_text(encoding="utf-8") == SUMMARY
    assert capsys.readouterr().out == LINE


def test_every_model_call_is_counted(tmp_path: Path) -> None:
    """REQ-130.1: the counts cover each model the session called, not one of them."""
    calls = {"claude-example": CALLS, "claude-other": {**CALLS, "inputTokens": 5}}
    usage = read_usage(output(result(modelUsage=calls)))
    assert usage == ReviewUsage(6, 1205, 680, 112000, 15600)


def test_a_review_that_called_no_model_used_nothing() -> None:
    """REQ-130.1: a session that stopped before its first call has counts, and they are zero."""
    assert read_usage(output(result(num_turns=0, modelUsage={}))) == ReviewUsage(0, 0, 0, 0, 0)


def test_the_last_result_holds_the_sessions_counts() -> None:
    """REQ-130.1: a session can give more than one result, and the last one covers them all."""
    early = result(num_turns=1, modelUsage={})
    assert read_usage(output(early, result())).turns == 6


def test_no_text_of_the_session_reaches_the_summary_or_the_log(
    summary: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-073.1, REQ-130.1: the output holds the prompt and the pull request; neither is shown."""
    calls = {TEXT: {**CALLS, "provider": TEXT}}
    path = written(tmp_path, output(result(modelUsage=calls, errors=[TEXT])))
    assert MARKER in Path(path).read_text(encoding="utf-8")
    assert main([path]) == 0
    shown = capsys.readouterr()
    for text in (summary.read_text(encoding="utf-8"), shown.out, shown.err):
        assert MARKER not in text
        assert "::" not in text
        assert "##[" not in text


def test_a_missing_output_fails_and_says_so(
    summary: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-130.1: with no file there is no count, and the step does not pass in silence."""
    for arguments in ([], [""], [str(tmp_path / "absent.json")], [str(tmp_path)]):
        assert main(arguments) == 1
        assert capsys.readouterr().out == f"review-usage: FAIL: {MISSING}\n"
    assert summary.read_text(encoding="utf-8") == ""


BROKEN_COUNTS = [
    {name: value} for name in CALLS for value in (None, TEXT, 1.5, -1, True, [TEXT], {TEXT: 1})
]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", UNEXPECTED),
        (TEXT, UNEXPECTED),
        (f'{{"type": "result", "{MARKER}": 1}}', UNEXPECTED),
        (json.dumps(MARKER), UNEXPECTED),
        ("[" * 100_000, UNEXPECTED),
        (f'[{{"type": "result", "num_turns": {"9" * 5000}}}]', UNEXPECTED),
        ("[]", NO_RESULT),
        (output(), NO_RESULT),
        (output(TEXT, [TEXT], None, {"type": [TEXT]}), NO_RESULT),
        (output(result(num_turns=TEXT)), UNEXPECTED),
        (output(result(num_turns=True)), UNEXPECTED),
        (output(result(num_turns=-1)), UNEXPECTED),
        (output(result(modelUsage=None)), UNEXPECTED),
        (output(result(modelUsage=[CALLS])), UNEXPECTED),
        (output(result(modelUsage={"claude-example": TEXT})), UNEXPECTED),
        *(
            (output(result(modelUsage={"claude-example": {**CALLS, **each}})), UNEXPECTED)
            for each in BROKEN_COUNTS
        ),
    ],
)
def test_an_output_that_is_not_as_expected_fails_with_fixed_text(
    text: str,
    reason: str,
    summary: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-130.1: a changed format is a failure, never a count of zero or a piece of the file."""
    assert main([written(tmp_path, text)]) == 1
    shown = capsys.readouterr()
    assert (shown.out, shown.err) == (f"review-usage: FAIL: {reason}\n", "")
    assert summary.read_text(encoding="utf-8") == ""


def test_an_output_that_is_not_text_fails(
    summary: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-130.1: bytes that are not UTF-8 are not a missing file, and are not repeated."""
    path = tmp_path / "output.json"
    path.write_bytes(b'["\xff"]')
    assert main([str(path)]) == 1
    assert capsys.readouterr().out == f"review-usage: FAIL: {UNEXPECTED}\n"


def test_the_counts_are_added_to_the_summary(summary: Path, tmp_path: Path) -> None:
    """REQ-130.1: what the step's summary already holds stays."""
    summary.write_text("Already here\n", encoding="utf-8")
    assert main([written(tmp_path, output(result()))]) == 0
    assert summary.read_text(encoding="utf-8") == f"Already here\n{SUMMARY}"


def test_a_summary_that_cannot_be_written_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-130.1: counts that nobody can see are a failure."""
    path = written(tmp_path, output(result()))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert main([path]) == 1
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path))
    assert main([path]) == 1
    assert capsys.readouterr().out == f"review-usage: FAIL: {NO_SUMMARY}\n" * 2


def test_the_script_runs_on_the_standard_library_alone(tmp_path: Path) -> None:
    """REQ-130.1: the runner has no packages, so the script needs none."""
    script = REPO_ROOT / "tools" / "ci" / "review_usage.py"
    assert Path(review_usage.__file__).resolve() == script.resolve()
    summary = tmp_path / "summary.md"
    done = subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, "-S", "-E", str(script), written(tmp_path, output(result()))],
        capture_output=True,
        text=True,
        env={"PATH": os.defpath, "GITHUB_STEP_SUMMARY": str(summary)},
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, LINE, "")
    assert summary.read_text(encoding="utf-8") == SUMMARY
