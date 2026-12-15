"""A nested Claude Code started from the shell (SD-6, BR5.1, REQ-005.1).

A Claude Code that the agent starts from the shell runs with the settings,
hooks and permission mode its command line chooses (``--settings``,
``--dangerously-skip-permissions``), so its tool calls may never reach this
guard. A segment is blocked as ``nested-agent`` when it:

- **runs the ``claude`` program**, bare or by any path, behind any wrapper the
  analyser unwraps, or as the script a shell or ``source`` runs;
- **runs Claude Code's package through a package runner** (``npx``, ``bunx``,
  ``pnpx``, ``npm exec``, ``pnpm dlx``, ``yarn dlx``, ``bun x`` and the
  JavaScript runtimes): a word naming ``@anthropic-ai/claude-code``, or the
  ``claude`` program itself (``npx claude``).

The launcher, ``~/.local/bin/claude``, and the native installer's folder,
``~/.local/share/claude/``, are protected paths as well, so a path to them is
blocked by the path rules first, whatever the program's file is called.
"""

from sre_guard.commands import Command, values

CLAUDE_PROGRAMS = frozenset({"claude"})
"""The program names Claude Code installs."""

CLAUDE_PACKAGE = "@anthropic-ai/claude-code"
"""Claude Code's npm package."""

PACKAGE_RUNNERS = frozenset({"npx", "pnpx", "bunx", "npm", "pnpm", "yarn", "bun", "node", "deno"})
"""Programs that can fetch or run an npm package's program by name."""


def starts_claude(command: Command) -> bool:
    """Return True if the command starts a Claude Code session.

    Raises :class:`~sre_guard.commands.UnreadableError` when a package runner
    gets a word the guard cannot know, since it could name the package.
    """
    if command.name in CLAUDE_PROGRAMS:
        return True
    if command.name not in PACKAGE_RUNNERS:
        return False
    for word in values(command.args):
        folded = word.casefold()
        if CLAUDE_PACKAGE in folded:
            return True
        if folded in CLAUDE_PROGRAMS or folded.startswith(tuple(f"{p}@" for p in CLAUDE_PROGRAMS)):
            return True
    return False
