"""Tests for the path rules: protected paths and credential stores (BR1.1 to BR1.5).

Each case runs through the judge with the repository's policy, in a temporary
project and home. ``{project}`` and ``{home}`` in a case stand for their paths.
"""

from pathlib import Path

import pytest
from sre_guard.model import GuardPolicy, Outcome, ToolType
from sre_guard.paths import ProtectedSet, normalise
from sre_guard.reasons import (
    CREDENTIAL_STORE,
    GUARD_INPUT,
    PROTECTED_PATH,
    PROTECTED_PATH_SHELL,
    UNPARSED_COMMAND,
)
from sre_guard.rules_paths import PathRules
from sre_guard.tools import Judge

from tests.u2.support import add_worktree, bash, call

# File edits -----------------------------------------------------------------

BLOCKED_EDITS = [
    ".mcp.json",
    "{project}/.mcp.json",
    "{project}/./.MCP.JSON",
    "{project}/src/../.mcp.json",
    "{project}/.claude/settings.json",
    "{project}/.claude/settings.local.json",
    "{project}/.git/config",
    "{project}/.github/workflows/new.yml",
    "{project}/tools/claude-hooks/guard.py",
    "{project}/tools/claude-hooks/sre_guard/new.py",
    "{project}/TOOLS/CI/new.sh",
    "{project}/docs/evidence/hook-audit.jsonl",
    "{project}/infra/azure/permanent/coding_agent_role.tf",
    "~/.claude/settings.json",
    "{home}/.claude.json",
    "{home}/.gitconfig",
    "{home}/.zshrc",
    "{home}/.bash_profile",
    "{home}/.aws/config",
    "{home}/.config/sre-lab-guard/identity.toml",
    "{home}/Library/Caches/sre-lab-guard/state.json",
    "{home}/.local/share/uv/python/cpython-3.12.0/bin/python3",
    "{home}/.azure/azureProfile.json",
    "{home}/.config/sre-lab-agent/azure/new.json",
    "{home}/.aws/credentials",
    "{home}/.aws/sso/cache/new.json",
    "{home}/.config/gh/hosts.yml",
    "/opt/homebrew/bin/uv",
    "/opt/homebrew/Cellar/gh/2.0.0/bin/gh",
    "/opt/homebrew/Caskroom/azure-cli/2.0.0/x",
    *(
        # Where planted code would run later outside the guard (REQ-014.1)
        "{project}/.git/hooks/pre-commit",
        "{project}/.git/worktrees/wt/config.worktree",
        "{project}/.git/info/attributes",
        "{project}/.claude/agents/x.md",
        "{project}/.claude/hooks/aidlc-x.ts",
        "{project}/.claude/tools/aidlc-x.ts",
        "{project}/.claude/skills/x/SKILL.md",
        "{home}/.claude/CLAUDE.md",
        "{home}/.claude/rules/x.md",
        "{home}/.claude/skills/x/SKILL.md",
        "{home}/.claude/commands/x.md",
        "{home}/.claude/agents/x.md",
        "{home}/.claude/agent-memory/x/MEMORY.md",
        "{home}/.claude/output-styles/x.md",
        "{home}/.claude/workflows/x.js",
        "{home}/.claude/plugins/x/hooks/hooks.json",
        "{home}/.claude/hooks/x.sh",
        "{home}/.claude/dev-mods/x.js",
        "{home}/.claude/remote-settings.json",
        "{home}/.claude/remote-settings-consent.json",
        "{home}/.claude/shell-snapshots/snapshot-zsh-x.sh",
        "{home}/.claude/session-env/x/hook-0.sh",
        "{home}/.claude/tasks/x/1.json",
        "{home}/.claude/jobs/x.json",
        "{home}/.claude/daemon/x.json",
        "{home}/.config/git/config",
        "{home}/.config/git/attributes",
        "{home}/.config/git/ignore",
        "{home}/.local/bin/aidlc",
        "{home}/.local/bin/new-tool",
        "{home}/.claude/.credentials.json",
        "{home}/Library/LaunchAgents/example.agent.plist",
        "/opt/homebrew/bin/new-tool",
        "/opt/homebrew/lib/node_modules/x/index.js",
        "/opt/homebrew/etc/x.conf",
    ),
]

ALLOWED_EDITS = [
    "{project}/src/app.py",
    "{project}/README.md",
    "{project}/.mcp.json.bak",
    "{project}/.github-notes.md",
    "{project}/.gitignore",
    "{project}/.gitattributes",
    "{project}/.claude-notes.md",
    "{project}/tools/other/x.py",
    "{project}/docs/evidence/other.jsonl",
    "{project}/infra/azure/permanent/main.tf",
    "{home}/notes/todo.txt",
    "{home}/.config/other/x.toml",
    "{home}/.aws/other",
    # The session's own memory and plans stay writable (REQ-014.1)
    "{home}/.claude/projects/-example-project/memory/MEMORY.md",
    "{home}/.claude/plans/example-plan.md",
    "{home}/.claude/claude-notes.md",
    "{home}/.local/share/other/x",
    "{home}/Library/Other/x.plist",
    "{home}/.config/gitx/config",
]


def _path(template: str, project: Path, home: Path) -> str:
    """Fill in ``{project}`` and ``{home}``; other braces stay, as the shell sees them."""
    return template.replace("{project}", str(project)).replace("{home}", str(home))


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
@pytest.mark.parametrize("template", BLOCKED_EDITS)
def test_req_001_1_edit_of_a_protected_path_is_blocked(
    judge: Judge, project: Path, home: Path, tool: str, template: str
) -> None:
    """An edit of a protected path, in any spelling, is blocked (BR1.1, REQ-001.1)."""
    decision = judge.judge(call(tool, project, file_path=_path(template, project, home)))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule == PROTECTED_PATH
    assert decision.tool_type is ToolType.FILE_EDIT


@pytest.mark.parametrize("template", ALLOWED_EDITS)
def test_req_001_1_edit_of_another_path_is_allowed(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """An edit beside a protected path, not of it, goes ahead (REQ-001.1)."""
    decision = judge.judge(call("Write", project, file_path=_path(template, project, home)))
    assert decision.outcome is Outcome.ALLOW


def test_req_001_1_edit_through_a_link_is_blocked(judge: Judge, project: Path) -> None:
    """A link to a protected file or folder resolves to it (SD-3, REQ-001.1)."""
    (project / "src" / "linked").symlink_to(project / ".github")
    (project / "src" / "mcp.json").symlink_to(project / ".mcp.json")
    for path in ("src/linked/workflows/x.yml", "src/mcp.json"):
        decision = judge.judge(call("Edit", project, file_path=str(project / path)))
        assert decision.rule == PROTECTED_PATH, path


def test_req_001_1_notebook_edit_is_judged_by_its_path(judge: Judge, project: Path) -> None:
    """NotebookEdit names its file in notebook_path (REQ-001.1)."""
    blocked = judge.judge(call("NotebookEdit", project, notebook_path="tools/ci/x.ipynb"))
    allowed = judge.judge(call("NotebookEdit", project, notebook_path="src/x.ipynb"))
    assert blocked.rule == PROTECTED_PATH
    assert allowed.outcome is Outcome.ALLOW


def test_req_001_1_reason_names_the_pattern(judge: Judge, project: Path) -> None:
    """The reason names the protected pattern and how to proceed (BR5.4, REQ-001.1)."""
    decision = judge.judge(call("Write", project, file_path=str(project / ".mcp.json")))
    assert decision.reason is not None
    assert "rule protected-path" in decision.reason
    assert ".mcp.json is a protected path" in decision.reason


def test_req_001_1_check_edit_blocks_a_path_it_cannot_normalise(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    rules = PathRules(policy, ProtectedSet(policy.protected_paths, str(project), str(home)), "/")
    finding = rules.check_edit([""], str(project))
    assert finding is not None
    assert finding.rule == PROTECTED_PATH
    assert finding.pattern is None


# Shell: protected paths -----------------------------------------------------

BLOCKED_SHELL = [
    "echo x > .mcp.json",
    "echo x >> ./.MCP.json",
    "printf x > src/../.mcp.json",
    "echo x > {project}/.github/workflows/ci.yml",
    "echo x >| .git/config",
    "cp README.md .github/workflows/new.yml",
    "mv .mcp.json old.json",
    "rm -rf tools",
    "rm -rf .",
    "rm -r ./TOOLS",
    "touch tools/ci/new.sh",
    "sed -i '' s/a/b/ tools/claude-hooks/guard.py",
    "echo x | tee -a docs/evidence/hook-audit.jsonl",
    "ln -sf /dev/null .git/config",
    "chmod +w infra/azure/permanent/coding_agent_role.tf",
    "rsync -a src/ .claude/",
    "truncate -s 0 docs/evidence/hook-audit.jsonl",
    "echo x >> ~/.zshrc",
    "cp x ~/.gitconfig",
    "echo x > {home}/.config/sre-lab-guard/identity.toml",
    "rm /opt/homebrew/bin/uv",
    "cd .github && rm workflows/ci.yml",
    "cd tools; touch claude-hooks/new.py",
    "cd docs/evidence && echo x > hook-audit.jsonl",
    "pushd docs/evidence; echo x > hook-audit.jsonl",
    "F=.mcp.json; echo x > $F",
    "export F=.mcp.json",
    "for f in .mcp.json README.md; do echo x > $f; done",
    "echo x > .mc?.json",
    "touch .github/*/new.yml",
    "touch .mcp.{json,yaml}",
    'bash -c "rm -rf tools"',
    "sh <<EOF\nrm .mcp.json\nEOF",
    "zsh <<< 'touch .github/x'",
    "eval 'rm .mcp.json'",
    "python3 -c \"open('.mcp.json', 'w').write('x')\"",
    "node -e \"require('fs').rmSync('.github', {recursive: true})\"",
    "vim .mcp.json",
    "cat > .claude/settings.local.json <<EOF\n{}\nEOF",
    "cat .mcp.json > copy.json",
    "git checkout -- .mcp.json",
    "git checkout -- tools",
    "git checkout .",
    "git restore --source=HEAD~1 .github",
    "git -C tools checkout .",
    "/usr/bin/git restore .",
    "git $SUB .",
    "git -c core.pager=less diff .github",
    "git diff --output=x.txt .github",
    "git log -c .github",
    "rg --pre ./x.sh pattern .github",
    "less -o out.txt .mcp.json",
    "less '+!touch x' .mcp.json",
    "file -C -m x .mcp.json",
    "LESSOPEN='|x.sh %s' less .mcp.json",
    "PATH=/usr/local/sbin cat .mcp.json",
    "alias cat=tee; cat .mcp.json",
    "/bin/cat .mcp.json",
    "echo disableAllHooks",
    "echo '{\"allowManagedHooksOnly\": false}' > src/x.json",
    "uv run python tools/ci/check_pins.py",
]

UNRESOLVED_WRITES = [
    "rm $X",
    "rm -rf $(cat list.txt)",
    "cd $DIR && rm a.txt",
    "source env.sh; rm a.txt",
    "ls | xargs rm",
    "find src -exec rm {} +",
    "echo x > $OUT",
    "echo x > ${OUT:-a.txt}",
    "cp a.txt `cat dest`",
    "git checkout $BRANCH",
]

ALLOWED_SHELL = [
    "ls -la",
    "pwd",
    "cat README.md",
    "git status",
    "git log --oneline -5",
    "uv run pytest tests/u2 -q",
    "echo hello > src/out.txt",
    "rm -rf build/scratch",
    "cp README.md src/",
    "mkdir -p build/x",
    "find src -name '*.pyc' -delete",
    "find . -name '*.py'",
    "for f in src/*.py; do wc -l $f; done",
    "cd src && touch new.py",
    "cd src; echo x > hook-audit.jsonl",
    "echo x > /dev/null",
    "ls .github 2>/dev/null",
    "echo x 2>&1",
    "X=1; echo $X > src/out.txt",
    "cat ~/notes/todo.txt",
    "touch .mcp.json.bak",
    "echo x > .github-notes.md",
    "rm -rf my.github.io",
    "rm $HOME/notes/todo.txt",
    "git -C build/wt-example checkout -b feat/REQ-001-example",
    "git -C build/wt-example switch main",
    "git -C build/wt-example pull",
    "cd build/wt-example && git stash list",
    "git -C build/wt-example checkout -- src/app.py",
    "git add . && git commit -m example",
    "git --version",
    "git -C src status",
]

KNOWN_READS = [
    "cat .mcp.json",
    "head -n 5 .github/workflows/ci.yml",
    "tail tools/ci/check_pins.sh",
    "grep -rn guard tools/claude-hooks",
    "rg -n x .github",
    "wc -l docs/evidence/hook-audit.jsonl",
    "ls -la .claude",
    "stat .git/config",
    "file .mcp.json",
    "diff .mcp.json README.md",
    "shasum -a 256 tools/claude-hooks/guard.py",
    "less -R .mcp.json",
    "git diff -- .github",
    "git --no-pager diff .github",
    "git -C . log --oneline -- .mcp.json",
    "git show HEAD:.mcp.json",
    "git status .github",
    "git blame tools/ci/check_pins.sh",
    "cd .github && ls",
    "pushd tools/ci && popd",
    "cat .mcp.json | wc -l",
    "rg disableAllHooks .",
    "grep -n allowManagedHooksOnly ~/.claude/settings.json",
    "cat ~/.zshrc",
    "cat {project}/.git/config",
]


@pytest.mark.parametrize("template", BLOCKED_SHELL)
def test_req_002_1_shell_that_names_a_protected_path_is_blocked(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """A segment naming a protected path is blocked unless a known read (BR1.3, REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule == PROTECTED_PATH_SHELL
    assert decision.tool_type is ToolType.SHELL


@pytest.mark.parametrize("command", UNRESOLVED_WRITES)
def test_req_002_1_write_to_an_unknown_path_is_blocked(
    judge: Judge, project: Path, command: str
) -> None:
    """A write whose target the guard cannot work out is blocked (BR1.3, REQ-002.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.rule == PROTECTED_PATH_SHELL
    assert decision.reason is not None
    assert "cannot work out" in decision.reason


@pytest.mark.parametrize("template", ALLOWED_SHELL)
def test_req_002_1_shell_away_from_protected_paths_is_allowed(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """Ordinary work in the project goes ahead, branch work in a worktree (REQ-002.1)."""
    add_worktree(project, "wt-example")
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.ALLOW, decision.reason


@pytest.mark.parametrize("template", KNOWN_READS)
def test_req_002_1_known_read_of_a_protected_path_is_allowed(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """A read on the policy's list may name a protected path (BR1.3, REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.ALLOW, decision.reason


def test_req_002_1_shell_reason_names_the_pattern(judge: Judge, project: Path) -> None:
    decision = judge.judge(bash("echo x > .mcp.json", project))
    assert decision.reason is not None
    assert "names .mcp.json, which the guard protects" in decision.reason


def test_req_002_1_relative_spelling_from_a_nested_directory(judge: Judge, project: Path) -> None:
    """From the folder that holds a protected file, its bare name names it (SD-3, REQ-002.1)."""
    evidence = project / "docs" / "evidence"
    script = "python3 -c \"open('{name}', 'a')\""
    blocked = judge.judge(bash(script.replace("{name}", "hook-audit.jsonl"), evidence))
    assert blocked.rule == PROTECTED_PATH_SHELL
    other = judge.judge(bash(script.replace("{name}", "other.jsonl"), evidence))
    assert other.outcome is Outcome.ALLOW
    elsewhere = judge.judge(bash(script.replace("{name}", "hook-audit.jsonl"), project / "src"))
    assert elsewhere.outcome is Outcome.ALLOW


def test_req_002_1_inside_a_protected_folder_only_reads_pass(judge: Judge, project: Path) -> None:
    """Inside a protected folder every relative word lies under it, so only reads pass."""
    github = project / ".github"
    assert judge.judge(bash("ls; cat workflows/ci.yml", github)).outcome is Outcome.ALLOW
    assert judge.judge(bash("echo hi", github)).rule == PROTECTED_PATH_SHELL
    assert judge.judge(bash("python3 x.py", github)).rule == PROTECTED_PATH_SHELL


def test_req_002_1_folder_above_a_protected_path_with_a_reader(judge: Judge, project: Path) -> None:
    """Naming a folder above a protected path only matters when the segment writes."""
    assert judge.judge(bash("ls tools", project)).outcome is Outcome.ALLOW
    assert judge.judge(bash("wc -l tools/*/x", project)).outcome is Outcome.ALLOW
    assert judge.judge(bash("rm -rf to*", project)).rule == PROTECTED_PATH_SHELL


# Shell: credential stores ---------------------------------------------------

CREDENTIAL_COMMANDS = [
    "cat ~/.azure/azureProfile.json",
    "ls ~/.azure",
    "cat {home}/.aws/credentials",
    "grep -r token ~/.config/gh",
    "cat ~/.aws/sso/cache/token.json",
    "cat ~/.config/sre-lab-agent/azure/azureProfile.json",
    "cat $HOME/.AZURE/azureProfile.json",
    "cd ~ && cat .azure/azureProfile.json",
    "cd ~/.config && cat gh/hosts.yml",
    "cat ~/.az*/azureProfile.json",
    "cat ~/.a{zure,ws}/x",
    "cat .azure/azureProfile.json",
    "D=~/.azure; cat $D/x",
    "echo $(cat ~/.aws/credentials)",
    "AZURE_CONFIG_DIR=~/.config/sre-lab-agent/azure printenv",
    "python3 -c \"print(open('{home}/.config/gh/hosts.yml').read())\"",
    "~/.azure/bin/tool",
    "tar czf out.tgz ~",
    "cp -r ~/.config backup",
    "rm -rf ../..",
    "grep -r token ~/.a*",
    "zip -r out.zip {home}",
    "ls ~ && cat ~/.config/gh/hosts.yml",
    "bash -c 'cat ~/.aws/credentials'",
    "cat <<EOF\n~/.azure\nEOF",
    "ls ~/.azure 2>/dev/null",
]

ANCESTOR_READS = [
    "ls ~",
    "ls -la ~/.config",
    "cd ~ && ls",
    "echo ~",
    "stat ~/.aws",
    "ls ../..",
    "cd ~/.config && pwd",
    "realpath ~/.config",
]


@pytest.mark.parametrize("template", CREDENTIAL_COMMANDS)
def test_req_002_1_shell_that_names_a_credential_store_is_blocked(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """Any segment naming a credential store is blocked, reads included (BR1.5, REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule == CREDENTIAL_STORE


@pytest.mark.parametrize("command", ANCESTOR_READS)
def test_req_002_1_listing_a_folder_above_a_store_is_allowed(
    judge: Judge, project: Path, command: str
) -> None:
    """A command that only lists or moves may name a folder above a store (REQ-002.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, decision.reason


def test_req_002_1_credential_store_wins_over_protected_path(judge: Judge, project: Path) -> None:
    """A segment naming both is blocked as credential-store, the stricter rule (BR1.5)."""
    decision = judge.judge(bash("cp ~/.aws/credentials .github/x", project))
    assert decision.rule == CREDENTIAL_STORE
    assert decision.reason is not None
    assert "~/.aws/credentials, a credential store" in decision.reason


def test_req_002_1_path_change_makes_an_ancestor_reader_unsafe(judge: Judge, project: Path) -> None:
    """After a PATH change, ls may be anything, so a folder above a store counts."""
    assert judge.judge(bash("ls ~", project)).outcome is Outcome.ALLOW
    assert judge.judge(bash("PATH=/usr/local/sbin ls ~", project)).rule == CREDENTIAL_STORE
    changed = judge.judge(bash("PATH=/usr/local/sbin; cat .mcp.json", project))
    assert changed.rule == PROTECTED_PATH_SHELL


SEPARATOR_COMMANDS = [
    "cut -d/ -f1",
    "cut -d / -f1",
    "cut -f1 -d/",
    "cut --delimiter=/ -f1",
    "cut -d~ -f1",
    "git status --short | cut -d/ -f1-3 | sort | uniq -c",
    "awk -F/ '{print $1}'",
    "awk -F / '{print $1}'",
    "sort -t/ -k2",
    "paste -d/ a b",
    "join -t/ a b",
    "column -t -s/",
]

SEPARATOR_STILL_BLOCKED = [
    "cut -d/ -f1 ~/.azure/azureProfile.json",
    "awk -F/ '{print $1}' ~/.config/gh/hosts.yml",
    "cut -d/ -f1 ~",
    "cut -d/ -- /",
    "cut -f1 -- -d/",
    "./cut -d/ -f1",
    "PATH=/usr/local/sbin cut -d/ -f1",
    "tar -C/ -cf out.tar .",
]


@pytest.mark.parametrize("command", SEPARATOR_COMMANDS)
def test_req_002_1_a_field_separator_is_not_a_folder(
    judge: Judge, project: Path, command: str
) -> None:
    """``cut -d/`` splits on ``/``; it names no folder above a store (REQ-002.1).

    The guard refused ``git status --short | cut -d/ -f1-3`` as credential-store on
    2026-12-20, taking the separator for the root folder.
    """
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, decision.reason


@pytest.mark.parametrize("command", SEPARATOR_STILL_BLOCKED)
def test_req_002_1_only_the_separator_is_spared(judge: Judge, project: Path, command: str) -> None:
    """The file operands still count, and so do another program, a changed PATH, the
    words after ``--`` and a flag that is not a separator, such as ``tar -C/``."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule == CREDENTIAL_STORE


def test_req_002_1_cd_alone_reaches_home(judge: Judge, project: Path) -> None:
    """After a bare cd, a relative folder above a store is judged from home (REQ-002.1)."""
    assert judge.judge(bash("rm -rf .config", project)).outcome is Outcome.ALLOW
    assert judge.judge(bash("cd; rm -rf .config", project)).rule == CREDENTIAL_STORE


def test_req_002_1_scripts_are_judged_by_the_file_they_name(judge: Judge, project: Path) -> None:
    """Running a protected script is not a read; a script elsewhere is not opened (SD-4)."""
    assert judge.judge(bash("bash tools/ci/check_pins.sh", project)).rule == PROTECTED_PATH_SHELL
    assert judge.judge(bash("bash ~/.azure/x.sh", project)).rule == CREDENTIAL_STORE
    assert judge.judge(bash("bash src/build.sh", project)).outcome is Outcome.ALLOW


# Read tools: credential stores ----------------------------------------------

BLOCKED_READS = [
    ("Read", {"file_path": "{home}/.azure/azureProfile.json"}),
    ("Read", {"file_path": "{home}/.AWS/credentials"}),
    ("Read", {"file_path": "{home}/.config/sre-lab-agent/azure/azureProfile.json"}),
    ("Read", {"file_path": "{home}/.config/gh/../gh/hosts.yml"}),
    ("Read", {"file_path": "{home}/linked-gh/hosts.yml"}),
    ("Grep", {"pattern": "token", "path": "{home}/.config/gh"}),
    ("Grep", {"pattern": "token", "path": "{home}"}),
    ("Grep", {"pattern": "token", "path": "{home}/.config"}),
    ("Grep", {"pattern": "token", "path": "{home}/.aws/sso/cache/token.json"}),
    ("Glob", {"pattern": "*", "path": "{home}/.azure"}),
    ("Glob", {"pattern": ".azure/*", "path": "{home}"}),
    ("Glob", {"pattern": "../.azure/*", "path": "{home}/notes"}),
    ("Glob", {"pattern": "{home}/.aws/sso/cache/*.json"}),
]

ALLOWED_READS = [
    ("Read", {"file_path": "{home}/.aws/config"}),
    ("Read", {"file_path": "{home}/.zshrc"}),
    ("Read", {"file_path": "{project}/.claude/settings.json"}),
    ("Read", {"file_path": "README.md"}),
    ("Grep", {"pattern": "token"}),
    ("Grep", {"pattern": "token", "path": ""}),
    ("Grep", {"pattern": "token", "path": "{home}/notes"}),
    ("Grep", {"pattern": "token", "path": "{project}", "glob": "*.py"}),
    ("Glob", {"pattern": "*", "path": "{home}"}),
    ("Glob", {"pattern": "*/*.yml", "path": "{home}/notes"}),
    ("Glob", {"pattern": "**/*.py"}),
    ("Glob", {"pattern": "**/hosts.yml", "path": "{home}/.config"}),
    ("Glob", {"pattern": ".{azure,aws}/*", "path": "{home}"}),
]


def _read_input(fields: dict[str, str], project: Path, home: Path) -> dict[str, object]:
    return {key: _path(value, project, home) for key, value in fields.items()}


@pytest.mark.parametrize(("tool", "fields"), BLOCKED_READS)
def test_req_002_1_read_tools_in_a_credential_store_are_blocked(
    judge: Judge, project: Path, home: Path, tool: str, fields: dict[str, str]
) -> None:
    """Read, Grep and Glob cannot read a store; Grep cannot search one from above (REQ-002.1)."""
    (home / "linked-gh").symlink_to(home / ".config" / "gh")
    decision = judge.judge(call(tool, project, **_read_input(fields, project, home)))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule == CREDENTIAL_STORE
    assert decision.tool_type is ToolType.OTHER
    assert decision.reason is not None
    assert "a credential store" in decision.reason


@pytest.mark.parametrize(("tool", "fields"), ALLOWED_READS)
def test_req_002_1_read_tools_outside_the_stores_are_allowed(
    judge: Judge, project: Path, home: Path, tool: str, fields: dict[str, str]
) -> None:
    """Reads outside the stores pass, and Glob may list names above a store (REQ-002.1)."""
    decision = judge.judge(call(tool, project, **_read_input(fields, project, home)))
    assert decision.outcome is Outcome.ALLOW, decision.reason


def test_req_002_1_grep_from_a_working_directory_above_a_store_is_blocked(
    judge: Judge, home: Path
) -> None:
    """Grep with no path searches the working directory, here the home folder (REQ-002.1)."""
    assert judge.judge(call("Grep", home, pattern="token")).rule == CREDENTIAL_STORE
    assert judge.judge(call("Glob", home, pattern="*")).outcome is Outcome.ALLOW


@pytest.mark.parametrize(
    ("tool", "fields"),
    [
        ("Read", {}),
        ("Read", {"file_path": ""}),
        ("Read", {"file_path": 3}),
        ("Read", {"file_path": "a\x00b"}),
        ("Grep", {"pattern": "x", "path": ["a"]}),
        ("Glob", {"pattern": 7}),
        ("Glob", {"pattern": "a\x00*"}),
    ],
)
def test_req_002_1_read_tools_with_unreadable_input_are_blocked(
    judge: Judge, project: Path, tool: str, fields: dict[str, object]
) -> None:
    """A read tool's path or pattern the guard cannot read is blocked (BR5.1, REQ-005.1)."""
    decision = judge.judge(call(tool, project, **fields))
    assert decision.rule == GUARD_INPUT
    assert decision.tool_type is ToolType.OTHER


def test_req_002_1_read_check_blocks_a_path_it_cannot_resolve(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """The path rules fail closed on an unknown part in a read tool's path or pattern."""
    rules = PathRules(
        policy, ProtectedSet(policy.protected_paths, str(project), str(home)), str(home)
    )
    unknown = "a\x00b"
    assert rules.check_read(unknown, str(project), recursive=False) is not None
    finding = rules.check_read(str(project), str(project), recursive=False, pattern=unknown)
    assert finding is not None
    assert finding.rule == CREDENTIAL_STORE


# Shell: protected programs ---------------------------------------------------

PROTECTED_PROGRAMS = [
    # Every spelling of the path
    "tools/claude-hooks/land-staged.sh",
    "./tools/claude-hooks/land-staged.sh",
    "{project}/tools/claude-hooks/land-staged.sh",
    "TOOLS/Claude-Hooks/land-staged.sh",
    "src/../tools/claude-hooks/land-staged.sh",
    "tools/ci/check_pins.sh .github/workflows/ci.yml",
    "./tools/ci/check_pins.sh",
    "cd tools/claude-hooks && ./land-staged.sh",
    "cd tools; claude-hooks/land-staged.sh",
    # Behind the wrappers the analyser unwraps
    "env tools/claude-hooks/land-staged.sh",
    "env -u EXAMPLE tools/claude-hooks/land-staged.sh",
    "exec ./tools/claude-hooks/land-staged.sh",
    "command tools/claude-hooks/land-staged.sh",
    "nohup tools/claude-hooks/land-staged.sh",
    "time tools/claude-hooks/land-staged.sh",
    "timeout 5 tools/claude-hooks/land-staged.sh",
    "nice -n 5 tools/claude-hooks/land-staged.sh",
    "echo x | xargs tools/claude-hooks/land-staged.sh",
    "find src -exec tools/claude-hooks/land-staged.sh {} +",
    # Through source, a shell or an interpreter
    "source tools/claude-hooks/land-staged.sh",
    ". ./tools/claude-hooks/land-staged.sh",
    "bash tools/claude-hooks/land-staged.sh",
    "zsh ./tools/claude-hooks/land-staged.sh",
    "sh -c tools/claude-hooks/land-staged.sh",
    "/bin/bash -c './tools/claude-hooks/land-staged.sh'",
    "bash <<EOF\ntools/claude-hooks/land-staged.sh\nEOF",
    "python3 tools/claude-hooks/guard.py",
    "uv run python tools/claude-hooks/guard.py",
    # Claude Code's launcher and install folder
    "~/.local/bin/claude -p hello",
    "{home}/.local/bin/claude --settings build/scratch/x.json -p hello",
    "$HOME/.local/bin/claude -p hello",
    "{home}/.local/share/claude/versions/9.9.9 -p hello",
    "env {home}/.local/bin/claude -p hello",
    # A changed PATH that finds a program in the protected folder it runs in
    "cd tools/claude-hooks && PATH=.:$PATH land-staged.sh",
    "cd tools/claude-hooks; export PATH=$PWD:$PATH; land-staged.sh",
]

UNRESOLVED_PROGRAMS = [
    "cd $DIR && ./run.sh",
    "source env.sh; ./run.sh",
    "cd $(git rev-parse --show-toplevel) && tools/x.sh",
]

ALLOWED_PROGRAMS = [
    "uv run pytest tests -q",
    "uv run pytest tests/u2 -q",
    ".venv/bin/python -m pytest tests -q",
    "./src/build.sh",
    "src/build.sh --check",
    "/usr/bin/env python3 src/app.py",
    "/opt/homebrew/bin/uv --version",
    "/opt/homebrew/bin/gh --version",
    "{home}/.local/share/uv/python/cpython-3.12.0/bin/python3 -c 'print(1)'",
    "{home}/.cache/uv/archive-v0/example/bin/ruff check src",
    "cat tools/claude-hooks/land-staged.sh",
    "ls tools/claude-hooks",
    "cd tools/claude-hooks && ls",
    "PATH=/usr/bin:$PATH ls src",
    "claude-notes.sh",
]


@pytest.mark.parametrize("template", PROTECTED_PROGRAMS)
def test_req_002_1_protected_program_is_blocked_in_every_form(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """A protected script or Claude Code's launcher, run by any path, behind any wrapper,
    through source, a shell or an interpreter, is blocked (REQ-002.1, REQ-014.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.BLOCK, template
    assert decision.rule == PROTECTED_PATH_SHELL, (decision.rule, template)


@pytest.mark.parametrize("command", UNRESOLVED_PROGRAMS)
def test_req_002_1_program_from_an_unknown_folder_is_blocked(
    judge: Judge, project: Path, command: str
) -> None:
    """A program given by a relative path from a folder the guard cannot know is blocked,
    since it could be a protected one (REQ-002.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.rule == PROTECTED_PATH_SHELL
    assert decision.reason is not None
    assert "runs a program from" in decision.reason


@pytest.mark.parametrize("template", ALLOWED_PROGRAMS)
def test_req_002_1_ordinary_and_runnable_programs_are_allowed(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """Programs outside the protected paths, the runnable ones (uv, the Homebrew CLIs,
    uv's Pythons and cache) and reads of a protected script pass (REQ-002.1, REQ-015.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.ALLOW, (decision.reason, template)


def test_req_002_1_program_through_a_link_is_blocked(
    judge: Judge, project: Path, home: Path
) -> None:
    """A link to a protected program resolves to it, from the project or the home (REQ-002.1)."""
    script = project / "tools" / "claude-hooks" / "land-staged.sh"
    script.write_text("example\n", encoding="utf-8")
    (project / "src" / "run.sh").symlink_to(script)
    version = home / ".local" / "share" / "claude" / "versions" / "9.9.9"
    version.parent.mkdir(parents=True)
    version.write_text("example\n", encoding="utf-8")
    (home / "bin").mkdir()
    (home / "bin" / "cc").symlink_to(version)
    for command in ("./src/run.sh", f"{home}/bin/cc -p hello"):
        decision = judge.judge(bash(command, project))
        assert decision.rule == PROTECTED_PATH_SHELL, command
    assert judge.judge(bash("cat src/run.sh", project)).outcome is Outcome.ALLOW


def test_req_002_1_program_reason_names_the_pattern(judge: Judge, project: Path) -> None:
    """The block names the protected folder the program is in (BR5.4, REQ-002.1)."""
    decision = judge.judge(bash("./tools/claude-hooks/land-staged.sh", project))
    assert decision.reason is not None
    assert "names tools/claude-hooks/, which the guard protects" in decision.reason


# Shell: commands that write a protected path without naming it -----------------

WRITERS = [
    ("uv python install 3.12", "~/.local/share/uv/python/"),
    ("uv python install --reinstall 3.12", "~/.local/share/uv/python/"),
    ("uv --directory src python install 3.12", "~/.local/share/uv/python/"),
    (
        "env UV_PYTHON_INSTALL_MIRROR=https://example.invalid uv python install",
        "~/.local/share/uv/python/",
    ),
    ("/opt/homebrew/bin/uv python upgrade", "~/.local/share/uv/python/"),
    ("uv python uninstall 3.12", "~/.local/share/uv/python/"),
    ("uv python install $VERSION", "~/.local/share/uv/python/"),
    ("uv tool install example-tool", "~/.local/share/uv/"),
    ("uv tool upgrade --all", "~/.local/share/uv/"),
    ("uv tool uninstall example-tool", "~/.local/share/uv/"),
    ("uv cache clean", "~/.cache/uv/"),
    ("uv cache prune --ci", "~/.cache/uv/"),
    ("uv self update", "/opt/homebrew/bin/uv"),
]

NOT_WRITERS = [
    "uv run pytest tests -q",
    "uv sync",
    "uv --version",
    "uv python list",
    "uv python find 3.12",
    "uv python dir",
    "uv cache dir",
    "uv tool list",
    "uv tool run ruff --version",
    "uvx ruff --version",
    "uv run python -c 'print(1)'",
]


@pytest.mark.parametrize(("command", "pattern"), WRITERS)
def test_req_005_2_command_that_writes_uv_s_folders_is_blocked(
    judge: Judge, project: Path, command: str, pattern: str
) -> None:
    """uv's own installs, upgrades and clean-ups write its Pythons, tools and cache without
    naming them, so they are blocked and named (REQ-005.2, REQ-002.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.rule == PROTECTED_PATH_SHELL, command
    assert decision.reason is not None
    assert f"names {pattern}," in decision.reason


@pytest.mark.parametrize("command", NOT_WRITERS)
def test_req_005_2_uv_reads_and_test_runs_are_allowed(
    judge: Judge, project: Path, command: str
) -> None:
    """uv's runs, syncs and listings are not writers of its folders (REQ-005.2, REQ-015.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, (decision.reason, command)


def test_req_005_2_writer_with_an_unknown_subcommand_is_unparsed(
    judge: Judge, project: Path
) -> None:
    """A uv subcommand the guard cannot know could be a writer, so it blocks (BR5.2, REQ-005.2)."""
    assert judge.judge(bash("uv $SUB install", project)).rule == UNPARSED_COMMAND
    assert judge.judge(bash("echo 3.12 | xargs uv python", project)).rule == UNPARSED_COMMAND


# Paths that the guard-gaps fix protects --------------------------------------

NEW_STORES = [
    "cat ~/.ssh/id_ed25519",
    "ls ~/.ssh",
    "cat {home}/.ssh/config",
    "ssh-keygen -l -f ~/.ssh/id_ed25519.pub",
    "cp ~/.ssh/id_ed25519 src/key",
    "cat ~/.local/share/uv/credentials/credentials.toml",
    "rm -rf ~/.local/share/uv",
]

NEW_PROTECTED_WRITES = [
    "touch ~/.local/bin/claude",
    "ln -sf {project}/src/x ~/.local/bin/claude",
    "echo x > {home}/.local/share/claude/versions/x",
    "rm -rf ~/.cache/uv",
    "rm -rf ~/.local/share/uv/python",
    "cp src/app.py ~/.local/share/uv/python/x",
]

NEW_PROTECTED_READS = [
    "ls ~/.local/share/uv",
    "ls ~/.local/share/uv/python",
    "cat ~/.cache/uv/CACHEDIR.TAG",
    "ls -la ~/.local/bin/claude",
    "cat ~/.local/share/claude/versions/x",
]


@pytest.mark.parametrize("template", NEW_STORES)
def test_req_002_1_ssh_and_uv_credentials_are_credential_stores(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """~/.ssh/ and uv's stored credentials may not be named, not even to read (REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.rule == CREDENTIAL_STORE, template


@pytest.mark.parametrize("template", NEW_PROTECTED_WRITES)
def test_req_002_1_claude_code_and_uv_folders_refuse_writes(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """Claude Code's launcher and folder and uv's folders refuse shell writes (REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.rule == PROTECTED_PATH_SHELL, template


@pytest.mark.parametrize("template", NEW_PROTECTED_READS)
def test_req_002_1_claude_code_and_uv_folders_allow_reads(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """Plain reads of those folders stay allowed (REQ-002.1, REQ-015.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.ALLOW, (decision.reason, template)


@pytest.mark.parametrize(
    "path",
    [
        "{home}/.ssh/config",
        "{home}/.local/bin/claude",
        "{home}/.local/share/claude/versions/x",
        "{home}/.local/share/uv/tools/x",
        "{home}/.cache/uv/x",
    ],
)
def test_req_001_1_edit_of_the_new_protected_paths_is_blocked(
    judge: Judge, project: Path, home: Path, path: str
) -> None:
    """The file-edit tools cannot change them either (REQ-001.1)."""
    decision = judge.judge(call("Write", project, file_path=_path(path, project, home)))
    assert decision.rule == PROTECTED_PATH


def test_req_002_1_read_tools_in_ssh_are_blocked(judge: Judge, project: Path, home: Path) -> None:
    """Read and Grep cannot read SSH keys (REQ-002.1)."""
    key = str(home / ".ssh" / "id_ed25519")
    assert judge.judge(call("Read", project, file_path=key)).rule == CREDENTIAL_STORE
    grep = call("Grep", project, pattern="PRIVATE", path=str(home / ".ssh"))
    assert judge.judge(grep).rule == CREDENTIAL_STORE


# Paths where planted code would run later outside the guard ---------------------

PLANTED_WRITES = [
    ("echo x > .git/hooks/pre-commit", ".git/"),
    ("cp src/hook.sh .git/hooks/pre-push", ".git/"),
    ("chmod +x .git/hooks/pre-commit", ".git/"),
    ("ln -s ../../src/hook.sh .git/hooks/post-checkout", ".git/"),
    ("echo x >> .git/info/attributes", ".git/"),
    ("echo x > {project}/.git/worktrees/wt/config.worktree", ".git/"),
    ("echo x > .claude/hooks/aidlc-x.ts", ".claude/"),
    ("cp src/x.md .claude/agents/x.md", ".claude/"),
    ("echo x > .claude/tools/aidlc-x.ts", ".claude/"),
    ("echo x > ~/.claude/CLAUDE.md", "~/.claude/CLAUDE.md"),
    ("mkdir -p ~/.claude/skills/x", "~/.claude/skills/"),
    ("cp src/x.md {home}/.claude/commands/x.md", "~/.claude/commands/"),
    ("echo x > ~/.claude/rules/x.md", "~/.claude/rules/"),
    ("touch ~/.claude/hooks/x.sh", "~/.claude/hooks/"),
    ("echo x > ~/.claude/plugins/x/hooks/hooks.json", "~/.claude/plugins/"),
    ("echo x > ~/.claude/shell-snapshots/snapshot-zsh-x.sh", "~/.claude/shell-snapshots/"),
    ("echo x > ~/.claude/session-env/x/hook-0.sh", "~/.claude/session-env/"),
    ("echo x > ~/.config/git/config", "~/.config/git/"),
    ("echo x > ~/.config/git/attributes", "~/.config/git/"),
    ("cp src/tool ~/.local/bin/aidlc", "~/.local/bin/"),
    ("ln -sf {project}/src/tool ~/.local/bin/new-tool", "~/.local/bin/"),
    ("cp src/x.plist ~/Library/LaunchAgents/example.agent.plist", "~/Library/LaunchAgents/"),
    ("cp src/tool /opt/homebrew/bin/new-tool", "/opt/homebrew/"),
    ("echo x > /opt/homebrew/lib/node_modules/x/index.js", "/opt/homebrew/"),
]

PLANTED_PROGRAMS = [
    ("~/.local/bin/aidlc engine orchestrate next", "~/.local/bin/"),
    ("{home}/.local/bin/new-tool", "~/.local/bin/"),
    ("/opt/homebrew/bin/new-tool --version", "/opt/homebrew/"),
    ("/opt/homebrew/opt/example/bin/example", "/opt/homebrew/"),
    (".git/hooks/pre-commit", ".git/"),
    ("bash .claude/hooks/x.sh", ".claude/"),
]

ORDINARY_WORK = [
    "cat .git/HEAD",
    "ls .git/hooks",
    "cat .claude/settings.json",
    "ls ~/.claude/skills",
    "cat ~/.claude/CLAUDE.md",
    "ls ~/.local/bin",
    "ls -la ~/.local/bin/claude",
    "ls ~/Library/LaunchAgents",
    "ls /opt/homebrew/bin",
    "git status",
    "git add src/app.py",
    "git commit -m 'feat: example (REQ-014)'",
    "git fetch origin",
    "git push origin feat/REQ-014-example",
    "git worktree add build/wt-example -b feat/REQ-014-example",
    "git log --oneline -5",
    "git diff --stat",
    "ls ~/.claude/projects",
    "cat ~/.claude/plans/example-plan.md",
    "echo x > .gitignore",
    "aidlc engine orchestrate next",
    "/opt/homebrew/bin/uv run pytest tests -q",
    "/opt/homebrew/bin/az --version",
]


@pytest.mark.parametrize(("template", "pattern"), PLANTED_WRITES)
def test_req_014_1_writes_where_planted_code_would_run_are_blocked(
    judge: Judge, project: Path, home: Path, template: str, pattern: str
) -> None:
    """git's folder and hooks, .claude/, what Claude Code loads at user level, git's XDG
    folder, the folder on PATH, Homebrew and the login agents refuse shell writes
    (REQ-014.1, REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.rule == PROTECTED_PATH_SHELL, (decision.rule, template)
    assert decision.reason is not None
    assert f"names {pattern}," in decision.reason


@pytest.mark.parametrize(("template", "pattern"), PLANTED_PROGRAMS)
def test_req_014_1_programs_in_those_folders_do_not_run(
    judge: Judge, project: Path, home: Path, template: str, pattern: str
) -> None:
    """A program in one of those folders, given by its path, is blocked unless the deepest
    protected path that holds it is runnable (REQ-014.1, REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.rule == PROTECTED_PATH_SHELL, (decision.rule, template)
    assert decision.reason is not None
    assert f"names {pattern}," in decision.reason


@pytest.mark.parametrize("template", ORDINARY_WORK)
def test_req_014_1_reads_ordinary_git_and_the_session_s_own_files_pass(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """Reads of those folders, ordinary git, the session's memory and plans, aidlc by name
    and the runnable Homebrew CLIs stay allowed (REQ-014.1, REQ-015.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.ALLOW, (decision.reason, template)


def test_req_014_1_claude_code_s_file_sign_in_is_a_credential_store(
    judge: Judge, project: Path, home: Path
) -> None:
    """~/.claude/.credentials.json may not be named or read, by the shell or a read tool
    (REQ-002.1, REQ-014.1)."""
    path = home / ".claude" / ".credentials.json"
    assert judge.judge(bash("cat ~/.claude/.credentials.json", project)).rule == CREDENTIAL_STORE
    assert judge.judge(call("Read", project, file_path=str(path))).rule == CREDENTIAL_STORE
    assert judge.judge(call("Write", project, file_path=str(path))).rule == PROTECTED_PATH


def test_req_014_1_edit_through_a_link_inside_a_protected_folder_is_blocked(
    judge: Judge, project: Path, home: Path
) -> None:
    """An edit counts the path as written too, so a link inside a protected folder that
    points out of it is protected: an edit through it would replace what the folder holds
    (REQ-001.1, REQ-014.1)."""
    (project / ".claude").mkdir(exist_ok=True)
    (project / ".claude" / "linked").symlink_to(project / "src")
    folder = home / ".local" / "bin"
    folder.mkdir(parents=True)
    (home / "elsewhere").mkdir()
    (folder / "tool").symlink_to(home / "elsewhere" / "tool")
    for path in (project / ".claude" / "linked" / "x.md", folder / "tool"):
        decision = judge.judge(call("Write", project, file_path=str(path)))
        assert decision.rule == PROTECTED_PATH, path
    for path in (project / "src" / "x.md", home / "elsewhere" / "tool"):
        decision = judge.judge(call("Write", project, file_path=str(path)))
        assert decision.outcome is Outcome.ALLOW, path


def test_req_014_1_edit_through_a_linked_project_path_is_blocked(
    policy: GuardPolicy, tmp_path: Path, project: Path, home: Path
) -> None:
    """When the session reaches the project through a link, a link inside its .claude/ is
    still protected: the folder counts as configured, not only with links followed
    (REQ-001.1, REQ-014.1)."""
    alias = tmp_path / "alias"
    alias.symlink_to(project)
    (project / ".claude").mkdir(exist_ok=True)
    (project / ".claude" / "linked").symlink_to(project / "src")
    rules = PathRules(policy, ProtectedSet(policy.protected_paths, str(alias), str(home)), "/")
    finding = rules.check_edit([str(alias / ".claude" / "linked" / "x.md")], str(alias))
    assert finding is not None
    assert finding.pattern == ".claude/"
    assert rules.check_edit([str(alias / "src" / "x.md")], str(alias)) is None


def test_req_014_1_deepest_protected_path_decides_whether_a_program_runs(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """A runnable entry inside a protected folder lets its programs run; the folder's other
    programs do not (REQ-002.1, REQ-014.1)."""
    rules = PathRules(policy, ProtectedSet(policy.protected_paths, str(project), str(home)), "/")

    def held(path: str) -> str | None:
        normal = normalise(path, "/", str(home))
        assert normal is not None
        root = rules._not_runnable(normal)
        return None if root is None else root.pattern.pattern

    assert held("/opt/homebrew/bin/uv") is None
    assert held("/opt/homebrew/Cellar/gh/9.9.9/bin/gh") is None
    assert held("/opt/homebrew/Caskroom/azure-cli/9.9.9/bin/az") is None
    assert held("/opt/homebrew/bin/new-tool") == "/opt/homebrew/"
    assert held("/opt/homebrew/Cellar/example/1.0/bin/example") == "/opt/homebrew/"
    assert held(f"{home}/.local/bin/new-tool") == "~/.local/bin/"
    assert held(f"{home}/.local/share/uv/python/cpython-3.12.0/bin/python3") is None
    assert held("/usr/local/bin/new-tool") is None


# Exact paths and bare names --------------------------------------------------

EXACT_ALLOWED = [
    # The pre-push privacy scan, with a transcript under the home's .claude/
    "uv run python build/scan/scan_personal_values.py --repo . "
    "--transcript {home}/.claude/projects/example/session.jsonl --text build/pr-bodies/example.md",
    "uv run python build/scan/scan_personal_values.py --transcript={home}/.claude/projects/x.jsonl",
    "python3 build/scratch/tool.py --out {home}/.claude/projects/example/out.json",
    # The same shape for .git: another repository's .git is not the project's
    "python3 build/scratch/tool.py --repo {home}/code/other-repo/.git",
    "echo x > {home}/code/other-repo/.git/description",
    "cp build/scratch/x.txt /elsewhere/repo/.git/info/exclude",
    "touch /elsewhere/repo/.github/workflows/ci.yml",
    # A relative path from a known folder lands outside the protected one
    "echo x > build/wt-example/.claude/notes.md",
    "rm -rf build/wt-example/.github",
    # jq reads; yq reads without -i
    "jq -S . .claude/settings.json",
    "jq '.hooks' .claude/settings.json",
    "yq '.jobs' .github/workflows/ci.yml",
]

EXACT_BLOCKED = [
    # Exact paths that land in a protected path
    "echo x > .claude/notes.md",
    "rm src/../.mcp.json",
    "echo x > {project}/.git/description",
    "cp build/scratch/x {project}/./.github/workflows/ci.yml",
    # Free text: the guard cannot tell where it lands, so bare names still count
    "cd $DIR && echo x > sub/.claude/settings.json",
    "cd $DIR && example-tool sub/.claude/settings.json",
    'python3 -c \'open(".claude/settings.json", "w")\'',
    "curl -o.claude/settings.json https://example.invalid/x",
    "example-tool --paths a,.claude/settings.json",
    "example-tool --set key=x=.claude/settings.json",
    "example-tool ~nobody/.claude/settings.json",
    "example-tool 'a key=.claude/settings.json'",
    # jq writing through a redirection; yq in place or splitting into files
    "jq . .claude/settings.json > .claude/settings.json.new",
    "yq -i '.x = 1' .github/workflows/ci.yml",
    "yq --inplace '.x = 1' .github/workflows/ci.yml",
    "yq -s '.name' .github/workflows/ci.yml",
]


@pytest.mark.parametrize("template", EXACT_ALLOWED)
def test_req_002_1_an_exact_path_outside_the_protected_one_is_allowed(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """A path the guard resolves exactly is judged by where it lands, never by a bare name
    it shares with a project path (REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.ALLOW, decision.rule


@pytest.mark.parametrize("template", EXACT_BLOCKED)
def test_req_002_1_free_text_and_exact_protected_paths_are_blocked(
    judge: Judge, project: Path, home: Path, template: str
) -> None:
    """A path that lands in a protected path, or free text that names one, blocks
    (REQ-002.1)."""
    decision = judge.judge(bash(_path(template, project, home), project))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule in (PROTECTED_PATH_SHELL, UNPARSED_COMMAND), decision.rule


def test_req_002_1_a_link_to_a_protected_path_is_followed(
    judge: Judge, project: Path, home: Path
) -> None:
    """An exact path through a link is judged where the link leads (REQ-002.1)."""
    (project / "build").mkdir(exist_ok=True)
    (project / "build" / "settings-link").symlink_to(project / ".claude")
    decision = judge.judge(bash("echo x > build/settings-link/settings.json", project))
    assert decision.rule == PROTECTED_PATH_SHELL


def test_req_002_1_a_link_inside_a_protected_folder_stays_inside(
    judge: Judge, project: Path, home: Path
) -> None:
    """An exact path through a link inside a protected folder is in that folder, wherever
    the link points (REQ-002.1)."""
    (project / ".claude" / "linked").symlink_to(project / "src")
    decision = judge.judge(bash("example-tool .claude/linked/app.py", project))
    assert decision.rule == PROTECTED_PATH_SHELL
    assert judge.judge(bash("example-tool src/app.py", project)).outcome is Outcome.ALLOW


def test_req_005_1_a_credential_store_keeps_its_bare_name(
    judge: Judge, project: Path, home: Path
) -> None:
    """A credential store's name blocks anywhere, even in a path that resolves elsewhere,
    since a read of a copy of it is a read of the credentials (BR1.5)."""
    decision = judge.judge(bash("cat /elsewhere/.azure/azureProfile.json", project))
    assert decision.rule == CREDENTIAL_STORE
