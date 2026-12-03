"""Tests of tools/lab/configure_rancher_azure.py (plan Step 14).

Rancher is the in-memory FakeRancher from conftest.py, with the response shapes
of Rancher 2.15, and Key Vault is the in-memory FakeKeyVault, so no test reaches
a network or a cloud. Every secret is generated per test, and each test checks
the state the script leaves behind, not only its exit status.
"""

import io
import json
import secrets
from types import ModuleType
from typing import Any

import pytest

LAB_VAULT = "https://kv-sre-lab-000000.vault.azure.net"
OPERATOR_PRINCIPAL = "azuread_user://00000000-0000-0000-0000-000000000003"
TENANT_ID = "00000000-0000-0000-0000-000000000001"
READ_VERBS = {"get", "list", "watch"}
AGENT_RESOURCES = {
    "pods",
    "pods/log",
    "events",
    "namespaces",
    "deployments",
    "replicasets",
    "services",
    "nodes",
}
CREATING_PATHS = {
    "/v3/users",
    "/v3/roletemplates",
    "/v3/globalrolebindings",
    "/v1/management.cattle.io.globalrolebindings",
    "/v3/clusters",
    "/v3/clusterroletemplatebindings",
    "/v3/clusterregistrationtokens",
    "/v1/fleet.cattle.io.gitrepos",
}


def run(
    script: ModuleType,
    lab: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    *extra: str,
    settings: str | None = None,
) -> int:
    """Run the script's main() against the fake vaults and the fake Rancher."""
    return int(
        script.main(
            ["--settings", "-", *extra],
            store=lab.vault,
            clock=clock[1],
            transport=rancher.transport(),
            stdin=io.StringIO(lab.settings_json() if settings is None else settings),
        )
    )


def secrets_in_play(lab: Any, rancher: Any) -> list[str]:
    """Every secret value the run handled: passwords, the client secret, all bearers and keys."""
    values = [lab.admin_password, lab.client_secret, *rancher.passwords.values()]
    for bearer in rancher.issued_bearers:
        values += [bearer, bearer.split(":", 1)[1]]
    return values


def test_req_022_second_run_creates_nothing_and_only_rotates_the_token(
    configure_rancher_azure: ModuleType, lab_azure: Any, azure_rancher: Any, azure_clock: Any
) -> None:
    """REQ-022, REQ-050.1: the script is idempotent.

    The first run creates the role, user, bindings, cluster record and GitRepo
    once. The second run creates none of them again; it only issues a new agent
    token and deletes the one before it.
    """
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    first = len(azure_rancher.calls)
    counts = {
        "users": len(azure_rancher.users),
        "roletemplates": len(azure_rancher.roletemplates),
        "globalrolebindings": len(azure_rancher.globalrolebindings),
        "clusters": len(azure_rancher.clusters),
        "crtbs": len(azure_rancher.crtbs),
        "registration_tokens": len(azure_rancher.registration_tokens),
        "gitrepos": len(azure_rancher.gitrepos),
    }
    first_token = lab_azure.agent_token()

    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0

    second_calls = azure_rancher.calls[first:]
    created = [path for method, path in second_calls if method == "POST" and path in CREATING_PATHS]
    assert created == []
    assert {
        "users": len(azure_rancher.users),
        "roletemplates": len(azure_rancher.roletemplates),
        "globalrolebindings": len(azure_rancher.globalrolebindings),
        "clusters": len(azure_rancher.clusters),
        "crtbs": len(azure_rancher.crtbs),
        "registration_tokens": len(azure_rancher.registration_tokens),
        "gitrepos": len(azure_rancher.gitrepos),
    } == counts
    second_token = lab_azure.agent_token()
    assert second_token
    assert second_token != first_token
    assert len(azure_rancher.api_tokens_of("sre-agent")) == 1
    # No session of either run is left signed in.
    assert [t for t in azure_rancher.tokens.values() if t["kind"] == "session"] == []


def test_req_021_1_entra_sign_in_admits_only_the_operator_with_the_vault_secret(
    configure_rancher_azure: ModuleType, lab_azure: Any, azure_rancher: Any, azure_clock: Any
) -> None:
    """REQ-021.1: Rancher signs people in with Microsoft Entra ID, and only the operator.

    The provider is on in access mode ``required`` with one allowed principal,
    uses the tenant's v2.0 endpoints and the client secret read from Key Vault,
    and the operator's principal holds Rancher's admin role. The local admin's
    Key Vault password stays valid for break-glass use.
    """
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0

    config = azure_rancher.authconfig
    assert ("PUT", "/v3/azureADConfigs/azuread") in azure_rancher.calls
    assert config["type"] == "azureADConfig"
    assert config["enabled"] is True
    assert config["accessMode"] == "required"
    assert config["allowedPrincipalIds"] == [OPERATOR_PRINCIPAL]
    assert config["tenantId"] == TENANT_ID
    assert config["applicationId"] == "00000000-0000-0000-0000-000000000002"
    assert config["applicationSecret"] == lab_azure.client_secret
    assert config["endpoint"] == "https://login.microsoftonline.com/"
    assert config["graphEndpoint"] == "https://graph.microsoft.com"
    assert config["tokenEndpoint"].endswith(f"/{TENANT_ID}/oauth2/v2.0/token")
    assert config["authEndpoint"].endswith(f"/{TENANT_ID}/oauth2/v2.0/authorize")
    assert config["rancherUrl"] == "https://rancher.lab.example.invalid/verify-auth-azure"
    assert azure_rancher.settings["server-url"] == "https://rancher.lab.example.invalid"

    admins = [
        b
        for b in azure_rancher.globalrolebindings.values()
        if b.get("globalRoleId") == "admin" and b.get("userPrincipalId") == OPERATOR_PRINCIPAL
    ]
    assert len(admins) == 1
    assert azure_rancher.passwords["admin"] == lab_azure.admin_password
    assert azure_rancher.users["user-admin"]["mustChangePassword"] is False


def test_req_050_1_agent_role_reads_eight_resources_and_no_secrets(
    configure_rancher_azure: ModuleType, lab_azure: Any, azure_rancher: Any, azure_clock: Any
) -> None:
    """REQ-050.1: agent-readonly allows get, list and watch on the eight resources only.

    No rule names Secrets, a wildcard or a write verb, and a role that drifted
    (here: someone added Secrets and a write verb) is corrected on the next run.
    """
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    (template,) = azure_rancher.roletemplates.values()

    def check(rules: list[dict[str, Any]]) -> None:
        resources = {resource for rule in rules for resource in rule["resources"]}
        verbs = {verb for rule in rules for verb in rule["verbs"]}
        groups = {group for rule in rules for group in rule["apiGroups"]}
        assert resources == AGENT_RESOURCES
        assert verbs == READ_VERBS
        assert "*" not in resources | verbs | groups
        assert "secrets" not in resources

    assert template["name"] == "agent-readonly"
    assert template["context"] == "cluster"
    assert template["roleTemplateIds"] == []
    check(template["rules"])

    template["rules"].append(
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get", "delete"]}
    )
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    check(template["rules"])


def test_req_050_1_agent_user_holds_login_access_and_one_read_binding(
    configure_rancher_azure: ModuleType, lab_azure: Any, azure_rancher: Any, azure_clock: Any
) -> None:
    """REQ-050.1: sre-agent can sign in and read the one cluster, and nothing more.

    Its only global role is login access, its only cluster binding is
    agent-readonly, and extra roles someone granted are removed on the next run.
    """
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    user_id = azure_rancher.user_id("sre-agent")
    (cluster_id,) = azure_rancher.clusters
    (template_id,) = azure_rancher.roletemplates

    def global_roles() -> list[str]:
        return [
            b["globalRoleId"]
            for b in azure_rancher.globalrolebindings.values()
            if b.get("userId") == user_id
        ]

    def cluster_roles() -> list[str]:
        return [b["roleTemplateId"] for b in azure_rancher.crtbs.values() if b["userId"] == user_id]

    assert global_roles() == ["user-base"]
    assert cluster_roles() == [template_id]

    azure_rancher.globalrolebindings["grb-extra"] = {
        "id": "grb-extra",
        "globalRoleId": "admin",
        "userId": user_id,
    }
    azure_rancher.crtbs["crtb-extra"] = {
        "id": "crtb-extra",
        "clusterId": cluster_id,
        "userId": user_id,
        "roleTemplateId": "cluster-owner",
    }
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    assert global_roles() == ["user-base"]
    assert cluster_roles() == [template_id]


def test_req_022_aks_is_imported_with_cloud_azure_and_fleet_targets_that_label(
    configure_rancher_azure: ModuleType,
    lab_azure: Any,
    azure_rancher: Any,
    azure_clock: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-022: the AKS cluster is an imported cluster labelled cloud=azure, and Fleet follows it.

    The script prints the registration commands for the person to run and waits
    for Rancher to report the cluster Ready. The GitRepo reads platform/ on main
    over HTTPS with no credential and targets clusters labelled cloud=azure.
    """
    azure_rancher.polls_until_active = 3
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0

    (cluster,) = azure_rancher.clusters.values()
    assert cluster["name"] == "aks-sre-lab"
    assert cluster["labels"] == {"cloud": "azure"}
    printed = capsys.readouterr().out
    (registration,) = azure_rancher.registration_tokens.values()
    assert registration["command"] in printed
    assert "holds a registration token" in printed
    assert "do not paste it" in printed
    assert "az aks get-credentials --resource-group rg-sre-lab-env --name aks-sre-lab" in printed
    assert azure_clock[0].sleeps, "the script waited for the cluster, not just read it once"

    (gitrepo,) = azure_rancher.gitrepos.values()
    assert gitrepo["metadata"] == {
        "name": "sre-lab-platform",
        "namespace": "fleet-default",
        "resourceVersion": "1",
    }
    spec = gitrepo["spec"]
    assert spec["repo"].startswith("https://github.com/")
    assert spec["branch"] == "main"
    assert spec["paths"] == ["platform"]
    assert spec["targets"] == [
        {"name": "cloud-azure", "clusterSelector": {"matchLabels": {"cloud": "azure"}}}
    ]
    assert "clientSecretName" not in spec

    # A cluster that lost its label, and a GitRepo that drifted, are corrected.
    cluster["labels"] = {"owner": "someone"}
    spec["branch"] = "other"
    spec["clientSecretName"] = "left-over"
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    assert cluster["labels"] == {"owner": "someone", "cloud": "azure"}
    (gitrepo,) = azure_rancher.gitrepos.values()
    assert gitrepo["spec"]["branch"] == "main"
    assert "clientSecretName" not in gitrepo["spec"]


def test_req_103_1_agent_token_expires_in_30_days_and_lives_only_in_key_vault(
    configure_rancher_azure: ModuleType,
    lab_azure: Any,
    azure_rancher: Any,
    azure_clock: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-103.1, REQ-050.1: the agent's token is short-lived and stored in Key Vault alone.

    The token has a 30-day expiry, belongs to sre-agent, signs in, and is the
    only value the script writes to a vault. The run reports the expiry Rancher
    set, not the token.
    """
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0

    stored = lab_azure.agent_token()
    assert stored
    (token,) = azure_rancher.api_tokens_of("sre-agent")
    assert stored == f"{token['name']}:{token['key']}"
    assert token["ttl"] == 30 * 86_400_000
    assert token["expiresAt"] == azure_rancher.expires_on_first_use
    assert lab_azure.vault.writes == [(LAB_VAULT, "rancher-agent-token")]

    printed = capsys.readouterr().out
    assert azure_rancher.expires_on_first_use in printed
    assert "rancher-agent-token" in printed
    assert stored not in printed


@pytest.mark.parametrize("failure", ["none", "logins", "vault", "logout", "cluster"])
def test_req_103_1_no_secret_is_ever_printed(
    configure_rancher_azure: ModuleType,
    lab_azure: Any,
    azure_rancher: Any,
    azure_clock: Any,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    """REQ-103.1: no password, client secret or token reaches standard output or error.

    Checked for a clean run and for runs that fail at a sign-in, at the Key
    Vault write (whose SDK error quotes the value), at the logout and while
    waiting for the cluster.
    """
    azure_rancher.reject_logins = failure == "logins"
    azure_rancher.refuse_logout = failure == "logout"
    lab_azure.vault.fail_writes = failure == "vault"
    if failure == "cluster":
        azure_rancher.polls_until_active = None

    status = run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock)

    assert status == (0 if failure in ("none", "logout") else 1)
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert text, "the script reports what it did"
    for value in secrets_in_play(lab_azure, azure_rancher):
        assert value not in text
    if failure == "vault":
        assert "HttpResponseError" in captured.err
    if failure == "cluster":
        assert "did not turn Ready" in captured.err


def test_req_021_1_a_missing_prerequisite_stops_the_run_before_any_change(
    configure_rancher_azure: ModuleType,
    lab_azure: Any,
    azure_rancher: Any,
    azure_clock: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-021.1, REQ-050.1: the script fails loudly, and changes nothing, when an input is missing.

    Without the Entra client secret, with malformed settings, or with a Rancher
    that never answers, it exits 1, names the cause, and makes no write to
    Rancher or to a vault.
    """
    del lab_azure.vault.values[(LAB_VAULT, "rancher-entra-client-secret")]
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 1
    assert "rancher-entra-client-secret" in capsys.readouterr().err
    assert azure_rancher.writes() == []
    assert lab_azure.vault.writes == []

    for bad in (
        "not json",
        "[]",
        json.dumps({**json.loads(lab_azure.settings_json()), "tenant_id": "contoso"}),
        json.dumps({**json.loads(lab_azure.settings_json()), "rancher_url": "http://rancher.test"}),
    ):
        status = run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock, settings=bad)
        assert status == 1
        assert "setting" in capsys.readouterr().err
    assert azure_rancher.calls == [("GET", "/ping")]

    lab_azure.vault.values[(LAB_VAULT, "rancher-entra-client-secret")] = secrets.token_urlsafe(30)
    azure_rancher.ready = False
    status = run(
        configure_rancher_azure, lab_azure, azure_rancher, azure_clock, "--wait-minutes", "1"
    )
    assert status == 1
    assert "Rancher did not answer" in capsys.readouterr().err
    assert azure_clock[0].now >= 60
    assert azure_rancher.writes() == []


def test_req_103_1_rotation_deletes_every_other_token_of_the_agent(
    configure_rancher_azure: ModuleType, lab_azure: Any, azure_rancher: Any, azure_clock: Any
) -> None:
    """REQ-103.1, REQ-050.1: after a run, the token in Key Vault is the agent's only token.

    A token someone made by hand for sre-agent, and a session an interrupted
    run left behind, carry other descriptions than the script's; both are
    deleted. Tokens of other users are left alone.
    """
    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0
    agent_id = azure_rancher.user_id("sre-agent")
    by_hand = azure_rancher._issue(agent_id, "", "made by hand in the Rancher UI")
    left_over = azure_rancher._issue(agent_id, "session", "a session of an interrupted run")
    someone_else = azure_rancher._issue("user-admin", "", "an admin's own API key")

    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 0

    stored = lab_azure.agent_token()
    assert stored
    agent_tokens = [t for t in azure_rancher.tokens.values() if t["userId"] == agent_id]
    assert [f"{t['name']}:{t['key']}" for t in agent_tokens] == [stored]
    assert by_hand["name"] not in azure_rancher.tokens
    assert left_over["name"] not in azure_rancher.tokens
    assert someone_else["name"] in azure_rancher.tokens


@pytest.mark.parametrize("failure", ["cluster", "vault", "agent-login"])
def test_req_103_1_admin_session_is_logged_out_when_a_step_fails(
    configure_rancher_azure: ModuleType,
    lab_azure: Any,
    azure_rancher: Any,
    azure_clock: Any,
    failure: str,
) -> None:
    """REQ-103.1, REQ-021.1: a failed run leaves no admin session, and no agent session, valid.

    Checked for a failure while waiting for the cluster, at the Key Vault write
    during the token rotation, and at the agent's own sign-in.
    """
    if failure == "cluster":
        azure_rancher.polls_until_active = None
    lab_azure.vault.fail_writes = failure == "vault"
    if failure == "agent-login":
        real_login = azure_rancher._login

        def refuse_the_agent(body: dict[str, Any]) -> Any:
            azure_rancher.reject_logins = body.get("username") == "sre-agent"
            return real_login(body)

        azure_rancher._login = refuse_the_agent

    assert run(configure_rancher_azure, lab_azure, azure_rancher, azure_clock) == 1

    assert ("POST", "/v1-public/login") in azure_rancher.calls
    assert [t for t in azure_rancher.tokens.values() if t["kind"] == "session"] == []
