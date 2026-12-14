"""The ``guardrail-paths`` check: a protected path changes only with the owner's label.

REQ-007.1, BR6.2, SD-11 and SD-13. The job runs ``main``'s copy of this script on
``pull_request_target``::

    python3 tools/ci/gate_paths.py

It reads the protected paths from ``main``'s ``tools/claude-hooks/guard-policy.toml``
and the pull request through GitHub's API, as data. It compares paths with the
guard's own code (``sre_guard.paths``), so both ignore case, follow ``main``'s
symbolic links and agree on what a folder holds.

Rules:

1. **Protected paths.** A pull request touches one when a changed file is the path,
   lies under it, or would replace a folder above it. Both names of a moved file
   count, whatever its status. It then passes only with the owner's label.
2. **The owner's label.** ``guardrail-change`` is on the pull request now, and its
   newest event is a ``labeled`` event by the repository owner. GitHub documents no
   order for these events, so the newest is found by its time.
3. **Staging.** A pull request that still holds a file under ``guardrail-staging/``
   fails, with or without the label, so a staged copy never reaches ``main``.

A finding names the policy's pattern, such as ``.github/``, never the pull request's
own file name. Exit status: 0 pass, 1 a rule is broken, 2 the check could not be
made. The job fails on 1 and 2. Standard library only, with the guard's own package.
"""

import os
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Final

from gate_github import (
    ChangedFile,
    CheckOutcome,
    GateError,
    GateRequest,
    GitHub,
    LabelAction,
    Opener,
    PullRequestFacts,
    default_opener,
    latest_label_event,
    read_changed_files,
    read_label_events,
    read_pull_request,
    read_request,
    run_check,
)

ROOT: Final = Path(__file__).resolve().parents[2]
"""The checkout this script is in. In the gate's jobs that is ``main``."""
sys.path.insert(0, str(ROOT / "tools" / "claude-hooks"))

from sre_guard.model import PathScope  # noqa: E402 - the package's folder is added above
from sre_guard.paths import ProtectedSet, fold, normalise  # noqa: E402
from sre_guard.policy import PolicyError, load_policy  # noqa: E402

CHECK: Final = "guardrail-paths"
LABEL: Final = "guardrail-change"
POLICY: Final = "tools/claude-hooks/guard-policy.toml"
STAGING: Final = "guardrail-staging"


def owner_label_problem(facts: PullRequestFacts, owner: str) -> str | None:
    """Say why the owner's label does not count, or return None when it does (BR6.2)."""
    if LABEL not in facts.labels:
        return f"the {LABEL} label is not on the pull request"
    latest = latest_label_event(facts.label_events, LABEL)
    if latest is None or latest.action is not LabelAction.LABELED:
        return f"no labeled event was found for the {LABEL} label"
    if latest.actor_login != owner:
        return f"the {LABEL} label was not added by the repository owner"
    return None


def confirm_unchanged(github: GitHub, request: GateRequest, first: PullRequestFacts) -> None:
    """Read the pull request again, and fail if a push or a label came in meanwhile."""
    if read_pull_request(github, request) != first:
        raise GateError("the pull request changed while it was being read")


def load_protected(root: Path) -> ProtectedSet:
    """Return the protected paths of the policy in ``root`` that lie in the repository."""
    try:
        policy = load_policy(root / POLICY)
    except PolicyError:
        raise GateError(f"main's {POLICY} cannot be read") from None
    patterns = [each for each in policy.protected_paths if each.scope is PathScope.PROJECT]
    if not patterns:
        raise GateError(f"main's {POLICY} protects no path in the repository")
    return ProtectedSet(patterns, project_root=str(root), home=str(root))


def touched_patterns(
    facts: PullRequestFacts, protected: ProtectedSet, root: Path
) -> tuple[str, ...]:
    """Return the policy's pattern of every protected path the pull request touches."""
    paths = {_in_checkout(name, root) for name in _changed_names(facts)}
    return tuple(
        each.pattern.pattern
        for each in protected.roots
        if any(each.contains(path) or each.is_below(path) for path in paths)
    )


def holds_staging(facts: PullRequestFacts) -> bool:
    """Return True if a file under ``guardrail-staging/`` is left at the pull request's head."""
    return any(
        fold(entry.filename).split("/", 1)[0] == STAGING
        for entry in _files(facts)
        if entry.status != "removed"
    )


def check_paths(
    facts: PullRequestFacts, protected: ProtectedSet, owner: str, root: Path
) -> CheckOutcome:
    """Judge the pull request's changed files against the three rules."""
    findings = []
    if holds_staging(facts):
        findings.append(f"the pull request still holds {STAGING}/; land the staged files first")
    touched = touched_patterns(facts, protected, root)
    problem = owner_label_problem(facts, owner) if touched else None
    if problem is not None:
        findings += [f"{pattern} is protected and changes, but {problem}" for pattern in touched]
    if not touched:
        return CheckOutcome(CHECK, tuple(findings), note="no protected path changes")
    note = f"the repository owner's {LABEL} label covers {', '.join(touched)}"
    return CheckOutcome(CHECK, tuple(findings), note=note)


def _files(facts: PullRequestFacts) -> tuple[ChangedFile, ...]:
    if facts.changed_files is None:
        raise GateError("the changed files were not read")
    return facts.changed_files


def _changed_names(facts: PullRequestFacts) -> set[str]:
    return {name for entry in _files(facts) for name in entry.names}


def _in_checkout(name: str, root: Path) -> str:
    """Return a changed file's name as the guard compares paths, placed in ``root``."""
    if not name or {"", ".", ".."} & set(name.split("/")):
        raise GateError("a changed file's name is not a path in the repository")
    path = normalise(os.path.join(str(root), name), cwd=str(root), home=str(root))
    if path is None:
        raise GateError("a changed file's name cannot be compared")
    return path


def judge(environ: Mapping[str, str], opener: Opener, root: Path) -> CheckOutcome:
    """Read the pull request named in ``environ`` and check it against ``root``'s policy."""
    request = read_request(environ)
    protected = load_protected(root)
    github = GitHub(request.repository, request.token, opener)
    pull = read_pull_request(github, request)
    facts = replace(
        pull,
        changed_files=read_changed_files(github, pull),
        label_events=read_label_events(github, pull.number),
    )
    confirm_unchanged(github, request, pull)
    return check_paths(facts, protected, request.owner, root)


def main() -> int:
    return run_check(CHECK, lambda: judge(os.environ, default_opener(), ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
