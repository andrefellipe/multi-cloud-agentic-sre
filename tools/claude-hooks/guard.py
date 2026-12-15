"""The coding agent's guard: a Claude Code PreToolUse hook for every tool call (GC1).

Claude Code starts it once per tool call, before the call runs, with the call as
JSON on standard input. It judges the call against ``guard-policy.toml`` beside
it and prints a JSON deny when the call is blocked; an allowed call prints
nothing (SD-2). Any failure blocks the call (BR5.1).

It runs on the standard library only, under uv-managed CPython 3.12 started with
``-I -S`` (REQ-005.2). Isolated mode leaves this file's folder off the import
path, so it puts the folder first itself and then calls the package. If even the
package cannot be imported, the call is blocked with exit status 2.

``settings.hooks.json`` beside it holds the hook entry that starts it, and
``.claude/settings.json`` holds the same entry (REQ-005.1, REQ-009.1).
"""

import sys
from pathlib import Path

GUARD_DIR = Path(__file__).resolve().parent


def _start() -> int:
    sys.path.insert(0, str(GUARD_DIR))
    try:
        # Imported here, once the path is set; a broken package must still block the call.
        from sre_guard.main import main
    except BaseException:
        sys.stderr.write(
            "sre-guard: the guard package could not be imported, so the call is blocked "
            "(rule guard-failure).\n"
        )
        return 2
    return main(GUARD_DIR)


if __name__ == "__main__":
    raise SystemExit(_start())
