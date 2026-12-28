"""Tests for the role-scope rule's one exception in tools/ci/check_plan.py (plan Step 23).

The coding agent's read-only assignment sits at the subscription by design
(REQ-013.2). The role-scope rule (REQ-102.1) refuses every other assignment that
wide, and accepts this one only when every condition of ``cicd-pipeline.md``
section 5 holds. Each refused case below breaks one condition and keeps the rest.

The plans are built here in the shape ``terraform show -json`` gives a plan
(format 1.2), checked against a local plan of the same shape: an unknown value
is left out of ``change.after`` and marked ``true`` in ``change.after_unknown``,
and ``configuration.root_module`` lists each resource's ``expressions`` with
their ``references``. Every ID is made up; the principal ID is CI's placeholder.
"""

import importlib.util
import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "ci" / "check_plan.py"

SUBSCRIPTION = "/subscriptions/00000000-0000-0000-0000-000000000000"
OTHER_SUBSCRIPTION = "/subscriptions/11111111-1111-1111-1111-111111111111"
GROUP = f"{SUBSCRIPTION}/resourceGroups/rg-example"
MANAGEMENT_GROUP = "/providers/Microsoft.Management/managementGroups/mg-example"
ROLE_DEFINITIONS = f"{SUBSCRIPTION}/providers/Microsoft.Authorization/roleDefinitions"
DEFINITION_ID = f"{ROLE_DEFINITIONS}/22222222-2222-2222-2222-222222222222"
OTHER_DEFINITION_ID = f"{ROLE_DEFINITIONS}/33333333-3333-3333-3333-333333333333"
PLACEHOLDER_OBJECT_ID = "00000000-0000-0000-0000-000000000000"

ASSIGNMENT = "azurerm_role_assignment.coding_agent_read_only"
DEFINITION = "azurerm_role_definition.coding_agent_read_only"
SUBSCRIPTION_DATA = "data.azurerm_subscription.current"
NOT_ACTIONS = (
    "Microsoft.Storage/storageAccounts/listKeys/action",
    "Microsoft.ContainerService/managedClusters/listClusterUserCredential/action",
)
EXCEPTION_LINE = (
    "permanent: role-scope: the coding agent's read-only assignment at the subscription "
    "passed through its exception (REQ-013.2)"
)


@pytest.fixture(scope="module")
def plan_check() -> ModuleType:
    """tools/ci/check_plan.py, loaded from its path under a name of this file's own."""
    spec = importlib.util.spec_from_file_location("u2_check_plan", SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class RolePlan:
    """The parts of a plan of the coding agent's role that the cases vary, one at a time.

    The defaults are the accepted case on the first plan, before the role definition
    exists, so both role definition IDs are unknown. ``None`` for ``scope``,
    ``actions`` or ``assignable_scopes`` leaves that value out of the plan;
    ``definition_actions=None`` leaves the role definition out of the plan.
    """

    address: str = ASSIGNMENT
    configured: bool = True
    scope: str | None = SUBSCRIPTION
    scope_references: tuple[str, ...] = (f"{SUBSCRIPTION_DATA}.id", SUBSCRIPTION_DATA)
    subscription_arguments: tuple[str, ...] = ()
    definition_references: tuple[str, ...] = (
        f"{DEFINITION}.role_definition_resource_id",
        DEFINITION,
    )
    role_name: str | None = None
    planned_definition_id: str | None = None
    assigned_definition_id: str | None = None
    principal_type: str = "User"
    principal_references: tuple[str, ...] = ("var.coding_agent_object_id",)
    actions: tuple[str, ...] | None = ("*/read",)
    data_actions: tuple[str, ...] = ()
    permissions_known: bool = True
    assignable_scopes: tuple[str, ...] | None = (SUBSCRIPTION,)
    definition_actions: tuple[str, ...] | None = ("create",)
    assignment_actions: tuple[str, ...] = ("create",)


LATER_PLAN = RolePlan(
    planned_definition_id=DEFINITION_ID,
    assigned_definition_id=DEFINITION_ID.lower(),
    definition_actions=("no-op",),
    assignment_actions=("delete", "create"),
)
"""A plan after the first apply: both IDs known, and CI's placeholder principal ID
forces the assignment's replacement, as it does for every assignment to you."""


def _expression(references: tuple[str, ...], constant: object) -> dict[str, Any]:
    """A configured value: its references, or its constant when it refers to nothing."""
    return {"references": list(references)} if references else {"constant_value": constant}


def _permissions(parts: RolePlan) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The role definition's permission block, and its marks of unknown values."""
    block: dict[str, Any] = {
        "not_actions": list(NOT_ACTIONS),
        "data_actions": list(parts.data_actions),
        "not_data_actions": [],
    }
    marks: dict[str, Any] = {"not_actions": [False] * len(NOT_ACTIONS)}
    if parts.actions is not None:
        block["actions"] = list(parts.actions)
        marks["actions"] = [False] * len(parts.actions)
    return [block], [marks]


def _definition_change(parts: RolePlan) -> dict[str, Any] | None:
    """The plan's change of the role definition, or None when the plan has none."""
    if parts.definition_actions is None:
        return None
    after: dict[str, Any] = {
        "name": "sre-lab-coding-agent-read-only",
        "scope": SUBSCRIPTION,
        "description": "Made-up description.",
    }
    unknown: dict[str, Any] = {"id": True, "role_definition_id": True}
    permissions, marks = _permissions(parts)
    if parts.permissions_known:
        after["permissions"], unknown["permissions"] = permissions, marks
    else:
        unknown["permissions"] = True
    if parts.assignable_scopes is None:
        unknown["assignable_scopes"] = True
    else:
        after["assignable_scopes"] = list(parts.assignable_scopes)
    if parts.planned_definition_id is None:
        unknown["role_definition_resource_id"] = True
    else:
        after["role_definition_resource_id"] = parts.planned_definition_id
    change: dict[str, Any] = {
        "actions": list(parts.definition_actions),
        "after": after,
        "after_unknown": unknown,
    }
    if parts.definition_actions == ("delete",):
        change.update(after=None, after_unknown={})
    return {
        "address": DEFINITION,
        "mode": "managed",
        "type": "azurerm_role_definition",
        "name": "coding_agent_read_only",
        "change": change,
    }


def _assignment_change(parts: RolePlan) -> dict[str, Any]:
    """The plan's change of the coding agent's role assignment."""
    after: dict[str, Any] = {
        "principal_id": PLACEHOLDER_OBJECT_ID,
        "principal_type": parts.principal_type,
        "skip_service_principal_aad_check": False,
    }
    unknown: dict[str, Any] = {"id": True, "name": True, "condition_version": True}
    for key, value in (
        ("scope", parts.scope),
        ("role_definition_id", parts.assigned_definition_id),
        ("role_definition_name", parts.role_name),
    ):
        if value is None:
            unknown[key] = True
        else:
            after[key] = value
    entry: dict[str, Any] = {
        "address": parts.address,
        "mode": "managed",
        "type": "azurerm_role_assignment",
        "name": "coding_agent_read_only",
        "change": {
            "actions": list(parts.assignment_actions),
            "after": after,
            "after_unknown": unknown,
        },
    }
    if parts.address.startswith("module."):
        entry["module_address"] = parts.address.split(".azurerm_", 1)[0]
    if parts.address.endswith("]"):
        entry["index"] = 0
    return entry


def _configuration(parts: RolePlan) -> list[dict[str, Any]]:
    """The root module's configured resources: the data source, the definition, the assignment."""
    assignment: dict[str, Any] = {
        "scope": _expression(parts.scope_references, parts.scope),
        "principal_id": _expression(parts.principal_references, PLACEHOLDER_OBJECT_ID),
        "principal_type": {"constant_value": parts.principal_type},
    }
    if parts.definition_references:
        assignment["role_definition_id"] = {"references": list(parts.definition_references)}
    if parts.role_name is not None:
        assignment["role_definition_name"] = {"constant_value": parts.role_name}
    resources: list[dict[str, Any]] = [
        {
            "address": SUBSCRIPTION_DATA,
            "mode": "data",
            "type": "azurerm_subscription",
            "name": "current",
            "expressions": {
                argument: {"references": ["var.other_subscription"]}
                for argument in parts.subscription_arguments
            },
        },
        {
            "address": DEFINITION,
            "mode": "managed",
            "type": "azurerm_role_definition",
            "name": "coding_agent_read_only",
            "expressions": {"scope": {"references": [f"{SUBSCRIPTION_DATA}.id"]}},
        },
    ]
    if parts.configured:
        resources.append(
            {
                "address": ASSIGNMENT,
                "mode": "managed",
                "type": "azurerm_role_assignment",
                "name": "coding_agent_read_only",
                "expressions": assignment,
            }
        )
    return resources


def role_plan(parts: RolePlan, extra: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A plan holding the coding agent's role definition and assignment, and ``extra`` changes."""
    definition = _definition_change(parts)
    changes = [definition] if definition is not None else []
    changes.append(_assignment_change(parts))
    return {
        "format_version": "1.2",
        "resource_changes": changes + (extra or []),
        "configuration": {"root_module": {"resources": _configuration(parts)}},
    }


def findings(report: Any) -> list[tuple[str, str, str]]:
    return [(finding.rule, finding.address, finding.reason) for finding in report.findings]


@pytest.mark.parametrize("parts", [RolePlan(), LATER_PLAN], ids=["first-plan", "later-plan"])
def test_req_013_2_the_coding_agents_assignment_at_the_subscription_passes(
    plan_check: ModuleType, parts: RolePlan
) -> None:
    """REQ-013.2, REQ-102.1: the coding agent's read-only assignment passes role-scope at the
    subscription, before its role definition exists and after, through the one exception."""
    plan = role_plan(parts)

    report = plan_check.check_plan(plan, root="permanent")

    assert report.findings == ()
    assert report.exceptions == 1
    assignment = plan["resource_changes"][-1]
    assert plan_check.check_role_scope(plan, assignment, root="permanent") is None


WIDE = "its scope is wider than one resource"
SCOPE_SHOWN = "its scope is not a subscription the plan shows"
NOT_ITS_DEFINITION = f"its role definition is not {DEFINITION}"
OTHER_DEFINITION_ID_REASON = f"its role definition ID in the plan is not that of {DEFINITION}"
NOT_ONLY_SUBSCRIPTION = "its role definition is not assignable at its subscription alone"

# role-scope: each case breaks one condition of the exception and keeps the others.
ROLE_SCOPE_EXCEPTION_REFUSED: list[tuple[str, RolePlan, str]] = [
    ("scope-resource-group", RolePlan(scope=GROUP), SCOPE_SHOWN),
    ("scope-management-group", RolePlan(scope=MANAGEMENT_GROUP), SCOPE_SHOWN),
    ("scope-below-subscription", RolePlan(scope=f"{SUBSCRIPTION}/"), SCOPE_SHOWN),
    ("scope-unknown", RolePlan(scope=None), SCOPE_SHOWN),
    (
        "scope-from-a-variable",
        RolePlan(scope_references=("var.subscription_scope",)),
        f"its scope does not come from {SUBSCRIPTION_DATA} alone",
    ),
    (
        "scope-from-a-literal",
        RolePlan(scope_references=()),
        f"its scope does not come from {SUBSCRIPTION_DATA} alone",
    ),
    (
        "scope-of-another-subscription",
        RolePlan(subscription_arguments=("subscription_id",)),
        f"{SUBSCRIPTION_DATA} is not the root's own subscription",
    ),
    ("role-by-name", RolePlan(role_name="Owner", definition_references=()), NOT_ITS_DEFINITION),
    (
        "another-role-definition",
        RolePlan(
            definition_references=(
                "azurerm_role_definition.other.role_definition_resource_id",
                "azurerm_role_definition.other",
            )
        ),
        NOT_ITS_DEFINITION,
    ),
    (
        "definition-id-differs",
        replace(LATER_PLAN, assigned_definition_id=OTHER_DEFINITION_ID),
        OTHER_DEFINITION_ID_REASON,
    ),
    (
        "definition-id-known-assignment-id-unknown",
        replace(LATER_PLAN, assigned_definition_id=None),
        OTHER_DEFINITION_ID_REASON,
    ),
    (
        "assignment-id-known-definition-id-unknown",
        replace(LATER_PLAN, planned_definition_id=None),
        OTHER_DEFINITION_ID_REASON,
    ),
    (
        "action-that-writes",
        RolePlan(actions=("*/read", "Microsoft.Storage/storageAccounts/write")),
        "its role definition grants an action that does not end in /read",
    ),
    (
        "every-action",
        RolePlan(actions=("*",)),
        "its role definition grants an action that does not end in /read",
    ),
    (
        "actions-not-shown",
        RolePlan(actions=None),
        "the plan does not show its role definition's actions",
    ),
    (
        "data-action",
        RolePlan(data_actions=("Microsoft.KeyVault/vaults/secrets/getSecret/action",)),
        "its role definition grants data actions",
    ),
    (
        "permissions-unknown",
        RolePlan(permissions_known=False),
        "the plan does not show its role definition's permissions",
    ),
    (
        "second-assignable-scope",
        RolePlan(assignable_scopes=(SUBSCRIPTION, OTHER_SUBSCRIPTION)),
        NOT_ONLY_SUBSCRIPTION,
    ),
    (
        "assignable-at-a-management-group",
        RolePlan(assignable_scopes=(MANAGEMENT_GROUP,)),
        NOT_ONLY_SUBSCRIPTION,
    ),
    ("assignable-scopes-unknown", RolePlan(assignable_scopes=None), NOT_ONLY_SUBSCRIPTION),
    (
        "definition-not-in-plan",
        RolePlan(definition_actions=None),
        f"{DEFINITION} is not in the plan, or the plan deletes it",
    ),
    (
        "definition-deleted",
        RolePlan(definition_actions=("delete",)),
        f"{DEFINITION} is not in the plan, or the plan deletes it",
    ),
    (
        "service-principal",
        RolePlan(principal_type="ServicePrincipal"),
        "its principal type is not User",
    ),
    ("group", RolePlan(principal_type="Group"), "its principal type is not User"),
    (
        "principal-from-another-variable",
        RolePlan(principal_references=("var.operator_object_id",)),
        "its principal ID does not come from var.coding_agent_object_id alone",
    ),
    (
        "principal-written-in",
        RolePlan(principal_references=()),
        "its principal ID does not come from var.coding_agent_object_id alone",
    ),
    ("no-configuration", RolePlan(configured=False), "the plan holds no configuration for it"),
]


@pytest.mark.parametrize(
    ("parts", "why_not"),
    [(parts, why_not) for _, parts, why_not in ROLE_SCOPE_EXCEPTION_REFUSED],
    ids=[case for case, _, _ in ROLE_SCOPE_EXCEPTION_REFUSED],
)
def test_req_102_1_each_broken_condition_refuses_the_exception(
    plan_check: ModuleType, parts: RolePlan, why_not: str
) -> None:
    """REQ-102.1, REQ-013.2: with any one condition of the exception broken, role-scope refuses
    the coding agent's wide assignment and names the condition."""
    report = plan_check.check_plan(role_plan(parts), root="permanent")

    [(rule, address, reason)] = findings(report)
    assert (rule, address) == ("role-scope", ASSIGNMENT)
    assert "wider than one resource, and its exception does not hold: " in reason
    assert reason.endswith(why_not)
    assert report.exceptions == 0


@pytest.mark.parametrize(
    "address",
    [f"module.agent.{ASSIGNMENT}", f"{ASSIGNMENT}[0]"],
    ids=["inside-a-module", "with-an-index"],
)
def test_req_102_1_another_address_gets_no_exception(plan_check: ModuleType, address: str) -> None:
    """REQ-102.1: the exception is for that exact address in the root module; the same
    resource inside a module or with an index is refused as before."""
    report = plan_check.check_plan(role_plan(RolePlan(address=address)), root="permanent")

    assert findings(report) == [("role-scope", address, WIDE)]
    assert report.exceptions == 0


@pytest.mark.parametrize("root", ["lab", ""], ids=["lab-root", "no-root"])
def test_req_102_1_the_same_address_in_another_root_is_refused(
    plan_check: ModuleType, root: str
) -> None:
    """REQ-102.1: the same assignment in a plan of another root, or of no named root, is refused."""
    report = plan_check.check_plan(role_plan(RolePlan()), root=root)

    [(rule, address, reason)] = findings(report)
    assert (rule, address) == ("role-scope", ASSIGNMENT)
    assert reason.endswith("it applies only in the permanent root")


def test_req_102_1_another_wide_assignment_beside_it_is_refused(plan_check: ModuleType) -> None:
    """REQ-102.1: beside the accepted assignment, another one at the subscription to the same
    role and variable, and an azapi assignment of the same name, are refused as before."""
    extra = [
        {
            "address": "azurerm_role_assignment.agent_reader",
            "mode": "managed",
            "type": "azurerm_role_assignment",
            "name": "agent_reader",
            "change": {
                "actions": ["create"],
                "after": {"scope": SUBSCRIPTION, "principal_type": "User"},
            },
        },
        {
            "address": "azapi_resource.coding_agent_read_only",
            "mode": "managed",
            "type": "azapi_resource",
            "name": "coding_agent_read_only",
            "change": {
                "actions": ["create"],
                "after": {
                    "type": "Microsoft.Authorization/roleAssignments@2022-04-01",
                    "parent_id": SUBSCRIPTION,
                },
            },
        },
    ]

    report = plan_check.check_plan(role_plan(RolePlan(), extra), root="permanent")

    assert findings(report) == [
        ("role-scope", "azurerm_role_assignment.agent_reader", WIDE),
        ("role-scope", "azapi_resource.coding_agent_read_only", WIDE),
    ]
    assert report.exceptions == 1


def test_req_152_1_the_log_says_the_exception_passed_without_an_id(
    plan_check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-152.1, REQ-013.2: run on the permanent root's plan file, the check passes and says so
    in one line, with no address, scope or ID; the same plan named for the lab root fails."""
    plan = json.dumps(role_plan(LATER_PLAN))
    permanent = tmp_path / "permanent.json"
    permanent.write_text(plan, encoding="utf-8")
    lab = tmp_path / "lab.json"
    lab.write_text(plan, encoding="utf-8")

    assert plan_check.main([str(permanent)]) == 0
    output = capsys.readouterr().out
    # u3's lab-stop-roles adds a line of its own (tests/u3/test_check_plan_lab_stop.py).
    lines = [line for line in output.splitlines() if ": lab-stop-roles: " not in line]
    assert lines == [
        "permanent: 1 to add, 0 to change, 1 to destroy.",
        "permanent: no-nat-gateway: pass",
        "permanent: role-scope: pass",
        EXCEPTION_LINE,
    ]
    assert "subscriptions" not in output
    assert "0000" not in output

    assert plan_check.main([str(lab)]) == 1
    output = capsys.readouterr().out
    assert (
        f"lab: role-scope: FAIL: {ASSIGNMENT}: its scope is wider than one resource, "
        "and its exception does not hold: it applies only in the permanent root"
    ) in output
    assert "passed through its exception" not in output
