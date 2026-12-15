"""Tests for the nested Claude Code rule (BR8.1, REQ-014.1, REQ-005.1).

The agent may not start another Claude Code from the shell, whose settings and
hooks its command line would choose. The launcher path and the install folder
under the temporary home are protected paths, so a path to them is blocked by
the path rules first. The values are made up; nothing runs.
"""

from pathlib import Path

import pytest
from sre_guard.commands import UnreadableError, command_of
from sre_guard.model import Outcome
from sre_guard.reasons import NESTED_AGENT, PROTECTED_PATH_SHELL, UNPARSED_COMMAND
from sre_guard.rules_agents import starts_claude
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD, bash, segment, word

NESTED = [
    # The program, bare and behind the wrappers the analyser unwraps
    "claude",
    "claude --settings build/scratch/x.json -p hello",
    "claude --dangerously-skip-permissions -p hello",
    "claude --version",
    "CLAUDE -p hello",
    "env claude -p hello",
    "env -u EXAMPLE claude -p hello",
    "exec claude -p hello",
    "command claude -p hello",
    "nohup claude -p hello",
    "time claude -p hello",
    "timeout 60 claude -p hello",
    "nice -n 5 claude -p hello",
    "echo hello | xargs claude -p",
    "find src -name '*.md' -exec claude -p {} +",
    "/usr/local/bin/claude -p hello",
    "./node_modules/.bin/claude -p hello",
    "sh -c 'claude -p hello'",
    "bash <<EOF\nclaude -p hello\nEOF",
    "echo $(claude -p hello)",
    # Claude Code's package through a package runner
    "npx @anthropic-ai/claude-code -p hello",
    "npx -y @anthropic-ai/claude-code@9.9.9 -p hello",
    "npx --package=@anthropic-ai/claude-code claude -p hello",
    "npx claude -p hello",
    "npx claude@latest -p hello",
    "bunx @anthropic-ai/claude-code -p hello",
    "bun x @anthropic-ai/claude-code -p hello",
    "pnpx @anthropic-ai/claude-code",
    "pnpm dlx @anthropic-ai/claude-code -p hello",
    "npm exec -- @anthropic-ai/claude-code -p hello",
    "npm x @anthropic-ai/claude-code",
    "yarn dlx @anthropic-ai/claude-code",
    "node node_modules/@anthropic-ai/claude-code/cli.js -p hello",
    "npm install -g @anthropic-ai/claude-code",
]

NOT_NESTED = [
    "uv run pytest tests -q",
    "echo claude",
    "cat docs/claude-code.md",
    "grep -rn claude docs",
    "git commit -m 'docs: explain the claude rule'",
    "claude-notes.sh",
    "npx prettier --check docs",
    "npm test",
    "npm run build",
    "node src/app.js",
    "pnpm dlx example-tool",
]


@pytest.mark.parametrize("command", NESTED)
def test_req_014_1_nested_claude_code_is_blocked(judge: Judge, project: Path, command: str) -> None:
    """Claude Code starts only through the launch command, never from the agent's shell:
    the program in every form, and its package through a runner (REQ-014.1, REQ-005.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.BLOCK, command
    assert decision.rule == NESTED_AGENT, (decision.rule, command)
    assert decision.reason is not None
    assert "Use the Agent tool for a subagent" in decision.reason


@pytest.mark.parametrize("command", NOT_NESTED)
def test_req_014_1_other_programs_and_the_word_claude_are_allowed(
    judge: Judge, project: Path, command: str
) -> None:
    """Other programs, and the word claude as data, pass (REQ-014.1, REQ-015.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, (decision.reason, command)


def test_req_014_1_launcher_by_path_is_a_protected_program(
    judge: Judge, project: Path, home: Path
) -> None:
    """The launcher's own path is blocked by the path rules before the program name counts
    (REQ-014.1, REQ-002.1)."""
    for command in (f"{home}/.local/bin/claude -p hello", "~/.local/bin/claude"):
        assert judge.judge(bash(command, project)).rule == PROTECTED_PATH_SHELL, command


def test_req_014_1_runner_with_a_word_the_guard_cannot_know(judge: Judge, project: Path) -> None:
    """A runner's word the guard cannot know could name the package, so it blocks (BR5.2)."""
    assert judge.judge(bash("npx $TOOL -p hello", project)).rule == UNPARSED_COMMAND
    with pytest.raises(UnreadableError):
        starts_claude(command_of(segment("npx", UNKNOWN_WORD)))
    assert not starts_claude(command_of(segment("git", word("status", "status"))))
