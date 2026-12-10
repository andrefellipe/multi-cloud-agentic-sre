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
    PROTECTED_PATH_SHELL,
    UNPARSED_COMMAND,
)
from sre_guard.rules_credentials import CredentialRules
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD as UNKNOWN
from tests.u2.support import bash, segment, word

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
    "git config user.name example",
    "git config --get remote.origin.url",
    "git -c core.pager=cat log -3",
    "git -C build/wt status",
    "git commit -m 'docs: explain the credential rule'",
    "git",
    "gh auth status",
    "az account show",
    "az account list",
    "security list-keychains",
    "security",
    "cat > notes.txt <<'EOF'\nexport EDITOR=vi\nEOF",
    "cdk diff",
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


def test_req_012_2_git_without_a_subcommand(policy: GuardPolicy) -> None:
    """git with only options, or a lone -c, names no credential setting (REQ-012.2)."""
    rules = CredentialRules(policy)
    assert not rules.check(command_of(segment("git", word("--version", "--version"))))
    assert not rules.check(command_of(segment("git", word("-c", "-c"))))
