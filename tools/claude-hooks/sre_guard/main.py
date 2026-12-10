"""The guard's sequence for one tool call (GC1, SD-2, BR5.1).

In order:

1. Start the deadline: 10 seconds until the policy has loaded, then the
   policy's ``guardDeadlineSeconds`` counted from the start. On expiry the call
   is blocked as ``guard-deadline``.
2. Check the interpreter (``guard-runtime``).
3. Read and check the hook input (``guard-input``).
4. Load and check the policy (``guard-policy``).
5. Judge the call by its tool type.
6. On a block, append the audit line and print the JSON deny. On an allow,
   print nothing.

Any exception is a ``guard-failure`` block. If even the deny cannot be printed,
the guard exits with status 2 and a note on standard error, which Claude Code
also treats as a block; the hook's ``onFailure: block`` covers a crash before
this module runs.

:func:`run` takes its streams, home, environment, runtime check, clocks and
deadline as arguments, so the tests drive the whole sequence in-process.
"""

import os
import signal
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import BinaryIO, TextIO

from sre_guard.audit import DEFAULT_AUDIT_LOG, append_record
from sre_guard.hookio import HookInputError, deny_output, parse_call, read_input
from sre_guard.model import GuardAuditRecord, GuardDecision, GuardPolicy, ToolType
from sre_guard.policy import PolicyError, load_policy
from sre_guard.reasons import (
    GUARD_DEADLINE,
    GUARD_FAILURE,
    GUARD_INPUT,
    GUARD_POLICY,
    GUARD_RUNTIME,
    block,
)
from sre_guard.selfcheck import current_facts, problems
from sre_guard.tools import Judge

POLICY_FILE = "guard-policy.toml"
"""The policy's file name, in the guard's own folder. Nothing else can point elsewhere."""

STARTUP_DEADLINE_SECONDS = 10.0
"""The deadline until the policy, which sets its own, has loaded (SD-2)."""


class DeadlineExceededError(BaseException):
    """Raised by the timer. A BaseException, so ordinary ``except Exception`` cannot catch it."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """The decision on a call, and the policy when it loaded (for the audit log's path)."""

    decision: GuardDecision
    policy: GuardPolicy | None


def _expire(signum: int, frame: FrameType | None) -> None:
    raise DeadlineExceededError


@contextmanager
def _timer() -> Iterator[Callable[[float], None]]:
    """Yield a function that (re)arms a one-shot timer; disarm it on the way out.

    Signals work only in the main thread; elsewhere the timer is not armed and
    Claude Code's own 30-second hook timeout is the bound.
    """
    try:
        previous = signal.signal(signal.SIGALRM, _expire)
    except ValueError:
        yield lambda seconds: None
        return

    def arm(seconds: float) -> None:
        if seconds <= 0:
            raise DeadlineExceededError
        signal.setitimer(signal.ITIMER_REAL, seconds)

    try:
        yield arm
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _decide(
    *,
    guard_dir: Path,
    stdin: BinaryIO,
    home: str,
    env: Mapping[str, str],
    check_runtime: Callable[[], list[str]],
    arm: Callable[[float], None],
    started: float,
    clock: Callable[[], float],
) -> Outcome:
    if check_runtime():
        return Outcome(block(GUARD_RUNTIME, ToolType.UNKNOWN), None)
    try:
        call = parse_call(read_input(stdin))
    except HookInputError:
        return Outcome(block(GUARD_INPUT, ToolType.UNKNOWN), None)
    try:
        policy = load_policy(guard_dir / POLICY_FILE)
    except PolicyError:
        return Outcome(block(GUARD_POLICY, ToolType.UNKNOWN), None)
    arm(policy.guard_deadline_seconds - (clock() - started))
    judge = Judge(policy, project_root=str(guard_dir.parent.parent), home=home, env=env)
    return Outcome(judge.judge(call), policy)


def run(
    *,
    guard_dir: Path,
    stdin: BinaryIO,
    stdout: BinaryIO,
    stderr: TextIO,
    home: str,
    env: Mapping[str, str],
    check_runtime: Callable[[], list[str]],
    deadline_seconds: float = STARTUP_DEADLINE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Judge one tool call and answer Claude Code; return the exit status."""
    started = clock()
    with _timer() as arm:
        try:
            arm(deadline_seconds)
            outcome = _decide(
                guard_dir=guard_dir,
                stdin=stdin,
                home=home,
                env=env,
                check_runtime=check_runtime,
                arm=arm,
                started=started,
                clock=clock,
            )
        except DeadlineExceededError:
            outcome = Outcome(block(GUARD_DEADLINE, ToolType.UNKNOWN), None)
        except Exception:
            outcome = Outcome(block(GUARD_FAILURE, ToolType.UNKNOWN), None)
        decision = outcome.decision
        if not decision.blocked:
            return 0
        try:
            _audit(guard_dir, outcome, stderr, now)
        except DeadlineExceededError:
            stderr.write("sre-guard: the audit line was cut short by the deadline.\n")
    return _deny(decision, stdout, stderr)


def _audit(guard_dir: Path, outcome: Outcome, stderr: TextIO, now: Callable[[], datetime]) -> None:
    decision = outcome.decision
    relative = DEFAULT_AUDIT_LOG if outcome.policy is None else outcome.policy.audit_log_path
    record = GuardAuditRecord(
        timestamp=now(),
        tool_type=decision.tool_type,
        rule=decision.rule or GUARD_FAILURE,
        mcp_server=decision.mcp_server,
        mcp_tool=decision.mcp_tool,
    )
    append_record(guard_dir.parent.parent / relative, record, stderr)


def _deny(decision: GuardDecision, stdout: BinaryIO, stderr: TextIO) -> int:
    try:
        stdout.write(deny_output(decision))
        stdout.flush()
    except (OSError, ValueError):
        stderr.write(f"sre-guard: blocked (rule {decision.rule}); the deny could not be printed.\n")
        return 2
    return 0


def main(guard_dir: Path) -> int:
    """Run the guard as Claude Code's hook process."""
    try:
        home = str(Path.home())
        return run(
            guard_dir=guard_dir,
            stdin=sys.stdin.buffer,
            stdout=sys.stdout.buffer,
            stderr=sys.stderr,
            home=home,
            env=dict(os.environ),
            check_runtime=lambda: problems(current_facts(), home, str(guard_dir)),
        )
    except BaseException:
        # The last line of BR5.1: anything at all, a late deadline included, blocks.
        sys.stderr.write(
            "sre-guard: the guard failed, so the call is blocked (rule guard-failure).\n"
        )
        return 2
