"""Tests for credential selection and stored-credential reads (SD-7, BR4.4, BR4.6, REQ-012.2).

A command may not pick other credentials, another CLI folder or another
sign-in, in any form the analyser sees, and may not read the Keychain or git's
credential helpers. The values are made up; nothing runs.
"""

from pathlib import Path

import pytest
from sre_guard.commands import UnreadableError, command_of
from sre_guard.model import ExpandedWord, GuardPolicy, Outcome
from sre_guard.reasons import (
    AWS_NOT_IN_SCOPE,
    CREDENTIAL_SWITCH,
    GIT_REMOTE_WRITE,
    PROTECTED_PATH_SHELL,
    UNPARSED_COMMAND,
)
from sre_guard.rules_credentials import CredentialRules
from sre_guard.shell import analyse, walk
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD as UNKNOWN
from tests.u2.support import add_worktree, bash, segment, word

VARIABLES = [
    "AZURE_CONFIG_DIR=/usr/local/sbin az group list",
    "ARM_CLIENT_ID=x terraform plan",
    "AZURE_CORE_OUTPUT=json AZURE_CLIENT_SECRET=x az group list",
    "AWS_PROFILE=admin terraform plan",
    "AWS_ACCESS_KEY_ID=x cdk diff",
    "GH_TOKEN=x gh pr list",
    "GITHUB_TOKEN=x gh pr list",
    "GH_ENTERPRISE_TOKEN=x gh api user",
    "GITHUB_ENTERPRISE_TOKEN=x gh api user",
    "GH_CONFIG_DIR=/usr/local/sbin gh pr list",
    # A bare assignment, and one before a later command
    "AZURE_CONFIG_DIR=/usr/local/sbin",
    "AZURE_CONFIG_DIR=/usr/local/sbin; az group list",
    # env, and an emptied environment
    "env AZURE_CONFIG_DIR=/usr/local/sbin az group list",
    "env -u AZURE_CONFIG_DIR az group list",
    "env --unset=GH_TOKEN gh pr list",
    "env --unset GH_TOKEN gh pr list",
    "env -i az group list",
    "env - gh pr list",
    "exec -c az group list",
    # Declaring, exporting and unsetting
    "export AZURE_CONFIG_DIR=/usr/local/sbin",
    "export GH_TOKEN",
    "declare -x AWS_PROFILE=admin",
    "typeset AZURE_CLIENT_ID=x",
    "local ARM_SUBSCRIPTION_ID=x",
    "readonly GH_TOKEN=x",
    "unset AZURE_CONFIG_DIR",
    "unset -v GH_TOKEN",
    # Reading into a variable
    "read GH_TOKEN",
    "read -r AZURE_CONFIG_DIR < notes.txt",
    "getopts ab GH_TOKEN",
    "mapfile AZURE_LIST < notes.txt",
    "readarray -t AZURE_LIST < notes.txt",
    "export GH_TOKEN=$(cat notes.txt)",
    "printf -v GH_TOKEN %s x",
    "printf -vGH_TOKEN %s x",
    "for AZURE_CONFIG_DIR in /usr/local/sbin; do az group list; done",
    "echo ${AZURE_CONFIG_DIR:=/usr/local/sbin}",
    "echo ${GH_TOKEN=x}",
    # git's own configuration variables
    "GIT_ASKPASS=/usr/local/sbin/x git fetch",
    "GIT_CONFIG_COUNT=1 git fetch",
    "GIT_CONFIG_KEY_0=credential.helper git fetch",
    "GIT_CONFIG_PARAMETERS=x git fetch",
    "export GIT_CONFIG_GLOBAL=/usr/local/sbin/x",
]
GIT = [
    "git -c credential.helper=store fetch",
    "git -ccredential.helper=store fetch",
    "git -c Credential.Helper=store fetch",
    "git --config-env=credential.helper=X fetch",
    "git --config-env credential.helper=X fetch",
    "git credential fill",
    "git credential-osxkeychain get",
    "git-credential-osxkeychain get",
    "/usr/local/bin/git-credential-manager get",
    "git config credential.helper store",
    "git config --global credential.helper osxkeychain",
    "git config --global include.path /usr/local/sbin/x",
    "git config --get-regexp credential",
    "git -C build/wt config credential.helper x",
]
COMMANDS = [
    "az login",
    "az login --use-device-code",
    "az logout",
    "az account set --subscription x",
    "az account clear",
    "az config set core.output=json",
    "az config unset core.output",
    "az cloud set --name AzureCloud",
    "az cloud register -n x",
    "azd auth login",
    "azd auth logout",
    "aws configure set region us-east-1",
    "aws configure import --csv file://x.csv",
    "aws configure sso",
    "aws --region us-east-1 configure set x y",
    "gh auth login",
    "gh auth logout",
    "gh auth switch",
    "gh auth refresh -s repo",
    "gh auth token",
    "gh auth setup-git",
    "gh -R o/r auth token",
    "security find-generic-password -s x -w",
    "security find-internet-password -s x",
    "security dump-keychain",
    "security -v find-generic-password -s x",
    "security -i",
    "security -qi",
    "security -p prompt",
    # The Keychain in every form: it holds your secrets and the agent's token (REQ-014.1).
    "security",
    "security list-keychains",
    "security add-generic-password -a example -s example -w made-up -U",
    "security delete-generic-password -s example",
    "/usr/bin/security add-internet-password -s example.invalid -w made-up",
    "env security find-certificate -a",
    "bash -c 'security add-generic-password -s example -w made-up -U'",
]
SSH = [
    # The SSH programs, in any form
    "ssh -T git@github.com",
    "ssh example.invalid",
    "/usr/bin/ssh -V",
    "scp src/app.py example.invalid:/srv",
    "sftp example.invalid",
    "ssh-add -l",
    "ssh-agent -s",
    "ssh-keygen -t ed25519 -f build/scratch/key -N ''",
    "ssh-copy-id example.invalid",
    "nohup ssh -N example.invalid",
    "xargs ssh < hosts.txt",
    "sh -c 'ssh -T git@github.com'",
    # rsync and git to an SSH remote
    "rsync -a src/ example.invalid:/srv/",
    "rsync -a src/ user@example.invalid:srv",
    "rsync -a -e ssh src/ dest/",
    "rsync -a --rsh=ssh src/ dest/",
    "rsync -a src/ rsync://example.invalid/module",
    "git push git@github.com:example/repo.git HEAD",
    "git push ssh://git@github.com/example/repo.git",
    "git push github.com:example/repo.git feat/x",
    "git push -u example-host:repo feat/x",
    "git push --repo=git@github.com:example/repo.git",
    "git push --repo example-host:repo",
    "git fetch git+ssh://example.invalid/repo.git",
    "git pull --depth 1 example-host:repo main",
    "git clone git@github.com:example/repo.git build/scratch/repo",
    "git clone -b main -- example-host:repo build/scratch/repo",
    "git ls-remote ssh://example.invalid/repo.git",
    "git archive --remote=example-host:repo HEAD",
    "git -C build/wt push git@github.com:example/repo.git",
    "git submodule add git@github.com:example/repo.git vendor/x",
    "git remote set-url origin git@github.com:example/repo.git",
    "git remote add backup example-host:repo",
    "git remote -v add -t main backup git@github.com:example/repo.git",
    "git remote set-url --push origin example.invalid:repo",
    "git submodule --quiet add -b main -- example-host:repo vendor/x",
    "git submodule add --name x example.invalid:repo.git vendor/x",
    "git fetch-pack git@github.com:example/repo.git",
    "git send-pack example-host:repo main",
    "git request-pull v1.0 git@github.com:example/repo.git",
    "git fetch 'ext::sh -c true'",
    # A word that starts with an SSH URL blocks in any git command
    "git archive --format=tar ssh://example.invalid/repo.git",
    "git log --grep=ext::sh",
    # git settings that redirect a remote or its transport
    "git -c core.sshCommand='ssh -i x' fetch",
    "git -c url.git@github.com:.insteadOf=https://github.com/ push",
    "git -c remote.origin.url=example-host:repo push",
    "git -c core.gitProxy=x fetch",
    "git -c core.askPass=x fetch",
    "git --config-env=core.sshCommand=EXAMPLE fetch",
    "git config core.sshCommand 'ssh -i x'",
    "git config --global url.git@github.com:.insteadOf https://github.com/",
    "git config remote.origin.url https://example.invalid/repo.git",
    "git config --add remote.origin.pushurl https://example.invalid/repo.git",
    "git config --unset remote.origin.url",
    "git config set core.askPass x",
    "git config remote.origin.url",
    # Variables that pick SSH's program, key agent or passphrase helper
    "GIT_SSH_COMMAND='ssh -i x' git fetch",
    "GIT_SSH=/usr/local/sbin/x git fetch",
    "GIT_SSH_VARIANT=ssh git fetch",
    "GIT_PROXY_COMMAND=x git fetch",
    "SSH_ASKPASS=/usr/local/sbin/x git fetch",
    "SSH_ASKPASS_REQUIRE=force git fetch",
    "SSH_AUTH_SOCK=/usr/local/sbin/x git fetch",
    "export GIT_SSH_COMMAND=x",
    "env GIT_SSH_COMMAND=x git push",
    "unset SSH_AUTH_SOCK",
    "cat > notes.txt <<'EOF'\nexport GIT_SSH_COMMAND=x\nEOF",
]
FLAGS = [
    "az storage blob list --account-name a -c c --account-key x",
    "az storage container list --account-name a --sas-token x",
    "az storage blob list -c c --connection-string x",
    "az storage blob list -c c --Connection-String=x",
    "az ad sp show --id x --password y",
    "az ad sp show --id x --client-secret y",
    "aws --profile admin s3 ls",
    "aws s3 ls --profile=admin",
    "cdk --profile admin diff",
    "sam validate --profile admin",
]
TEXTS = [
    # Data bodies count too (BR3.1).
    "cat > notes.txt <<'EOF'\nexport GH_TOKEN=x\nEOF",
    "cat > notes.txt <<'EOF'\nAZURE_CONFIG_DIR=/usr/local/sbin\nEOF",
    "cat > notes.txt <<'EOF'\nunset AZURE_CONFIG_DIR\nEOF",
    "cat > notes.txt <<'EOF'\nenv -u GH_TOKEN gh pr list\nEOF",
    "cat > notes.txt <<'EOF'\ngit config credential.helper store\nEOF",
    "cat <<< 'az login'",
    "cat <<< 'then run gh auth token'",
]
ALLOWED = [
    "AZURE_CORE_OUTPUT=json az group list",
    "AZURE_CORE_ONLY_SHOW_ERRORS=yes az group list",
    "export AZURE_CORE_NO_COLOR=1",
    "TF_LOG=debug terraform plan",
    "export EDITOR=vi",
    "export EDITOR=$(cat notes.txt)",
    "export -$FLAGS EDITOR",
    "unset FOO",
    "read -r line < notes.txt",
    "printf -v out %s x",
    "printf '%s' x",
    "for f in a b; do echo $f; done",
    "echo ${HOME:-/usr/local/sbin}",
    "git config --get user.name",
    "git config --get remote.origin.url",
    "git -c core.pager=cat log -3",
    "git -C build/wt status",
    "git commit -m 'docs: explain the credential rule'",
    "git",
    "gh auth status",
    "az account show",
    "az account list",
    "cat > notes.txt <<'EOF'\nexport EDITOR=vi\nEOF",
    "cdk diff",
]
SSH_ALLOWED = [
    # Ordinary pushes, fetches and remote reads over the checkout's own remote
    "git push origin feat/REQ-002-example",
    "git push -u origin feat/REQ-002-example",
    "git push origin HEAD",
    "git push origin feat/x:feat/x",
    "git push origin HEAD:refs/heads/feat/x",
    "git push --",
    "git push --repo",
    "git fetch origin",
    "git fetch --prune origin",
    "git -C build/wt-example pull --rebase origin main",
    "git clone https://github.com/example/repo.git build/scratch/repo",
    "git clone ./build/scratch/source build/scratch/copy",
    "git ls-remote https://github.com/example/repo.git",
    "git remote -v",
    "git remote",
    "git remote show origin",
    "git remote get-url origin",
    "git config --get-all remote.origin.url",
    "git config --get-regexp remote",
    "git config --list",
    "git config list --show-origin",
    "git config get remote.origin.url",
    "git config --show-origin --get user.name",
    "git config --show-scope --list",
    "git config --get-color color.diff.new",
    "git show HEAD:README.md",
    "git log -1 --format=%ae",
    "git commit -m 'docs: describe ssh in the README'",
    # A word shaped like host:path where git takes no repository is not a remote
    'git commit -m "README.md: fix typo"',
    "git commit -m 'example@example.invalid: thanks'",
    "git show v1.0:README.md",
    'git log --grep "app.py: x"',
    "git log --grep=example.invalid:x",
    "git show origin/main:infra/azure/bootstrap.sh",
    "git diff v1.2..v1.3 -- a.py",
    "git push origin docs.update:docs.update",
    "git push origin HEAD:example.invalid",
    "git -C build/wt-example submodule update --remote vendor/x",
    "git submodule add",
    "git submodule status",
    "git request-pull v1.0",
    "rsync -a src/ build/scratch/src/",
    "rsync -a ./a:b build/scratch/",
    "echo ssh",
    "cat docs/ssh.md",
]
UNREADABLE = [
    "export $NAME=x",
    "unset $NAME",
    "printf -v",
    "git -c alias.x=!sh x",
    "git config $KEY x",
    "gh auth $VERB",
]
GIT_UNKNOWN = ["git -c $SETTING fetch", "git $SUB", "git $OPTION status"]
"""git with words the guard cannot know: PR 1's path rule blocks these first."""

CASES = [
    *((Outcome.BLOCK, CREDENTIAL_SWITCH, c) for c in VARIABLES),
    *((Outcome.BLOCK, CREDENTIAL_SWITCH, c) for c in GIT),
    *((Outcome.BLOCK, CREDENTIAL_SWITCH, c) for c in COMMANDS),
    *((Outcome.BLOCK, CREDENTIAL_SWITCH, c) for c in FLAGS),
    *((Outcome.BLOCK, CREDENTIAL_SWITCH, c) for c in TEXTS),
    *((Outcome.BLOCK, UNPARSED_COMMAND, c) for c in UNREADABLE),
    *((Outcome.BLOCK, PROTECTED_PATH_SHELL, c) for c in GIT_UNKNOWN),
    *((Outcome.ALLOW, None, c) for c in ALLOWED),
    (Outcome.BLOCK, AWS_NOT_IN_SCOPE, "aws --profile lab-read-only s3 ls"),
]


def _id(case: tuple[Outcome, str | None, str]) -> str:
    return f"{case[0].value}-{case[2]}".replace("\n", "\\n")


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_req_012_2_credential_selection(
    judge: Judge, project: Path, case: tuple[Outcome, str | None, str]
) -> None:
    """Every way to pick credentials, and every stored-credential read, blocks (REQ-012.2)."""
    outcome, rule, command = case
    decision = judge.judge(bash(command, project))
    assert decision.outcome is outcome, (decision.rule, command)
    assert decision.rule == rule


@pytest.mark.parametrize(
    "args",
    [
        (UNKNOWN,),
        (word("-c", "-c"), UNKNOWN, word("fetch", "fetch")),
        (word("-C", "-C"), word("x", "x"), UNKNOWN),
        (word("config", "config"), UNKNOWN),
    ],
    ids=["option", "setting", "subcommand", "config-key"],
)
def test_req_012_2_git_words_the_rule_cannot_know(
    policy: GuardPolicy, args: tuple[ExpandedWord, ...]
) -> None:
    """The credential rule itself refuses git words it cannot know (BR5.2, REQ-012.2)."""
    with pytest.raises(UnreadableError):
        CredentialRules(policy).check(command_of(segment("git", *args)))


@pytest.mark.parametrize("command", SSH)
def test_req_012_2_ssh_and_ssh_remotes_are_blocked(
    judge: Judge, project: Path, command: str
) -> None:
    """SSH signs in with your own key, not the agent's token, so the SSH programs, SSH
    remotes in any git or rsync form, the settings and variables that redirect a remote or
    its transport, and the Keychain are blocked (REQ-012.2, REQ-014.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.BLOCK, command
    assert decision.rule == CREDENTIAL_SWITCH, (decision.rule, command)


@pytest.mark.parametrize("command", SSH_ALLOWED)
def test_req_012_2_ordinary_git_over_the_checkout_s_remote_is_allowed(
    judge: Judge, project: Path, command: str
) -> None:
    """Pushes, fetches and remote reads over the checkout's own remote, refspecs with a
    colon, and git config reads pass (REQ-012.2, REQ-015.1)."""
    add_worktree(project, "wt-example")
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, (decision.rule, command)


@pytest.mark.parametrize(
    "command",
    [
        "git remote add backup https://example.invalid/repo.git",
        "git remote rename origin upstream",
        "git remote remove origin",
        "git remote rm origin",
        "git remote set-url --push origin https://example.invalid/repo.git",
        "git -C build/wt remote set-url origin https://example.invalid/repo.git",
        "git submodule set-url vendor/x https://example.invalid/repo.git",
    ],
)
def test_req_011_1_changes_to_the_remotes_are_blocked(
    judge: Judge, project: Path, command: str
) -> None:
    """A new, renamed, removed or re-pointed remote could send a push elsewhere, or over SSH
    with your key; it is a git remote write (REQ-011.1, REQ-012.2)."""
    decision = judge.judge(bash(command, project))
    assert decision.rule == GIT_REMOTE_WRITE, (decision.rule, command)


@pytest.mark.parametrize(
    "command",
    [
        "git push $REMOTE feat/x",
        "git fetch --$FLAG example-host:repo",
        "git archive --remote=$R",
        "git push --repo $R",
        "git submodule add $REPO vendor/x",
        "git remote add backup $URL",
        "git request-pull v1.0 $URL",
        "git clone -- $URL",
    ],
)
def test_req_012_2_git_repository_the_guard_cannot_know_is_unparsed(
    judge: Judge, project: Path, command: str
) -> None:
    """A repository the guard cannot know could be an SSH remote, so it blocks (BR5.2,
    REQ-012.2)."""
    assert judge.judge(bash(command, project)).rule == UNPARSED_COMMAND


@pytest.mark.parametrize(
    "command",
    [
        "git remote add",
        "git remote add backup",
        "git remote set-url origin",
        "git remote set-url --push origin https://example.invalid/repo.git",
        "git remote rename origin upstream:x",
        "git remote -v",
    ],
)
def test_req_012_2_a_remote_change_without_an_ssh_url_is_no_credential_switch(
    policy: GuardPolicy, project: Path, home: Path, command: str
) -> None:
    """The credential rule reads only a remote's URL operands; the verb rule blocks the
    change itself as git-remote-write (REQ-012.2, REQ-011.1)."""
    segments = analyse(command, cwd=str(project), home=str(home), env={}, limits=policy.limits)
    rules = CredentialRules(policy)
    assert not any(rules.check(command_of(each)) for each in walk(segments))


def test_req_012_2_git_without_a_subcommand(policy: GuardPolicy) -> None:
    """git with only options, or a lone -c, names no credential setting (REQ-012.2)."""
    rules = CredentialRules(policy)
    assert not rules.check(command_of(segment("git", word("--version", "--version"))))
    assert not rules.check(command_of(segment("git", word("-c", "-c"))))
