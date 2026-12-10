"""Fixtures shared by u2's tests: a temporary home, a temporary project root and the policy.

No test reaches a network, a cloud or GitHub, and none reads the real home
directory: every home path the guard judges is under ``tmp_path``. The policy
is the repository's own ``tools/claude-hooks/guard-policy.toml`` unless a test
writes a variant of it.
"""

from pathlib import Path

import pytest
from sre_guard.model import GuardPolicy
from sre_guard.policy import load_policy
from sre_guard.tools import Judge

from tests.u2.support import HOME_FILES, POLICY_FILE, PROJECT_FILES, judge_for, make_tree


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A home directory with a credential store, settings and startup files, under tmp_path."""
    return make_tree(tmp_path / "home" / "example", HOME_FILES)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project checkout with protected and ordinary files, under tmp_path."""
    return make_tree(tmp_path / "work" / "project", PROJECT_FILES)


@pytest.fixture(scope="session")
def policy_text() -> str:
    """The repository's guard policy, as text, for tests that write a variant of it."""
    return POLICY_FILE.read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def policy() -> GuardPolicy:
    """The repository's guard policy, loaded."""
    return load_policy(POLICY_FILE)


@pytest.fixture
def judge(policy: GuardPolicy, project: Path, home: Path) -> Judge:
    """The repository's policy, judging calls in the temporary project and home."""
    return judge_for(policy, project, home)
