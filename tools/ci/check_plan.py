"""Check a Terraform plan's JSON against two guard rules, and print its change counts.

The ``terraform`` workflow runs this on the output of ``terraform show -json`` for
each planned root (``cicd-pipeline.md``). It prints the change counts and the
result of each rule, and nothing else from the plan: no address, value or ID of a
resource that passes reaches the job log.

The rules:

- ``no-nat-gateway`` (BR8.1): the plan holds no ``azurerm_nat_gateway``.
- ``role-scope`` (REQ-102.1): every Azure role assignment is scoped to a single
  resource. One at a subscription, a resource group, a management group or the
  root is refused. Both ``azurerm_role_assignment`` (its ``scope``) and an
  ``azapi_resource`` of type ``Microsoft.Authorization/roleAssignments`` (its
  ``parent_id``) are read.

A scope that is only known after the apply is judged from the configuration: a
reference straight to a resource passes; a reference to a resource group, a
subscription or a management group is refused; anything else (a variable, a
local, a module output) cannot be judged and is refused too, so that the check
fails closed. Refer to the resource itself in ``scope``.

``role-scope`` has one exception (REQ-013.2; ``cicd-pipeline.md`` of u2,
section 5): the coding agent's read-only assignment,
``azurerm_role_assignment.coding_agent_read_only``, may sit at the subscription.
It passes only when every one of these holds in the plan:

- **Address and root.** Its address is exactly that one, in the root module, and
  the plan is the ``permanent`` root's. The plan JSON does not name its root, so
  the root is the plan file's name: the workflow names each plan after its
  root's folder (``infra/azure/permanent`` gives ``permanent.json``), and that
  name is also the label of every line printed for it.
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

Any other assignment wider than one resource is refused as before. When the
exception holds, one line in the job log says so, without the address.

Resources the plan only deletes are not checked.

Usage:
    python3 tools/ci/check_plan.py PLAN_JSON...

Exit status: 0 when every plan passes, 1 when a rule is broken (each finding is
printed with the resource's address), 2 when an input cannot be read.

Standard library only: the workflow runs it with the runner's own Python.
"""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

NAT_GATEWAY_TYPE: Final = "azurerm_nat_gateway"
ROLE_ASSIGNMENT_TYPE: Final = "azurerm_role_assignment"
AZAPI_RESOURCE_TYPE: Final = "azapi_resource"
AZAPI_ROLE_ASSIGNMENT: Final = "microsoft.authorization/roleassignments"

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

# The one exception to role-scope: the coding agent's read-only assignment (REQ-013.2).
CODING_AGENT_ROOT: Final = "permanent"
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


class InputError(Exception):
    """A plan file cannot be read, or is not the JSON of a Terraform plan."""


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
    """How many assignments role-scope passed through its one exception."""


def load_plan(path: Path) -> dict[str, Any]:
    """Return the plan in ``path`` as a dictionary."""
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise InputError(f"cannot read the plan file {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise InputError(f"{path} is not JSON: {error}") from error
    if not isinstance(plan, dict) or "format_version" not in plan:
        raise InputError(f"{path} is not the output of `terraform show -json` for a plan")
    return plan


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


def _scope_references(plan: dict[str, Any], change: dict[str, Any], key: str) -> list[str] | None:
    """The references in the configured ``key`` of a resource, or None when not found."""
    for resource in _module_resources(plan, change.get("module_address") or ""):
        if resource.get("type") == change.get("type") and resource.get("name") == change.get(
            "name"
        ):
            expression = (resource.get("expressions") or {}).get(key) or {}
            references = expression.get("references")
            return list(references) if isinstance(references, list) else None
    return None


def _reference_type(reference: str) -> str:
    """``azurerm_key_vault`` for ``azurerm_key_vault.main.id`` or its data source."""
    parts = reference.split(".")
    if parts[0] == "data" and len(parts) > 1:
        return parts[1]
    return parts[0]


def _judge_unknown_scope(references: list[str] | None) -> str | None:
    """Return why a scope that is unknown until the apply is refused, or None when it passes."""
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


def _exception_scope(candidate: _Candidate) -> str | None:
    """Its scope is the subscription the root plans in, as the plan shows it."""
    scope = candidate.after.get("scope")
    if not isinstance(scope, str) or SUBSCRIPTION_SCOPE.fullmatch(scope) is None:
        return "its scope is not a subscription the plan shows"
    if not _refers_only_to(_references(candidate.expressions, "scope"), SUBSCRIPTION_ID):
        return f"its scope does not come from {SUBSCRIPTION_DATA_SOURCE} alone"
    source = _root_resource(candidate.plan, "data", "azurerm_subscription", "current")
    if source is None or "subscription_id" in (source.get("expressions") or {}):
        return f"{SUBSCRIPTION_DATA_SOURCE} is not the root's own subscription"
    return None


def _exception_definition_reference(candidate: _Candidate) -> str | None:
    """Its role definition is the coding agent's, by reference and, once known, by ID."""
    expressions = candidate.expressions
    references = _references(expressions, "role_definition_id")
    if "role_definition_name" in expressions or not _refers_only_to(
        references, CODING_AGENT_DEFINITION_ID
    ):
        return f"its role definition is not {CODING_AGENT_DEFINITION}"
    planned = _planned(candidate.definition)[0].get("role_definition_resource_id")
    assigned = candidate.after.get("role_definition_id")
    if planned is None and assigned is None:
        return None
    if (
        isinstance(planned, str)
        and isinstance(assigned, str)
        and planned.lower() == assigned.lower()
    ):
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
    definition = next(
        (
            entry
            for entry in plan.get("resource_changes") or []
            if entry.get("address") == CODING_AGENT_DEFINITION and entry.get("mode") == "managed"
        ),
        None,
    )
    candidate = _Candidate(
        plan, _planned(change)[0], configured.get("expressions") or {}, definition
    )
    for condition in EXCEPTION_CONDITIONS:
        reason = condition(candidate)
        if reason is not None:
            return reason
    return None


# --- The rules ---------------------------------------------------------------------


def _judge_role_scope(
    plan: dict[str, Any], change: dict[str, Any], root: str
) -> tuple[Finding | None, bool]:
    """The ``role-scope`` finding for one change, and whether its exception passed the change."""
    key = _role_scope_key(change)
    if key is None:
        return None, False
    address = str(change.get("address") or "(no address)")
    reason = _wide_scope_reason(plan, change, key)
    if reason is None:
        return None, False
    if change.get("type") != ROLE_ASSIGNMENT_TYPE or address != CODING_AGENT_ASSIGNMENT:
        return Finding("role-scope", address, reason), False
    why_not = coding_agent_exception(plan, change, root)
    if why_not is None:
        return None, True
    detail = f"{reason}, and its exception does not hold: {why_not}"
    return Finding("role-scope", address, detail), False


def check_role_scope(
    plan: dict[str, Any], change: dict[str, Any], *, root: str = ""
) -> Finding | None:
    """Apply the ``role-scope`` rule, with its one exception, to one change of the ``root`` plan."""
    return _judge_role_scope(plan, change, root)[0]


def check_plan(plan: dict[str, Any], *, root: str = "") -> PlanReport:
    """Count the plan's changes and apply both rules; ``root`` names the root the plan is of."""
    findings: list[Finding] = []
    exceptions = 0
    if plan.get("errored"):
        findings.append(Finding("plan", "(plan)", "Terraform marked this plan as errored"))
    for change in _managed_changes(plan):
        if change.get("type") == NAT_GATEWAY_TYPE:
            address = str(change.get("address") or "(no address)")
            findings.append(
                Finding("no-nat-gateway", address, "the lab network has no NAT gateway (BR8.1)")
            )
        finding, excepted = _judge_role_scope(plan, change, root)
        if finding is not None:
            findings.append(finding)
        if excepted:
            exceptions += 1
    add, change_count, destroy = count_changes(plan)
    return PlanReport(add, change_count, destroy, tuple(findings), exceptions)


def report_lines(label: str, report: PlanReport) -> list[str]:
    """The lines printed for one plan: counts, then each rule's result or findings."""
    lines = [
        f"{label}: {report.add} to add, {report.change} to change, {report.destroy} to destroy."
    ]
    for rule in ("plan", "no-nat-gateway", "role-scope"):
        found = [finding for finding in report.findings if finding.rule == rule]
        if not found and rule != "plan":
            lines.append(f"{label}: {rule}: pass")
        lines.extend(
            f"{label}: {rule}: FAIL: {finding.address}: {finding.reason}" for finding in found
        )
    if report.exceptions:
        lines.append(f"{label}: role-scope: {EXCEPTION_NOTE}")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check Terraform plan JSON: no NAT gateway, role assignments on one resource."
    )
    parser.add_argument("plans", nargs="+", type=Path, metavar="PLAN_JSON")
    arguments = parser.parse_args(argv)
    failed = False
    for path in arguments.plans:
        try:
            report = check_plan(load_plan(path), root=path.stem)
        except InputError as error:
            print(f"check_plan: {error}", file=sys.stderr)
            return 2
        for line in report_lines(path.stem, report):
            print(line)
        failed = failed or bool(report.findings)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
