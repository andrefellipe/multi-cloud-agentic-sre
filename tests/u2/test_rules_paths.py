"""Tests for the path rules: protected paths and credential stores (BR1.1 to BR1.5).

Each case runs through the judge with the repository's policy, in a temporary
project and home. ``{project}`` and ``{home}`` in a case stand for their paths.
"""

from pathlib import Path

import pytest
from sre_guard.model import GuardPolicy, Outcome, ToolType
from sre_guard.paths import ProtectedSet
from sre_guard.reasons import CREDENTIAL_STORE, GUARD_INPUT, PROTECTED_PATH, PROTECTED_PATH_SHELL
from sre_guard.rules_paths import PathRules
from sre_guard.tools import Judge

from tests.u2.support import bash, call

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
]

ALLOWED_EDITS = [
    "{project}/src/app.py",
    "{project}/README.md",
    "{project}/.mcp.json.bak",
    "{project}/.github-notes.md",
    "{project}/tools/other/x.py",
    "{project}/docs/evidence/other.jsonl",
    "{project}/infra/azure/permanent/main.tf",
    "{project}/.claude/agents/x.md",
    "{home}/notes/todo.txt",
    "{home}/.config/other/x.toml",
    "{home}/.aws/other",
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
    "git checkout -b feat/REQ-001-example",
    "git switch main",
    "git pull",
    "git stash",
    "git checkout -- src/app.py",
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
    """Ordinary work in the project goes ahead (REQ-002.1)."""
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
