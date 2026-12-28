"""The meta-tests: every u3 test cites a requirement, and u3's list matches the citations.

CI's citation check fails when an ID on ``tests/u3/req-ids.txt`` is cited by no
test. These tests also fail the other way: when a test cites a detailed ID the
list leaves out, or a requirement the list has no ID of.
"""

import ast
from pathlib import Path

from tools.ci.check_req_citations import (
    citations_of,
    collect_citations,
    find_test_files,
    find_uncited,
    iter_tests,
    read_requirements,
)

U3_TESTS = Path(__file__).parent
REQ_IDS = U3_TESTS / "req-ids.txt"


def test_req_151_every_u3_test_cites_a_requirement() -> None:
    """REQ-151.2: each u3 test cites the REQ IDs it verifies, in its name or its docstring."""
    uncited: list[str] = []
    files = find_test_files([U3_TESTS])
    assert len(files) >= 2
    for path in files:
        tree = ast.parse(path.read_text("utf-8"))
        uncited.extend(
            f"{path.name}::{test.name}" for test in iter_tests(tree.body) if not citations_of(test)
        )
    assert uncited == []


def test_req_151_the_u3_list_and_the_citations_agree() -> None:
    """REQ-151.2: every ID on u3's list is cited, and every cited ID is on the list or under it."""
    listed = read_requirements(REQ_IDS)
    cited = collect_citations(find_test_files([U3_TESTS]))
    assert find_uncited(listed, cited) == []
    unlisted = [
        citation
        for citation in sorted(cited)
        if citation not in listed
        and not ("." not in citation and any(item.startswith(f"{citation}.") for item in listed))
    ]
    assert unlisted == []
