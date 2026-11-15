"""Tests of tools/lab/configure_rancher.py (plan Step 11).

AWS is moto and Rancher is the in-memory FakeRancher from conftest.py, so no test
reaches a network. Every secret is generated per test, and each test checks the
state the script leaves behind, not only its exit status.
"""

import secrets
from types import ModuleType
from typing import Any

import pytest

AGENT_CREDENTIAL = "sre-lab/rancher-agent-token"
ADMIN_CREDENTIAL = "sre-lab/rancher-admin-password"
READ_VERBS = {"get", "list", "watch"}
LOOKUP_ROLE = "agent-cluster-lookup"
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
    "/v3/globalroles",
    "/v3/globalrolebindings",
    "/v1/management.cattle.io.globalrolebindings",
    "/v3/clusters",
    "/v3/clusterroletemplatebindings",
    "/v3/clusterregistrationtokens",
    "/v1/fleet.cattle.io.gitrepos",
}


def run(script: ModuleType, lab_aws: Any, rancher: Any, clock: tuple[Any, Any]) -> int:
    """Run the script's main() against the fake account and the fake Rancher."""
    return int(
        script.main([], session=lab_aws.session, clock=clock[1], transport=rancher.transport())
    )


def secrets_in_play(lab_aws: Any, rancher: Any) -> list[str]:
    """Every secret value the run handled: passwords, the client secret, all bearers and keys."""
    values = [lab_aws.admin_password, lab_aws.client_secret, *rancher.passwords.values()]
    for bearer in rancher.issued_bearers:
        values += [bearer, bearer.split(":", 1)[1]]
    return values


def test_req_022_second_run_creates_nothing_and_only_rotates_the_token(
    configure_rancher: ModuleType, lab_aws: Any, rancher: Any, clock: tuple[Any, Any]
) -> None:
    """REQ-022, REQ-050.1: the script is idempotent.

    The first run creates the role, user, bindings, cluster record and GitRepo
    once. The second run creates none of them again and corrects nothing; it
    only issues a new agent token and deletes the one before it.
    """
    assert run(configure_rancher, lab_aws, rancher, clock) == 0
    first = len(rancher.calls)
    counts = {
        "users": len(rancher.users),
        "roletemplates": len(rancher.roletemplates),
        "globalroles": len(rancher.globalroles),
        "globalrolebindings": len(rancher.globalrolebindings),
        "clusters": len(rancher.clusters),
        "crtbs": len(rancher.crtbs),
        "registration_tokens": len(rancher.registration_tokens),
        "gitrepos": len(rancher.gitrepos),
    }
    first_token = lab_aws.agent_token()
    cluster_id = next(iter(rancher.clusters))
    assert lab_aws.cluster_id() == cluster_id

    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    assert counts == {
        "users": 3,
        "roletemplates": 1,
        "globalroles": 1,
        "globalrolebindings": 3,
        "clusters": 1,
        "crtbs": 1,
        "registration_tokens": 1,
        "gitrepos": 1,
    }
    assert counts["users"] == len(rancher.users)
    assert counts["roletemplates"] == len(rancher.roletemplates)
    assert counts["globalroles"] == len(rancher.globalroles)
    assert counts["globalrolebindings"] == len(rancher.globalrolebindings)
    assert counts["crtbs"] == len(rancher.crtbs)
    assert counts["gitrepos"] == len(rancher.gitrepos)
    second_writes = [call for call in rancher.calls[first:] if call[0] != "GET"]
    assert not [call for call in second_writes if call[0] == "POST" and call[1] in CREATING_PATHS]
    assert not [call for call in second_writes if call[0] == "PUT" and "roletemplates" in call[1]]
    assert not [call for call in second_writes if call[0] == "PUT" and "globalroles" in call[1]]
    assert not [call for call in second_writes if call[0] == "PUT" and "gitrepos" in call[1]]
    agent_tokens = rancher.api_tokens_of("sre-agent")
    assert len(agent_tokens) == 1
    newest = f"{agent_tokens[0]['name']}:{agent_tokens[0]['key']}"
    assert lab_aws.agent_token() == newest != first_token
    assert lab_aws.cluster_id() == cluster_id


def test_req_103_agent_token_is_stored_with_30_day_expiry_and_never_printed(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-103.1, REQ-050.1: the sre-agent token lands in its Secrets Manager secret.

    It is stored as {"token": ...}, the JSON key the Gateway's credential provider
    reads (ADR-0002). It expires in 30 days, the sessions the script opened are
    deleted, and no password, client secret, token or token key appears in
    anything it prints.
    """
    assert run(configure_rancher, lab_aws, rancher, clock) == 0
    out, err = capsys.readouterr()

    agent_tokens = rancher.api_tokens_of("sre-agent")
    assert len(agent_tokens) == 1
    assert agent_tokens[0]["ttl"] == 30 * 86_400_000
    assert lab_aws.agent_token() == f"{agent_tokens[0]['name']}:{agent_tokens[0]['key']}"
    assert not [token for token in rancher.tokens.values() if token["kind"] == "session"]
    for value in secrets_in_play(lab_aws, rancher):
        assert value not in out
        assert value not in err
    assert f"which signs in and expires {rancher.expires_on_first_use}" in out
    assert "Note:" not in out
    assert "Rancher is configured." in out


def test_req_050_agent_role_reads_only_and_never_touches_secrets(
    configure_rancher: ModuleType, lab_aws: Any, rancher: Any, clock: tuple[Any, Any]
) -> None:
    """REQ-050.1: the agent-readonly role holds get, list and watch only, and no Secrets.

    A role, a global role and a cluster binding that grant more (left by hand,
    for example) are corrected: the role gets the read rules back, and the
    agent keeps only login access, its cluster lookup (ADR-0008) and the
    read-only cluster binding.
    """
    rancher.roletemplates["rt-old"] = {
        "id": "rt-old",
        "name": "agent-readonly",
        "context": "cluster",
        "roleTemplateIds": ["cluster-owner"],
        "rules": [{"apiGroups": ["*"], "resources": ["secrets", "pods"], "verbs": ["*"]}],
    }
    rancher.users["u-agent"] = {"id": "u-agent", "username": "sre-agent", "enabled": True}
    rancher.passwords["sre-agent"] = secrets.token_urlsafe(16)
    rancher.globalrolebindings["grb-old"] = {
        "id": "grb-old",
        "globalRoleId": "user",
        "userId": "u-agent",
    }
    rancher.clusters["c-lab"] = {
        "id": "c-lab",
        "name": "sre-lab-eks",
        "labels": {"cloud": "aws"},
        "state": "active",
        "conditions": [{"type": "Ready", "status": "True"}],
    }
    rancher.crtbs["crtb-old"] = {
        "id": "crtb-old",
        "clusterId": "c-lab",
        "userId": "u-agent",
        "roleTemplateId": "cluster-owner",
    }

    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    role = rancher.roletemplates["rt-old"]
    assert role["context"] == "cluster"
    assert role["roleTemplateIds"] == []
    granted: set[str] = set()
    for rule in role["rules"]:
        assert set(rule["verbs"]) == READ_VERBS
        assert "*" not in rule["apiGroups"]
        assert "*" not in rule["resources"]
        assert "secrets" not in rule["resources"]
        granted |= set(rule["resources"])
    assert granted == AGENT_RESOURCES
    agent_roles = [
        g["globalRoleId"]
        for g in rancher.globalrolebindings.values()
        if g.get("userId") == "u-agent"
    ]
    lookup_ids = [r["id"] for r in rancher.globalroles.values() if r["name"] == LOOKUP_ROLE]
    assert sorted(agent_roles) == sorted(["user-base", *lookup_ids])
    assert len(lookup_ids) == 1
    agent_bindings = [c for c in rancher.crtbs.values() if c["userId"] == "u-agent"]
    assert [(c["clusterId"], c["roleTemplateId"]) for c in agent_bindings] == [("c-lab", "rt-old")]


def test_req_050_cluster_lookup_role_gets_two_cluster_records_and_nothing_else(
    configure_rancher: ModuleType, lab_aws: Any, rancher: Any, clock: tuple[Any, Any]
) -> None:
    """REQ-050.1, ADR-0008: the agent's lookup role gets the local and lab cluster records only.

    rancher-ai-mcp looks the lab cluster up in Rancher's own cluster before every
    read, and Rancher answers only a user who may get the local record. A lookup
    role widened by hand (list, every cluster, inherited cluster roles, a default
    for new users) or still naming an earlier rebuild's cluster is corrected to
    get on the two records, and the agent is bound to it once.
    """
    rancher.clusters["c-lab"] = {
        "id": "c-lab",
        "name": "sre-lab-eks",
        "labels": {"cloud": "aws"},
        "state": "active",
        "conditions": [{"type": "Ready", "status": "True"}],
    }
    rancher.globalroles["gr-old"] = {
        "id": "gr-old",
        "name": LOOKUP_ROLE,
        "rules": [
            {
                "apiGroups": ["management.cattle.io"],
                "resources": ["clusters"],
                "resourceNames": ["c-earlier", "local"],
                "verbs": ["get", "list"],
            },
            {"apiGroups": ["*"], "resources": ["*"], "verbs": ["get"]},
        ],
        "newUserDefault": True,
        "inheritedClusterRoles": ["cluster-owner"],
    }

    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    role = rancher.globalroles["gr-old"]
    assert role["rules"] == [
        {
            "apiGroups": ["management.cattle.io"],
            "resources": ["clusters"],
            "resourceNames": ["c-lab", "local"],
            "verbs": ["get"],
        }
    ]
    assert role["newUserDefault"] is False
    assert role["inheritedClusterRoles"] == []
    assert role["namespacedRules"] == {}
    assert len(rancher.globalroles) == 1
    agent_id = rancher.user_id("sre-agent")
    lookup_bindings = [
        g
        for g in rancher.globalrolebindings.values()
        if g.get("userId") == agent_id and g["globalRoleId"] == "gr-old"
    ]
    assert len(lookup_bindings) == 1


def test_req_022_fleet_reads_platform_on_main_for_clusters_labelled_cloud_aws(
    configure_rancher: ModuleType, lab_aws: Any, rancher: Any, clock: tuple[Any, Any]
) -> None:
    """REQ-022: Fleet deploys from platform/ on main to clusters labelled cloud=aws.

    The repository is read over HTTPS with no credentials (the repository is
    public, so there is no deploy key). A cluster record without the label, and
    a GitRepo pointing elsewhere or holding a credential, are corrected.
    """
    rancher.clusters["c-lab"] = {
        "id": "c-lab",
        "name": "sre-lab-eks",
        "labels": {},
        "state": "active",
        "conditions": [{"type": "Ready", "status": "True"}],
    }
    rancher.gitrepos["fleet-default/sre-lab-platform"] = {
        "id": "fleet-default/sre-lab-platform",
        "metadata": {
            "name": "sre-lab-platform",
            "namespace": "fleet-default",
            "resourceVersion": "7",
        },
        "spec": {
            "repo": "git@github.com:someone/elsewhere.git",
            "branch": "develop",
            "paths": ["other"],
            "clientSecretName": "deploy-key",
        },
    }

    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    assert rancher.clusters["c-lab"]["labels"] == {"cloud": "aws"}
    gitrepo = rancher.gitrepos["fleet-default/sre-lab-platform"]
    assert gitrepo["metadata"]["namespace"] == "fleet-default"
    assert gitrepo["metadata"]["resourceVersion"] == "7"
    spec = gitrepo["spec"]
    assert spec["repo"] == "https://github.com/andrefellipe/multi-cloud-agentic-sre"
    assert spec["branch"] == "main"
    assert spec["paths"] == ["platform"]
    assert [t["clusterSelector"] for t in spec["targets"]] == [{"matchLabels": {"cloud": "aws"}}]
    assert "clientSecretName" not in spec


def test_req_021_cognito_sign_in_needs_mfa_and_admits_only_the_operator(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-021.1: Rancher signs in through Cognito only when the pool requires MFA.

    With MFA off, the script stops and leaves sign-in untouched. With MFA on, it
    enables Cognito for the operator's identity alone, makes that identity an
    admin once, and keeps the local admin password valid for break-glass use.
    """
    lab_aws.set_mfa("OFF")
    assert run(configure_rancher, lab_aws, rancher, clock) == 1
    assert "does not require MFA" in capsys.readouterr().err
    assert rancher.authconfig["enabled"] is False
    assert ("PUT", "/v3/cognitoConfigs/cognito") not in rancher.calls

    lab_aws.set_mfa("ON")
    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    principal = f"cognito_user://{lab_aws.operator_sub}"
    config = rancher.authconfig
    assert config["enabled"] is True
    assert config["accessMode"] == "required"
    assert config["allowedPrincipalIds"] == [principal]
    assert config["clientSecret"] == lab_aws.client_secret
    assert config["issuer"] == f"https://cognito-idp.us-east-1.amazonaws.com/{lab_aws.user_pool_id}"
    assert config["rancherUrl"] == "https://rancher.example.com/verify-auth"
    assert config["pkceMethod"] == "S256"
    operators = [uid for uid, u in rancher.users.items() if principal in u.get("principalIds", [])]
    assert len(operators) == 1
    admins = [g for g in rancher.globalrolebindings.values() if g["globalRoleId"] == "admin"]
    assert [(g.get("userPrincipalId"), g.get("userId")) for g in admins] == [
        (principal, operators[0])
    ]
    assert ("POST", "/v1/management.cattle.io.globalrolebindings") in rancher.calls
    assert rancher.passwords["admin"] == lab_aws.admin_password
    assert rancher.users["user-admin"]["mustChangePassword"] is False
    assert rancher.settings["server-url"] == "https://rancher.example.com"


def test_req_021_operator_who_already_signed_in_is_made_admin_without_a_second_user(
    configure_rancher: ModuleType, lab_aws: Any, rancher: Any, clock: tuple[Any, Any]
) -> None:
    """REQ-021.1: an operator who signed in once before the script ran keeps one user.

    Rancher created that user at the first sign-in, as a standard user. The
    script binds the admin role to the same principal, so Rancher binds it to
    that user and creates no second one.
    """
    principal = f"cognito_user://{lab_aws.operator_sub}"
    rancher.users["u-operator"] = {
        "id": "u-operator",
        "type": "user",
        "principalIds": [principal, "local://u-operator"],
        "enabled": True,
    }

    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    assert [uid for uid, u in rancher.users.items() if principal in u.get("principalIds", [])] == [
        "u-operator"
    ]
    admins = [g for g in rancher.globalrolebindings.values() if g["globalRoleId"] == "admin"]
    assert [g.get("userId") for g in admins] == ["u-operator"]


def test_req_021_v3_refusal_of_the_admin_binding_stops_the_run(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-021.1: when Rancher refuses the admin binding, the script stops and says why.

    Nothing after the binding runs: no agent user, no cluster record, no token.
    """
    rancher.refuse_global_role_bindings = True

    assert run(configure_rancher, lab_aws, rancher, clock) == 1

    err = capsys.readouterr().err
    assert "POST /v1/management.cattle.io.globalrolebindings failed: HTTP 422" in err
    assert "Nothing after this step ran" in err
    assert not [u for u in rancher.users.values() if u.get("username") == "sre-agent"]
    assert not rancher.clusters
    assert lab_aws.secret_value(AGENT_CREDENTIAL) is None


def test_rancher_that_never_answers_fails_without_any_write(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Failure path (plan Step 11): Rancher never answers /ping.

    The script waits its full limit, then stops with a pointer to the host's
    boot log, having signed in nowhere and written nothing.
    """
    rancher.ready = False

    assert run(configure_rancher, lab_aws, rancher, clock) == 1

    assert "did not answer" in capsys.readouterr().err
    assert rancher.writes() == []
    assert clock[0].now >= 1800
    assert lab_aws.secret_value(AGENT_CREDENTIAL) is None


def test_req_021_admin_secret_without_value_stops_before_signing_in(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-021.1: the admin password comes only from the secret the Rancher host wrote.

    While that secret has no value, the script waits, then stops and names the
    secret. It never tries another password and never signs in.
    """
    client = lab_aws.session.client("secretsmanager")
    client.delete_secret(SecretId=ADMIN_CREDENTIAL, ForceDeleteWithoutRecovery=True)
    client.create_secret(Name=ADMIN_CREDENTIAL)

    assert run(configure_rancher, lab_aws, rancher, clock) == 1

    assert f"the secret {ADMIN_CREDENTIAL} still has no value" in capsys.readouterr().err
    assert {path for _, path in rancher.calls} == {"/ping"}


def test_req_103_refused_admin_sign_in_fails_without_writes_or_leaks(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-103.1: when Rancher refuses the admin sign-in, the script stops cleanly.

    It reports the refusal without the password, and changes nothing in Rancher
    or in the agent's token store.
    """
    rancher.reject_logins = True

    assert run(configure_rancher, lab_aws, rancher, clock) == 1

    out, err = capsys.readouterr()
    assert "refused the sign-in as admin" in err
    assert lab_aws.admin_password not in out + err
    assert rancher.writes() == [("POST", "/v1-public/login")]
    assert lab_aws.secret_value(AGENT_CREDENTIAL) is None


def test_req_022_new_cluster_that_reads_active_still_gets_its_registration_command(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-022: the script waits for Rancher's Ready condition, not the record's state.

    Rancher reads a new cluster record as "active" before its agent connects, so
    the script must still print the registration command and wait until Rancher
    reports the cluster Ready, as it did not on the first lab run.
    """
    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    out = capsys.readouterr().out
    assert out.count("kubectl apply -f https://rancher.example.com/v3/import/") == 1
    assert "Cluster sre-lab-eks: ready." in out
    (cluster,) = rancher.clusters.values()
    assert {"type": "Ready", "status": "True"} in cluster["conditions"]
    assert out.index("Cluster sre-lab-eks: ready.") < out.index("Rancher is configured.")


def test_req_103_sessions_log_out_and_a_failed_logout_is_only_a_note(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-103.1: the script's sessions end by logging out, as Rancher 2.15 requires.

    Rancher refuses to delete the token of the session that asks, so every
    session the script opened logs itself out. When a logout fails, the run
    still succeeds and says that the session expires on its own.
    """
    assert run(configure_rancher, lab_aws, rancher, clock) == 0
    assert not [t for t in rancher.tokens.values() if t["kind"] == "session"]
    assert not [c for c in rancher.calls if c[0] == "DELETE" and c[1].startswith("/v3/tokens/")]
    assert "Note:" not in capsys.readouterr().out

    rancher.refuse_logout = True

    assert run(configure_rancher, lab_aws, rancher, clock) == 0

    out = capsys.readouterr().out
    assert out.count("Note: could not log out the session") == 2
    assert "HTTP 500" in out
    assert "Rancher is configured." in out


def test_req_050_cluster_that_never_turns_active_gets_no_agent_token(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-050.1: no agent token is issued until the cluster it reads is registered.

    The script prints the one registration command for you to run against EKS,
    waits its full limit, then stops. It made no write to EKS itself.
    """
    rancher.polls_until_active = None

    assert run(configure_rancher, lab_aws, rancher, clock) == 1

    out, err = capsys.readouterr()
    assert out.count("kubectl apply -f https://rancher.example.com/v3/import/") == 1
    assert "did not turn Ready" in err
    assert rancher.api_tokens_of("sre-agent") == []
    assert lab_aws.secret_value(AGENT_CREDENTIAL) is None
    assert lab_aws.cluster_id() == "unset"


def test_req_034_missing_cluster_id_parameter_stops_before_the_agent_token(
    configure_rancher: ModuleType,
    lab_aws: Any,
    rancher: Any,
    clock: tuple[Any, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-034: the agent runtime finds the cluster through /sre-lab/rancher-cluster-id.

    infra/aws/lab creates that parameter. Without it, the script stops after the
    cluster turns Ready, names the parameter, and issues no agent token.
    """
    lab_aws.session.client("ssm").delete_parameter(Name="/sre-lab/rancher-cluster-id")

    assert run(configure_rancher, lab_aws, rancher, clock) == 1

    err = capsys.readouterr().err
    assert "/sre-lab/rancher-cluster-id does not exist; apply infra/aws/lab first" in err
    assert rancher.api_tokens_of("sre-agent") == []
    assert lab_aws.secret_value(AGENT_CREDENTIAL) is None
