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
from collections.abc import Iterator, Sequence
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


def check_role_scope(plan: dict[str, Any], change: dict[str, Any]) -> Finding | None:
    """Apply the ``role-scope`` rule to one change."""
    key = _role_scope_key(change)
    if key is None:
        return None
    address = str(change.get("address") or "(no address)")
    scope = ((change.get("change") or {}).get("after") or {}).get(key)
    if isinstance(scope, str) and scope:
        if SINGLE_RESOURCE_SCOPE.fullmatch(scope):
            return None
        return Finding("role-scope", address, "its scope is wider than one resource")
    reason = _judge_unknown_scope(_scope_references(plan, change, key))
    return Finding("role-scope", address, reason) if reason else None


def check_plan(plan: dict[str, Any]) -> PlanReport:
    """Count the plan's changes and apply both rules."""
    findings: list[Finding] = []
    if plan.get("errored"):
        findings.append(Finding("plan", "(plan)", "Terraform marked this plan as errored"))
    for change in _managed_changes(plan):
        if change.get("type") == NAT_GATEWAY_TYPE:
            address = str(change.get("address") or "(no address)")
            findings.append(
                Finding("no-nat-gateway", address, "the lab network has no NAT gateway (BR8.1)")
            )
        finding = check_role_scope(plan, change)
        if finding is not None:
            findings.append(finding)
    add, change_count, destroy = count_changes(plan)
    return PlanReport(add, change_count, destroy, tuple(findings))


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
            report = check_plan(load_plan(path))
        except InputError as error:
            print(f"check_plan: {error}", file=sys.stderr)
            return 2
        for line in report_lines(path.stem, report):
            print(line)
        failed = failed or bool(report.findings)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
