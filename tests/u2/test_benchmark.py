"""The guard's time budget (SD-15, REQ-005.3).

A fixed corpus of ordinary commands runs through the real hook process, started
as the hook settings will start it: through uv with the documented flags when
uv is on hand, otherwise the interpreter itself. The 95th percentile of the
wall-clock time per call must stay at or under 100 ms, or 300 ms on CI runners
(three times the target, SD-15). The measured value is printed and recorded as
the test's ``p95_ms`` property.

The corpus includes an Azure read, a ``gh`` read and a ``git fetch``, so the
identity gate is in the measure (REQ-012.1). Its policy names fake ``az`` and
``gh`` that confirm made-up identities: the first gated call of the session
runs the check, and the rest reuse the verdict, as in a real session.
"""

import math
import os
import time
from collections.abc import Callable
from pathlib import Path

from sre_guard.reasons import PROTECTED_PATH

from tests.u2.support import (
    confirming_clis,
    hook_command,
    hook_env,
    hook_input,
    identity_env,
    install_guard,
    link_managed_pythons,
    managed_interpreter,
    policy_with_commands,
    run_hook,
)

CORPUS = Path(__file__).parent / "fixtures" / "benchmark-commands.txt"
LOCAL_P95_MS = 100.0
CI_P95_MS = 300.0
ROUNDS = 2


def _corpus() -> list[str]:
    lines = CORPUS.read_text("utf-8").splitlines()
    return [line for line in lines if line.strip() and not line.startswith("#")]


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def test_req_005_3_p95_within_budget(
    project: Path, home: Path, tmp_path: Path, record_property: Callable[[str, object], None]
) -> None:
    """Ordinary calls take at most 100 ms at p95, or 300 ms on CI (SD-15, REQ-005.3)."""
    interpreter = managed_interpreter()
    link_managed_pythons(home, interpreter)
    bin_dir = tmp_path / "fake-bin"
    confirming_clis(bin_dir, home)
    guard = install_guard(project, policy_with_commands(bin_dir))
    command = hook_command(guard, interpreter, through_uv=True)
    launch = {k: v for k, v in identity_env(home).items() if k not in ("HOME", "PATH")}
    env = hook_env(home, launch)
    warm = run_hook(
        command, hook_input("Write", project, file_path=".mcp.json"), cwd=project, env=env
    )
    assert b"rule " + PROTECTED_PATH.encode() in warm.stdout, warm.stderr
    samples: list[float] = []
    for _ in range(ROUNDS):
        for line in _corpus():
            data = hook_input("Bash", project, command=line, description="benchmark")
            started = time.perf_counter()
            done = run_hook(command, data, cwd=project, env=env)
            samples.append((time.perf_counter() - started) * 1000)
            assert done.returncode == 0, done.stderr
            assert done.stdout == b"", f"{line!r} was blocked: {done.stdout!r}"
    p95 = _p95(samples)
    limit = CI_P95_MS if os.environ.get("CI") else LOCAL_P95_MS
    record_property("p95_ms", round(p95, 1))
    print(
        f"\nguard p95 {p95:.1f} ms over {len(samples)} calls ({command[0]}); limit {limit:.0f} ms"
    )
    assert p95 <= limit


def test_req_005_3_p95_picks_the_95th_percentile() -> None:
    assert _p95([float(value) for value in range(1, 101)]) == 95.0
    assert _p95([5.0, 1.0, 3.0]) == 5.0
    assert _p95([7.0]) == 7.0
