"""Tests for the Azure CLI read model (SD-5, BR3.6, BR3.8, REQ-011.2).

Every ``secretReads`` entry, each secret word inside a longer word, ``--debug``,
a flag before the command words and each ``az rest`` form has a case. The
commands are test data; no test runs ``az``.
"""

import dataclasses
from pathlib import Path

import pytest
from sre_guard.commands import command_of
from sre_guard.model import CloudCli, GuardPolicy, Outcome, Provider
from sre_guard.reasons import CLOUD_CLI_NOT_READ, UNPARSED_COMMAND
from sre_guard.rules_azure import denied, is_ungated, read_operation
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD, bash, judge_for, segment, word

SECRET_READS = [
    "az account get-access-token",
    "az account get-access-token --resource https://management.azure.com",
    "az keyvault secret show --vault-name kv -n name",
    "az keyvault secret list --vault-name kv",
    "az keyvault key list --vault-name kv",
    "az keyvault certificate download --vault-name kv -n c -f c.pem",
    "az storage account keys list -n account",
    "az storage account show-connection-string -n account",
    "az storage blob download --account-name a -c c -n b -f f",
    "az storage blob download-batch --account-name a -s c -d d",
    "az storage file download --account-name a -s s -p p",
    "az storage file download-batch --account-name a -s s -d d",
    "az storage message get --account-name a -q q",
    "az storage message peek --account-name a -q q",
    "az aks get-credentials -g rg -n aks",
    "az acr login -n registry",
    "az acr credential show -n registry",
    "az webapp deployment list-publishing-credentials -g rg -n app",
    "az webapp config appsettings list -g rg -n app",
    "az webapp config connection-string list -g rg -n app",
]
SECRET_WORDS = [
    # Each secret word, alone and inside a longer word, case-folded.
    "az cosmosdb keys list -g rg -n db",
    "az cosmosdb list-keys -g rg -n db",
    "az containerapp secret list -g rg -n app",
    "az spring app list-secrets -g rg -n app",
    "az ad sp credential list --id x",
    "az ad app list-credentials --id x",
    "az sql db show-connection-string -s srv -n db -c ado.net",
    "az sql db list-connection-strings -s srv -n db",
    "az functionapp config appsettings list -g rg -n f",
    "az example list-appsettings",
    "az storage list-sas",
    "az example sas list",
    "az acr token list -r registry",
    "az example list-tokens",
    "az KeyVault Secret Show --vault-name kv -n name",
    "az example SHOW-KEYS",
]
NOT_READS = [
    "az group delete -n rg --yes",
    "az group create -n rg -l eastus",
    "az vm start -g rg -n vm",
    "az provider register --namespace Microsoft.AlertsManagement",
    "az extension add -n aks-preview",
    "az aks get-upgrades -g rg -n aks",
    "az version",
    "az",
    "az group list --debug",
    "az --debug group list",
    "az aks check-acr -g rg -n aks --acr registry.azurecr.io",
]
REST_BLOCKED = [
    "az rest --method put --url https://management.azure.com/x",
    "az rest -m DELETE --url https://management.azure.com/x",
    "az rest --method Post --url https://management.azure.com/x",
    "az rest --method=patch --url https://management.azure.com/x",
    "az rest --url https://graph.microsoft.com/v1.0/me",
    "az rest --url https://management.azure.com.example.invalid/x",
    "az rest --url http://management.azure.com/x",
    "az rest --url //example.invalid/x",
    "az rest --url relative/path",
    "az rest --url @request.txt",
    "az rest --url https://management.azure.com/x --headers a=b",
    "az rest --url https://management.azure.com/x --body {}",
    "az rest --url https://management.azure.com/x --resource https://example.invalid",
    "az rest --url https://management.azure.com/x --skip-authorization-header",
    "az rest --url https://management.azure.com/x -mget",
    "az rest --url",
    "az rest --method get",
    "az rest",
    "az rest https://management.azure.com/x",
]
REST_ALLOWED = [
    "az rest --url https://management.azure.com/subscriptions/x/resourcegroups?api-version=1",
    "az rest --method get --url https://management.azure.com/x",
    "az rest --method GET --uri https://MANAGEMENT.azure.com/x --output json",
    "az rest -m get -u https://management.azure.com/x -o tsv --query value",
    "az rest --url=/subscriptions/x/providers --method=get",
    "az rest --uri /subscriptions/x --uri-parameters api-version=1 --url-parameters a=b",
]
READS = [
    "az group list -o table",
    "az aks show -g rg -n aks",
    "az aks list",
    "az resource list -g rg --query [].name -o tsv",
    "az monitor metrics list --resource x --metric y",
    "az monitor activity-log list -g rg --offset 40m",
    "az monitor log-analytics query -w ws --analytics-query q",
    "az monitor app-insights query --app a --analytics-query q",
    "az graph query -q q",
    "az storage account check-name -n account",
    "az vm list-sizes -l eastus",
    "az network nic show-effective-route-table -g rg -n nic",
    "az group exists -n rg",
    "az account show",
    "az group list --help",
    'az aks show -g rg -n aks --query "agentPoolProfiles[].{n:name, scale:count}"',
]
UNGATED = ["az --version", "az --help", "az -h", "/opt/homebrew/bin/az --version"]
UNREADABLE = [
    "az --subscription x group list",
    "az -o json group list",
    "az group $VERB",
    "az group list --query $QUERY",
    "az @args.txt",
    "az group @verb.txt",
    "echo rg | xargs az group show -n",
    "az $(echo group) list",
]

CASES = [
    *((Outcome.BLOCK, CLOUD_CLI_NOT_READ, c) for c in SECRET_READS),
    *((Outcome.BLOCK, CLOUD_CLI_NOT_READ, c) for c in SECRET_WORDS),
    *((Outcome.BLOCK, CLOUD_CLI_NOT_READ, c) for c in NOT_READS),
    *((Outcome.BLOCK, CLOUD_CLI_NOT_READ, c) for c in REST_BLOCKED),
    *((Outcome.BLOCK, UNPARSED_COMMAND, c) for c in UNREADABLE),
    *((Outcome.ALLOW, None, c) for c in REST_ALLOWED),
    *((Outcome.ALLOW, None, c) for c in READS),
    *((Outcome.ALLOW, None, c) for c in UNGATED),
]


@pytest.mark.parametrize(("outcome", "rule", "command"), CASES)
def test_req_011_2_azure_read_model(
    judge: Judge, project: Path, outcome: Outcome, rule: str | None, command: str
) -> None:
    """Only reads that return no secret pass; anything unclear blocks (SD-5, REQ-011.2)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is outcome, (decision.rule, command)
    assert decision.rule == rule


def test_req_011_2_every_secret_read_entry_has_a_case(policy: GuardPolicy) -> None:
    """Each command of each secretReads entry is among the blocked cases (BR3.8, REQ-011.2)."""
    commands = {entry for ref in policy.secret_reads for entry in ref.cli_commands}
    cased = {case.removeprefix("az ") for case in SECRET_READS}
    for entry in commands:
        assert any(case == entry or case.startswith(entry + " ") for case in cased), entry


@pytest.mark.parametrize("command", [*READS, *REST_ALLOWED])
def test_req_012_1_an_azure_read_needs_the_azure_verdict(
    judge: Judge, project: Path, command: str
) -> None:
    """An allowed Azure read still needs the session's Azure verdict (BR4.1, REQ-012.1)."""
    assert judge.assess(bash(command, project)).providers == (Provider.AZURE,)


@pytest.mark.parametrize("command", UNGATED)
def test_req_012_1_version_and_help_need_no_verdict(
    judge: Judge, project: Path, command: str
) -> None:
    """az --version and the help forms call no Azure API, so need no verdict (REQ-012.1)."""
    assert judge.assess(bash(command, project)).providers == ()


def test_req_011_2_denied_even_if_read(policy: GuardPolicy, project: Path, home: Path) -> None:
    """A deniedEvenIfRead entry blocks a read whose command words start with it (SD-5)."""
    models = tuple(
        dataclasses.replace(model, denied_even_if_read=("aks check-*", "vm list"))
        if model.cli is CloudCli.AZ
        else model
        for model in policy.cloud_cli_read_models
    )
    judge = judge_for(dataclasses.replace(policy, cloud_cli_read_models=models), project, home)
    for command in ("az aks check-acr -g rg -n aks --acr r", "az vm list", "az vm list -d"):
        assert judge.judge(bash(command, project)).rule == CLOUD_CLI_NOT_READ
    for command in ("az vm list-sizes -l eastus", "az aks list"):
        assert judge.judge(bash(command, project)).rule is None


def test_req_011_2_no_read_model_blocks_every_az(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """A policy without an az read model blocks every az command but the ungated (SD-5)."""
    models = tuple(m for m in policy.cloud_cli_read_models if m.cli is not CloudCli.AZ)
    judge = judge_for(dataclasses.replace(policy, cloud_cli_read_models=models), project, home)
    assert judge.judge(bash("az group list", project)).rule == CLOUD_CLI_NOT_READ
    assert judge.judge(bash("az --version", project)).rule is None


def test_req_011_2_helpers() -> None:
    """Prefix entries end in *; others match whole words (SD-5, REQ-011.2)."""
    assert is_ungated(command_of(segment("az", word("--version", "--version"))))
    assert not is_ungated(command_of(segment("az", UNKNOWN_WORD)))
    assert read_operation("list-sizes", ["list-*"])
    assert read_operation("show", ["Show"])
    assert not read_operation("shows", ["show"])
    assert denied("vm list", ["vm list"])
    assert denied("vm list x", ["vm list"])
    assert not denied("vm list-sizes", ["vm list"])
    assert denied("aks check-acr", ["aks check-*"])
    assert not denied("aks show", ["aks check-*"])
