"""Tests for the persistence rule: code left to run later outside the guard (REQ-014.1).

The agent may not leave code that runs later in the owner's terminal, an
AI-DLC hook or another Claude Code session, with the owner's sign-ins and
without this guard: through git's configuration, a program installed into a
folder on PATH, or a job macOS starts later. The folders such code sits in are
protected paths (``test_rules_paths``); this rule covers the commands that write
there, or schedule code, without naming a path. The values are made up; nothing
runs.
"""

from dataclasses import replace
from pathlib import Path

import pytest
from sre_guard.commands import UnreadableError, command_of
from sre_guard.model import Outcome
from sre_guard.reasons import PERSISTENCE, PROTECTED_PATH_SHELL, UNPARSED_COMMAND
from sre_guard.rules_credentials import config_writes
from sre_guard.rules_persistence import PersistenceRules
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD, bash, segment, word

# Item 1: git's configuration and hooks -------------------------------------------

GIT_BLOCKED = [
    # Every scope
    "git config user.name example",
    "git config --local user.name example",
    "git config --global core.editor vi",
    "git config --system core.pager less",
    "git config --worktree core.hooksPath build/scratch/hooks",
    "git config --file build/scratch/x.cfg a.b c",
    "git config -f build/scratch/x.cfg a.b c",
    "git config --blob HEAD:x.cfg a.b c",
    "git -C build/wt config core.hooksPath build/scratch/hooks",
    "git config core.fsmonitor build/scratch/x.sh",
    "git config filter.example.clean build/scratch/x.sh",
    "git config diff.example.textconv build/scratch/x.sh",
    # Every form
    "git config --add core.hooksPath build/scratch/hooks",
    "git config --replace-all a.b c",
    "git config --unset user.name",
    "git config --unset-all a.b",
    "git config --rename-section a b",
    "git config --remove-section a",
    "git config --edit",
    "git config -e",
    "git config --global --edit",
    "git config set user.name example",
    "git config set --global core.editor vi",
    "git config unset user.name",
    "git config --get user.name --unset a.b",
    "git config",
    # A bare key reads, but is not told from a write
    "git config user.name",
    # Jobs and hooks
    "git maintenance start",
    "git maintenance register",
    "git maintenance unregister",
    "git maintenance stop",
    "git lfs install",
    "git lfs uninstall",
    "git lfs update --force",
    "git init --template=build/scratch/t build/scratch/repo",
    "git init --template build/scratch/t",
    "git init --template=$TEMPLATES build/scratch/repo",
    "git clone --template=build/scratch/t https://example.invalid/r.git build/scratch/r",
    "git clone -c core.hooksPath=x https://example.invalid/r.git build/scratch/r",
    "git clone --config core.hooksPath=x https://example.invalid/r.git build/scratch/r",
    "git clone --config=core.hooksPath=x https://example.invalid/r.git build/scratch/r",
    "git -c init.templateDir=build/scratch/t init build/scratch/repo",
    "git --config-env init.templateDir=EXAMPLE init build/scratch/repo",
    "git --config-env=init.templateDir=EXAMPLE init build/scratch/repo",
    "GIT_TEMPLATE_DIR=build/scratch/t git init build/scratch/repo",
    "env GIT_TEMPLATE_DIR=build/scratch/t git init build/scratch/repo",
    "export GIT_TEMPLATE_DIR=build/scratch/t",
    # Behind the wrappers and shells the analyser unwraps
    "sh -c 'git config --global core.editor vi'",
    "echo x | xargs git config",
]

GIT_ALLOWED = [
    "git --version",
    "git config --get user.name",
    "git config --get-all user.name",
    "git config --get-regexp user",
    "git config --get-urlmatch http https://example.invalid",
    "git config --list",
    "git config -l",
    "git config --global --list",
    "git config --show-origin --list",
    "git config --show-scope --get user.name",
    "git config --file .gitmodules --get-regexp path",
    "git config --type bool --get core.bare",
    "git config get user.name",
    "git config get --all user.name",
    "git config list",
    "git config list --show-origin",
    "git maintenance run",
    "git lfs ls-files",
    "git init build/scratch/repo",
    "git clone https://example.invalid/r.git build/scratch/r",
    "git status",
    "git add src/app.py",
    "git commit -m 'feat: explain git config --global (REQ-014)'",
    "git fetch origin",
    "git push origin feat/REQ-014-example",
    "git worktree add build/wt-example -b feat/REQ-014-example",
    "git log --oneline -5",
    "git -c core.pager=cat log -3",
    "echo GIT_TEMPLATE_DIR",
    "unset GIT_TEMPLATE_DIR",
]

# Item 3: programs installed into a folder on PATH --------------------------------

INSTALLERS_BLOCKED = [
    # Homebrew
    "brew",
    "brew install example-tool",
    "brew upgrade",
    "brew uninstall example-tool",
    "brew reinstall example-tool",
    "brew link example-tool",
    "brew tap example/tap",
    "brew bundle",
    "brew update",
    "brew cleanup",
    "brew services start example-tool",
    "brew -v install example-tool",
    "brew --cache",
    "echo example-tool | xargs brew install",
    "echo install | xargs brew",
    # Node package managers
    "npm install -g example-tool",
    "npm i -g example-tool",
    "npm install --global example-tool",
    "npm --global install example-tool",
    "npm -g i example-tool",
    "npm install --location=global example-tool",
    "npm install --location global example-tool",
    "npm install -gf example-tool",
    "npm uninstall -g example-tool",
    "npm update -g",
    "npm link",
    "npm link example-tool",
    "npm ln",
    "npm config set prefix build/scratch/x",
    "npm config delete prefix",
    "npm config edit",
    "pnpm add -g example-tool",
    "pnpm add --global example-tool",
    "pnpm link --global",
    "pnpm setup",
    "pnpm self-update",
    "yarn global add example-tool",
    "yarn global remove example-tool",
    "yarn global",
    "yarn link",
    "yarn config set prefix build/scratch/x",
    "bun add -g example-tool",
    "bun install --global example-tool",
    "bun link",
    "bun upgrade",
    "deno install -g jsr:@example/tool",
    "deno upgrade",
    "corepack enable",
    "corepack disable",
    "corepack install -g pnpm@9.0.0",
    # pip outside a virtual environment's own pip, or with --user
    "pip install example-lib",
    "pip3 install example-lib",
    "pip3.12 install example-lib",
    "pip install --user example-lib",
    "pip uninstall example-lib",
    "python3 -m pip install example-lib",
    "python -m pip install --user example-lib",
    "python3 -mpip install example-lib",
    "python3 -X utf8 -m pip install example-lib",
    "/usr/bin/pip3 install example-lib",
    "build/scratch/bin/pip install example-lib",
    "pip config set global.index-url https://example.invalid/simple",
    "pip config unset global.index-url",
    "pip config edit",
    # uv outside the project
    "uv pip install --system example-lib",
    "uv pip install --break-system-packages example-lib",
    "uv pip uninstall --system example-lib",
    "uv pip sync --system requirements.txt",
    "uv tool update-shell",
    "uv python update-shell",
    # pipx, cargo, go and gem
    "pipx",
    "pipx install example-tool",
    "pipx inject example-tool example-lib",
    "pipx upgrade-all",
    "pipx ensurepath",
    "pipx run example-tool",
    "pipx uninstall example-tool",
    "cargo install example-tool",
    "cargo +nightly install example-tool",
    "cargo --locked install example-tool",
    "cargo uninstall example-tool",
    "cargo binstall example-tool",
    "go install example.invalid/tool@latest",
    "gem install example",
    "gem update",
    "gem uninstall example",
]

INSTALLERS_ALLOWED = [
    "brew list",
    "brew ls --versions",
    "brew info example-tool",
    "brew --prefix",
    "brew --prefix example-tool",
    "brew --version",
    "brew -v",
    "brew config",
    "brew doctor",
    "echo example-tool | xargs brew info",
    "npm --version",
    "python3 -V",
    "npm install",
    "npm ci",
    "npm install example-lib",
    "npm install -D example-lib",
    "npm run build",
    "npm test",
    "npm ls -g",
    "npm list --global",
    "npm config get prefix",
    "npm config list",
    "npm root -g",
    "npm prefix -g",
    "pnpm install",
    "pnpm add example-lib",
    "yarn add example-lib",
    "yarn global list",
    "yarn global bin",
    "bun install",
    "bun add example-lib",
    "npx prettier --check docs",
    "corepack --version",
    "pip --version",
    "pip list",
    "pip show example-lib",
    "pip freeze",
    "pip config list",
    "pip config get global.index-url",
    "python3 -m pip list",
    "python3 -m pytest tests -q",
    "python3 -c 'print(1)'",
    "python3 src/app.py",
    "uv sync",
    "uv add example-lib",
    "uv run pytest tests -q",
    "uv lock",
    "uv pip install example-lib",
    "uv pip list",
    "uv tool run ruff --version",
    "uvx ruff --version",
    "pipx list",
    "pipx list --short",
    "pipx --version",
    "cargo build",
    "cargo test",
    "cargo +nightly build",
    "go build ./...",
    "go test ./...",
    "go env GOPATH",
    "gem list",
    "gem env",
]

# Item 4: jobs macOS starts later ---------------------------------------------------

AUTOSTART_BLOCKED = [
    "launchctl list",
    "launchctl bootstrap gui/501 build/scratch/x.plist",
    "launchctl submit -l example -- /bin/echo x",
    "launchctl setenv EXAMPLE x",
    "crontab build/scratch/cron.txt",
    "crontab -e",
    "crontab -r",
    "crontab -",
    "echo x | crontab -",
    "crontab -l -u example",
    "crontab",
    "osascript -e 'display notification \"x\"'",
    "osascript build/scratch/x.scpt",
    "at now + 1 minute",
    "echo x | at now",
    "batch",
    "env launchctl list",
    "sh -c 'crontab -r'",
    "/usr/bin/crontab -e",
]

AUTOSTART_ALLOWED = [
    "crontab -l",
    "echo launchctl",
    "cat docs/launchctl.md",
    "grep -rn osascript docs",
    "ls ~/Library/LaunchAgents",
]

# Words the guard cannot know where they could change the decision ------------------

UNREADABLE = [
    "git maintenance $VERB",
    "git init $FLAGS",
    "brew $VERB",
    "npm $VERB -g example-tool",
    "pip $VERB example-lib",
    "python3 -m pip $VERB example-lib",
    "cargo $VERB example-tool",
    "echo -g | xargs npm install",
    "echo example-tool | xargs npm",
    "echo set | xargs npm config",
    "echo --system | xargs uv pip install",
    "echo install | xargs pip",
    "echo set | xargs pip config",
    "python3 -m $MODULE install example-lib",
]

CASES = [
    *((Outcome.BLOCK, PERSISTENCE, command) for command in GIT_BLOCKED),
    *((Outcome.ALLOW, None, command) for command in GIT_ALLOWED),
    *((Outcome.BLOCK, PERSISTENCE, command) for command in INSTALLERS_BLOCKED),
    *((Outcome.ALLOW, None, command) for command in INSTALLERS_ALLOWED),
    *((Outcome.BLOCK, PERSISTENCE, command) for command in AUTOSTART_BLOCKED),
    *((Outcome.ALLOW, None, command) for command in AUTOSTART_ALLOWED),
    *((Outcome.BLOCK, UNPARSED_COMMAND, command) for command in UNREADABLE),
]


def _id(case: tuple[Outcome, str | None, str]) -> str:
    return f"{case[0].value}-{case[2]}"


def _venv(project: Path) -> None:
    """Make ``.venv`` in the project look like a virtual environment."""
    folder = project / ".venv" / "bin"
    folder.mkdir(parents=True)
    (project / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    for name in ("pip", "python"):
        (folder / name).write_text("example\n", encoding="utf-8")


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_req_014_1_req_002_1_persistence(
    judge: Judge, project: Path, case: tuple[Outcome, str | None, str]
) -> None:
    """git configuration writes in any scope and form, installers that write a folder on
    PATH, and the macOS schedulers block; reads, ordinary git and project installs pass
    (REQ-014.1, REQ-002.1, REQ-015.1)."""
    outcome, rule, command = case
    decision = judge.judge(bash(command, project))
    assert decision.outcome is outcome, (decision.rule, command)
    assert decision.rule == rule, command


def test_req_014_1_the_reason_says_what_to_do_instead(judge: Judge, project: Path) -> None:
    """The block says why and what to use instead (BR5.4, REQ-014.1)."""
    decision = judge.judge(bash("git config --global core.editor vi", project))
    assert decision.reason is not None
    assert "rule persistence" in decision.reason
    assert "uv sync or uv add" in decision.reason
    assert "git config --get or --list" in decision.reason


def test_req_014_1_a_virtual_environment_s_own_pip_installs_into_it(
    judge: Judge, project: Path
) -> None:
    """A virtual environment's own pip or Python installs into the environment, so it
    passes; with --user it would not, so it blocks (REQ-014.1, REQ-015.1)."""
    _venv(project)
    for command in (
        ".venv/bin/pip install example-lib",
        ".venv/bin/python -m pip install example-lib",
        f"{project}/.venv/bin/pip uninstall example-lib",
    ):
        assert judge.judge(bash(command, project)).outcome is Outcome.ALLOW, command
    for command in (
        ".venv/bin/pip install --user example-lib",
        "build/.venv/bin/pip install example-lib",
        ".venv/pip install example-lib",
    ):
        assert judge.judge(bash(command, project)).rule == PERSISTENCE, command
    added = "echo --user | xargs .venv/bin/pip install"
    assert judge.judge(bash(added, project)).rule == UNPARSED_COMMAND


def test_req_014_1_a_pip_whose_environment_is_not_known_is_not_a_venv_s(
    project: Path, home: Path
) -> None:
    """Without a known working directory, or with a part the guard cannot know, a
    relative pip is not taken for a virtual environment's own (REQ-014.1)."""
    _venv(project)
    rules = PersistenceRules(str(home))
    install = word("install", "install")
    found = replace(segment(".venv/bin/pip", install), cwds=(str(project),))
    assert not rules.check(command_of(found))
    for changed in (
        replace(found, cwd_unknown=True),
        replace(found, cwds=()),
        replace(found, executable="$X/bin/pip".replace("$X", "\x00")),
        replace(found, cwds=(str(project), str(project / "src"))),
    ):
        assert rules.check(command_of(changed)), changed
    absolute = replace(found, executable=f"{project}/.venv/bin/pip", cwds=())
    assert not rules.check(command_of(absolute))


def test_req_014_1_uv_s_tool_installs_stay_with_the_path_rule(judge: Judge, project: Path) -> None:
    """uv tool install, upgrade and uninstall write uv's data folder, a protected path,
    so the path rule's writtenBy list blocks them first (REQ-005.2, REQ-014.1)."""
    for command in (
        "uv tool install example-tool",
        "uv tool upgrade example-tool",
        "uv tool uninstall example-tool",
    ):
        assert judge.judge(bash(command, project)).rule == PROTECTED_PATH_SHELL, command


def test_req_014_1_credential_settings_keep_the_credential_rule(
    judge: Judge, project: Path
) -> None:
    """A git config write of a remote or credential setting stays credential-switch, which
    runs first (REQ-012.2, REQ-014.1)."""
    for command in (
        "git config --global credential.helper store",
        "git config remote.origin.url https://example.invalid/r.git",
        "git config --global core.sshCommand 'ssh -i x'",
    ):
        assert judge.judge(bash(command, project)).rule == "credential-switch", command


@pytest.mark.parametrize(
    ("words", "writes"),
    [
        ([], True),
        (["user.name", "example"], True),
        (["user.name"], True),
        (["--get", "user.name"], False),
        (["--GET", "user.name"], False),
        (["-l"], False),
        (["--show-origin", "--list"], False),
        (["--show-origin"], True),
        (["--show-scope", "user.name", "example"], True),
        (["set", "--get", "user.name", "x"], True),
        (["--global", "unset", "user.name"], True),
        (["--get", "a.b", "--add", "a.b", "c"], True),
        (["get", "user.name"], False),
        (["list"], False),
        (["set", "user.name", "x"], True),
        (["--file", "get", "a.b", "c"], True),
        (["--file", "x.cfg", "get", "a.b"], False),
        (["--blob", "HEAD:x", "--list"], False),
    ],
)
def test_req_014_1_git_config_reads_are_told_from_writes(words: list[str], writes: bool) -> None:
    """git config reads only with a read flag or the get and list subcommands, and never
    with a write flag; a flag's value is not the subcommand (REQ-014.1)."""
    assert config_writes(words) is writes


def test_req_014_1_unknown_words_raise(home: Path) -> None:
    """A word the guard cannot know, where it could make the command a write, raises
    (BR5.2, REQ-014.1)."""
    rules = PersistenceRules(str(home))
    for executable, args in (
        ("git", (word("maintenance", "maintenance"), UNKNOWN_WORD)),
        ("git", (UNKNOWN_WORD, word("config", "config"))),
        ("git", (word("-c", "-c"), UNKNOWN_WORD, word("init", "init"))),
        ("git", (word("clone", "clone"), UNKNOWN_WORD)),
        ("brew", (UNKNOWN_WORD,)),
        ("npm", (UNKNOWN_WORD, word("-g", "-g"))),
        ("python3", (UNKNOWN_WORD, word("pip", "pip"))),
    ):
        with pytest.raises(UnreadableError):
            rules.check(command_of(segment(executable, *args)))
    assert not rules.check(command_of(segment("git", word("status", "status"))))
    assert not rules.check(command_of(segment("example-tool", UNKNOWN_WORD)))
