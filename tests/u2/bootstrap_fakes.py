"""Fake ``az`` and ``gh`` for the tests of ``infra/azure/bootstrap.sh`` (u2 plan Step 26).

The tests put small ``/bin/sh`` wrappers named ``az``, ``gh`` and ``sleep``
first on ``PATH``. Each runs this file, with the tool's name and its own
arguments, on the test's interpreter in isolated mode. The fake:

- answers from a JSON state file that the test prepares (``FAKE_STATE``);
- records every call, with its arguments and, for ``gh secret set``, the value
  it read from standard input, as one JSON line (``FAKE_LOG``);
- changes nothing but that state file, so no call reaches Azure or GitHub.

A call it does not know fails with exit status 2, so a call the script adds
cannot pass unnoticed. So does a create of something that already exists. The
fake ``sleep`` fails too (``SLEEP_STATUS``).

``gh``'s ``--jq`` runs through the real ``jq`` (``FAKE_JQ``) over JSON in the
shape GitHub's REST API returns, so the script's own expressions are tested.
``az``'s ``--query`` is not evaluated: the fake recognises each query the
script sends, answers it from the state, and fails on any other.

Every ID here is made up and belongs to no tenant, subscription, user or
repository.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

type State = dict[str, Any]

SUBSCRIPTION_ID = "0f0f0f0f-1111-4222-8333-444444444444"
TENANT_ID = "1e1e1e1e-5555-4666-8777-888888888888"
OWNER_OBJECT_ID = "2d2d2d2d-9999-4aaa-8bbb-cccccccccccc"
REPOSITORY = "example-owner/example-repo"
OWNER_LOGIN = "example-owner"
MANAGEMENT_GROUP = "example-lab-group"
GRAPH_APP_ID = "00000003-0000-0000-c000-000000000000"
MANAGEMENT_GROUPS = "/providers/Microsoft.Management/managementGroups/"
RESOURCE_GRAPH_URL = "https://management.azure.com/providers/Microsoft.ResourceGraph/resources"
LAB_GROUP = "rg-sre-lab"
_NAMESPACE = uuid.UUID("3c3c3c3c-dddd-4eee-8fff-000000000000")

# Flags of az and gh that take no value.
_BOOLEAN_FLAGS = frozenset({"--include-inherited", "--only-show-errors", "--silent", "--yes"})


def made_up_id(kind: str, name: str) -> str:
    """A GUID derived from ``kind`` and ``name``, the same on every run."""
    return str(uuid.uuid5(_NAMESPACE, f"{kind}:{name}"))


def app_id(display_name: str) -> str:
    """The client ID the fake gives the app registration named ``display_name``."""
    return made_up_id("app", display_name)


def principal_id(display_name: str) -> str:
    """The object ID the fake gives that app's service principal."""
    return made_up_id("service-principal", app_id(display_name))


def graph_role_id(permission: str) -> str:
    """The ID the fake gives Microsoft Graph's application permission ``permission``."""
    return made_up_id("graph-app-role", permission)


REVIEW_FOUNDRY_PREFIX = "aif-sre-review-"
"""The review's own Foundry resource (``foundry_review.tf``), holding the review's role."""
SHARED_FOUNDRY_PREFIX = "aif-sre-lab-"
"""The lab's shared Foundry resource (``foundry.tf``), which holds the hosted agent's project."""


def foundry_name(
    prefix: str = REVIEW_FOUNDRY_PREFIX, subscription_id: str = SUBSCRIPTION_ID
) -> str:
    """A Foundry resource's name as the permanent layer derives it: the prefix and name_suffix."""
    return prefix + hashlib.sha256(subscription_id.encode()).hexdigest()[:6]


def foundry_id(prefix: str = REVIEW_FOUNDRY_PREFIX, subscription_id: str = SUBSCRIPTION_ID) -> str:
    """That Foundry resource's ID in the permanent layer's resource group."""
    return (
        f"/subscriptions/{subscription_id}/resourceGroups/{LAB_GROUP}"
        f"/providers/Microsoft.CognitiveServices/accounts/{foundry_name(prefix, subscription_id)}"
    )


def environment(name: str, branch_policy: dict[str, bool] | None) -> dict[str, Any]:
    """A GitHub environment as ``GET /repos/{owner}/{repo}/environments/{name}`` returns it."""
    return {
        "id": 1,
        "node_id": "EN_example",
        "name": name,
        "protection_rules": [],
        "deployment_branch_policy": branch_policy,
    }


def branch_policies(*policies: tuple[str, str]) -> dict[str, Any]:
    """An environment's deployment branch policies, as ``(type, name)`` pairs."""
    return {
        "total_count": len(policies),
        "branch_policies": [
            {"id": number, "node_id": f"BP_{number}", "type": kind, "name": name}
            for number, (kind, name) in enumerate(policies, start=1)
        ],
    }


MAIN_ONLY = {"protected_branches": False, "custom_branch_policies": True}


def default_state() -> State:
    """A subscription and repository ready for the script: the environments exist and are right.

    The bootstrap's own resources of u1 already exist; the two CI identities do not.
    """
    repo = f"repos/{REPOSITORY}"
    plan_environment = environment("terraform-plan", None)
    plan_environment["protection_rules"] = [
        {
            "id": 2,
            "node_id": "PR_example",
            "type": "required_reviewers",
            "prevent_self_review": False,
            "reviewers": [{"type": "User", "reviewer": {"login": OWNER_LOGIN, "id": 1}}],
        }
    ]
    return {
        "subscription": SUBSCRIPTION_ID,
        "tenant": TENANT_ID,
        "owner_object_id": OWNER_OBJECT_ID,
        "management_group": MANAGEMENT_GROUP,
        "refuse_management_group_writes": False,
        # The shared resource is always there; the review's only once the
        # permanent layer with foundry_review.tf is applied.
        "review_foundry": True,
        "apps": {},
        "service_principals": {},
        "role_definitions": {},
        # See _listed. A test that fills the gaps also lets the script wait.
        "role_list_gaps": {},
        "role_left_out": False,
        "may_wait": False,
        "role_assignments": [],
        "repository": REPOSITORY,
        "owner_login": OWNER_LOGIN,
        "github": {
            f"{repo}/environments/terraform-plan": plan_environment,
            f"{repo}/actions/oidc/customization/sub": {"use_default": True},
            f"{repo}/environments/guardrail-checks": environment("guardrail-checks", MAIN_ONLY),
            f"{repo}/environments/guardrail-checks/deployment-branch-policies": branch_policies(
                ("branch", "main")
            ),
            f"{repo}/environments/claude-review": environment("claude-review", None),
        },
        "secrets": {},
    }


# Parsing ---------------------------------------------------------------------


@dataclass(frozen=True)
class Parsed:
    """A command line: its leading words, and each flag with the values after it."""

    words: tuple[str, ...]
    flags: dict[str, list[str]] = field(default_factory=dict)

    def flag(self, name: str) -> str:
        """The first value given to ``name``, or an empty string."""
        values = self.flags.get(name) or [""]
        return values[0]


def parse(args: Iterable[str]) -> Parsed:
    """Split ``args`` into the command's words and its flags; a flag may take several words."""
    words: list[str] = []
    flags: dict[str, list[str]] = {}
    current: str | None = None
    for arg in args:
        if arg.startswith("--"):
            flags.setdefault(arg, [])
            current = None if arg in _BOOLEAN_FLAGS else arg
        elif current is not None:
            flags[current].append(arg)
        else:
            words.append(arg)
    return Parsed(tuple(words), flags)


def _emit(lines: Iterable[str]) -> int:
    """Print ``lines``, one a line, as az's and gh's text output does, and succeed."""
    for line in lines:
        print(line)
    return 0


def _fail(message: str, status: int = 1) -> int:
    print(message, file=sys.stderr)
    return status


def _unknown(tool: str, parsed: Parsed) -> int:
    return _fail(f"fake {tool}: unexpected call: {' '.join(parsed.words)} {parsed.flags}", 2)


def _quoted(pattern: str, text: str) -> str:
    """The first group of ``pattern`` in ``text``, or an empty string."""
    found = re.search(pattern, text)
    return found.group(1) if found else ""


# The fake az -----------------------------------------------------------------


def _app(state: State, client_id: str) -> dict[str, Any]:
    """The stored app registration with ``client_id``; changes to it are kept."""
    for app in state["apps"].values():
        if app["appId"] == client_id:
            found: dict[str, Any] = app
            return found
    raise LookupError(f"no app {client_id}")


def _service_principal(state: State, object_id: str) -> dict[str, Any]:
    """The stored service principal with ``object_id``; changes to it are kept."""
    for principal in state["service_principals"].values():
        if principal["id"] == object_id:
            found: dict[str, Any] = principal
            return found
    raise LookupError(f"no service principal {object_id}")


def _refuse(state: State, action: str, scope: str) -> int:
    """Azure's refusal for lack of rights, with the IDs it names."""
    owner = state["owner_object_id"]
    return _fail(
        f"(AuthorizationFailed) The client '{owner}' with object id '{owner}' does not have "
        f"authorization to perform action '{action}' over scope '{scope}' or the scope is invalid."
    )


def _refused(state: State, scope: str) -> bool:
    return bool(state["refuse_management_group_writes"]) and scope.startswith(MANAGEMENT_GROUPS)


def _accept(parsed: Parsed, state: State) -> int:
    """A call to u1's own resources that changes nothing the tests look at."""
    return 0


def _account_show(parsed: Parsed, state: State) -> int:
    key = {"id": "subscription", "tenantId": "tenant"}.get(parsed.flag("--query"))
    return _emit([state[key]]) if key else _unknown("az", parsed)


def _signed_in_user(parsed: Parsed, state: State) -> int:
    return _emit([state["owner_object_id"]])


def _storage_account_list(parsed: Parsed, state: State) -> int:
    return _emit(["stsrelabtfexample"])


def _storage_account_show(parsed: Parsed, state: State) -> int:
    group = f"/subscriptions/{state['subscription']}/resourceGroups/rg-sre-lab-state"
    return _emit([f"{group}/providers/Microsoft.Storage/storageAccounts/stsrelabtfexample"])


def _appconfig_list(parsed: Parsed, state: State) -> int:
    return _emit(["appcs-sre-lab-example"])


def _appconfig_show(parsed: Parsed, state: State) -> int:
    group = f"/subscriptions/{state['subscription']}/resourceGroups/rg-sre-lab-state"
    return _emit([f"{group}/providers/Microsoft.AppConfiguration/configurationStores/example"])


def _appconfig_kv_show(parsed: Parsed, state: State) -> int:
    return _emit([parsed.flag("--key")])


def _app_list(parsed: Parsed, state: State) -> int:
    name = _quoted(r"^displayName eq '([^']+)'$", parsed.flag("--filter"))
    app = state["apps"].get(name)
    return _emit([app["appId"]] if app else [])


def _app_create(parsed: Parsed, state: State) -> int:
    name = parsed.flag("--display-name")
    if name in state["apps"]:
        return _fail(f"fake az: the app {name} already exists; the script created it twice", 2)
    state["apps"][name] = {
        "appId": app_id(name),
        "secrets": [],
        "federated": {},
        "requested": [],
    }
    return _emit([app_id(name)])


def _app_show(parsed: Parsed, state: State) -> int:
    app = _app(state, parsed.flag("--id"))
    query = parsed.flag("--query")
    if query == "[passwordCredentials[].keyId, keyCredentials[].keyId][]":
        return _emit(app["secrets"])
    if query == f"requiredResourceAccess[?resourceAppId=='{GRAPH_APP_ID}'].resourceAccess[].id":
        return _emit(app["requested"])
    return _unknown("az", parsed)


def _sp_list(parsed: Parsed, state: State) -> int:
    client_id = _quoted(r"^appId eq '([^']+)'$", parsed.flag("--filter"))
    principal = state["service_principals"].get(client_id)
    return _emit([principal["id"]] if principal else [])


def _sp_create(parsed: Parsed, state: State) -> int:
    client_id = parsed.flag("--id")
    if client_id in state["service_principals"]:
        return _fail("fake az: the service principal already exists; created twice", 2)
    object_id = made_up_id("service-principal", client_id)
    state["service_principals"][client_id] = {"id": object_id, "secrets": [], "granted": []}
    return _emit([object_id])


def _sp_show(parsed: Parsed, state: State) -> int:
    query = parsed.flag("--query")
    if parsed.flag("--id") == GRAPH_APP_ID:
        permission = _quoted(
            r"^appRoles\[\?value=='([^']+)' && contains\(allowedMemberTypes, 'Application'\)\]"
            r"\.id \| \[0\]$",
            query,
        )
        return _emit([graph_role_id(permission)]) if permission else _unknown("az", parsed)
    if query == "[passwordCredentials[].keyId, keyCredentials[].keyId][]":
        return _emit(_service_principal(state, parsed.flag("--id"))["secrets"])
    return _unknown("az", parsed)


def _federated_list(parsed: Parsed, state: State) -> int:
    credentials = _app(state, parsed.flag("--id"))["federated"]
    query = parsed.flag("--query")
    other = _quoted(r"^\[\?name!='([^']+)'\]\.name$", query)
    if other:
        return _emit(name for name in credentials if name != other)
    name = _quoted(r"^\[\?name=='([^']+)'\]\.subject \| \[0\]$", query)
    if name:
        credential = credentials.get(name)
        return _emit([credential["subject"]] if credential else [])
    return _unknown("az", parsed)


def _federated_write(parsed: Parsed, state: State) -> int:
    credentials = _app(state, parsed.flag("--id"))["federated"]
    parameters = json.loads(parsed.flag("--parameters"))
    exists = parameters["name"] in credentials
    if parsed.words[-1] == "create" and exists:
        return _fail("fake az: the federated credential already exists", 2)
    if parsed.words[-1] == "update" and (
        not exists or parsed.flag("--federated-credential-id") != parameters["name"]
    ):
        return _fail("fake az: no such federated credential to update", 2)
    credentials[parameters["name"]] = parameters
    return 0


def _role_summary(role: dict[str, Any]) -> str:
    parts = [
        " ".join(sorted(role["actions"])),
        " ".join(role["notActions"]),
        " ".join(role["dataActions"]),
        " ".join(role["notDataActions"]),
        " ".join(role["assignableScopes"]),
    ]
    return "|".join(parts)


def role_guid(name: str) -> str:
    """The GUID that the fake Azure gives the custom role ``name``."""
    return made_up_id("role-definition", name)


def _listed(state: State, name: str) -> bool:
    """Whether Azure's list shows the custom role ``name`` this time.

    ``role_list_gaps`` holds, by role, an answer for each coming lookup once it exists: true
    leaves the role out, as Azure does now and then for some minutes after its creation.
    """
    if name not in state["role_definitions"]:
        return False
    gaps: list[bool] = state["role_list_gaps"].get(name, [])
    state["role_left_out"] = bool(gaps) and gaps.pop(0)
    return not state["role_left_out"]


def _role_definition_list(parsed: Parsed, state: State) -> int:
    name = parsed.flag("--name")
    query = parsed.flag("--query")
    listed = _listed(state, name)
    if query == "[].roleName":
        return _emit([name] if listed else [])
    if query == "[0].id":
        return _emit([role_guid(name)] if listed else [])
    if query.startswith("[].join('|', [name, "):
        role = state["role_definitions"].get(name)
        return _emit([f"{role_guid(name)}|{_role_summary(role)}"] if role and listed else [])
    return _unknown("az", parsed)


def _role_definition_write(parsed: Parsed, state: State) -> int:
    definition = json.loads(parsed.flag("--role-definition"))
    name = definition["Name"]
    scope = definition["AssignableScopes"][0]
    if _refused(state, scope):
        return _refuse(state, "Microsoft.Authorization/roleDefinitions/write", scope)
    exists = name in state["role_definitions"]
    if exists and parsed.words[-1] == "create" and state["role_left_out"]:
        return _fail(
            "ERROR: (RoleDefinitionWithSameNameExists) A custom role with the same name "
            "already exists in this directory. Use a different name."
        )
    if exists == (parsed.words[-1] == "create"):
        return _fail(f"fake az: role definition {parsed.words[-1]} for {name} out of place", 2)
    state["role_definitions"][name] = {
        "actions": definition["Actions"],
        "notActions": definition["NotActions"],
        "dataActions": definition["DataActions"],
        "notDataActions": definition["NotDataActions"],
        "assignableScopes": definition["AssignableScopes"],
    }
    return 0


def _role_assignment_create(parsed: Parsed, state: State) -> int:
    scope = parsed.flag("--scope")
    if _refused(state, scope):
        return _refuse(state, "Microsoft.Authorization/roleAssignments/write", scope)
    role = parsed.flag("--role")
    if role in state["role_definitions"] and not _listed(state, role):
        return _fail(f"ERROR: Role '{role}' doesn't exist.")
    state["role_assignments"].append(
        {
            "principalId": parsed.flag("--assignee-object-id"),
            "principalType": parsed.flag("--assignee-principal-type"),
            "role": role,
            "scope": scope,
        }
    )
    return 0


def _role_assignment_list(parsed: Parsed, state: State) -> int:
    query = parsed.flag("--query")
    named = parsed.flag("--role")
    if named in state["role_definitions"] and not _listed(state, named):
        return _fail(f"ERROR: Role '{named}' doesn't exist.")
    found = re.fullmatch(
        r"\[\?principalId=='([^']+)'"
        r"(?: && ends_with\(roleDefinitionId, '/([^']+)'\))?\]\.(scope|id)",
        query,
    )
    if not found or bool(named) == bool(found[2]):
        return _unknown("az", parsed)
    principal, guid, field_name = found.groups()
    scope = parsed.flag("--scope").lower()
    inherited = "--include-inherited" in parsed.flags
    matches = [
        assignment
        for assignment in state["role_assignments"]
        if assignment["principalId"] == principal
        and (role_guid(assignment["role"]) == guid if guid else assignment["role"] == named)
        and (inherited or assignment["scope"].lower() == scope)
    ]
    if field_name == "scope":
        return _emit(assignment["scope"] for assignment in matches)
    return _emit(made_up_id("role-assignment", json.dumps(item)) for item in matches)


def _permission_add(parsed: Parsed, state: State) -> int:
    role_id, kind = parsed.flag("--api-permissions").split("=")
    if parsed.flag("--api") != GRAPH_APP_ID or kind != "Role":
        return _unknown("az", parsed)
    for app in state["apps"].values():
        if app["appId"] == parsed.flag("--id") and role_id not in app["requested"]:
            app["requested"].append(role_id)
    return 0


def _admin_consent(parsed: Parsed, state: State) -> int:
    client_id = parsed.flag("--id")
    requested = _app(state, client_id)["requested"]
    principal = state["service_principals"][client_id]
    for role_id in requested:
        if role_id not in principal["granted"]:
            principal["granted"].append(role_id)
    return 0


def _rest(parsed: Parsed, state: State) -> int:
    method = parsed.flag("--method")
    url = parsed.flag("--url")
    if method == "post" and url.startswith(RESOURCE_GRAPH_URL):
        body = json.loads(parsed.flag("--body"))
        if body["subscriptions"] != [state["subscription"]] or parsed.flag("--query") != (
            "data[0].parent"
        ):
            return _unknown("az", parsed)
        group = state["management_group"]
        return _emit([group] if group else [])
    principal = _quoted(
        r"^https://graph\.microsoft\.com/v1\.0/servicePrincipals/([^/]+)/appRoleAssignments$", url
    )
    if method == "get" and principal and parsed.flag("--query") == "value[].appRoleId":
        return _emit(_service_principal(state, principal)["granted"])
    return _unknown("az", parsed)


def _foundry_list(parsed: Parsed, state: State) -> int:
    name = _quoted(r"^\[\?name=='([^']+)'\]\.id$", parsed.flag("--query"))
    if parsed.flag("--resource-group") != LAB_GROUP or not name:
        return _unknown("az", parsed)
    subscription = state["subscription"]
    prefixes = [SHARED_FOUNDRY_PREFIX]
    if state["review_foundry"]:
        prefixes.append(REVIEW_FOUNDRY_PREFIX)
    return _emit(
        foundry_id(prefix, subscription)
        for prefix in prefixes
        if foundry_name(prefix, subscription) == name
    )


_Handler = Callable[[Parsed, State], int]

_AZ: dict[tuple[str, ...], _Handler] = {
    ("account", "show"): _account_show,
    ("ad", "signed-in-user", "show"): _signed_in_user,
    ("provider", "register"): _accept,
    ("group", "create"): _accept,
    ("storage", "account", "list"): _storage_account_list,
    ("storage", "account", "blob-service-properties", "update"): _accept,
    ("storage", "container-rm", "show"): _accept,
    ("storage", "account", "show"): _storage_account_show,
    ("appconfig", "list"): _appconfig_list,
    ("appconfig", "show"): _appconfig_show,
    ("appconfig", "kv", "list"): _accept,
    ("appconfig", "kv", "show"): _appconfig_kv_show,
    ("ad", "app", "list"): _app_list,
    ("ad", "app", "create"): _app_create,
    ("ad", "app", "show"): _app_show,
    ("ad", "sp", "list"): _sp_list,
    ("ad", "sp", "create"): _sp_create,
    ("ad", "sp", "show"): _sp_show,
    ("ad", "app", "federated-credential", "list"): _federated_list,
    ("ad", "app", "federated-credential", "create"): _federated_write,
    ("ad", "app", "federated-credential", "update"): _federated_write,
    ("role", "definition", "list"): _role_definition_list,
    ("role", "definition", "create"): _role_definition_write,
    ("role", "definition", "update"): _role_definition_write,
    ("role", "assignment", "create"): _role_assignment_create,
    ("role", "assignment", "list"): _role_assignment_list,
    ("ad", "app", "permission", "add"): _permission_add,
    ("ad", "app", "permission", "admin-consent"): _admin_consent,
    ("rest",): _rest,
    ("cognitiveservices", "account", "list"): _foundry_list,
}


def fake_az(parsed: Parsed, state: State) -> int:
    handler = _AZ.get(parsed.words)
    return handler(parsed, state) if handler else _unknown("az", parsed)


# The fake gh -----------------------------------------------------------------


def _gh_output(document: object, parsed: Parsed) -> int:
    """Print ``document`` as JSON, or what ``--jq`` makes of it, as gh does."""
    expression = parsed.flag("--jq")
    if not expression:
        return _emit([json.dumps(document)])
    result = subprocess.run(  # noqa: S603 - jq by absolute path, with the script's own expression
        [os.environ["FAKE_JQ"], "-r", expression],
        input=json.dumps(document),
        capture_output=True,
        text=True,
        check=False,
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.returncode


def fake_gh(parsed: Parsed, state: State, stdin: str | None) -> int:
    words = parsed.words
    if words == ("auth", "status"):
        return 0
    if words == ("repo", "view") and parsed.flag("--json") == "nameWithOwner":
        return _gh_output({"nameWithOwner": state["repository"]}, parsed)
    if len(words) == 2 and words[0] == "api" and parsed.flag("--method").upper() in ("", "GET"):
        path = words[1]
        document = {"login": state["owner_login"]} if path == "user" else state["github"].get(path)
        if document is None:
            return _fail("gh: Not Found (HTTP 404)")
        return _gh_output(document, parsed)
    if len(words) == 3 and words[:2] == ("secret", "set") and stdin is not None:
        environment_name = parsed.flag("--env")
        if not environment_name or parsed.flag("--repo") != state["repository"]:
            return _unknown("gh", parsed)
        state["secrets"].setdefault(environment_name, {})[words[2]] = stdin
        return 0
    return _unknown("gh", parsed)


SLEEP_STATUS = 97
"""The fake ``sleep`` records its call and fails with this status, so the script stops.

The script sleeps only while it waits for Azure to catch up, which the fakes
never make it do unless the state says ``may_wait``; any other test that reaches
a wait fails at once instead of waiting. The fake never waits itself.
"""


def main(argv: list[str]) -> int:
    tool, args = argv[1], argv[2:]
    parsed = parse(args)
    reads_stdin = tool == "gh" and parsed.words[:2] == ("secret", "set")
    stdin = sys.stdin.read() if reads_stdin else None
    with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as log:
        log.write(json.dumps({"tool": tool, "argv": args, "stdin": stdin}) + "\n")
    state_file = Path(os.environ["FAKE_STATE"])
    state: State = json.loads(state_file.read_text("utf-8"))
    if tool == "sleep":
        if state["may_wait"]:
            return 0
        return _fail("fake sleep: the script waited for Azure", SLEEP_STATUS)
    status = fake_az(parsed, state) if tool == "az" else fake_gh(parsed, state, stdin)
    state_file.write_text(json.dumps(state, indent=1), "utf-8")
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
