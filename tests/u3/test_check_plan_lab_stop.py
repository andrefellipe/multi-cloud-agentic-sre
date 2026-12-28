"""Tests for the plan rules u3 adds to tools/ci/check_plan.py (PR 2).

They cover role-scope's second exception for the stop job, the tightened judgement
of unknown scopes, and lab-stop-roles, which reads the permanent and lab plans
together (u3's ``cicd-pipeline.md``; ``security-design.md``, LSD-3).

The plans are built here in the shape ``terraform show -json`` gives a plan
(format 1.2), from a sound pair: the permanent plan and the lab plan as they stand
once the job's rights are applied. Each refused case changes one part of it. The
lab's group names come from the real settings file, as the workflow reads them.

The script is loaded from ``guardrail-staging/`` while its change waits there to
land, and from ``tools/ci/`` once it has landed. All IDs are made up.
"""

import copy
import importlib.util
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGED = REPO_ROOT / "guardrail-staging" / "tools" / "ci" / "check_plan.py"
LANDED = REPO_ROOT / "tools" / "ci" / "check_plan.py"
SETTINGS = REPO_ROOT / "infra" / "azure" / "lab-operations.json"
LAB_GROUPS: dict[str, str] = json.loads(SETTINGS.read_text(encoding="utf-8"))["lab"]["groups"]

PERMANENT = "permanent"
LAB = "lab"
SCOPE_RULE = "role-scope"
RULE = "lab-stop-roles"

SUBSCRIPTION_ID = "11111111-1111-1111-1111-111111111111"
OTHER_SUBSCRIPTION_ID = "99999999-9999-9999-9999-999999999999"
SUBSCRIPTION = f"/subscriptions/{SUBSCRIPTION_ID}"
JOB_ID = "22222222-2222-2222-2222-222222222222"
PIPELINE_ID = "33333333-3333-3333-3333-333333333333"
OPERATOR_ID = "44444444-4444-4444-4444-444444444444"

PERMANENT_GROUP = f"{SUBSCRIPTION}/resourceGroups/rg-example-permanent"
ACCOUNT = f"{PERMANENT_GROUP}/providers/Microsoft.DocumentDB/databaseAccounts/cosmos-example"
APP_INSIGHTS = f"{PERMANENT_GROUP}/providers/Microsoft.Insights/components/appi-example"
HOST_STORAGE = f"{PERMANENT_GROUP}/providers/Microsoft.Storage/storageAccounts/stexample"
VAULT = f"{PERMANENT_GROUP}/providers/Microsoft.KeyVault/vaults/kv-example"


def group_id(name: str, subscription: str = SUBSCRIPTION_ID) -> str:
    return f"/subscriptions/{subscription}/resourceGroups/{name}"


ENV_GROUP = group_id(LAB_GROUPS["env"])
AKS_GROUP = group_id(LAB_GROUPS["aks_nodes"])
CAE_GROUP = group_id(LAB_GROUPS["cae"])
CLUSTER = f"{ENV_GROUP}/providers/Microsoft.ContainerService/managedClusters/aks-example"
HOST = f"{ENV_GROUP}/providers/Microsoft.Compute/virtualMachines/vm-example"

ROLE_DEFINITIONS = f"{SUBSCRIPTION}/providers/Microsoft.Authorization/roleDefinitions"
DEFINITION_IDS = {
    "lab_stop_group_list": f"{ROLE_DEFINITIONS}/55555555-5555-5555-5555-555555555551",
    "lab_stop_reader": f"{ROLE_DEFINITIONS}/55555555-5555-5555-5555-555555555552",
    "lab_stop_cluster": f"{ROLE_DEFINITIONS}/55555555-5555-5555-5555-555555555553",
    "lab_stop_host": f"{ROLE_DEFINITIONS}/55555555-5555-5555-5555-555555555554",
}

# The job's control-plane definitions, as infrastructure-specification.md lists them.
GROUPS_READ = "Microsoft.Resources/subscriptions/resourceGroups/read"
CLUSTER_READ = "Microsoft.ContainerService/managedClusters/read"
HOST_READ = "Microsoft.Compute/virtualMachines/read"
DEFINITION_ACTIONS = {
    "lab_stop_group_list": [GROUPS_READ],
    "lab_stop_reader": [
        GROUPS_READ,
        "Microsoft.Resources/subscriptions/resourceGroups/resources/read",
        CLUSTER_READ,
        HOST_READ,
        "Microsoft.Compute/virtualMachines/instanceView/read",
    ],
    "lab_stop_cluster": [CLUSTER_READ, "Microsoft.ContainerService/managedClusters/stop/action"],
    "lab_stop_host": [HOST_READ, "Microsoft.Compute/virtualMachines/deallocate/action"],
}

# The Cosmos DB data roles: u1's two on the ledger, and u3's four.
COSMOS = "Microsoft.DocumentDB/databaseAccounts"
ITEMS = f"{COSMOS}/sqlDatabases/containers/items"
READ_METADATA = f"{COSMOS}/readMetadata"
EXECUTE_QUERY = f"{COSMOS}/sqlDatabases/containers/executeQuery"
CHANGE_FEED = f"{COSMOS}/sqlDatabases/containers/readChangeFeed"
LEDGER_READS = [READ_METADATA, EXECUTE_QUERY, CHANGE_FEED, f"{ITEMS}/read"]
DATA_ROLES = {
    "ledger_reader": ("ledger-reader", "incidents", LEDGER_READS),
    "ledger_writer": ("ledger-writer", "incidents", [*LEDGER_READS, f"{ITEMS}/*"]),
    "lab_lease_reader": ("lab-lease-reader", "lab_lease", [READ_METADATA, f"{ITEMS}/read"]),
    "lab_run_writer": (
        "lab-run-writer",
        "lab_stop_runs",
        [READ_METADATA, f"{ITEMS}/create", f"{ITEMS}/read", EXECUTE_QUERY, CHANGE_FEED],
    ),
    "lab_lease_writer": (
        "lab-lease-writer",
        "lab_lease",
        [READ_METADATA, f"{ITEMS}/read", f"{ITEMS}/create", f"{ITEMS}/replace"],
    ),
    "lab_run_reader": (
        "lab-run-reader",
        "lab_stop_runs",
        [READ_METADATA, f"{ITEMS}/read", EXECUTE_QUERY, CHANGE_FEED],
    ),
}
CONTAINERS = {"incidents": "incidents", "lab_lease": "lab-lease", "lab_stop_runs": "lab-stop-runs"}

JOB_MODULE = 'module.function_app["labstop"]'
PIPELINE_MODULE = 'module.function_app["pipeline"]'
JOB_PRINCIPAL = f"{JOB_MODULE}.principal_id"
PIPELINE_PRINCIPAL = f"{PIPELINE_MODULE}.principal_id"
JOB_IN_LAB = "local.permanent.lab_stop_principal_id"
MODULE_IDENTITY = "azurerm_user_assigned_identity.this"
OPERATOR = "var.operator_object_id"
SUBSCRIPTION_DATA = "data.azurerm_subscription.current"
CLIENT_CONFIG = "data.azurerm_client_config.current"
NODE_GROUP_ID = "azurerm_kubernetes_cluster.lab.node_resource_group_id"
DEFINITION_ID = "role_definition_resource_id"

ASSIGNMENT = "azurerm_role_assignment"
DATA_ASSIGNMENT = "azurerm_cosmosdb_sql_role_assignment"
GROUP_LIST = f"{ASSIGNMENT}.lab_stop_lists_groups"
READS_ENV = f"{ASSIGNMENT}.lab_stop_reads_env"
READS_AKS = f"{ASSIGNMENT}.lab_stop_reads_aks_nodes"
READS_CAE = f"{ASSIGNMENT}.lab_stop_reads_cae"
STOPS_CLUSTER = f"{ASSIGNMENT}.lab_stop_stops_cluster"
DEALLOCATES_HOST = f"{ASSIGNMENT}.lab_stop_deallocates_host"
TELEMETRY = f'{ASSIGNMENT}.function_publishes_telemetry["labstop"]'
READS_LEASE = f"{DATA_ASSIGNMENT}.lab_stop_reads_lease"
WRITES_LEASE = f"{DATA_ASSIGNMENT}.operator_writes_lease"
READS_RUNS = f"{DATA_ASSIGNMENT}.operator_reads_runs"
PIPELINE_LEDGER = f"{DATA_ASSIGNMENT}.pipeline_writes_ledger"
LAB_JOB_ROWS = [READS_ENV, READS_AKS, READS_CAE, STOPS_CLUSTER, DEALLOCATES_HOST]

BEYOND = "a role beyond its twelve"
BEYOND_DATA = "a data role beyond its three"
WRITES = "may write lab-lease (REQ-131.8)"
UNATTRIBUTED = "cannot be attributed to a principal"
NOT_A_CONTAINER = "not one Cosmos DB container's"

MODULE_CALL = re.compile(r"module\.([^.\[]+)")


@pytest.fixture(scope="module")
def plan_check() -> ModuleType:
    """check_plan.py: the staged copy while it waits to land, else the landed script."""
    script = STAGED if STAGED.is_file() else LANDED
    spec = importlib.util.spec_from_file_location("u3_check_plan", script)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {script}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --- Building plans -------------------------------------------------------------------


def refs(*references: str) -> dict[str, Any]:
    return {"references": list(references)}


def const(value: Any) -> dict[str, Any]:
    return {"constant_value": value}


@dataclass
class Res:
    """One resource change, with its configuration."""

    type: str
    name: str
    after: dict[str, Any]
    expressions: dict[str, Any] = field(default_factory=dict)
    module: str = ""
    index: str | None = None
    actions: tuple[str, ...] = ("create",)
    unknown: dict[str, Any] = field(default_factory=dict)
    for_each: tuple[str, ...] = ()
    configured: bool = True

    @property
    def address(self) -> str:
        prefix = f"{self.module}." if self.module else ""
        key = f'["{self.index}"]' if self.index is not None else ""
        return f"{prefix}{self.type}.{self.name}{key}"


def _state_module(state: dict[str, dict[str, Any]]) -> dict[str, Any]:
    root: dict[str, Any] = {"resources": [], "child_modules": []}
    children: dict[str, dict[str, Any]] = {}
    for address, values in state.items():
        entry = {"address": address, "values": values}
        if not address.startswith("module."):
            root["resources"].append(entry)
            continue
        module = address.rsplit(".", 2)[0]
        if module not in children:
            children[module] = {"address": module, "resources": []}
            root["child_modules"].append(children[module])
        children[module]["resources"].append(entry)
    return root


def plan_json(
    resources: list[Res],
    *,
    data: dict[str, dict[str, Any]],
    state: dict[str, dict[str, Any]] | None,
    outputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A plan of ``resources``; the configuration of each instanced resource is its first's."""
    changes: list[dict[str, Any]] = []
    root: dict[str, Any] = {"resources": []}
    seen: set[tuple[str, str, str]] = set()
    for resource in resources:
        entry: dict[str, Any] = {
            "address": resource.address,
            "mode": "managed",
            "type": resource.type,
            "name": resource.name,
            "change": {
                "actions": list(resource.actions),
                "after": resource.after,
                "after_unknown": resource.unknown,
            },
        }
        if resource.module:
            entry["module_address"] = resource.module
        if resource.index is not None:
            entry["index"] = resource.index
        changes.append(entry)
        calls = MODULE_CALL.findall(resource.module)
        key = (".".join(calls), resource.type, resource.name)
        if not resource.configured or key in seen:
            continue
        seen.add(key)
        config: dict[str, Any] = {
            "address": f"{resource.type}.{resource.name}",
            "mode": "managed",
            "type": resource.type,
            "name": resource.name,
            "expressions": resource.expressions,
        }
        if resource.for_each:
            config["for_each_expression"] = refs(*resource.for_each)
        module = root
        for call in calls:
            module = module.setdefault("module_calls", {}).setdefault(call, {})
            module = module.setdefault("module", {})
        module.setdefault("resources", []).append(config)
    for address, expressions in data.items():
        _, kind, name = address.split(".")
        root["resources"].append(
            {
                "address": address,
                "mode": "data",
                "type": kind,
                "name": name,
                "expressions": expressions,
            }
        )
    if outputs is not None:
        root["outputs"] = outputs
    plan: dict[str, Any] = {
        "format_version": "1.2",
        "resource_changes": changes,
        "configuration": {"root_module": root},
    }
    if state is not None:
        plan["prior_state"] = {
            "format_version": "1.0",
            "values": {"root_module": _state_module(state)},
        }
    return plan


def role_assignment(
    name: str,
    *,
    principal: tuple[str, ...],
    principal_id: str | None,
    role: dict[str, Any],
    role_after: dict[str, Any],
    scope: tuple[str, ...],
    scope_value: str | None,
    module: str = "",
    index: str | None = None,
    for_each: tuple[str, ...] = (),
) -> Res:
    """An ``azurerm_role_assignment``; a value given as None is unknown in the plan."""
    after: dict[str, Any] = {"principal_type": "ServicePrincipal", **role_after}
    unknown: dict[str, Any] = {}
    for key, value in (("principal_id", principal_id), ("scope", scope_value)):
        if value is None:
            unknown[key] = True
        else:
            after[key] = value
    return Res(
        ASSIGNMENT,
        name,
        after,
        {
            "principal_id": refs(*principal) if principal else const(principal_id),
            "principal_type": const("ServicePrincipal"),
            "scope": refs(*scope),
            **role,
        },
        module=module,
        index=index,
        unknown=unknown,
        for_each=for_each,
    )


def by_name(role: str) -> tuple[dict[str, Any], dict[str, Any]]:
    return {"role_definition_name": const(role)}, {"role_definition_name": role}


def by_reference(reference: str, value: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    expression = refs(reference, reference.rsplit(".", 1)[0])
    return {"role_definition_id": expression}, ({"role_definition_id": value} if value else {})


def definition(name: str) -> Res:
    return Res(
        "azurerm_role_definition",
        name,
        {
            "name": f"example-{name}",
            "scope": SUBSCRIPTION,
            "assignable_scopes": [SUBSCRIPTION],
            "permissions": [
                {
                    "actions": list(DEFINITION_ACTIONS[name]),
                    "not_actions": [],
                    "data_actions": [],
                    "not_data_actions": [],
                }
            ],
            "role_definition_resource_id": DEFINITION_IDS[name],
        },
        actions=("no-op",),
    )


def container_scope(container: str) -> str:
    return f"{ACCOUNT}/dbs/sre/colls/{CONTAINERS.get(container, container)}"


def container_refs(container: str) -> tuple[str, ...]:
    return (
        "azurerm_cosmosdb_account.ledger.id",
        "azurerm_cosmosdb_account.ledger",
        "azurerm_cosmosdb_sql_database.sre.name",
        "azurerm_cosmosdb_sql_database.sre",
        f"azurerm_cosmosdb_sql_container.{container}.name",
        f"azurerm_cosmosdb_sql_container.{container}",
    )


def data_definition(name: str) -> Res:
    azure_name, container, actions = DATA_ROLES[name]
    return Res(
        "azurerm_cosmosdb_sql_role_definition",
        name,
        {
            "name": azure_name,
            "type": "CustomRole",
            "assignable_scopes": [container_scope(container)],
            "permissions": [{"data_actions": list(actions)}],
        },
        {"name": const(azure_name), "assignable_scopes": refs(*container_refs(container))},
        actions=("no-op",),
    )


def data_assignment(
    name: str,
    role: str,
    principal: tuple[str, ...],
    principal_id: str | None,
    container: str | None = None,
    module: str = "",
) -> Res:
    """An ``azurerm_cosmosdb_sql_role_assignment`` of ``role`` on its definition's container."""
    target = container or DATA_ROLES[role][1]
    after: dict[str, Any] = {"scope": container_scope(target)}
    unknown: dict[str, Any] = {"role_definition_id": True}
    if principal_id is None:
        unknown["principal_id"] = True
    else:
        after["principal_id"] = principal_id
    reference = f"azurerm_cosmosdb_sql_role_definition.{role}"
    return Res(
        DATA_ASSIGNMENT,
        name,
        after,
        {
            "scope": refs(*container_refs(target)),
            "principal_id": refs(*principal) if principal else const(principal_id),
            "role_definition_id": refs(f"{reference}.id", reference),
        },
        module=module,
        unknown=unknown,
    )


def job_data_assignment(name: str, role: str, container: str | None = None) -> Res:
    return data_assignment(name, role, (JOB_PRINCIPAL, JOB_MODULE), JOB_ID, container)


def identity(module: str, principal_id: str) -> Res:
    return Res(
        "azurerm_user_assigned_identity",
        "this",
        {"principal_id": principal_id},
        module=module,
        actions=("no-op",),
    )


def telemetry(key: str, principal_id: str) -> Res:
    role, role_after = by_name("Monitoring Metrics Publisher")
    return role_assignment(
        "function_publishes_telemetry",
        principal=("module.function_app", "each.key"),
        principal_id=principal_id,
        role=role,
        role_after=role_after,
        scope=("azurerm_application_insights.lab.id", "azurerm_application_insights.lab"),
        scope_value=APP_INSIGHTS,
        index=key,
        for_each=("local.function_apps",),
    )


def host_role(module: str, name: str, role_name: str, principal_id: str) -> Res:
    role, role_after = by_name(role_name)
    return role_assignment(
        name,
        principal=(f"{MODULE_IDENTITY}.principal_id", MODULE_IDENTITY),
        principal_id=principal_id,
        role=role,
        role_after=role_after,
        scope=("azurerm_storage_account.host.id", "azurerm_storage_account.host"),
        scope_value=HOST_STORAGE,
        module=module,
    )


def lab_row(
    name: str,
    role_output: str,
    definition_name: str,
    scope: tuple[str, ...],
    scope_value: str | None,
) -> Res:
    role, role_after = by_reference(
        f"local.permanent.{role_output}", DEFINITION_IDS[definition_name]
    )
    return role_assignment(
        name,
        principal=(JOB_IN_LAB, "local.permanent"),
        principal_id=JOB_ID,
        role=role,
        role_after=role_after,
        scope=scope,
        scope_value=scope_value,
    )


def other_assignment(
    name: str,
    principal: tuple[str, ...],
    principal_id: str | None,
    *,
    module: str = "",
    index: str | None = None,
    for_each: tuple[str, ...] = (),
    scope_value: str = VAULT,
) -> Res:
    """An assignment on one key vault, to the given principal."""
    role, role_after = by_name("Key Vault Secrets User")
    return role_assignment(
        name,
        principal=principal,
        principal_id=principal_id,
        role=role,
        role_after=role_after,
        scope=("azurerm_key_vault.example.id", "azurerm_key_vault.example"),
        scope_value=scope_value,
        module=module,
        index=index,
        for_each=for_each,
    )


def permanent_resources() -> list[Res]:
    group_list_role, group_list_after = by_reference(
        "azurerm_role_definition.lab_stop_group_list.role_definition_resource_id",
        DEFINITION_IDS["lab_stop_group_list"],
    )
    return [
        identity(JOB_MODULE, JOB_ID),
        identity(PIPELINE_MODULE, PIPELINE_ID),
        *(definition(name) for name in DEFINITION_ACTIONS),
        role_assignment(
            "lab_stop_lists_groups",
            principal=(JOB_PRINCIPAL, JOB_MODULE),
            principal_id=JOB_ID,
            role=group_list_role,
            role_after=group_list_after,
            scope=(f"{SUBSCRIPTION_DATA}.id", SUBSCRIPTION_DATA),
            scope_value=SUBSCRIPTION,
        ),
        telemetry("labstop", JOB_ID),
        telemetry("pipeline", PIPELINE_ID),
        host_role(JOB_MODULE, "host_blobs", "Storage Blob Data Owner", JOB_ID),
        host_role(JOB_MODULE, "host_tables", "Storage Table Data Contributor", JOB_ID),
        host_role(PIPELINE_MODULE, "host_blobs", "Storage Blob Data Owner", PIPELINE_ID),
        host_role(PIPELINE_MODULE, "host_tables", "Storage Table Data Contributor", PIPELINE_ID),
        *(
            Res("azurerm_cosmosdb_sql_container", key, {"name": name}, actions=("no-op",))
            for key, name in CONTAINERS.items()
        ),
        *(data_definition(name) for name in DATA_ROLES),
        data_assignment(
            "pipeline_writes_ledger",
            "ledger_writer",
            (PIPELINE_PRINCIPAL, PIPELINE_MODULE),
            PIPELINE_ID,
        ),
        job_data_assignment("lab_stop_reads_lease", "lab_lease_reader"),
        job_data_assignment("lab_stop_writes_runs", "lab_run_writer"),
        job_data_assignment("lab_stop_reads_ledger", "ledger_reader"),
        data_assignment("operator_writes_lease", "lab_lease_writer", (OPERATOR,), OPERATOR_ID),
        data_assignment("operator_reads_runs", "lab_run_reader", (OPERATOR,), OPERATOR_ID),
    ]


def lab_resources(*, known: bool) -> list[Res]:
    """The lab plan: a fresh build when not ``known``, else a later plan with every scope known."""
    cae_refs = (
        f"{CLIENT_CONFIG}.subscription_id",
        CLIENT_CONFIG,
        "local.lab_operations.lab.groups.cae",
        "local.lab_operations.lab.groups",
        "local.lab_operations.lab",
        "local.lab_operations",
    )
    cluster = ("azurerm_kubernetes_cluster.lab.id", "azurerm_kubernetes_cluster.lab")
    operator_role, operator_after = by_name("Azure Kubernetes Service RBAC Cluster Admin")
    return [
        lab_row(
            "lab_stop_reads_env",
            "lab_stop_reader_role_id",
            "lab_stop_reader",
            ("azurerm_resource_group.lab.id", "azurerm_resource_group.lab"),
            ENV_GROUP if known else None,
        ),
        lab_row(
            "lab_stop_reads_aks_nodes",
            "lab_stop_reader_role_id",
            "lab_stop_reader",
            (NODE_GROUP_ID, "azurerm_kubernetes_cluster.lab"),
            AKS_GROUP if known else None,
        ),
        lab_row(
            "lab_stop_reads_cae", "lab_stop_reader_role_id", "lab_stop_reader", cae_refs, CAE_GROUP
        ),
        lab_row(
            "lab_stop_stops_cluster",
            "lab_stop_cluster_role_id",
            "lab_stop_cluster",
            cluster,
            CLUSTER if known else None,
        ),
        lab_row(
            "lab_stop_deallocates_host",
            "lab_stop_host_role_id",
            "lab_stop_host",
            ("azurerm_linux_virtual_machine.rancher.id", "azurerm_linux_virtual_machine.rancher"),
            HOST if known else None,
        ),
        role_assignment(
            "operator_cluster_admin",
            principal=(OPERATOR,),
            principal_id=OPERATOR_ID,
            role=operator_role,
            role_after=operator_after,
            scope=cluster,
            scope_value=CLUSTER if known else None,
        ),
        other_assignment(
            "rancher_reads_vault",
            (
                "azurerm_user_assigned_identity.rancher_host.principal_id",
                "azurerm_user_assigned_identity.rancher_host",
            ),
            None,
        ),
    ]


def permanent_outputs() -> dict[str, Any]:
    expressions = {
        "lab_stop_principal_id": JOB_PRINCIPAL,
        "lab_stop_reader_role_id": f"azurerm_role_definition.lab_stop_reader.{DEFINITION_ID}",
        "lab_stop_cluster_role_id": f"azurerm_role_definition.lab_stop_cluster.{DEFINITION_ID}",
        "lab_stop_host_role_id": f"azurerm_role_definition.lab_stop_host.{DEFINITION_ID}",
    }
    return {
        name: {"expression": refs(expression, expression.rsplit(".", 1)[0])}
        for name, expression in expressions.items()
    }


@dataclass
class Pair:
    """The permanent and lab plans, as parts a case can change before they are built."""

    resources: dict[str, list[Res]]
    data: dict[str, dict[str, dict[str, Any]]]
    state: dict[str, dict[str, dict[str, Any]]]
    outputs: dict[str, Any]

    def resource(self, root: str, address: str) -> Res:
        return next(item for item in self.resources[root] if item.address == address)

    def plans(self) -> dict[str, dict[str, Any]]:
        """Both plans, keyed by root, in the order the workflow's glob passes them."""
        return {
            root: plan_json(
                self.resources[root],
                data=self.data[root],
                state=self.state.get(root),
                outputs=self.outputs if root == PERMANENT else None,
            )
            for root in (LAB, PERMANENT)
        }


def sound_pair(*, known: bool = False) -> Pair:
    return Pair(
        resources={PERMANENT: permanent_resources(), LAB: lab_resources(known=known)},
        data={PERMANENT: {SUBSCRIPTION_DATA: {}}, LAB: {CLIENT_CONFIG: {}}},
        state={
            PERMANENT: {
                f"{JOB_MODULE}.{MODULE_IDENTITY}": {"principal_id": JOB_ID},
                f"{PIPELINE_MODULE}.{MODULE_IDENTITY}": {"principal_id": PIPELINE_ID},
            },
            LAB: {CLIENT_CONFIG: {"subscription_id": SUBSCRIPTION_ID}},
        },
        outputs=permanent_outputs(),
    )


# --- Changing one part -----------------------------------------------------------------

type Mutation = Callable[[Pair], None]


def setting(root: str, address: str, **after: Any) -> Mutation:
    """Set planned values of a resource."""

    def mutate(pair: Pair) -> None:
        resource = pair.resource(root, address)
        resource.after.update(copy.deepcopy(after))
        for key in after:
            resource.unknown.pop(key, None)

    return mutate


def unknowing(root: str, address: str, key: str) -> Mutation:
    """Make a planned value unknown."""

    def mutate(pair: Pair) -> None:
        resource = pair.resource(root, address)
        resource.after.pop(key, None)
        resource.unknown[key] = True

    return mutate


def expressing(root: str, address: str, key: str, expression: dict[str, Any] | None) -> Mutation:
    """Set, or with None remove, one configured expression of a resource."""

    def mutate(pair: Pair) -> None:
        expressions = pair.resource(root, address).expressions
        if expression is None:
            expressions.pop(key, None)
        else:
            expressions[key] = copy.deepcopy(expression)

    return mutate


def adding(root: str, resource: Res) -> Mutation:
    def mutate(pair: Pair) -> None:
        pair.resources[root].append(copy.deepcopy(resource))

    return mutate


def dropping(root: str, address: str) -> Mutation:
    def mutate(pair: Pair) -> None:
        pair.resources[root] = [item for item in pair.resources[root] if item.address != address]

    return mutate


def moving(root: str, address: str, to_root: str, **where: Any) -> Mutation:
    """Put a copy of a resource in another root's plan, or at another address."""

    def mutate(pair: Pair) -> None:
        moved = copy.deepcopy(pair.resource(root, address))
        for key, value in where.items():
            setattr(moved, key, value)
        pair.resources[to_root].append(moved)

    return mutate


def changing_output(name: str, expression: str | None) -> Mutation:
    def mutate(pair: Pair) -> None:
        if expression is None:
            pair.outputs.pop(name)
        else:
            pair.outputs[name] = {"expression": refs(expression, expression.rsplit(".", 1)[0])}

    return mutate


def changing(mutate: Callable[[Pair], Any]) -> Mutation:
    """Any other change, written inline."""

    def apply(pair: Pair) -> None:
        mutate(pair)

    return apply


def both(*mutations: Mutation) -> Mutation:
    def mutate(pair: Pair) -> None:
        for mutation in mutations:
            mutation(pair)

    return mutate


# Each finding expected: its root, rule, address, and a part of its reason.
type Expected = list[tuple[str, str, str, str]]


def found(reports: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    return [
        (root, finding.rule, finding.address, finding.reason)
        for root, report in reports.items()
        for finding in report.findings
    ]


def assert_findings(reports: dict[str, Any], expected: Expected) -> None:
    actual = found(reports)
    assert sorted(item[:3] for item in actual) == sorted(item[:3] for item in expected)
    for root, rule, address, part in expected:
        assert any(item[:3] == (root, rule, address) and part in item[3] for item in actual), (
            root,
            rule,
            address,
            part,
        )


def check(plan_check: ModuleType, pair: Pair) -> dict[str, Any]:
    reports: dict[str, Any] = plan_check.check_plans(pair.plans(), LAB_GROUPS)
    return reports


# --- role-scope's second exception -----------------------------------------------------


def first_permanent_plan(pair: Pair) -> None:
    """The plan that first creates the job's identity and definitions: their IDs unknown."""
    pair.state[PERMANENT] = {}
    for resource in pair.resources[PERMANENT]:
        if resource.type in ("azurerm_user_assigned_identity", "azurerm_role_definition"):
            resource.actions = ("create",)
        for key in ("principal_id", "role_definition_resource_id", "role_definition_id"):
            if key in resource.after and resource.type != "azurerm_cosmosdb_sql_role_assignment":
                resource.after.pop(key)
                resource.unknown[key] = True


@pytest.mark.parametrize(
    ("known", "mutation", "expected"),
    [
        pytest.param(False, None, {LAB: 3, PERMANENT: 1}, id="fresh-lab-build"),
        pytest.param(True, None, {LAB: 3, PERMANENT: 1}, id="later-plans-every-scope-known"),
        pytest.param(
            False, first_permanent_plan, {LAB: 3, PERMANENT: 1}, id="first-permanent-plan"
        ),
    ],
)
def test_req_152_each_accepted_row_passes_through_the_exception(
    plan_check: ModuleType,
    known: bool,
    mutation: Mutation | None,
    expected: dict[str, int],
) -> None:
    """REQ-152.3, REQ-102.1: the group list at the subscription and the three readers on their
    lab groups pass role-scope through its second exception, whether their scopes are known or
    not yet, and lab-stop-roles passes the sound pair."""
    pair = sound_pair(known=known)
    if mutation is not None:
        mutation(pair)

    reports = check(plan_check, pair)

    assert found(reports) == []
    assert {root: report.stop_job_exceptions for root, report in reports.items()} == expected
    assert all(report.exceptions == 0 for report in reports.values())


ROLE_SCOPE_REFUSED: list[Any] = [
    pytest.param(
        expressing(PERMANENT, GROUP_LIST, "principal_id", const(JOB_ID)),
        [
            (PERMANENT, SCOPE_RULE, GROUP_LIST, "its principal ID does not come from"),
            (PERMANENT, RULE, GROUP_LIST, BEYOND),
        ],
        id="group-list-principal-a-literal-id",
    ),
    pytest.param(
        expressing(PERMANENT, GROUP_LIST, "principal_id", refs("var.lab_stop_principal_id")),
        [
            (PERMANENT, SCOPE_RULE, GROUP_LIST, "its principal ID does not come from"),
            (PERMANENT, RULE, GROUP_LIST, BEYOND),
        ],
        id="group-list-principal-a-variable",
    ),
    pytest.param(
        expressing(LAB, READS_ENV, "principal_id", refs("local.job_principal_id")),
        [
            (LAB, SCOPE_RULE, READS_ENV, "its principal ID does not come from"),
            (LAB, RULE, READS_ENV, BEYOND),
        ],
        id="reader-principal-another-local",
    ),
    pytest.param(
        expressing(LAB, READS_ENV, "role_definition_id", refs("var.reader_role_id")),
        [
            (LAB, SCOPE_RULE, READS_ENV, "its role definition does not come from"),
            (LAB, RULE, READS_ENV, BEYOND),
        ],
        id="reader-role-a-variable",
    ),
    pytest.param(
        expressing(LAB, READS_AKS, "role_definition_id", const(DEFINITION_IDS["lab_stop_reader"])),
        [
            (LAB, SCOPE_RULE, READS_AKS, "its role definition does not come from"),
            (LAB, RULE, READS_AKS, BEYOND),
        ],
        id="reader-role-a-literal-id",
    ),
    pytest.param(
        both(
            expressing(LAB, READS_CAE, "role_definition_id", None),
            expressing(LAB, READS_CAE, "role_definition_name", const("Reader")),
            setting(LAB, READS_CAE, role_definition_name="Reader"),
        ),
        [
            (LAB, SCOPE_RULE, READS_CAE, "its role definition does not come from"),
            (LAB, RULE, READS_CAE, BEYOND),
        ],
        id="reader-role-by-name",
    ),
    pytest.param(
        expressing(LAB, READS_ENV, "scope", refs("var.env_group_id")),
        [
            (LAB, SCOPE_RULE, READS_ENV, "its scope does not come from"),
            (LAB, RULE, READS_ENV, BEYOND),
        ],
        id="env-scope-a-variable",
    ),
    pytest.param(
        expressing(LAB, READS_AKS, "scope", refs("local.node_group_id")),
        [
            (LAB, SCOPE_RULE, READS_AKS, "its scope does not come from"),
            (LAB, RULE, READS_AKS, BEYOND),
        ],
        id="aks-scope-another-local",
    ),
    pytest.param(
        expressing(
            LAB,
            READS_AKS,
            "scope",
            refs(
                "azurerm_kubernetes_cluster.lab.oidc_issuer_url", "azurerm_kubernetes_cluster.lab"
            ),
        ),
        [
            (LAB, SCOPE_RULE, READS_AKS, "not a resource's id"),
            (LAB, RULE, READS_AKS, BEYOND),
        ],
        id="aks-scope-an-unknown-attribute-not-id",
    ),
    pytest.param(
        setting(LAB, READS_ENV, scope=group_id("rg-example-other")),
        [(LAB, SCOPE_RULE, READS_ENV, "not the settings file's group lab.groups.env")],
        id="env-scope-a-literal-other-group",
    ),
    pytest.param(
        setting(LAB, READS_AKS, scope=group_id(LAB_GROUPS["aks_nodes"], OTHER_SUBSCRIPTION_ID)),
        [(LAB, SCOPE_RULE, READS_AKS, "in the plan's own subscription")],
        id="aks-scope-in-another-subscription",
    ),
    pytest.param(
        expressing(
            LAB,
            READS_CAE,
            "scope",
            refs(f"{CLIENT_CONFIG}.subscription_id", CLIENT_CONFIG, "local.other_groups.cae"),
        ),
        [
            (LAB, SCOPE_RULE, READS_CAE, "its scope does not come from"),
            (LAB, RULE, READS_CAE, BEYOND),
        ],
        id="cae-scope-another-local",
    ),
    pytest.param(
        unknowing(LAB, READS_CAE, "scope"),
        [(LAB, SCOPE_RULE, READS_CAE, "its scope is not known in the plan")],
        id="cae-scope-not-known",
    ),
    pytest.param(
        setting(LAB, READS_CAE, scope=group_id(LAB_GROUPS["cae"], OTHER_SUBSCRIPTION_ID)),
        [(LAB, SCOPE_RULE, READS_CAE, "in the plan's own subscription")],
        id="cae-scope-in-another-subscription",
    ),
    pytest.param(
        setting(LAB, READS_CAE, scope=ENV_GROUP),
        [(LAB, SCOPE_RULE, READS_CAE, "not the settings file's group lab.groups.cae")],
        id="cae-scope-another-lab-group",
    ),
    pytest.param(
        setting(LAB, READS_ENV, principal_type="User"),
        [(LAB, SCOPE_RULE, READS_ENV, "its principal type is not ServicePrincipal")],
        id="principal-type-user",
    ),
    pytest.param(
        moving(PERMANENT, GROUP_LIST, LAB),
        [
            (LAB, SCOPE_RULE, GROUP_LIST, "it applies only in the permanent root"),
            (LAB, RULE, GROUP_LIST, BEYOND),
        ],
        id="group-list-in-the-lab-plan",
    ),
    pytest.param(
        moving(LAB, READS_ENV, PERMANENT),
        [
            (PERMANENT, SCOPE_RULE, READS_ENV, "it applies only in the lab root"),
            (PERMANENT, RULE, READS_ENV, BEYOND),
        ],
        id="reader-in-the-permanent-plan",
    ),
    pytest.param(
        moving(LAB, READS_ENV, LAB, module="module.extra"),
        [
            (LAB, SCOPE_RULE, f"module.extra.{READS_ENV}", "wider than one resource"),
            (LAB, RULE, f"module.extra.{READS_ENV}", BEYOND),
        ],
        id="reader-inside-a-module",
    ),
    pytest.param(
        moving(LAB, READS_AKS, LAB, index="x"),
        [
            (LAB, SCOPE_RULE, f'{READS_AKS}["x"]', "not a resource's id"),
            (LAB, RULE, f'{READS_AKS}["x"]', BEYOND),
        ],
        id="reader-with-an-index",
    ),
    pytest.param(
        unknowing(PERMANENT, GROUP_LIST, "scope"),
        [(PERMANENT, SCOPE_RULE, GROUP_LIST, "its scope is not a subscription the plan shows")],
        id="group-list-scope-not-known",
    ),
    pytest.param(
        changing(
            lambda pair: pair.data[PERMANENT].update(
                {SUBSCRIPTION_DATA: {"subscription_id": const(OTHER_SUBSCRIPTION_ID)}}
            )
        ),
        [(PERMANENT, SCOPE_RULE, GROUP_LIST, "is not the root's own subscription")],
        id="group-list-data-source-names-another-subscription",
    ),
    pytest.param(
        setting(PERMANENT, GROUP_LIST, role_definition_id=DEFINITION_IDS["lab_stop_reader"]),
        [(PERMANENT, SCOPE_RULE, GROUP_LIST, "its role definition ID in the plan is not that of")],
        id="group-list-definition-id-not-its-own",
    ),
    pytest.param(
        changing(lambda pair: setattr(pair.resource(LAB, READS_ENV), "configured", False)),
        [
            (LAB, SCOPE_RULE, READS_ENV, "the plan holds no configuration for it"),
            (LAB, RULE, READS_ENV, BEYOND),
        ],
        id="reader-without-configuration",
    ),
    pytest.param(
        changing(lambda pair: pair.state[LAB].clear()),
        [(LAB, SCOPE_RULE, READS_CAE, "does not show its own subscription")],
        id="lab-plan-without-its-subscription",
    ),
]


@pytest.mark.parametrize(("mutation", "expected"), ROLE_SCOPE_REFUSED)
def test_req_152_each_refused_form_of_a_row_fails_role_scope(
    plan_check: ModuleType, mutation: Mutation, expected: Expected
) -> None:
    """REQ-152.3, REQ-102.1: a row of the second exception with a literal ID, a variable,
    another local or an attribute other than its own, in another root or at another address,
    or with a scope that is not its own lab group in the plan's own subscription, fails
    role-scope; lab-stop-roles fails it too when it no longer matches the job's rights."""
    pair = sound_pair()
    mutation(pair)

    assert_findings(check(plan_check, pair), expected)


def test_req_152_the_exception_needs_the_settings_files_groups(plan_check: ModuleType) -> None:
    """REQ-152.3, REQ-102.1: checked without the settings file's group names, the three lab
    readers do not pass, and the group list still does."""
    plans = sound_pair(known=True).plans()

    lab = plan_check.check_plan(plans[LAB], root=LAB)
    permanent = plan_check.check_plan(plans[PERMANENT], root=PERMANENT)

    assert [(finding.address, finding.reason.rsplit(": ", 1)[-1]) for finding in lab.findings] == [
        (address, "the check was not given the lab's group names")
        for address in (READS_ENV, READS_AKS, READS_CAE)
    ]
    assert (permanent.findings, permanent.stop_job_exceptions) == ((), 1)


# --- The tightened judgement -------------------------------------------------------------


@pytest.mark.parametrize(
    ("references", "reason"),
    [
        pytest.param(("azurerm_key_vault.lab.id", "azurerm_key_vault.lab"), None, id="an-id"),
        pytest.param(
            (
                'azurerm_key_vault.lab["a"].id',
                'azurerm_key_vault.lab["a"]',
                "azurerm_key_vault.lab",
            ),
            None,
            id="an-instances-id",
        ),
        pytest.param(
            ("data.azurerm_key_vault.shared.id", "data.azurerm_key_vault.shared"),
            None,
            id="a-data-sources-id",
        ),
        pytest.param(
            ("azapi_resource.foundry_project.id", "azapi_resource.foundry_project"),
            None,
            id="a-path-below-an-id",
        ),
        pytest.param(
            ("azurerm_key_vault.lab.vault_uri", "azurerm_key_vault.lab"),
            "comes through azurerm_key_vault.lab.vault_uri, not a resource's id",
            id="another-attribute",
        ),
        pytest.param(
            (NODE_GROUP_ID, "azurerm_kubernetes_cluster.lab"),
            "not a resource's id",
            id="an-attribute-whose-value-is-a-group",
        ),
        pytest.param(("azurerm_key_vault.lab",), "comes through no resource id", id="no-attribute"),
        pytest.param(
            (
                "azurerm_key_vault.lab.id",
                "azurerm_key_vault.lab",
                "azurerm_storage_account.host.name",
                "azurerm_storage_account.host",
            ),
            "comes through azurerm_storage_account.host.name",
            id="an-id-beside-another-attribute",
        ),
        pytest.param(("local.vault_id",), "comes through local", id="a-local"),
        pytest.param(
            ("azurerm_resource_group.lab.id", "azurerm_resource_group.lab"),
            "refers to azurerm_resource_group",
            id="a-resource-groups-id",
        ),
    ],
)
def test_req_102_an_unknown_scope_passes_only_through_a_resources_id(
    plan_check: ModuleType, references: tuple[str, ...], reason: str | None
) -> None:
    """REQ-102.1: a scope unknown in the plan passes only when it comes through a resource's
    ``id``; another attribute, the resource alone, or a local is refused."""
    resource = other_assignment("app_reads_vault", (OPERATOR,), OPERATOR_ID)
    resource.after.pop("scope")
    resource.unknown["scope"] = True
    resource.expressions["scope"] = refs(*references)
    plan = plan_json([resource], data={}, state=None)

    report = plan_check.check_plan(plan, root=LAB, groups=LAB_GROUPS)

    if reason is None:
        assert report.findings == ()
    else:
        [finding] = report.findings
        assert (finding.rule, finding.address) == (SCOPE_RULE, resource.address)
        assert reason in finding.reason


# --- lab-stop-roles ------------------------------------------------------------------------

READER_DEFINITION = "azurerm_role_definition.lab_stop_reader"
CLUSTER_DEFINITION = "azurerm_role_definition.lab_stop_cluster"
HOST_DEFINITION = "azurerm_role_definition.lab_stop_host"
GROUP_LIST_DEFINITION = "azurerm_role_definition.lab_stop_group_list"
LEASE_READER = "azurerm_cosmosdb_sql_role_definition.lab_lease_reader"
LEASE_WRITER = "azurerm_cosmosdb_sql_role_definition.lab_lease_writer"
RUN_WRITER = "azurerm_cosmosdb_sql_role_definition.lab_run_writer"
RUN_READER = "azurerm_cosmosdb_sql_role_definition.lab_run_reader"


def block(**values: list[str]) -> list[dict[str, list[str]]]:
    return [{"not_actions": [], "data_actions": [], "not_data_actions": [], **values}]


LAB_STOP_ROLES_FAILURES: list[Any] = [
    # 1. The job's four control-plane definitions.
    pytest.param(
        setting(
            PERMANENT,
            READER_DEFINITION,
            permissions=block(
                actions=[
                    *DEFINITION_ACTIONS["lab_stop_reader"],
                    "Microsoft.Compute/virtualMachines/start/action",
                ]
            ),
        ),
        [(PERMANENT, RULE, READER_DEFINITION, "grants anything but its list")],
        id="1-a-definition-grants-one-action-more",
    ),
    pytest.param(
        setting(
            PERMANENT,
            CLUSTER_DEFINITION,
            permissions=block(actions=["Microsoft.ContainerService/managedClusters/*"]),
        ),
        [(PERMANENT, RULE, CLUSTER_DEFINITION, "or a wildcard")],
        id="1-a-definition-uses-a-wildcard",
    ),
    pytest.param(
        setting(
            PERMANENT,
            HOST_DEFINITION,
            permissions=block(actions=DEFINITION_ACTIONS["lab_stop_host"], not_actions=[HOST_READ]),
        ),
        [(PERMANENT, RULE, HOST_DEFINITION, "it uses not_actions or a data action")],
        id="1-a-definition-uses-not-actions",
    ),
    pytest.param(
        setting(
            PERMANENT,
            GROUP_LIST_DEFINITION,
            permissions=block(actions=[GROUPS_READ], data_actions=[f"{ITEMS}/read"]),
        ),
        [(PERMANENT, RULE, GROUP_LIST_DEFINITION, "it uses not_actions or a data action")],
        id="1-a-definition-grants-a-data-action",
    ),
    pytest.param(
        setting(PERMANENT, READER_DEFINITION, assignable_scopes=[PERMANENT_GROUP]),
        [(PERMANENT, RULE, READER_DEFINITION, "assignable anywhere but one subscription")],
        id="1-a-definition-assignable-at-a-group",
    ),
    pytest.param(
        setting(
            PERMANENT,
            READER_DEFINITION,
            assignable_scopes=[SUBSCRIPTION, f"/subscriptions/{OTHER_SUBSCRIPTION_ID}"],
        ),
        [(PERMANENT, RULE, READER_DEFINITION, "assignable anywhere but one subscription")],
        id="1-a-definition-assignable-at-two-subscriptions",
    ),
    pytest.param(
        unknowing(PERMANENT, CLUSTER_DEFINITION, "permissions"),
        [(PERMANENT, RULE, CLUSTER_DEFINITION, "does not show exactly one block")],
        id="1-a-definitions-permissions-not-known",
    ),
    pytest.param(
        setting(
            PERMANENT,
            HOST_DEFINITION,
            permissions=[*block(actions=[HOST_READ]), *block(actions=[HOST_READ])],
        ),
        [(PERMANENT, RULE, HOST_DEFINITION, "does not show exactly one block")],
        id="1-a-definition-with-two-blocks",
    ),
    pytest.param(
        setting(PERMANENT, HOST_DEFINITION, permissions=[{"not_actions": []}]),
        [(PERMANENT, RULE, HOST_DEFINITION, "does not show its actions")],
        id="1-a-definition-without-actions",
    ),
    # 2. u3's four Cosmos DB data definitions.
    pytest.param(
        setting(
            PERMANENT,
            LEASE_READER,
            permissions=[{"data_actions": [READ_METADATA, f"{ITEMS}/read", f"{ITEMS}/create"]}],
        ),
        [
            (PERMANENT, RULE, LEASE_READER, "it grants anything but its list"),
            (PERMANENT, RULE, READS_LEASE, WRITES),
        ],
        id="2-the-lease-reader-may-create",
    ),
    pytest.param(
        setting(
            PERMANENT,
            RUN_WRITER,
            permissions=[{"data_actions": [*DATA_ROLES["lab_run_writer"][2], f"{ITEMS}/replace"]}],
        ),
        [(PERMANENT, RULE, RUN_WRITER, "it grants anything but its list")],
        id="2-the-run-writer-may-replace",
    ),
    pytest.param(
        setting(
            PERMANENT,
            RUN_READER,
            permissions=[{"data_actions": [READ_METADATA, f"{ITEMS}/read", EXECUTE_QUERY]}],
        ),
        [(PERMANENT, RULE, RUN_READER, "it grants anything but its list")],
        id="2-the-run-reader-without-the-change-feed-cannot-query-through-the-sdk",
    ),
    pytest.param(
        setting(PERMANENT, LEASE_WRITER, assignable_scopes=[ACCOUNT]),
        [(PERMANENT, RULE, LEASE_WRITER, "not assignable at its one container, lab-lease")],
        id="2-the-lease-writer-assignable-at-the-account",
    ),
    pytest.param(
        setting(PERMANENT, RUN_READER, assignable_scopes=[container_scope("incidents")]),
        [(PERMANENT, RULE, RUN_READER, "not assignable at its one container, lab-stop-runs")],
        id="2-the-run-reader-assignable-at-another-container",
    ),
    pytest.param(
        setting(
            PERMANENT,
            LEASE_READER,
            assignable_scopes=[container_scope("lab_lease"), container_scope("lab_stop_runs")],
        ),
        [(PERMANENT, RULE, LEASE_READER, "not assignable at its one container")],
        id="2-the-lease-reader-assignable-at-two-containers",
    ),
    pytest.param(
        unknowing(PERMANENT, LEASE_READER, "permissions"),
        [
            (PERMANENT, RULE, LEASE_READER, "does not show exactly one block"),
            (PERMANENT, RULE, READS_LEASE, WRITES),
        ],
        id="2-the-lease-readers-permissions-not-known",
    ),
    pytest.param(
        both(
            setting(PERMANENT, LEASE_WRITER, assignable_scopes=[None]),
            changing(
                lambda pair: pair.resource(PERMANENT, LEASE_WRITER).unknown.update(
                    {"assignable_scopes": [True]}
                )
            ),
            expressing(
                PERMANENT, LEASE_WRITER, "assignable_scopes", refs(*container_refs("lab_stop_runs"))
            ),
        ),
        [(PERMANENT, RULE, LEASE_WRITER, "not assignable at its one container, lab-lease")],
        id="2-the-lease-writers-unknown-scope-names-another-container",
    ),
    # 3. The job's identity holds nothing beyond its twelve.
    pytest.param(
        adding(
            PERMANENT,
            other_assignment(
                "function_reads_vault",
                ("module.function_app", "each.key"),
                None,
                index="labstop",
                for_each=("local.function_apps",),
            ),
        ),
        [(PERMANENT, RULE, f'{ASSIGNMENT}.function_reads_vault["labstop"]', BEYOND)],
        id="3-an-extra-role-through-the-per-app-loop",
    ),
    pytest.param(
        adding(
            PERMANENT,
            other_assignment(
                "host_queues",
                (f"{MODULE_IDENTITY}.principal_id", MODULE_IDENTITY),
                None,
                module=JOB_MODULE,
            ),
        ),
        [(PERMANENT, RULE, f"{JOB_MODULE}.{ASSIGNMENT}.host_queues", BEYOND)],
        id="3-an-extra-role-inside-the-module",
    ),
    pytest.param(
        adding(
            PERMANENT,
            other_assignment(
                "app_reads_vault",
                (
                    "azurerm_function_app_flex_consumption.this.identity[0].principal_id",
                    "azurerm_function_app_flex_consumption.this.identity[0]",
                    "azurerm_function_app_flex_consumption.this.identity",
                    "azurerm_function_app_flex_consumption.this",
                ),
                None,
                module=JOB_MODULE,
            ),
        ),
        [(PERMANENT, RULE, f"{JOB_MODULE}.{ASSIGNMENT}.app_reads_vault", BEYOND)],
        id="3-another-identity-inside-the-jobs-module",
    ),
    pytest.param(
        adding(LAB, other_assignment("lab_stop_reads_vault", ("local.job_principal_id",), JOB_ID)),
        [(LAB, RULE, f"{ASSIGNMENT}.lab_stop_reads_vault", BEYOND)],
        id="3-the-jobs-principal-through-another-local",
    ),
    pytest.param(
        adding(LAB, other_assignment("lab_stop_reads_vault", (), JOB_ID)),
        [(LAB, RULE, f"{ASSIGNMENT}.lab_stop_reads_vault", BEYOND)],
        id="3-the-jobs-id-copied-as-a-literal",
    ),
    pytest.param(
        adding(PERMANENT, other_assignment("stop_job_reads_vault", ("var.stop_job_id",), JOB_ID)),
        [(PERMANENT, RULE, f"{ASSIGNMENT}.stop_job_reads_vault", BEYOND)],
        id="3-the-jobs-id-through-a-variable",
    ),
    pytest.param(
        both(
            expressing(
                PERMANENT, TELEMETRY, "role_definition_name", const("Monitoring Contributor")
            ),
            setting(PERMANENT, TELEMETRY, role_definition_name="Monitoring Contributor"),
        ),
        [(PERMANENT, RULE, TELEMETRY, "its role is not the built-in Monitoring Metrics Publisher")],
        id="3-the-telemetry-row-with-another-role",
    ),
    pytest.param(
        expressing(
            LAB,
            DEALLOCATES_HOST,
            "role_definition_id",
            refs("local.permanent.lab_stop_cluster_role_id", "local.permanent"),
        ),
        [(LAB, RULE, DEALLOCATES_HOST, "does not come from local.permanent.lab_stop_host_role_id")],
        id="3-a-lab-row-with-another-rows-role",
    ),
    pytest.param(
        setting(LAB, READS_ENV, principal_id=PIPELINE_ID),
        [(LAB, RULE, READS_ENV, "its principal ID in the plan is not the stop job's")],
        id="3-a-lab-rows-principal-not-the-jobs-in-the-permanent-plan",
    ),
    pytest.param(
        setting(LAB, STOPS_CLUSTER, role_definition_id=DEFINITION_IDS["lab_stop_host"]),
        [(LAB, RULE, STOPS_CLUSTER, f"not that of {CLUSTER_DEFINITION} in the permanent plan")],
        id="3-a-lab-rows-definition-id-not-the-permanent-plans",
    ),
    pytest.param(
        both(
            expressing(LAB, READS_ENV, "principal_id", refs(OPERATOR)),
            setting(LAB, READS_ENV, principal_id=OPERATOR_ID),
        ),
        [
            (LAB, SCOPE_RULE, READS_ENV, "its principal ID does not come from"),
            (LAB, RULE, READS_ENV, "its principal is not the job's"),
        ],
        id="3-a-jobs-address-held-by-another-principal",
    ),
    pytest.param(
        adding(PERMANENT, job_data_assignment("lab_stop_writes_lease", "lab_lease_writer")),
        [
            (PERMANENT, RULE, f"{DATA_ASSIGNMENT}.lab_stop_writes_lease", BEYOND_DATA),
            (PERMANENT, RULE, f"{DATA_ASSIGNMENT}.lab_stop_writes_lease", WRITES),
        ],
        id="3-the-job-holds-the-lease-writer",
    ),
    pytest.param(
        adding(PERMANENT, job_data_assignment("lab_stop_reads_lease_again", "lab_lease_reader")),
        [(PERMANENT, RULE, f"{DATA_ASSIGNMENT}.lab_stop_reads_lease_again", BEYOND_DATA)],
        id="3-the-job-holds-a-data-role-twice",
    ),
    pytest.param(
        both(
            expressing(PERMANENT, READS_LEASE, "scope", refs(*container_refs("lab_stop_runs"))),
            setting(PERMANENT, READS_LEASE, scope=container_scope("lab_stop_runs")),
        ),
        [(PERMANENT, RULE, READS_LEASE, BEYOND_DATA)],
        id="3-the-jobs-lease-reader-on-another-container",
    ),
    pytest.param(
        adding(
            LAB,
            data_assignment(
                "lab_stop_reads_lease", "lab_lease_reader", (JOB_IN_LAB, "local.permanent"), JOB_ID
            ),
        ),
        [
            (LAB, RULE, READS_LEASE, BEYOND_DATA),
            (LAB, RULE, READS_LEASE, WRITES),
        ],
        id="3-a-jobs-data-role-in-the-lab-plan",
    ),
    # 4. Data roles sit at one container.
    pytest.param(
        setting(PERMANENT, READS_RUNS, scope=ACCOUNT),
        [(PERMANENT, RULE, READS_RUNS, NOT_A_CONTAINER)],
        id="4-a-data-role-at-the-account",
    ),
    pytest.param(
        setting(PERMANENT, READS_RUNS, scope=f"{ACCOUNT}/dbs/sre"),
        [(PERMANENT, RULE, READS_RUNS, NOT_A_CONTAINER)],
        id="4-a-data-role-at-the-database",
    ),
    pytest.param(
        both(
            unknowing(PERMANENT, READS_RUNS, "scope"),
            expressing(
                PERMANENT,
                READS_RUNS,
                "scope",
                refs("azurerm_cosmosdb_account.ledger.id", "azurerm_cosmosdb_account.ledger"),
            ),
        ),
        [(PERMANENT, RULE, READS_RUNS, NOT_A_CONTAINER)],
        id="4-an-unknown-data-scope-naming-no-container",
    ),
    pytest.param(
        setting(PERMANENT, PIPELINE_LEDGER, scope=ACCOUNT),
        [
            (PERMANENT, RULE, PIPELINE_LEDGER, NOT_A_CONTAINER),
            (PERMANENT, RULE, PIPELINE_LEDGER, WRITES),
        ],
        id="4-a-writer-at-the-account-reaches-the-lease",
    ),
    # 5. Only you write the lease (REQ-131.8).
    pytest.param(
        adding(
            PERMANENT,
            data_assignment(
                "pipeline_writes_lease",
                "lab_lease_writer",
                (PIPELINE_PRINCIPAL, PIPELINE_MODULE),
                PIPELINE_ID,
            ),
        ),
        [(PERMANENT, RULE, f"{DATA_ASSIGNMENT}.pipeline_writes_lease", WRITES)],
        id="5-another-app-holds-the-lease-writer",
    ),
    pytest.param(
        expressing(PERMANENT, WRITES_LEASE, "principal_id", refs("var.lease_writer_id")),
        [(PERMANENT, RULE, WRITES_LEASE, WRITES)],
        id="5-the-lease-writer-through-another-variable",
    ),
    pytest.param(
        adding(
            PERMANENT,
            Res(
                DATA_ASSIGNMENT,
                "pipeline_role_on_lease",
                {"scope": container_scope("lab_lease"), "principal_id": PIPELINE_ID},
                {
                    "scope": refs(*container_refs("lab_lease")),
                    "principal_id": refs(PIPELINE_PRINCIPAL, PIPELINE_MODULE),
                    "role_definition_id": refs("var.lease_role_id"),
                },
            ),
        ),
        [(PERMANENT, RULE, f"{DATA_ASSIGNMENT}.pipeline_role_on_lease", WRITES)],
        id="5-a-role-the-plan-cannot-read-on-the-lease",
    ),
    pytest.param(
        both(
            expressing(PERMANENT, PIPELINE_LEDGER, "role_definition_id", refs("")),
            expressing(PERMANENT, PIPELINE_LEDGER, "scope", refs(*container_refs("lab_lease"))),
            setting(PERMANENT, PIPELINE_LEDGER, scope=container_scope("lab_lease")),
        ),
        [(PERMANENT, RULE, PIPELINE_LEDGER, WRITES)],
        id="5-a-blank-role-reference-on-the-lease",
    ),
    pytest.param(
        adding(
            PERMANENT,
            Res(
                DATA_ASSIGNMENT,
                "pipeline_contributes_to_lease",
                {
                    "scope": container_scope("lab_lease"),
                    "principal_id": PIPELINE_ID,
                    "role_definition_id": (
                        f"{ACCOUNT}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"
                    ),
                },
                {
                    "scope": refs(*container_refs("lab_lease")),
                    "principal_id": refs(PIPELINE_PRINCIPAL, PIPELINE_MODULE),
                },
            ),
        ),
        [(PERMANENT, RULE, f"{DATA_ASSIGNMENT}.pipeline_contributes_to_lease", WRITES)],
        id="5-the-built-in-contributor-on-the-lease",
    ),
    pytest.param(
        both(
            unknowing(PERMANENT, PIPELINE_LEDGER, "scope"),
            expressing(PERMANENT, PIPELINE_LEDGER, "scope", refs(*container_refs("unplanned"))),
        ),
        [(PERMANENT, RULE, PIPELINE_LEDGER, WRITES)],
        id="5-a-writer-on-a-container-the-plan-does-not-name",
    ),
    # 6. The permanent root's four outputs.
    pytest.param(
        changing_output("lab_stop_principal_id", PIPELINE_PRINCIPAL),
        [(PERMANENT, RULE, "output.lab_stop_principal_id", f"does not refer to {JOB_PRINCIPAL}")],
        id="6-the-principal-output-names-another-app",
    ),
    pytest.param(
        changing_output(
            "lab_stop_reader_role_id", f"{CLUSTER_DEFINITION}.role_definition_resource_id"
        ),
        [(PERMANENT, RULE, "output.lab_stop_reader_role_id", "does not refer to")],
        id="6-the-reader-output-names-the-cluster-role",
    ),
    pytest.param(
        changing_output("lab_stop_host_role_id", None),
        [(PERMANENT, RULE, "output.lab_stop_host_role_id", "it is missing")],
        id="6-an-output-the-lab-reads-is-missing",
    ),
    # The azapi role assignments, which escape attribution.
    pytest.param(
        adding(
            LAB,
            Res(
                "azapi_resource",
                "vault_reader",
                {"type": "Microsoft.Authorization/roleAssignments@2022-04-01", "parent_id": VAULT},
            ),
        ),
        [(LAB, RULE, "azapi_resource.vault_reader", "made through azapi_resource")],
        id="azapi-role-assignment",
    ),
    pytest.param(
        adding(
            PERMANENT,
            Res(
                "azapi_resource",
                "lease_writer",
                {
                    "type": "Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15",
                    "parent_id": ACCOUNT,
                },
            ),
        ),
        [(PERMANENT, RULE, "azapi_resource.lease_writer", "made through azapi_resource")],
        id="azapi-cosmos-role-assignment",
    ),
    pytest.param(
        adding(LAB, Res("azapi_resource", "unknown", {"parent_id": VAULT}, unknown={"type": True})),
        [(LAB, RULE, "azapi_resource.unknown", "its Azure type is not known in the plan")],
        id="azapi-resource-of-a-type-not-known",
    ),
]


@pytest.mark.parametrize(("mutation", "expected"), LAB_STOP_ROLES_FAILURES)
def test_req_152_each_lab_stop_roles_failure_is_found(
    plan_check: ModuleType, mutation: Mutation, expected: Expected
) -> None:
    """REQ-152.3, REQ-131.8: lab-stop-roles fails on a definition that grants more than its
    list, a role beyond the job's twelve (through u1's per-app loop, inside the module, through
    another local, as a literal ID), a data role wider than one container, a writer on the lease
    other than your sign-in, an output that names something else, and an azapi assignment."""
    pair = sound_pair()
    mutation(pair)

    assert_findings(check(plan_check, pair), expected)


UNATTRIBUTABLE: list[Any] = [
    pytest.param(
        LAB,
        other_assignment("someone_reads_vault", ("local.someone_principal_id",), None),
        id="a-local-not-known-yet",
    ),
    pytest.param(
        PERMANENT,
        other_assignment(
            "app_reads_vault", ("module.function_app", "local.app_key"), None, index="labstop"
        ),
        id="a-module-index-through-a-local",
    ),
    pytest.param(
        PERMANENT,
        other_assignment("app_reads_vault", ("module.function_app",), None),
        id="a-module-without-its-index",
    ),
    pytest.param(
        LAB, other_assignment("someone_reads_vault", (), OPERATOR_ID), id="another-literal-id"
    ),
    pytest.param(
        LAB,
        Res(
            ASSIGNMENT,
            "unconfigured",
            {"scope": VAULT, "principal_id": OPERATOR_ID},
            configured=False,
        ),
        id="no-configuration",
    ),
    pytest.param(
        PERMANENT,
        other_assignment(
            "loop_reads_vault",
            ("module.function_app", "each.key"),
            None,
            index="labstop",
            for_each=("local.other_apps",),
        ),
        id="a-loop-over-something-else",
    ),
    pytest.param(
        PERMANENT,
        other_assignment(
            "loop_reads_vault",
            ("module.function_app", "each.key"),
            None,
            index="extra",
            for_each=("local.function_apps",),
        ),
        id="a-loop-key-that-is-no-app",
    ),
    pytest.param(
        LAB,
        other_assignment(
            "shared_reads_vault",
            (
                "data.azurerm_user_assigned_identity.shared.principal_id",
                "data.azurerm_user_assigned_identity.shared",
            ),
            None,
        ),
        id="a-data-sources-identity-not-known",
    ),
    pytest.param(
        LAB,
        other_assignment("agent_reads_vault", ("module.agent.principal_id", "module.agent"), None),
        id="another-modules-output",
    ),
    pytest.param(
        LAB,
        other_assignment("pair_reads_vault", ("var.first_id", "var.second_id"), OPERATOR_ID),
        id="two-variables",
    ),
    pytest.param(
        LAB,
        other_assignment(
            "rancher_client_reads_vault",
            (
                "azurerm_user_assigned_identity.rancher_host.client_id",
                "azurerm_user_assigned_identity.rancher_host",
            ),
            None,
        ),
        id="an-identitys-attribute-that-is-no-principal",
    ),
    pytest.param(LAB, other_assignment("each_reads_vault", ("each.value",), None), id="each-value"),
    pytest.param(LAB, other_assignment("blank_reads_vault", ("",), None), id="a-blank-reference"),
    pytest.param(
        PERMANENT,
        data_assignment("someone_reads_runs", "lab_run_reader", ("local.someone_id",), None),
        id="a-data-role-through-a-local",
    ),
]


@pytest.mark.parametrize(("root", "resource"), UNATTRIBUTABLE)
def test_req_152_an_assignment_that_cannot_be_attributed_fails(
    plan_check: ModuleType, root: str, resource: Res
) -> None:
    """REQ-152.3: an assignment whose principal is neither the job's nor another principal's
    by the rule's forms fails lab-stop-roles, and the finding names its address."""
    pair = sound_pair()
    adding(root, resource)(pair)

    assert_findings(check(plan_check, pair), [(root, RULE, resource.address, UNATTRIBUTED)])


ATTRIBUTED_TO_ANOTHER: list[Any] = [
    pytest.param(
        PERMANENT,
        other_assignment("pipeline_reads_vault", (PIPELINE_PRINCIPAL, PIPELINE_MODULE), None),
        id="another-constant-key",
    ),
    pytest.param(
        PERMANENT,
        other_assignment(
            "function_reads_vault",
            ("module.function_app", "each.key"),
            None,
            index="pipeline",
            for_each=("local.function_apps",),
        ),
        id="another-instance-of-the-per-app-loop",
    ),
    pytest.param(
        PERMANENT,
        other_assignment(
            "host_queues",
            (f"{MODULE_IDENTITY}.principal_id", MODULE_IDENTITY),
            None,
            module=PIPELINE_MODULE,
        ),
        id="another-apps-module-identity",
    ),
    pytest.param(
        PERMANENT,
        other_assignment(
            "module_reads_vault",
            (f"{MODULE_IDENTITY}.principal_id", MODULE_IDENTITY),
            None,
        ),
        id="a-root-identity-named-like-the-modules",
    ),
    pytest.param(
        LAB, other_assignment("operator_reads_vault", (OPERATOR,), OPERATOR_ID), id="a-variable"
    ),
    pytest.param(
        LAB,
        other_assignment(
            "agent_reads_vault",
            (
                "azapi_resource.foundry_project.identity[0].principal_id",
                "azapi_resource.foundry_project.identity[0]",
                "azapi_resource.foundry_project.identity",
                "azapi_resource.foundry_project",
            ),
            None,
        ),
        id="a-resources-system-identity",
    ),
    pytest.param(
        LAB,
        other_assignment(
            "kubelet_reads_vault",
            (
                "azurerm_kubernetes_cluster.lab.kubelet_identity[0].object_id",
                "azurerm_kubernetes_cluster.lab.kubelet_identity[0]",
                "azurerm_kubernetes_cluster.lab.kubelet_identity",
                "azurerm_kubernetes_cluster.lab",
            ),
            None,
        ),
        id="a-kubelet-identity",
    ),
    pytest.param(
        LAB,
        other_assignment(
            "shared_reads_vault",
            (
                "data.azurerm_user_assigned_identity.shared.principal_id",
                "data.azurerm_user_assigned_identity.shared",
            ),
            OPERATOR_ID,
        ),
        id="a-data-sources-identity-known",
    ),
    pytest.param(
        PERMANENT,
        Res(
            DATA_ASSIGNMENT,
            "pipeline_reads_lease",
            {
                "scope": container_scope("lab_lease"),
                "principal_id": PIPELINE_ID,
                "role_definition_id": (
                    f"{ACCOUNT}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000001"
                ),
            },
            {
                "scope": refs(*container_refs("lab_lease")),
                "principal_id": refs(PIPELINE_PRINCIPAL, PIPELINE_MODULE),
            },
        ),
        id="the-built-in-reader-on-the-lease",
    ),
    pytest.param(
        PERMANENT,
        data_assignment(
            "pipeline_reads_runs_by_id",
            "lab_run_reader",
            (PIPELINE_PRINCIPAL, PIPELINE_MODULE),
            PIPELINE_ID,
        ),
        id="another-apps-reader-on-the-runs",
    ),
]


@pytest.mark.parametrize(("root", "resource"), ATTRIBUTED_TO_ANOTHER)
def test_req_152_another_principals_assignment_passes(
    plan_check: ModuleType, root: str, resource: Res
) -> None:
    """REQ-152.3, REQ-131.8: an assignment of another constant key, another loop instance,
    another module's identity, a variable or another resource's identity is another principal's
    and passes; so does a role that only reads the lease."""
    pair = sound_pair()
    adding(root, resource)(pair)

    assert found(check(plan_check, pair)) == []


@pytest.mark.parametrize(
    "mutation",
    [
        pytest.param(
            both(
                *(changing_output(name, None) for name in permanent_outputs()),
                *(dropping(LAB, address) for address in LAB_JOB_ROWS),
            ),
            id="outputs-missing-before-the-lab-reads-them",
        ),
        pytest.param(
            both(
                setting(PERMANENT, LEASE_WRITER, assignable_scopes=[None]),
                changing(
                    lambda pair: pair.resource(PERMANENT, LEASE_WRITER).unknown.update(
                        {"assignable_scopes": [True]}
                    )
                ),
            ),
            id="a-data-definitions-scope-not-known-yet",
        ),
        pytest.param(
            both(
                unknowing(PERMANENT, PIPELINE_LEDGER, "scope"),
                unknowing(PERMANENT, READS_LEASE, "scope"),
            ),
            id="data-scopes-not-known-yet",
        ),
        pytest.param(
            changing(lambda pair: pair.state[PERMANENT].clear()),
            id="the-jobs-id-read-from-its-planned-identity",
        ),
        pytest.param(
            adding(
                PERMANENT,
                Res("azapi_resource", "project", {"type": "Microsoft.Foundry/projects@2025-06-01"}),
            ),
            id="an-azapi-resource-of-another-type",
        ),
        pytest.param(dropping(PERMANENT, READER_DEFINITION), id="a-definition-not-planned-yet"),
    ],
)
def test_req_152_these_changes_still_pass(plan_check: ModuleType, mutation: Mutation) -> None:
    """REQ-152.3: outputs that no lab assignment reads yet, scopes not known yet, the job's ID
    read from its planned identity, and other azapi types do not fail lab-stop-roles."""
    pair = sound_pair()
    mutation(pair)

    assert found(check(plan_check, pair)) == []


def test_req_152_a_lab_plan_without_the_permanent_plan_fails(plan_check: ModuleType) -> None:
    """REQ-152.3: a lab plan that holds the job's assignments, checked without the permanent
    plan beside it, fails once for each of them; one that holds none of them passes alone."""
    pair = sound_pair()
    alone = {LAB: pair.plans()[LAB]}

    reports = plan_check.check_plans(alone, LAB_GROUPS)

    beside = "the permanent plan is not beside the lab plan"
    assert_findings(reports, [(LAB, RULE, address, beside) for address in LAB_JOB_ROWS])

    for address in LAB_JOB_ROWS:
        dropping(LAB, address)(pair)
    assert found(plan_check.check_plans({LAB: pair.plans()[LAB]}, LAB_GROUPS)) == []


# --- What the job log shows ------------------------------------------------------------------


def write_plans(tmp_path: Path, pair: Pair) -> list[str]:
    paths = []
    for root, plan in pair.plans().items():
        path = tmp_path / f"{root}.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        paths.append(str(path))
    return paths


def counts(plan_check: ModuleType, pair: Pair, root: str) -> str:
    add, change, destroy = plan_check.count_changes(pair.plans()[root])
    return f"{root}: {add} to add, {change} to change, {destroy} to destroy."


def test_req_103_the_log_names_rules_and_counts_but_no_value(
    plan_check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-103.5, REQ-152.3: run as the workflow runs it, on both plans at once, the check prints
    one line per rule per root in its order, with a line for the job's exception, and no
    address, scope, group name or ID."""
    pair = sound_pair(known=True)

    status = plan_check.main(["--settings", str(SETTINGS), *write_plans(tmp_path, pair)])

    output = capsys.readouterr().out
    assert status == 0
    note = "of the stop job's assignments passed through its exception (REQ-152.3)"
    assert output.splitlines() == [
        counts(plan_check, pair, LAB),
        "lab: no-nat-gateway: pass",
        "lab: role-scope: pass",
        f"lab: role-scope: 3 {note}",
        "lab: lab-stop-roles: pass",
        counts(plan_check, pair, PERMANENT),
        "permanent: no-nat-gateway: pass",
        "permanent: role-scope: pass",
        f"permanent: role-scope: 1 {note}",
        "permanent: lab-stop-roles: pass",
    ]
    for value in (SUBSCRIPTION_ID, JOB_ID, OPERATOR_ID, *LAB_GROUPS.values(), "lab_stop_"):
        assert value not in output


def test_req_103_a_failure_names_its_address_and_rule_but_no_value(
    plan_check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-103.5, REQ-152.3: a lab-stop-roles failure exits 1 and its line names the rule and
    the address, and no principal ID, scope or group name."""
    pair = sound_pair(known=True)
    adding(LAB, other_assignment("lab_stop_reads_vault", (), JOB_ID))(pair)

    status = plan_check.main(["--settings", str(SETTINGS), *write_plans(tmp_path, pair)])

    output = capsys.readouterr().out
    assert status == 1
    [line] = [line for line in output.splitlines() if ": FAIL: " in line]
    assert line == (
        f"lab: lab-stop-roles: FAIL: {ASSIGNMENT}.lab_stop_reads_vault: "
        "it gives the stop job's identity a role beyond its twelve"
    )
    for value in (SUBSCRIPTION_ID, JOB_ID, VAULT, *LAB_GROUPS.values()):
        assert value not in output


@pytest.mark.parametrize(
    ("settings", "names", "message"),
    [
        pytest.param(
            None, ["lab", "lab"], "two plan files are named for the root lab", id="one-root-twice"
        ),
        pytest.param(
            '{"lab": {"groups": {"env": "rg"}}}',
            ["lab"],
            "does not name the groups",
            id="groups-missing",
        ),
        pytest.param('{"lab": []}', ["lab"], "does not name the groups", id="lab-not-an-object"),
        pytest.param("{", ["lab"], "is not JSON", id="settings-not-json"),
        pytest.param("", ["lab"], "cannot read the settings file", id="settings-missing"),
    ],
)
def test_req_152_bad_input_is_a_usage_error(
    plan_check: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    settings: str | None,
    names: list[str],
    message: str,
) -> None:
    """REQ-152.3: two plans for one root, or a settings file that cannot be read or names no
    lab groups, exit 2 before any plan is printed."""
    plan = json.dumps(sound_pair().plans()[LAB])
    paths = []
    for number, name in enumerate(names):
        folder = tmp_path / str(number)
        folder.mkdir()
        (folder / f"{name}.json").write_text(plan, encoding="utf-8")
        paths.append(str(folder / f"{name}.json"))
    settings_path = SETTINGS if settings is None else tmp_path / "settings.json"
    if settings:
        settings_path.write_text(settings, encoding="utf-8")

    status = plan_check.main(["--settings", str(settings_path), *paths])

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert message in captured.err


def test_req_152_the_settings_file_is_found_beside_the_script(plan_check: ModuleType) -> None:
    """REQ-152.3: with no --settings, the check reads infra/azure/lab-operations.json of the
    checkout it runs from, found from its own place in it."""
    assert plan_check.SETTINGS_FILE.parts[-3:] == ("infra", "azure", "lab-operations.json")
    assert plan_check.SETTINGS_FILE.parents[2] == Path(plan_check.__file__).resolve().parents[2]
    groups = {key: LAB_GROUPS[key] for key in ("env", "aks_nodes", "cae")}
    assert plan_check.load_groups(SETTINGS) == groups
