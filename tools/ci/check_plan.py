"""Check Terraform plans' JSON against three guard rules, and print their change counts.

The ``terraform`` workflow runs this once, on the output of ``terraform show -json``
for every planned root (``cicd-pipeline.md``). It prints each plan's change counts
and the result of each rule, and nothing else from the plans: no address, value or
ID of a resource that passes reaches the job log.

The plan JSON does not name its root, so the root is the plan file's name: the
workflow names each plan after its root's folder (``infra/azure/permanent`` gives
``permanent.json``), and that name is also the label of every line printed for it.

The rules:

- ``no-nat-gateway`` (BR8.1): the plan holds no ``azurerm_nat_gateway``.
- ``role-scope`` (REQ-102.1): every Azure role assignment is scoped to a single
  resource. One at a subscription, a resource group, a management group or the
  root is refused. Both ``azurerm_role_assignment`` (its ``scope``) and an
  ``azapi_resource`` of type ``Microsoft.Authorization/roleAssignments`` (its
  ``parent_id``) are read. It has two named exceptions, below.
- ``lab-stop-roles`` (REQ-152.3, REQ-131.8; u3's ``cicd-pipeline.md``): the stop
  job holds exactly its rights, and only you write the lab's lease. It reads the
  ``permanent`` and ``lab`` plans together, below.

A scope that is only known after the apply is judged from the configuration. It
passes only through a resource's ``id`` (``azurerm_key_vault.lab.id``, or a path
below it). A reference to a resource group, a subscription or a management group
is refused; so is one through another attribute of a resource
(``azurerm_kubernetes_cluster.lab.node_resource_group_id``, whose value is a
group), and anything else that cannot be judged (a variable, a local, a module
output), so that the check fails closed. Refer to the resource's ``id`` in
``scope``.

``role-scope``'s first exception (REQ-013.2; ``cicd-pipeline.md`` of u2,
section 5): the coding agent's read-only assignment,
``azurerm_role_assignment.coding_agent_read_only``, may sit at the subscription.
It passes only when every one of these holds in the plan:

- **Address and root.** Its address is exactly that one, in the root module, and
  the plan is the ``permanent`` root's.
- **The subscription.** Its scope is ``/subscriptions/<GUID>``, known in the
  plan, and the configuration takes it from ``data.azurerm_subscription.current``
  alone, a data source of the root that names no other subscription.
- **Its role definition.** The configuration takes ``role_definition_id`` from
  ``azurerm_role_definition.coding_agent_read_only.role_definition_resource_id``
  alone and names no role by name. Before the definition's first apply both IDs
  are unknown, and the reference decides; once the definition's ID is known, the
  assignment's must be known and equal to it.
- **What that definition grants.** The definition is in the plan and not being
  deleted, and the plan shows its permissions: each action ends in ``/read``,
  there are no data actions, and its only assignable scope is the assignment's
  subscription.
- **The principal.** Its principal type is ``User``, and the configuration takes
  its principal ID from ``var.coding_agent_object_id`` alone.

``role-scope``'s second exception (REQ-152.3; LSD-3 of u3's ``security-design.md``,
and ``cicd-pipeline.md``): the stop job's four assignments wider than one
resource. Each is named by its address, in the root module of its root's plan,
with the principal type ``ServicePrincipal``, and its principal, role definition
and scope must come from exactly the references below, all of them and nothing
else (``JOB_RIGHTS``):

- **The group list**, ``azurerm_role_assignment.lab_stop_lists_groups``, in the
  ``permanent`` plan: principal ``module.function_app["labstop"].principal_id``;
  definition ``azurerm_role_definition.lab_stop_group_list.role_definition_resource_id``,
  and, once that definition's ID is known, the same ID; scope
  ``data.azurerm_subscription.current.id``, known in the plan as a subscription,
  from a data source of the root that names no other subscription.
- **The three readers**, in the ``lab`` plan, each with principal
  ``local.permanent.lab_stop_principal_id`` and definition
  ``local.permanent.lab_stop_reader_role_id``: ``lab_stop_reads_env`` through
  ``azurerm_resource_group.lab.id``; ``lab_stop_reads_aks_nodes`` through
  ``azurerm_kubernetes_cluster.lab.node_resource_group_id``; ``lab_stop_reads_cae``
  through ``data.azurerm_client_config.current.subscription_id`` and
  ``local.lab_operations.lab.groups.cae``. A reader's scope, once known, must be
  exactly ``/subscriptions/<the plan's own subscription>/resourceGroups/<its group>``,
  where its group is the settings file's ``lab.groups`` entry of that row
  (``env``, ``aks_nodes``, ``cae``), read from ``infra/azure/lab-operations.json``
  in the checked-out commit, and the plan's own subscription is the value of the
  lab root's ``data.azurerm_client_config.current``. The Container Apps group's
  scope must be known in the plan.

A literal ID, a variable, and any other local or module output stay refused.
When an exception holds, one line in the job log says so, without the address.
Any other assignment wider than one resource is refused as before.

``lab-stop-roles`` reads every ``azurerm_role_assignment`` and
``azurerm_cosmosdb_sql_role_assignment`` in every plan, in the root and in every
module instance, and attributes each to its principal:

- **The job's**, when its principal ID is known and is the job's (the principal
  of ``module.function_app["labstop"].azurerm_user_assigned_identity.this`` in
  the permanent plan's prior state, else in its planned values); or it refers to
  ``module.function_app["labstop"]`` or to
  ``local.permanent.lab_stop_principal_id``; or it is the ``labstop`` instance of
  a resource whose ``for_each`` refers to ``local.function_apps`` and whose
  principal is ``module.function_app[each.key]``; or it sits in
  ``module.function_app["labstop"]`` with an identity of that module.
- **Another principal's**, when it refers to another constant key of
  ``module.function_app``, is another instance of the last two forms (whose key
  must be an instance of ``module.function_app`` in the plan), is one variable
  with a known value, or is the identity of another resource (its
  ``principal_id`` or ``object_id``; a data source's only when its value is known).
- **Neither**, which fails, naming the address: for example a principal through a
  local, a literal ID that is not the job's, no configuration, or an index of
  ``module.function_app`` that is neither a constant nor ``each.key``.

It then fails when any of these holds:

1. One of the job's four control-plane definitions (``JOB_DEFINITIONS``) grants
   anything but its list, uses a wildcard, ``not_actions`` or a data action, or is
   assignable anywhere but one subscription.
2. One of u3's four Cosmos DB data definitions (``DATA_DEFINITIONS``, by their
   Azure names) grants anything but its list, or is assignable anywhere but its
   one container.
3. The job's identity holds an assignment beyond its twelve: the nine
   control-plane ones of ``JOB_RIGHTS``, each with exactly its references, and its
   three data roles (``JOB_DATA_ROLES``) in the permanent plan. A lab row's
   principal ID and role definition ID, once known in both plans, must be the
   job's and its definition's in the permanent plan. One of the nine addresses
   held by another principal fails too.
4. A Cosmos DB data-role assignment sits at an account or database scope, from
   which it would reach the lease, or its unknown scope names no one container.
5. A principal other than ``var.operator_object_id`` holds, on ``lab-lease``, a
   data role with any action that is not a read (REQ-131.8). An assignment whose
   container or role cannot be read is judged as if it could write the lease.
6. One of the permanent root's four outputs ``lab_stop_*`` (``JOB_OUTPUTS``)
   refers to anything but its expression, or is missing while the lab plan holds
   the job's assignments.
7. A lab plan that holds any of the job's assignments arrives without the
   permanent plan beside it.

An ``azapi_resource`` that makes a role assignment
(``Microsoft.Authorization/roleAssignments`` or
``Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments``) fails the rule at
once: it would escape the attribution.

Every finding names a rule and an address, never a value.

Resources the plan only deletes are not checked.

Usage:
    python3 tools/ci/check_plan.py [--settings SETTINGS_JSON] PLAN_JSON...

Exit status: 0 when every plan passes, 1 when a rule is broken (each finding is
printed with the resource's address), 2 when an input cannot be read.

Standard library only: the workflow runs it with the runner's own Python.
"""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

NAT_GATEWAY_TYPE: Final = "azurerm_nat_gateway"
ROLE_ASSIGNMENT_TYPE: Final = "azurerm_role_assignment"
COSMOS_ROLE_ASSIGNMENT_TYPE: Final = "azurerm_cosmosdb_sql_role_assignment"
COSMOS_ROLE_DEFINITION_TYPE: Final = "azurerm_cosmosdb_sql_role_definition"
COSMOS_CONTAINER_TYPE: Final = "azurerm_cosmosdb_sql_container"
AZAPI_RESOURCE_TYPE: Final = "azapi_resource"
AZAPI_ROLE_ASSIGNMENT: Final = "microsoft.authorization/roleassignments"
AZAPI_COSMOS_ROLE_ASSIGNMENT: Final = "microsoft.documentdb/databaseaccounts/sqlroleassignments"

SINGLE_PLAN_RULES: Final = ("plan", "no-nat-gateway", "role-scope")
"""The rules one plan is checked against on its own, in the order their lines are printed."""
LAB_STOP_ROLES: Final = "lab-stop-roles"
ALL_RULES: Final = (*SINGLE_PLAN_RULES, LAB_STOP_ROLES)
"""Every rule, in the order their lines are printed."""

PERMANENT_ROOT: Final = "permanent"
LAB_ROOT: Final = "lab"

SETTINGS_FILE: Final = (
    Path(__file__).resolve().parents[2] / "infra" / "azure" / "lab-operations.json"
)
"""The settings file of the checked-out commit, found from this script's place in it."""
LAB_GROUP_KEYS: Final = ("env", "aks_nodes", "cae")
"""The settings file's ``lab.groups`` entries: the three groups a lab reader may name."""

SINGLE_RESOURCE_SCOPE: Final = re.compile(
    r"/subscriptions/[^/]+/resourcegroups/[^/]+/providers/[^/]+/.+", re.IGNORECASE
)
"""A scope below a resource group: a resource, or a child of one."""

BROAD_REFERENCE_TYPES: Final = frozenset(
    {
        "azurerm_resource_group",
        "azurerm_subscription",
        "azurerm_subscriptions",
        "azurerm_client_config",
        "azurerm_management_group",
    }
)
"""Resources and data sources whose ID is a scope wider than one resource."""

INDIRECT_REFERENCE_ROOTS: Final = frozenset(
    {"var", "local", "module", "each", "count", "self", "path", "terraform"}
)
"""Reference roots that do not name a resource, so the scope behind them is not known."""

# role-scope's first exception: the coding agent's read-only assignment (REQ-013.2).
CODING_AGENT_ROOT: Final = PERMANENT_ROOT
"""The root of ``infra/azure/permanent``, by the name the workflow gives its plan file."""
CODING_AGENT_ASSIGNMENT: Final = "azurerm_role_assignment.coding_agent_read_only"
CODING_AGENT_DEFINITION: Final = "azurerm_role_definition.coding_agent_read_only"
CODING_AGENT_DEFINITION_ID: Final = f"{CODING_AGENT_DEFINITION}.role_definition_resource_id"
CODING_AGENT_PRINCIPAL: Final = "var.coding_agent_object_id"
SUBSCRIPTION_DATA_SOURCE: Final = "data.azurerm_subscription.current"
SUBSCRIPTION_ID: Final = f"{SUBSCRIPTION_DATA_SOURCE}.id"
SUBSCRIPTION_SCOPE: Final = re.compile(
    r"/subscriptions/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE
)
"""A subscription's ID, and nothing below it."""
READ_SUFFIX: Final = "/read"
EXCEPTION_NOTE: Final = (
    "the coding agent's read-only assignment at the subscription passed through "
    "its exception (REQ-013.2)"
)

# The stop job (u3's infrastructure-specification.md; REQ-152.3, REQ-131.8).
JOB_KEY: Final = "labstop"
"""The job's key in ``local.function_apps``, and so in ``module.function_app``."""
FUNCTION_APPS_MODULE: Final = "module.function_app"
FUNCTION_APPS_LOCAL: Final = "local.function_apps"
EACH_KEY: Final = "each.key"
JOB_MODULE: Final = f'{FUNCTION_APPS_MODULE}["{JOB_KEY}"]'
JOB_PRINCIPAL: Final = f"{JOB_MODULE}.principal_id"
LAB_OUTPUTS: Final = "local.permanent"
"""How the lab root reads the permanent root's outputs (``infra/azure/lab/main.tf``)."""
JOB_PRINCIPAL_IN_LAB: Final = f"{LAB_OUTPUTS}.lab_stop_principal_id"
MODULE_IDENTITY: Final = "azurerm_user_assigned_identity.this"
MODULE_IDENTITY_PRINCIPAL: Final = f"{MODULE_IDENTITY}.principal_id"
JOB_IDENTITY: Final = f"{JOB_MODULE}.{MODULE_IDENTITY}"
OPERATOR_PRINCIPAL: Final = "var.operator_object_id"
CLIENT_CONFIG: Final = "data.azurerm_client_config.current"
IDENTITY_ATTRIBUTES: Final = frozenset({"principal_id", "object_id"})
SERVICE_PRINCIPAL: Final = "ServicePrincipal"

GROUP_LIST_DEFINITION: Final = "azurerm_role_definition.lab_stop_group_list"
READER_DEFINITION: Final = "azurerm_role_definition.lab_stop_reader"
CLUSTER_DEFINITION: Final = "azurerm_role_definition.lab_stop_cluster"
HOST_DEFINITION: Final = "azurerm_role_definition.lab_stop_host"
DEFINITION_ID: Final = "role_definition_resource_id"

JOB_DEFINITIONS: Final[Mapping[str, frozenset[str]]] = {
    GROUP_LIST_DEFINITION: frozenset({"Microsoft.Resources/subscriptions/resourceGroups/read"}),
    READER_DEFINITION: frozenset(
        {
            "Microsoft.Resources/subscriptions/resourceGroups/read",
            "Microsoft.Resources/subscriptions/resourceGroups/resources/read",
            "Microsoft.ContainerService/managedClusters/read",
            "Microsoft.Compute/virtualMachines/read",
            "Microsoft.Compute/virtualMachines/instanceView/read",
        }
    ),
    CLUSTER_DEFINITION: frozenset(
        {
            "Microsoft.ContainerService/managedClusters/read",
            "Microsoft.ContainerService/managedClusters/stop/action",
        }
    ),
    HOST_DEFINITION: frozenset(
        {
            "Microsoft.Compute/virtualMachines/read",
            "Microsoft.Compute/virtualMachines/deallocate/action",
        }
    ),
}
"""The job's four control-plane definitions in the permanent root, and each one's actions."""

JOB_OUTPUTS: Final[Mapping[str, str]] = {
    "lab_stop_principal_id": JOB_PRINCIPAL,
    "lab_stop_reader_role_id": f"{READER_DEFINITION}.{DEFINITION_ID}",
    "lab_stop_cluster_role_id": f"{CLUSTER_DEFINITION}.{DEFINITION_ID}",
    "lab_stop_host_role_id": f"{HOST_DEFINITION}.{DEFINITION_ID}",
}
"""The permanent root's outputs that the lab root reads for the job, and each one's expression."""


@dataclass(frozen=True)
class JobRight:
    """One of the job's control-plane assignments: the root that makes it, and the references
    its principal, role and scope must use, all of them and nothing else. ``role`` is a
    reference, or a built-in role's name when ``by_name``."""

    root: str
    principal: tuple[str, ...]
    role: str
    scope: tuple[str, ...]
    by_name: bool = False


GROUP_LIST_ASSIGNMENT: Final = "azurerm_role_assignment.lab_stop_lists_groups"
READER_ROLE: Final = f"{LAB_OUTPUTS}.lab_stop_reader_role_id"

JOB_RIGHTS: Final[Mapping[str, JobRight]] = {
    GROUP_LIST_ASSIGNMENT: JobRight(
        PERMANENT_ROOT,
        (JOB_PRINCIPAL,),
        f"{GROUP_LIST_DEFINITION}.{DEFINITION_ID}",
        (SUBSCRIPTION_ID,),
    ),
    f'azurerm_role_assignment.function_publishes_telemetry["{JOB_KEY}"]': JobRight(
        PERMANENT_ROOT,
        (FUNCTION_APPS_MODULE, EACH_KEY),
        "Monitoring Metrics Publisher",
        ("azurerm_application_insights.lab.id",),
        by_name=True,
    ),
    f"{JOB_MODULE}.azurerm_role_assignment.host_blobs": JobRight(
        PERMANENT_ROOT,
        (MODULE_IDENTITY_PRINCIPAL,),
        "Storage Blob Data Owner",
        ("azurerm_storage_account.host.id",),
        by_name=True,
    ),
    f"{JOB_MODULE}.azurerm_role_assignment.host_tables": JobRight(
        PERMANENT_ROOT,
        (MODULE_IDENTITY_PRINCIPAL,),
        "Storage Table Data Contributor",
        ("azurerm_storage_account.host.id",),
        by_name=True,
    ),
    "azurerm_role_assignment.lab_stop_reads_env": JobRight(
        LAB_ROOT, (JOB_PRINCIPAL_IN_LAB,), READER_ROLE, ("azurerm_resource_group.lab.id",)
    ),
    "azurerm_role_assignment.lab_stop_reads_aks_nodes": JobRight(
        LAB_ROOT,
        (JOB_PRINCIPAL_IN_LAB,),
        READER_ROLE,
        ("azurerm_kubernetes_cluster.lab.node_resource_group_id",),
    ),
    "azurerm_role_assignment.lab_stop_reads_cae": JobRight(
        LAB_ROOT,
        (JOB_PRINCIPAL_IN_LAB,),
        READER_ROLE,
        (f"{CLIENT_CONFIG}.subscription_id", "local.lab_operations.lab.groups.cae"),
    ),
    "azurerm_role_assignment.lab_stop_stops_cluster": JobRight(
        LAB_ROOT,
        (JOB_PRINCIPAL_IN_LAB,),
        f"{LAB_OUTPUTS}.lab_stop_cluster_role_id",
        ("azurerm_kubernetes_cluster.lab.id",),
    ),
    "azurerm_role_assignment.lab_stop_deallocates_host": JobRight(
        LAB_ROOT,
        (JOB_PRINCIPAL_IN_LAB,),
        f"{LAB_OUTPUTS}.lab_stop_host_role_id",
        ("azurerm_linux_virtual_machine.rancher.id",),
    ),
}
"""The job's nine control-plane assignments, by address (``infrastructure-specification.md``)."""

STOP_JOB_EXCEPTION: Final[Mapping[str, str | None]] = {
    GROUP_LIST_ASSIGNMENT: None,
    "azurerm_role_assignment.lab_stop_reads_env": "env",
    "azurerm_role_assignment.lab_stop_reads_aks_nodes": "aks_nodes",
    "azurerm_role_assignment.lab_stop_reads_cae": "cae",
}
"""role-scope's second exception: each row's address, and the settings file's group its scope
must be once known (None: the subscription)."""
SCOPE_KNOWN_IN_PLAN: Final = frozenset({"cae"})
"""The rows whose scope must be known in the plan, so that it is judged by its value."""
STOP_JOB_NOTE: Final = "of the stop job's assignments passed through its exception (REQ-152.3)"

COSMOS_ACCOUNTS: Final = "Microsoft.DocumentDB/databaseAccounts"
CONTAINERS: Final = f"{COSMOS_ACCOUNTS}/sqlDatabases/containers"
READ_METADATA: Final = f"{COSMOS_ACCOUNTS}/readMetadata"
ITEMS_READ: Final = f"{CONTAINERS}/items/read"
ITEMS_CREATE: Final = f"{CONTAINERS}/items/create"
ITEMS_REPLACE: Final = f"{CONTAINERS}/items/replace"
EXECUTE_QUERY: Final = f"{CONTAINERS}/executeQuery"
READ_CHANGE_FEED: Final = f"{CONTAINERS}/readChangeFeed"
READ_DATA_ACTIONS: Final = frozenset(
    action.lower() for action in (READ_METADATA, ITEMS_READ, EXECUTE_QUERY, READ_CHANGE_FEED)
)
"""The Cosmos DB data actions that only read. Any other may write."""

LEASE_CONTAINER: Final = "lab-lease"
RUNS_CONTAINER: Final = "lab-stop-runs"
LEDGER_CONTAINER: Final = "incidents"

DATA_DEFINITIONS: Final[Mapping[str, tuple[str, frozenset[str]]]] = {
    "lab-lease-reader": (LEASE_CONTAINER, frozenset({READ_METADATA, ITEMS_READ})),
    "lab-run-writer": (
        RUNS_CONTAINER,
        frozenset({READ_METADATA, ITEMS_CREATE, ITEMS_READ, EXECUTE_QUERY, READ_CHANGE_FEED}),
    ),
    "lab-lease-writer": (
        LEASE_CONTAINER,
        frozenset({READ_METADATA, ITEMS_READ, ITEMS_CREATE, ITEMS_REPLACE}),
    ),
    "lab-run-reader": (
        RUNS_CONTAINER,
        frozenset({READ_METADATA, ITEMS_READ, EXECUTE_QUERY, READ_CHANGE_FEED}),
    ),
}
"""u3's four Cosmos DB data definitions, by Azure name: each one's container and data actions.

The two run-record roles hold ``readChangeFeed`` beside ``executeQuery``, which
``infrastructure-specification.md`` left out: Microsoft's data-plane reference says a query
through the SDKs needs both, as u1's ``ledger_read_actions`` in ``cosmos.tf`` already carry.
It only reads, so the lease's rule (condition 5) is unchanged."""
JOB_DATA_ROLES: Final = frozenset(
    {
        ("lab-lease-reader", LEASE_CONTAINER),
        ("lab-run-writer", RUNS_CONTAINER),
        ("ledger-reader", LEDGER_CONTAINER),
    }
)
"""The job's three data roles: each one's definition, by Azure name, and its container."""

CONTAINER_SCOPE: Final = re.compile(
    r"/subscriptions/[^/]+/resourcegroups/[^/]+/providers/microsoft\.documentdb/"
    r"databaseaccounts/[^/]+/dbs/[^/]+/colls/(?P<container>[^/]+)",
    re.IGNORECASE,
)
"""A Cosmos DB data-role scope of one container."""

REFERENCE_PART: Final = re.compile(r"\[[^\]]*\]|[^.\[]+")
"""The parts of a reference: names, and index keys with their brackets."""

UNATTRIBUTED: Final = (
    "it cannot be attributed to a principal: its principal ID is not a function app's, "
    "one variable's or another resource's identity"
)
AZAPI_ASSIGNMENT: Final = (
    "it is a role assignment made through azapi_resource, which escapes this rule's "
    "attribution; make it an azurerm role assignment"
)
BEYOND_TWELVE: Final = "it gives the stop job's identity a role beyond its twelve"
BEYOND_DATA_ROLES: Final = "it gives the stop job's identity a data role beyond its three"
NOT_THE_JOBS: Final = "it is one of the stop job's assignments, but its principal is not the job's"
WITHOUT_PERMANENT: Final = (
    "it is the stop job's, and the permanent plan is not beside the lab plan to show what "
    "its role definition grants"
)


class InputError(Exception):
    """A plan file or the settings file cannot be read, or does not hold what it should."""


@dataclass(frozen=True)
class Finding:
    rule: str
    address: str
    reason: str


@dataclass(frozen=True)
class PlanReport:
    add: int
    change: int
    destroy: int
    findings: tuple[Finding, ...]
    exceptions: int = 0
    """How many assignments role-scope passed through the coding agent's exception."""
    stop_job_exceptions: int = 0
    """How many assignments role-scope passed through the stop job's exception."""
    rules: tuple[str, ...] = SINGLE_PLAN_RULES
    """The rules this plan was checked against, in the order their lines are printed."""


def _read_json(path: Path, what: str) -> Any:
    """The JSON in ``path``, which holds ``what``."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise InputError(f"cannot read the {what} {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise InputError(f"{path} is not JSON: {error}") from error


def load_plan(path: Path) -> dict[str, Any]:
    """Return the plan in ``path`` as a dictionary."""
    plan = _read_json(path, "plan file")
    if not isinstance(plan, dict) or "format_version" not in plan:
        raise InputError(f"{path} is not the output of `terraform show -json` for a plan")
    return plan


def load_groups(path: Path) -> dict[str, str]:
    """The lab's three group names, from the settings file's ``lab.groups``."""
    settings = _read_json(path, "settings file")
    lab = settings.get("lab") if isinstance(settings, dict) else None
    groups = lab.get("groups") if isinstance(lab, dict) else None
    if not isinstance(groups, dict) or not all(
        isinstance(groups.get(key), str) and groups[key] for key in LAB_GROUP_KEYS
    ):
        raise InputError(f"{path} does not name the groups lab.groups.{{env,aks_nodes,cae}}")
    return {key: str(groups[key]) for key in LAB_GROUP_KEYS}


def _managed_changes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The plan's changes to managed resources, leaving out those it only deletes."""
    for change in plan.get("resource_changes") or []:
        if change.get("mode") != "managed":
            continue
        actions = (change.get("change") or {}).get("actions") or []
        if actions == ["delete"]:
            continue
        yield change


def count_changes(plan: dict[str, Any]) -> tuple[int, int, int]:
    """Return ``(add, change, destroy)`` as Terraform's own summary line counts them."""
    actions: Counter[str] = Counter()
    for change in plan.get("resource_changes") or []:
        if change.get("mode") != "managed":
            continue
        actions.update((change.get("change") or {}).get("actions") or [])
    return actions["create"], actions["update"], actions["delete"]


def _module_resources(plan: dict[str, Any], module_address: str) -> list[dict[str, Any]]:
    """The configured resources of the module at ``module_address`` ('' is the root)."""
    module = (plan.get("configuration") or {}).get("root_module") or {}
    names = re.findall(r"module\.([^.\[]+)", module_address)
    for name in names:
        module = ((module.get("module_calls") or {}).get(name) or {}).get("module") or {}
    return list(module.get("resources") or [])


def _configured(plan: dict[str, Any], change: dict[str, Any]) -> dict[str, Any] | None:
    """The configured resource a change is an instance of, or None when not found."""
    for resource in _module_resources(plan, change.get("module_address") or ""):
        if resource.get("type") == change.get("type") and resource.get("name") == change.get(
            "name"
        ):
            return resource
    return None


def _scope_references(plan: dict[str, Any], change: dict[str, Any], key: str) -> list[str] | None:
    """The references in the configured ``key`` of a resource, or None when not found."""
    resource = _configured(plan, change)
    if resource is None:
        return None
    expression = (resource.get("expressions") or {}).get(key) or {}
    references = expression.get("references")
    return list(references) if isinstance(references, list) else None


def _reference_type(reference: str) -> str:
    """``azurerm_key_vault`` for ``azurerm_key_vault.main.id`` or its data source."""
    parts = reference.split(".")
    if parts[0] == "data" and len(parts) > 1:
        return parts[1]
    return parts[0]


def _join(parts: Sequence[str]) -> str:
    """A reference from its parts, as ``REFERENCE_PART`` splits it."""
    text = parts[0]
    for part in parts[1:]:
        text += part if part.startswith("[") else f".{part}"
    return text


def _resource_of(reference: str) -> str | None:
    """``azurerm_key_vault.main`` for ``azurerm_key_vault.main.id``, or None when the
    reference names no resource or data source."""
    parts = REFERENCE_PART.findall(reference)
    if not parts or parts[0] in INDIRECT_REFERENCE_ROOTS:
        return None
    size = 3 if parts[0] == "data" else 2
    return _join(parts[:size]) if len(parts) >= size else None


def _attribute_of(reference: str) -> str:
    """What a reference reads from its resource, after any index: ``id`` for
    ``azurerm_key_vault.main.id``, ``identity[0].principal_id`` for an identity, ''
    for the resource itself."""
    parts = REFERENCE_PART.findall(reference)
    rest = parts[3 if parts[:1] == ["data"] else 2 :]
    if rest[:1] and rest[0].startswith("["):
        rest = rest[1:]
    return _join(rest) if rest else ""


def _judge_unknown_scope(references: list[str] | None) -> str | None:
    """Return why a scope that is unknown until the apply is refused, or None when it passes.

    It passes only through a resource's ``id``: every reference is a resource or its ``id``,
    and one of them is an ``id``.
    """
    if not references:
        return "its scope is not known in the plan and cannot be read from the configuration"
    types = {_reference_type(reference) for reference in references}
    broad = sorted(types & BROAD_REFERENCE_TYPES)
    if broad:
        return f"its scope refers to {', '.join(broad)}, which is wider than one resource"
    indirect = sorted(types & INDIRECT_REFERENCE_ROOTS)
    if indirect:
        return (
            f"its scope is not known in the plan and comes through {', '.join(indirect)}; "
            "refer to the resource itself"
        )
    attributes = {reference: _attribute_of(reference) for reference in references}
    other = sorted(
        reference
        for reference, attribute in attributes.items()
        if _resource_of(reference) is None or attribute not in ("", "id")
    )
    if other or "id" not in attributes.values():
        return (
            "its scope is not known in the plan and comes through "
            f"{', '.join(other) or 'no resource id'}, not a resource's id; refer to the "
            "resource's id"
        )
    return None


def _role_scope_key(change: dict[str, Any]) -> str | None:
    """The attribute that holds a role assignment's scope, or None for another resource."""
    if change.get("type") == ROLE_ASSIGNMENT_TYPE:
        return "scope"
    if change.get("type") == AZAPI_RESOURCE_TYPE:
        after = (change.get("change") or {}).get("after") or {}
        azure_type = str(after.get("type") or "").lower()
        if azure_type.split("@", 1)[0] == AZAPI_ROLE_ASSIGNMENT:
            return "parent_id"
    return None


def _wide_scope_reason(plan: dict[str, Any], change: dict[str, Any], key: str) -> str | None:
    """Return why a role assignment's scope is wider than one resource, or None when it is not."""
    scope = ((change.get("change") or {}).get("after") or {}).get(key)
    if isinstance(scope, str) and scope:
        if SINGLE_RESOURCE_SCOPE.fullmatch(scope):
            return None
        return "its scope is wider than one resource"
    return _judge_unknown_scope(_scope_references(plan, change, key))


# --- The coding agent's exception (REQ-013.2) ------------------------------------


@dataclass(frozen=True)
class _Candidate:
    """What the exception reads: the assignment's planned values and configuration, and the
    change of the role definition it must refer to (None when the plan has none)."""

    plan: dict[str, Any]
    after: dict[str, Any]
    expressions: dict[str, Any]
    definition: dict[str, Any] | None


def _root_resource(
    plan: dict[str, Any], mode: str, resource_type: str, name: str
) -> dict[str, Any] | None:
    """The root module's configured resource or data source, or None when it has none."""
    for resource in _module_resources(plan, ""):
        found = (resource.get("mode", "managed"), resource.get("type"), resource.get("name"))
        if found == (mode, resource_type, name):
            return resource
    return None


def _change_at(plan: dict[str, Any], address: str) -> dict[str, Any] | None:
    """The plan's change of the managed resource at ``address``, or None when it has none."""
    for entry in plan.get("resource_changes") or []:
        if entry.get("address") == address and entry.get("mode") == "managed":
            return dict(entry)
    return None


def _references(expressions: dict[str, Any], key: str) -> list[str]:
    """The references in the configured ``key``, or [] when it is not set or refers to nothing."""
    expression = expressions.get(key)
    references = expression.get("references") if isinstance(expression, dict) else None
    return [str(reference) for reference in references] if isinstance(references, list) else []


def _refers_only_to(references: list[str], target: str) -> bool:
    """Whether ``references`` name ``target``, and nothing but it and the object it is part of."""
    return target in references and set(references) <= {target, target.rsplit(".", 1)[0]}


def _has_unknown(marks: Any) -> bool:
    """Whether ``after_unknown`` marks any value in this part of a resource as unknown."""
    if marks is True:
        return True
    if isinstance(marks, list):
        return any(_has_unknown(mark) for mark in marks)
    if isinstance(marks, dict):
        return any(_has_unknown(mark) for mark in marks.values())
    return False


def _planned(change: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """A change's planned values (``after``) and its marks of unknown values (``after_unknown``)."""
    body = (change or {}).get("change") or {}
    after, unknown = body.get("after"), body.get("after_unknown")
    return (
        after if isinstance(after, dict) else {},
        unknown if isinstance(unknown, dict) else {},
    )


def _subscription_shown(scope: Any) -> bool:
    """Whether a planned scope is a subscription's ID, known in the plan."""
    return isinstance(scope, str) and SUBSCRIPTION_SCOPE.fullmatch(scope) is not None


def _own_subscription_reason(plan: dict[str, Any]) -> str | None:
    """Why the root's ``data.azurerm_subscription.current`` may name another subscription,
    or None when it is the root's own."""
    source = _root_resource(plan, "data", "azurerm_subscription", "current")
    if source is None or "subscription_id" in (source.get("expressions") or {}):
        return f"{SUBSCRIPTION_DATA_SOURCE} is not the root's own subscription"
    return None


def _same_definition_id(definition: dict[str, Any] | None, assigned: Any) -> bool:
    """Whether an assignment's role definition ID is its definition's: both unknown before the
    definition's first apply, and equal once the definition's is known."""
    planned = _planned(definition)[0].get(DEFINITION_ID)
    if planned is None and assigned is None:
        return True
    return _same_text(planned, assigned)


def _same_text(first: Any, second: Any) -> bool:
    """Whether two values are both strings, equal but for case."""
    return isinstance(first, str) and isinstance(second, str) and first.lower() == second.lower()


def _exception_scope(candidate: _Candidate) -> str | None:
    """Its scope is the subscription the root plans in, as the plan shows it."""
    if not _subscription_shown(candidate.after.get("scope")):
        return "its scope is not a subscription the plan shows"
    if not _refers_only_to(_references(candidate.expressions, "scope"), SUBSCRIPTION_ID):
        return f"its scope does not come from {SUBSCRIPTION_DATA_SOURCE} alone"
    return _own_subscription_reason(candidate.plan)


def _exception_definition_reference(candidate: _Candidate) -> str | None:
    """Its role definition is the coding agent's, by reference and, once known, by ID."""
    expressions = candidate.expressions
    references = _references(expressions, "role_definition_id")
    if "role_definition_name" in expressions or not _refers_only_to(
        references, CODING_AGENT_DEFINITION_ID
    ):
        return f"its role definition is not {CODING_AGENT_DEFINITION}"
    if _same_definition_id(candidate.definition, candidate.after.get("role_definition_id")):
        return None
    return f"its role definition ID in the plan is not that of {CODING_AGENT_DEFINITION}"


def _permissions_reason(permissions: list[Any]) -> str | None:
    """Return why a role definition's permission blocks are not read-only, or None."""
    for block in permissions:
        actions = block.get("actions") if isinstance(block, dict) else None
        if not isinstance(actions, list):
            return "the plan does not show its role definition's actions"
        if not all(
            isinstance(action, str) and action.lower().endswith(READ_SUFFIX) for action in actions
        ):
            return f"its role definition grants an action that does not end in {READ_SUFFIX}"
        if block.get("data_actions"):
            return "its role definition grants data actions"
    return None


def _exception_definition_grants(candidate: _Candidate) -> str | None:
    """That definition grants reads only, no data actions, at the subscription alone."""
    actions = ((candidate.definition or {}).get("change") or {}).get("actions")
    if candidate.definition is None or actions == ["delete"]:
        return f"{CODING_AGENT_DEFINITION} is not in the plan, or the plan deletes it"
    after, unknown = _planned(candidate.definition)
    permissions = after.get("permissions")
    if not isinstance(permissions, list) or _has_unknown(unknown.get("permissions")):
        return "the plan does not show its role definition's permissions"
    reason = _permissions_reason(permissions)
    if reason is not None:
        return reason
    scopes = after.get("assignable_scopes")
    scope = str(candidate.after.get("scope")).lower()
    if (
        _has_unknown(unknown.get("assignable_scopes"))
        or not isinstance(scopes, list)
        or [str(entry).lower() for entry in scopes] != [scope]
    ):
        return "its role definition is not assignable at its subscription alone"
    return None


def _exception_principal(candidate: _Candidate) -> str | None:
    """Its principal is a user, whose object ID comes from the variable."""
    if candidate.after.get("principal_type") != "User":
        return "its principal type is not User"
    references = _references(candidate.expressions, "principal_id")
    if not _refers_only_to(references, CODING_AGENT_PRINCIPAL):
        return f"its principal ID does not come from {CODING_AGENT_PRINCIPAL} alone"
    return None


EXCEPTION_CONDITIONS: Final[tuple[Callable[[_Candidate], str | None], ...]] = (
    _exception_scope,
    _exception_definition_reference,
    _exception_definition_grants,
    _exception_principal,
)
"""The exception's conditions after its address and root, in the order they are judged."""


def coding_agent_exception(plan: dict[str, Any], change: dict[str, Any], root: str) -> str | None:
    """Return why the coding agent's assignment does not meet its exception, or None when it does.

    ``change`` is the plan's change of ``azurerm_role_assignment.coding_agent_read_only``
    and ``root`` the name of the root the plan is of.
    """
    if root != CODING_AGENT_ROOT:
        return f"it applies only in the {CODING_AGENT_ROOT} root"
    configured = _root_resource(plan, "managed", ROLE_ASSIGNMENT_TYPE, "coding_agent_read_only")
    if configured is None:
        return "the plan holds no configuration for it"
    definition = _change_at(plan, CODING_AGENT_DEFINITION)
    candidate = _Candidate(
        plan, _planned(change)[0], configured.get("expressions") or {}, definition
    )
    for condition in EXCEPTION_CONDITIONS:
        reason = condition(candidate)
        if reason is not None:
            return reason
    return None


# --- References, as the plan lists them ----------------------------------------------


def _parts(reference: str) -> list[str]:
    """A reference's names and index keys: ``['module', 'function_app', '["labstop"]', 'x']``."""
    return list(REFERENCE_PART.findall(reference))


def _root_size(parts: Sequence[str]) -> int:
    """How many parts name what a reference starts from: ``data.<type>.<name>``, a module call
    with its instance key, or two parts for a resource, a local, a variable or ``each.key``."""
    if parts[:1] == ["data"]:
        return 3
    if parts[:1] == ["module"] and len(parts) > 2 and parts[2].startswith("["):
        return 3
    return 2


def _forms(reference: str) -> set[str]:
    """A reference and the shorter forms Terraform lists beside it, down to what it starts from."""
    parts = _parts(reference)
    if not parts:
        return {reference}
    size = min(_root_size(parts), len(parts))
    return {_join(parts[:end]) for end in range(size, len(parts) + 1)}


def _refers_exactly(references: Iterable[str], targets: Iterable[str]) -> bool:
    """Whether ``references`` name every one of ``targets``, and nothing but them and the
    shorter forms Terraform lists beside them."""
    found, wanted = set(references), set(targets)
    allowed: set[str] = set()
    for target in wanted:
        allowed |= _forms(target)
    return wanted <= found and found <= allowed


def _deepest(references: Sequence[str]) -> str:
    """The longest of ``references``: the one the others are shorter forms of, if any."""
    return max(references, key=lambda reference: len(_parts(reference)))


def _state_resources(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The resources and data sources of the plan's prior state, in every module."""
    values = (plan.get("prior_state") or {}).get("values") or {}
    modules = [values.get("root_module") or {}]
    while modules:
        module = modules.pop()
        yield from module.get("resources") or []
        modules.extend(module.get("child_modules") or [])


def _state_value(plan: dict[str, Any], address: str, key: str) -> str | None:
    """A non-empty string ``key`` of the resource at ``address`` in the prior state, or None."""
    for resource in _state_resources(plan):
        if resource.get("address") == address:
            value = (resource.get("values") or {}).get(key)
            return value if isinstance(value, str) and value else None
    return None


def _in_module(change: dict[str, Any], resource: str) -> str:
    """The address of ``resource`` in the module the change is in."""
    module = change.get("module_address") or ""
    return f"{module}.{resource}" if module else resource


# --- The stop job's exception (REQ-152.3) --------------------------------------------


def _right_reason(
    expressions: dict[str, Any], after: dict[str, Any], right: JobRight
) -> str | None:
    """Why an assignment's principal, role or scope does not come from exactly its row's
    references, or None when all three do."""
    if not _refers_exactly(_references(expressions, "principal_id"), right.principal):
        return f"its principal ID does not come from {' and '.join(right.principal)} alone"
    if right.by_name:
        if "role_definition_id" in expressions or after.get("role_definition_name") != right.role:
            return f"its role is not the built-in {right.role}"
    elif "role_definition_name" in expressions or not _refers_exactly(
        _references(expressions, "role_definition_id"), [right.role]
    ):
        return f"its role definition does not come from {right.role} alone"
    if not _refers_exactly(_references(expressions, "scope"), right.scope):
        return f"its scope does not come from {' and '.join(right.scope)} alone"
    return None


def _group_list_reason(plan: dict[str, Any], after: dict[str, Any]) -> str | None:
    """The group list sits at the root's own subscription, as the plan shows it, with its
    definition's ID once known."""
    if not _subscription_shown(after.get("scope")):
        return "its scope is not a subscription the plan shows"
    reason = _own_subscription_reason(plan)
    if reason is not None:
        return reason
    definition = _change_at(plan, GROUP_LIST_DEFINITION)
    if _same_definition_id(definition, after.get("role_definition_id")):
        return None
    return f"its role definition ID in the plan is not that of {GROUP_LIST_DEFINITION}"


def _lab_group_reason(
    plan: dict[str, Any], scope: Any, group: str, groups: Mapping[str, str] | None
) -> str | None:
    """A reader's scope, once known, is its own lab group in the plan's own subscription."""
    if groups is None:
        return "the check was not given the lab's group names"
    if not isinstance(scope, str) or not scope:
        if group in SCOPE_KNOWN_IN_PLAN:
            return "its scope is not known in the plan"
        return None
    subscription = _state_value(plan, CLIENT_CONFIG, "subscription_id")
    if subscription is None:
        return f"the plan does not show its own subscription in {CLIENT_CONFIG}"
    expected = f"/subscriptions/{subscription}/resourceGroups/{groups[group]}"
    if scope.lower() != expected.lower():
        return (
            f"its scope is not the settings file's group lab.groups.{group} in the plan's own "
            "subscription"
        )
    return None


def stop_job_exception(
    plan: dict[str, Any],
    change: dict[str, Any],
    root: str,
    groups: Mapping[str, str] | None,
) -> str | None:
    """Return why one of the stop job's four wide assignments does not meet its exception, or
    None when it does.

    ``change`` is the plan's change of an address in ``STOP_JOB_EXCEPTION``, ``root`` the name
    of the root the plan is of, and ``groups`` the settings file's ``lab.groups``.
    """
    address = str(change.get("address"))
    right, group = JOB_RIGHTS[address], STOP_JOB_EXCEPTION[address]
    if root != right.root:
        return f"it applies only in the {right.root} root"
    configured = _configured(plan, change)
    if configured is None:
        return "the plan holds no configuration for it"
    after = _planned(change)[0]
    if after.get("principal_type") != SERVICE_PRINCIPAL:
        return f"its principal type is not {SERVICE_PRINCIPAL}"
    reason = _right_reason(configured.get("expressions") or {}, after, right)
    if reason is not None:
        return reason
    if group is None:
        return _group_list_reason(plan, after)
    return _lab_group_reason(plan, after.get("scope"), group, groups)


# --- lab-stop-roles (REQ-152.3, REQ-131.8) -------------------------------------------

JOB: Final = "job"
OTHER: Final = "other"
FUNCTION_APP_INSTANCE: Final = re.compile(r'module\.function_app\["(?P<key>[^"]+)"\]')
CONSTANT_KEY: Final = re.compile(r'\["(?P<key>[^"]*)"\]')
BUILT_IN_DATA_READER: Final = "/sqlroledefinitions/00000000-0000-0000-0000-000000000001"
"""The end of the ID of Cosmos DB's built-in data reader, which only reads."""


@dataclass(frozen=True)
class _Assignment:
    """One role assignment of one plan, with what the rule reads of it."""

    root: str
    plan: dict[str, Any]
    change: dict[str, Any]
    after: dict[str, Any]
    configured: dict[str, Any] | None
    """Its configured resource, or None when the plan holds no configuration for it."""

    @property
    def address(self) -> str:
        return str(self.change.get("address") or "(no address)")

    @property
    def expressions(self) -> dict[str, Any]:
        return dict((self.configured or {}).get("expressions") or {})


def _job_principal_id(permanent: dict[str, Any] | None) -> str | None:
    """The job's principal ID: its identity's in the permanent plan's prior state, or in its
    planned values when known there; None when neither shows it."""
    if permanent is None:
        return None
    known = _state_value(permanent, JOB_IDENTITY, "principal_id")
    if known is not None:
        return known
    planned = _planned(_change_at(permanent, JOB_IDENTITY))[0].get("principal_id")
    return planned if isinstance(planned, str) and planned else None


def _function_app_keys(plan: dict[str, Any]) -> set[str]:
    """The instance keys of ``module.function_app`` in the plan."""
    keys: set[str] = set()
    for entry in plan.get("resource_changes") or []:
        match = FUNCTION_APP_INSTANCE.match(str(entry.get("module_address") or ""))
        if match:
            keys.add(match.group("key"))
    return keys


def _key_owner(key: str) -> str:
    return JOB if key == JOB_KEY else OTHER


def _instance_owner(assignment: _Assignment, app_keys: set[str]) -> str | None:
    """Whose an instance of a resource over ``local.function_apps`` is, by its instance key."""
    for_each = _references(assignment.configured or {}, "for_each_expression")
    key = assignment.change.get("index")
    if FUNCTION_APPS_LOCAL not in for_each or not isinstance(key, str) or key not in app_keys:
        return None
    return _key_owner(key)


def _identity_owner(assignment: _Assignment, reference: str) -> str | None:
    """Whose the identity a principal refers to is, or None when it is not an identity."""
    resource = _resource_of(reference)
    attribute = _parts(_attribute_of(reference))
    if resource is None or not attribute or attribute[-1] not in IDENTITY_ATTRIBUTES:
        return None
    module = FUNCTION_APP_INSTANCE.fullmatch(str(assignment.change.get("module_address") or ""))
    if module is not None and (module.group("key") == JOB_KEY or resource == MODULE_IDENTITY):
        return _key_owner(module.group("key"))
    if resource.startswith("data.") and not isinstance(assignment.after.get("principal_id"), str):
        return None
    return OTHER


def _attribute(assignment: _Assignment, job_id: str | None, app_keys: set[str]) -> str | None:
    """Whose an assignment is: the job's, another principal's, or None when it cannot be told
    (``cicd-pipeline.md``, "How the rule attributes an assignment")."""
    principal = assignment.after.get("principal_id")
    if job_id and isinstance(principal, str) and principal.lower() == job_id.lower():
        return JOB
    references = _references(assignment.expressions, "principal_id")
    if not references:
        return None
    if set(references) == {FUNCTION_APPS_MODULE, EACH_KEY}:
        return _instance_owner(assignment, app_keys)
    deepest = _deepest(references)
    parts = _parts(deepest)
    if not parts or not _refers_exactly(references, [deepest]):
        return None
    if parts[:2] == ["module", "function_app"]:
        key = CONSTANT_KEY.fullmatch(parts[2]) if len(parts) > 2 else None
        return _key_owner(key.group("key")) if key else None
    if deepest == JOB_PRINCIPAL_IN_LAB:
        return JOB
    if parts[0] == "var":
        return OTHER if isinstance(principal, str) else None
    if parts[0] in INDIRECT_REFERENCE_ROOTS:
        return None
    return _identity_owner(assignment, deepest)


def _definition_of(right: JobRight) -> str:
    """The permanent root's definition behind a lab row's role: the one its output names."""
    expression = JOB_OUTPUTS[right.role.removeprefix(f"{LAB_OUTPUTS}.")]
    return expression.rsplit(".", 1)[0]


def _job_right_reason(
    assignment: _Assignment, permanent: dict[str, Any] | None, job_id: str | None
) -> str | None:
    """Why one of the job's control-plane assignments is not one of its nine, or None."""
    right = JOB_RIGHTS.get(assignment.address)
    if right is None or right.root != assignment.root or assignment.configured is None:
        return BEYOND_TWELVE
    reason = _right_reason(assignment.expressions, assignment.after, right)
    if reason is not None:
        return f"{BEYOND_TWELVE}: {reason}"
    if right.root != LAB_ROOT or permanent is None:
        return None
    principal = assignment.after.get("principal_id")
    if job_id and isinstance(principal, str) and not _same_text(principal, job_id):
        return "its principal ID in the plan is not the stop job's in the permanent plan"
    definition = _definition_of(right)
    planned = _planned(_change_at(permanent, definition))[0].get(DEFINITION_ID)
    assigned = assignment.after.get("role_definition_id")
    if isinstance(planned, str) and isinstance(assigned, str) and not _same_text(planned, assigned):
        return f"its role definition ID is not that of {definition} in the permanent plan"
    return None


def _data_role(assignment: _Assignment) -> tuple[str | None, frozenset[str] | None]:
    """The Azure name and the data actions (lowercase) of a Cosmos DB assignment's role, each
    None when the plan cannot show it."""
    role_id = assignment.after.get("role_definition_id")
    if isinstance(role_id, str) and role_id.lower().endswith(BUILT_IN_DATA_READER):
        return None, READ_DATA_ACTIONS
    references = _references(assignment.expressions, "role_definition_id")
    if not references or not _refers_exactly(references, [_deepest(references)]):
        return None, None
    deepest = _deepest(references)
    resource = _resource_of(deepest)
    if _reference_type(deepest) != COSMOS_ROLE_DEFINITION_TYPE or resource is None:
        return None, None
    after, unknown = _planned(_change_at(assignment.plan, _in_module(assignment.change, resource)))
    name = after.get("name")
    permissions = after.get("permissions")
    actions: frozenset[str] | None = None
    if isinstance(permissions, list) and not _has_unknown(unknown.get("permissions")):
        listed = [
            action
            for block in permissions
            if isinstance(block, dict)
            for action in block.get("data_actions") or []
        ]
        actions = frozenset(str(action).lower() for action in listed)
    return (name if isinstance(name, str) else None), actions


def _container_of(
    plan: dict[str, Any], change: dict[str, Any], scope: Any, references: list[str]
) -> tuple[bool, str | None]:
    """Whether a Cosmos DB scope is one container's, and that container's name when the plan
    shows it."""
    if isinstance(scope, str) and scope:
        match = CONTAINER_SCOPE.fullmatch(scope)
        return (match is not None), (match.group("container") if match else None)
    containers = {
        _resource_of(reference)
        for reference in references
        if _reference_type(reference) == COSMOS_CONTAINER_TYPE and not reference.startswith("data.")
    }
    if len(containers) != 1 or None in containers:
        return False, None
    resource = str(containers.pop())
    name = _planned(_change_at(plan, _in_module(change, resource)))[0].get("name")
    return True, (name if isinstance(name, str) else None)


def _data_assignment_findings(
    assignment: _Assignment, owner: str, used: set[tuple[str, str]]
) -> list[Finding]:
    """Conditions 3 (the job's data roles), 4 (one container) and 5 (only you write the lease)."""
    findings: list[Finding] = []
    address = assignment.address
    one_container, container = _container_of(
        assignment.plan,
        assignment.change,
        assignment.after.get("scope"),
        _references(assignment.expressions, "scope"),
    )
    if not one_container:
        findings.append(
            Finding(
                LAB_STOP_ROLES,
                address,
                "its scope is not one Cosmos DB container's, and from an account or database "
                "scope it would reach the lease",
            )
        )
    name, actions = _data_role(assignment)
    if owner == JOB:
        pair = (name or "", container or "")
        if assignment.root != PERMANENT_ROOT or pair not in JOB_DATA_ROLES or pair in used:
            findings.append(Finding(LAB_STOP_ROLES, address, BEYOND_DATA_ROLES))
        used.add(pair)
    writes = actions is None or not actions <= READ_DATA_ACTIONS
    on_lease = container is None or container == LEASE_CONTAINER
    yours = _refers_exactly(
        _references(assignment.expressions, "principal_id"), [OPERATOR_PRINCIPAL]
    )
    if writes and on_lease and not yours:
        findings.append(
            Finding(
                LAB_STOP_ROLES,
                address,
                f"a principal other than {OPERATOR_PRINCIPAL} holds a data role that may write "
                f"{LEASE_CONTAINER} (REQ-131.8)",
            )
        )
    return findings


def _actions_reason(after: dict[str, Any], unknown: dict[str, Any]) -> str | None:
    """Why a control-plane definition's planned permissions are not one block of plain actions,
    or None."""
    permissions = after.get("permissions")
    if (
        not isinstance(permissions, list)
        or _has_unknown(unknown.get("permissions"))
        or len(permissions) != 1
        or not isinstance(permissions[0], dict)
    ):
        return "the plan does not show exactly one block of its permissions"
    block = permissions[0]
    if any(block.get(key) for key in ("not_actions", "data_actions", "not_data_actions")):
        return "it uses not_actions or a data action"
    if not isinstance(block.get("actions"), list):
        return "the plan does not show its actions"
    return None


def _definition_findings(permanent: dict[str, Any]) -> list[Finding]:
    """Condition 1: each of the job's four control-plane definitions grants exactly its list."""
    findings: list[Finding] = []
    for address, wanted in JOB_DEFINITIONS.items():
        change = _change_at(permanent, address)
        if change is None or (change.get("change") or {}).get("actions") == ["delete"]:
            continue
        after, unknown = _planned(change)
        reason = _actions_reason(after, unknown)
        if reason is None:
            actions = {str(action).lower() for action in after["permissions"][0]["actions"]}
            if actions != {action.lower() for action in wanted}:
                reason = "it grants anything but its list, or a wildcard"
        if reason is None:
            scopes = after.get("assignable_scopes")
            if (
                _has_unknown(unknown.get("assignable_scopes"))
                or not isinstance(scopes, list)
                or len(scopes) != 1
                or not _subscription_shown(scopes[0])
            ):
                reason = "it is assignable anywhere but one subscription"
        if reason is not None:
            findings.append(Finding(LAB_STOP_ROLES, address, reason))
    return findings


def _data_definition_reason(plan: dict[str, Any], change: dict[str, Any], name: str) -> str | None:
    """Condition 2: one of u3's data definitions grants its list, at its one container."""
    container, wanted = DATA_DEFINITIONS[name]
    after, unknown = _planned(change)
    permissions = after.get("permissions")
    if (
        not isinstance(permissions, list)
        or _has_unknown(unknown.get("permissions"))
        or len(permissions) != 1
        or not isinstance(permissions[0], dict)
    ):
        return "the plan does not show exactly one block of its permissions"
    actions = {str(action).lower() for action in permissions[0].get("data_actions") or []}
    if actions != {action.lower() for action in wanted}:
        return "it grants anything but its list"
    scopes = after.get("assignable_scopes")
    if not isinstance(scopes, list) or len(scopes) != 1:
        return f"it is not assignable at its one container, {container}, alone"
    expressions = (_configured(plan, change) or {}).get("expressions") or {}
    one, found = _container_of(
        plan, change, scopes[0], _references(expressions, "assignable_scopes")
    )
    if not one or found != container:
        return f"it is not assignable at its one container, {container}, alone"
    return None


def _output_findings(permanent: dict[str, Any], lab_holds_job: bool) -> list[Finding]:
    """Condition 6: the permanent root's four ``lab_stop_*`` outputs refer to their expressions."""
    root = (permanent.get("configuration") or {}).get("root_module") or {}
    outputs = root.get("outputs") or {}
    findings: list[Finding] = []
    for name, expression in JOB_OUTPUTS.items():
        output = outputs.get(name)
        address = f"output.{name}"
        if not isinstance(output, dict):
            if lab_holds_job:
                reason = "it is missing, and the lab plan's assignments of the stop job read it"
                findings.append(Finding(LAB_STOP_ROLES, address, reason))
            continue
        if not _refers_exactly(_references(output, "expression"), [expression]):
            findings.append(
                Finding(LAB_STOP_ROLES, address, f"it does not refer to {expression} alone")
            )
    return findings


def _azapi_assignment_reason(change: dict[str, Any]) -> str | None:
    """Why an ``azapi_resource`` fails the rule at once, or None when it makes no role
    assignment."""
    azure_type = _planned(change)[0].get("type")
    if not isinstance(azure_type, str):
        return "its Azure type is not known in the plan, so it may make a role assignment"
    if azure_type.lower().split("@", 1)[0] in (AZAPI_ROLE_ASSIGNMENT, AZAPI_COSMOS_ROLE_ASSIGNMENT):
        return AZAPI_ASSIGNMENT
    return None


def _assignments(root: str, plan: dict[str, Any]) -> Iterator[_Assignment]:
    """The plan's role assignments, Azure's and Cosmos DB's, in the root and every module."""
    for change in _managed_changes(plan):
        if change.get("type") in (ROLE_ASSIGNMENT_TYPE, COSMOS_ROLE_ASSIGNMENT_TYPE):
            yield _Assignment(root, plan, change, _planned(change)[0], _configured(plan, change))


def _plan_findings(
    root: str, plan: dict[str, Any], permanent: dict[str, Any] | None, job_id: str | None
) -> tuple[list[Finding], list[str]]:
    """One plan's findings of conditions 2 to 5 and the azapi failure, and the addresses of the
    job's assignments in it."""
    findings: list[Finding] = []
    job_addresses: list[str] = []
    used: set[tuple[str, str]] = set()
    app_keys = _function_app_keys(plan)
    for change in _managed_changes(plan):
        address = str(change.get("address") or "(no address)")
        if change.get("type") == AZAPI_RESOURCE_TYPE:
            reason = _azapi_assignment_reason(change)
            if reason is not None:
                findings.append(Finding(LAB_STOP_ROLES, address, reason))
        elif change.get("type") == COSMOS_ROLE_DEFINITION_TYPE:
            name = _planned(change)[0].get("name")
            if isinstance(name, str) and name in DATA_DEFINITIONS:
                reason = _data_definition_reason(plan, change, name)
                if reason is not None:
                    findings.append(Finding(LAB_STOP_ROLES, address, reason))
    for assignment in _assignments(root, plan):
        owner = _attribute(assignment, job_id, app_keys)
        if owner is None:
            findings.append(Finding(LAB_STOP_ROLES, assignment.address, UNATTRIBUTED))
            continue
        if owner == JOB:
            job_addresses.append(assignment.address)
        if assignment.change.get("type") == COSMOS_ROLE_ASSIGNMENT_TYPE:
            findings.extend(_data_assignment_findings(assignment, owner, used))
        elif owner == JOB:
            reason = _job_right_reason(assignment, permanent, job_id)
            if reason is not None:
                findings.append(Finding(LAB_STOP_ROLES, assignment.address, reason))
        elif assignment.address in JOB_RIGHTS and JOB_RIGHTS[assignment.address].root == root:
            findings.append(Finding(LAB_STOP_ROLES, assignment.address, NOT_THE_JOBS))
    return findings, job_addresses


def check_lab_stop_roles(plans: Mapping[str, dict[str, Any]]) -> dict[str, list[Finding]]:
    """Apply ``lab-stop-roles`` to the plans together, keyed by root; return each root's
    findings."""
    permanent = plans.get(PERMANENT_ROOT)
    job_id = _job_principal_id(permanent)
    findings: dict[str, list[Finding]] = {root: [] for root in plans}
    lab_jobs: list[str] = []
    for root, plan in plans.items():
        found, job_addresses = _plan_findings(root, plan, permanent, job_id)
        findings[root].extend(found)
        if root == LAB_ROOT:
            lab_jobs = job_addresses
    if permanent is not None:
        findings[PERMANENT_ROOT][:0] = _definition_findings(permanent)
        findings[PERMANENT_ROOT].extend(_output_findings(permanent, bool(lab_jobs)))
    elif lab_jobs:
        findings[LAB_ROOT].extend(
            Finding(LAB_STOP_ROLES, address, WITHOUT_PERMANENT) for address in lab_jobs
        )
    return findings


# --- The rules ---------------------------------------------------------------------


def _judge_role_scope(
    plan: dict[str, Any], change: dict[str, Any], root: str, groups: Mapping[str, str] | None
) -> tuple[Finding | None, str | None]:
    """The ``role-scope`` finding for one change, and which exception passed it, if one did."""
    key = _role_scope_key(change)
    if key is None:
        return None, None
    address = str(change.get("address") or "(no address)")
    reason = _wide_scope_reason(plan, change, key)
    if reason is None:
        return None, None
    if change.get("type") == ROLE_ASSIGNMENT_TYPE and address == CODING_AGENT_ASSIGNMENT:
        why_not, exception = coding_agent_exception(plan, change, root), CODING_AGENT_ASSIGNMENT
    elif change.get("type") == ROLE_ASSIGNMENT_TYPE and address in STOP_JOB_EXCEPTION:
        why_not, exception = stop_job_exception(plan, change, root, groups), JOB_KEY
    else:
        return Finding("role-scope", address, reason), None
    if why_not is None:
        return None, exception
    detail = f"{reason}, and its exception does not hold: {why_not}"
    return Finding("role-scope", address, detail), None


def check_role_scope(
    plan: dict[str, Any],
    change: dict[str, Any],
    *,
    root: str = "",
    groups: Mapping[str, str] | None = None,
) -> Finding | None:
    """Apply the ``role-scope`` rule, with its exceptions, to one change of the ``root`` plan."""
    return _judge_role_scope(plan, change, root, groups)[0]


def check_plan(
    plan: dict[str, Any], *, root: str = "", groups: Mapping[str, str] | None = None
) -> PlanReport:
    """Count one plan's changes and apply the rules that read it alone; ``root`` names the root
    the plan is of, and ``groups`` are the settings file's ``lab.groups``."""
    findings: list[Finding] = []
    passed: Counter[str] = Counter()
    if plan.get("errored"):
        findings.append(Finding("plan", "(plan)", "Terraform marked this plan as errored"))
    for change in _managed_changes(plan):
        if change.get("type") == NAT_GATEWAY_TYPE:
            address = str(change.get("address") or "(no address)")
            findings.append(
                Finding("no-nat-gateway", address, "the lab network has no NAT gateway (BR8.1)")
            )
        finding, exception = _judge_role_scope(plan, change, root, groups)
        if finding is not None:
            findings.append(finding)
        if exception is not None:
            passed[exception] += 1
    add, change_count, destroy = count_changes(plan)
    return PlanReport(
        add,
        change_count,
        destroy,
        tuple(findings),
        passed[CODING_AGENT_ASSIGNMENT],
        passed[JOB_KEY],
    )


def check_plans(
    plans: Mapping[str, dict[str, Any]], groups: Mapping[str, str] | None = None
) -> dict[str, PlanReport]:
    """Check every plan, keyed by its root, against all three rules; ``lab-stop-roles`` reads
    them together."""
    stop_roles = check_lab_stop_roles(plans)
    reports: dict[str, PlanReport] = {}
    for root, plan in plans.items():
        report = check_plan(plan, root=root, groups=groups)
        findings = report.findings + tuple(stop_roles[root])
        reports[root] = replace(report, findings=findings, rules=ALL_RULES)
    return reports


def report_lines(label: str, report: PlanReport) -> list[str]:
    """The lines printed for one plan: counts, then each rule's result or findings, with a
    line for each exception that passed an assignment, after role-scope's own."""
    lines = [
        f"{label}: {report.add} to add, {report.change} to change, {report.destroy} to destroy."
    ]
    for rule in report.rules:
        found = [finding for finding in report.findings if finding.rule == rule]
        if not found and rule != "plan":
            lines.append(f"{label}: {rule}: pass")
        lines.extend(
            f"{label}: {rule}: FAIL: {finding.address}: {finding.reason}" for finding in found
        )
        if rule == "role-scope" and report.exceptions:
            lines.append(f"{label}: role-scope: {EXCEPTION_NOTE}")
        if rule == "role-scope" and report.stop_job_exceptions:
            lines.append(f"{label}: role-scope: {report.stop_job_exceptions} {STOP_JOB_NOTE}")
    return lines


def load_plans(paths: Sequence[Path]) -> dict[str, dict[str, Any]]:
    """The plans in ``paths``, keyed by root: each file's name without ``.json``."""
    plans: dict[str, dict[str, Any]] = {}
    for path in paths:
        if path.stem in plans:
            raise InputError(f"two plan files are named for the root {path.stem}")
        plans[path.stem] = load_plan(path)
    return plans


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check Terraform plan JSON: no NAT gateway, role assignments on one resource, "
            "and the stop job's roles."
        )
    )
    parser.add_argument(
        "--settings",
        type=Path,
        default=SETTINGS_FILE,
        metavar="SETTINGS_JSON",
        help="the lab operations settings file (default: the checked-out commit's)",
    )
    parser.add_argument("plans", nargs="+", type=Path, metavar="PLAN_JSON")
    arguments = parser.parse_args(argv)
    try:
        plans = load_plans(arguments.plans)
        groups = load_groups(arguments.settings)
    except InputError as error:
        print(f"check_plan: {error}", file=sys.stderr)
        return 2
    reports = check_plans(plans, groups)
    for root, report in reports.items():
        for line in report_lines(root, report):
            print(line)
    return 1 if any(report.findings for report in reports.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
