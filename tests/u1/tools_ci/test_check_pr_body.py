"""Tests for tools/ci/check_pr_body.py, the check behind the required pr-evidence status."""

import importlib.util
import subprocess
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "ci" / "check_pr_body.py"
TEMPLATE = Path(__file__).resolve().parents[3] / ".github" / "pull_request_template.md"

GOOD_BODY = textwrap.dedent(
    """\
    ## Summary

    Adds the thing.

    Requirements: REQ-023, REQ-024

    ## AI involvement

    - AI wrote: the code and its tests.
    - I changed or rejected: nothing

    ## Evidence

    - [x] Tests or checks run: all pass
    """
)


@pytest.fixture(scope="module")
def pr_body() -> ModuleType:
    """tools/ci/check_pr_body.py, loaded from its path: tools/ci/ is a script folder."""
    spec = importlib.util.spec_from_file_location("check_pr_body", SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_a_filled_in_description_passes(pr_body: ModuleType) -> None:
    """A description with both involvement answers and requirement IDs has no problems."""
    assert pr_body.problems(GOOD_BODY) == []


@pytest.mark.parametrize("answer", ["n/a", "N/A", "none"])
def test_requirements_may_say_there_are_none(pr_body: ModuleType, answer: str) -> None:
    """Work with no requirement ID says so in the Requirements field."""
    body = GOOD_BODY.replace("REQ-023, REQ-024", answer)
    assert pr_body.problems(body) == []


def test_an_empty_description_reports_every_field(pr_body: ModuleType) -> None:
    """An empty body misses the section, both answers and the requirements."""
    found = pr_body.problems("")
    assert len(found) == 4
    assert any("## AI involvement" in problem for problem in found)
    assert any("AI wrote:" in problem for problem in found)
    assert any("I changed or rejected:" in problem for problem in found)
    assert any("Requirements:" in problem for problem in found)


def test_the_unfilled_template_fails(pr_body: ModuleType) -> None:
    """The repository's own template, submitted as it is, does not pass."""
    found = pr_body.problems(TEMPLATE.read_text(encoding="utf-8"))
    assert found
    assert any("Requirements:" in problem for problem in found)


def test_an_answer_hidden_in_a_comment_does_not_count(pr_body: ModuleType) -> None:
    """A field that exists only inside an HTML comment is treated as missing."""
    body = GOOD_BODY.replace(
        "- AI wrote: the code and its tests.", "<!-- - AI wrote: the code and its tests. -->"
    )
    assert pr_body.problems(body) == ["Missing 'AI wrote:' in the AI involvement section."]


def test_an_empty_answer_is_named_as_empty(pr_body: ModuleType) -> None:
    """A label with nothing after it is reported as empty, with the way out."""
    body = GOOD_BODY.replace("- I changed or rejected: nothing", "- I changed or rejected:")
    found = pr_body.problems(body)
    assert len(found) == 1
    assert "is empty" in found[0]
    assert "nothing" in found[0]


@pytest.mark.parametrize("answer", ["", "to be decided", "REQ-12", "see the issue"])
def test_requirements_need_an_id_or_an_explicit_none(pr_body: ModuleType, answer: str) -> None:
    """Free text, a malformed ID or nothing at all does not satisfy Requirements."""
    body = GOOD_BODY.replace("REQ-023, REQ-024", answer)
    found = pr_body.problems(body)
    assert len(found) == 1
    assert "Requirements:" in found[0]


def test_labels_count_without_the_list_dash_and_when_indented(pr_body: ModuleType) -> None:
    """The fields are found as plain lines and as indented list items."""
    body = GOOD_BODY.replace("- AI wrote:", "AI wrote:").replace(
        "- I changed or rejected:", "  - I changed or rejected:"
    )
    assert pr_body.problems(body) == []


def test_main_reads_the_body_from_the_environment(
    pr_body: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """main() returns 0 and says so for a good PR_BODY."""
    monkeypatch.setenv("PR_BODY", GOOD_BODY)
    assert pr_body.main() == 0
    assert "passed" in capsys.readouterr().out


def test_main_fails_and_lists_the_problems_when_the_body_is_missing(
    pr_body: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no PR_BODY at all, main() returns 1 and prints each problem."""
    monkeypatch.delenv("PR_BODY", raising=False)
    assert pr_body.main() == 1
    out = capsys.readouterr().out
    assert "PR description check failed:" in out
    assert out.count("  - ") == 4


def test_the_script_exits_with_the_status_the_workflow_reads() -> None:
    """Run as the workflow runs it: exit 1 on a bad body, 0 on a good one."""
    bad = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT)],
        env={"PR_BODY": "no fields"},
        capture_output=True,
        check=False,
    )
    good = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT)], env={"PR_BODY": GOOD_BODY}, capture_output=True, check=False
    )
    assert bad.returncode == 1
    assert good.returncode == 0
