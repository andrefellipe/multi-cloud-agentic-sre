"""Fixtures shared by u3's tests.

No test reaches a network or a cloud, and none changes the repository. A test
that needs a broken settings file builds it from the real one, changing one
value, and reads it from memory or from ``tmp_path``.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from agents.contracts.lab_operations import SETTINGS_FILE, LabOperations

REPO_ROOT = Path(__file__).resolve().parents[2]
"""The checkout these tests run in."""

JSON = dict[str, Any]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """The root of the checkout these tests run in."""
    return REPO_ROOT


@pytest.fixture(scope="session")
def settings_text() -> str:
    """The real settings file, ``infra/azure/lab-operations.json``, as text."""
    return (REPO_ROOT / SETTINGS_FILE).read_text(encoding="utf-8")


@pytest.fixture
def settings_data(settings_text: str) -> JSON:
    """The real settings file, decoded: a fresh copy that a test may change."""
    data: JSON = json.loads(settings_text)
    return data


@pytest.fixture(scope="session")
def lab_operations() -> LabOperations:
    """The real settings file, read as the lab tool reads it."""
    return LabOperations.from_file(REPO_ROOT / SETTINGS_FILE)
