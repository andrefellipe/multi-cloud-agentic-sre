"""The meta-tests: every rule has an allowed and a blocked case (BR6.4, REQ-015.1),
and every u2 test cites a requirement (REQ-151.1).

The judged rules' cases live in ``fixtures/rule-cases.json``; the identity
rules' and the guard-level rules' cases are the in-process scenarios in
``test_main.py``, one per rule in ``IDENTITY_RULES`` and ``GUARD_RULES``. A rule with no
blocked case, or no allowed case, fails these tests, and so does a case whose
call is not decided as it says.
"""

import ast
import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
from sre_guard.model import Outcome
from sre_guard.reasons import _REASONS, GUARD_RULES, IDENTITY_RULES, JUDGED_RULES
from sre_guard.tools import HookCall, Judge

from tests.u2.support import SESSION, write_mcp_json
from tools.ci.check_req_citations import citations_of, find_test_files, iter_tests

CASES_FILE = Path(__file__).parent / "fixtures" / "rule-cases.json"


def _cases() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = data["cases"]
    return cases


def _fill(value: object, project: Path, home: Path) -> object:
    if isinstance(value, str):
        return value.replace("{project}", str(project)).replace("{home}", str(home))
    if isinstance(value, dict):
        return {key: _fill(item, project, home) for key, item in value.items()}
    return value


def _id(case: dict[str, Any]) -> str:
    return f"{case['rule']}-{case['expect']}-{case['tool']}"


def test_req_015_1_every_judged_rule_has_both_cases() -> None:
    """BR6.4: a rule lacking an allowed or a blocked case fails the build (REQ-015.1)."""
    cases = _cases()
    for rule in JUDGED_RULES:
        kinds = {case["expect"] for case in cases if case["rule"] == rule}
        assert "block" in kinds, f"{rule} has no blocked case"
        assert "allow" in kinds, f"{rule} has no allowed case"
    assert {case["rule"] for case in cases} <= set(JUDGED_RULES)


def test_req_015_1_every_rule_has_a_fixed_reason() -> None:
    """Every rule, judged, identity or guard-level, has its fixed reason (BR5.4, REQ-015.1)."""
    assert set(_REASONS) == set(JUDGED_RULES) | set(IDENTITY_RULES) | set(GUARD_RULES)
    groups = [set(JUDGED_RULES), set(IDENTITY_RULES), set(GUARD_RULES)]
    assert sum(len(group) for group in groups) == len(set().union(*groups))


@pytest.mark.parametrize("case", _cases(), ids=_id)
def test_req_015_1_rule_case(judge: Judge, project: Path, home: Path, case: dict[str, Any]) -> None:
    """Each listed case is decided as it says, by the rule it names (REQ-015.1)."""
    write_mcp_json(project)
    tool_input = _fill(case["input"], project, home)
    assert isinstance(tool_input, dict)
    decision = judge.judge(HookCall(SESSION, case["tool"], str(project), tool_input))
    if case["expect"] == "block":
        assert decision.outcome is Outcome.BLOCK
        assert decision.rule == case["rule"]
    else:
        assert decision.outcome is Outcome.ALLOW, decision.reason


def test_req_150_guard_code_is_under_the_quality_gates() -> None:
    """REQ-150.1: Ruff, mypy strict and the 80% coverage floor all reach the guard's code."""
    root = Path(__file__).resolve().parents[2]
    makefile = (root / "Makefile").read_text("utf-8")
    sources = next(line for line in makefile.splitlines() if line.startswith("PYTHON_SOURCES"))
    assert "tools/claude-hooks" in sources.split()
    pyproject = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))
    assert "tools" in pyproject["tool"]["coverage"]["run"]["source"]
    assert pyproject["tool"]["coverage"]["report"]["fail_under"] >= 80
    assert pyproject["tool"]["mypy"]["strict"] is True
    assert "tools/claude-hooks" in pyproject["tool"]["pytest"]["ini_options"]["pythonpath"]


def test_req_151_every_u2_test_cites_a_requirement() -> None:
    """REQ-151.1: each u2 test cites the REQ IDs it verifies, in its name or its docstring."""
    uncited: list[str] = []
    files = find_test_files([Path(__file__).parent])
    assert len(files) >= 10
    for path in files:
        tree = ast.parse(path.read_text("utf-8"))
        uncited.extend(
            f"{path.name}::{test.name}" for test in iter_tests(tree.body) if not citations_of(test)
        )
    assert uncited == []
