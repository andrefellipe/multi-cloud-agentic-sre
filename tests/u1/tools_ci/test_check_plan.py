"""Tests for tools/ci/check_plan.py, the plan guard of the terraform workflow.

The plans are built here in the shape `terraform show -json` gives a plan
(format 1.2): ``resource_changes`` with ``change.actions`` and ``change.after``,
and ``configuration.root_module`` with each resource's ``expressions``. All IDs
are made up.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "ci" / "check_plan.py"
SUBSCRIPTION = "/subscriptions/00000000-0000-0000-0000-000000000000"
GROUP = f"{SUBSCRIPTION}/resourceGroups/rg-example"
VAULT = f"{GROUP}/providers/Microsoft.KeyVault/vaults/kv-example"


@pytest.fixture(scope="module")
def plan_check() -> ModuleType:
    """tools/ci/check_plan.py, loaded from its path: tools/ci/ is a script folder."""
    spec = importlib.util.spec_from_file_location("check_plan", SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def change(
    resource_type: str,
    name: str,
    after: dict[str, Any] | None,
    actions: list[str] | None = None,
    module_address: str = "",
) -> dict[str, Any]:
    """One entry of ``resource_changes`` for a managed resource."""
    prefix = f"{module_address}." if module_address else ""
    entry: dict[str, Any] = {
        "address": f"{prefix}{resource_type}.{name}",
        "mode": "managed",
        "type": resource_type,
        "name": name,
        "change": {"actions": actions or ["create"], "after": after},
    }
    if module_address:
        entry["module_address"] = module_address
    return entry


def configured(resource_type: str, name: str, key: str, references: list[str]) -> dict[str, Any]:
    """One configured resource whose ``key`` is an expression with ``references``."""
    return {
        "type": resource_type,
        "name": name,
        "expressions": {key: {"references": references}},
    }


def plan(changes: list[dict[str, Any]], resources: list[dict[str, Any]] | None = None) -> Any:
    return {
        "format_version": "1.2",
        "resource_changes": changes,
        "configuration": {"root_module": {"resources": resources or []}},
    }


def rules(report: Any) -> list[tuple[str, str]]:
    return [(finding.rule, finding.address) for finding in report.findings]


def test_req_102_role_assignment_on_one_resource_passes(plan_check: ModuleType) -> None:
    """REQ-102.1: a role assignment scoped to a single resource passes, and counts are right."""
    report = plan_check.check_plan(
        plan(
            [
                change("azurerm_role_assignment", "vault_reader", {"scope": VAULT}),
                change("azurerm_key_vault", "main", {"name": "kv-example"}, ["update"]),
                change("azurerm_public_ip", "old", None, ["delete"]),
                change("azurerm_subnet", "nodes", {"name": "nodes"}, ["delete", "create"]),
            ]
        )
    )

    assert report.findings == ()
    assert (report.add, report.change, report.destroy) == (2, 1, 2)


@pytest.mark.parametrize(
    "scope",
    [
        SUBSCRIPTION,
        GROUP,
        GROUP.lower() + "/",
        "/providers/Microsoft.Management/managementGroups/x",
        "/",
    ],
)
def test_req_102_role_assignment_wider_than_one_resource_is_refused(
    plan_check: ModuleType, scope: str
) -> None:
    """REQ-102.1: a subscription, resource group, management group or root scope is refused."""
    report = plan_check.check_plan(
        plan([change("azurerm_role_assignment", "broad", {"scope": scope})])
    )

    assert rules(report) == [("role-scope", "azurerm_role_assignment.broad")]


def test_req_102_azapi_role_assignment_is_read_from_its_parent(plan_check: ModuleType) -> None:
    """REQ-102.1: an azapi role assignment is judged by ``parent_id``; other azapi types are not."""
    role_type = "Microsoft.Authorization/roleAssignments@2022-04-01"
    report = plan_check.check_plan(
        plan(
            [
                change("azapi_resource", "narrow", {"type": role_type, "parent_id": VAULT}),
                change("azapi_resource", "broad", {"type": role_type, "parent_id": GROUP}),
                change(
                    "azapi_resource",
                    "account",
                    {"type": "Microsoft.CognitiveServices/accounts@2025-06-01", "parent_id": GROUP},
                ),
            ]
        )
    )

    assert rules(report) == [("role-scope", "azapi_resource.broad")]


def test_req_102_unknown_scope_is_judged_from_the_configuration(plan_check: ModuleType) -> None:
    """REQ-102.1: a scope known only after the apply passes when it refers to a resource,
    and is refused when it refers to a resource group or comes through a variable."""
    names = ["direct", "group", "indirect", "missing"]
    report = plan_check.check_plan(
        plan(
            [
                change("azurerm_role_assignment", name, {"role_definition_name": "x"})
                for name in names
            ],
            [
                configured(
                    "azurerm_role_assignment",
                    "direct",
                    "scope",
                    ["azurerm_key_vault.main.id", "azurerm_key_vault.main"],
                ),
                configured(
                    "azurerm_role_assignment",
                    "group",
                    "scope",
                    ["data.azurerm_resource_group.lab.id", "data.azurerm_resource_group.lab"],
                ),
                configured("azurerm_role_assignment", "indirect", "scope", ["var.scope"]),
            ],
        )
    )

    assert rules(report) == [
        ("role-scope", "azurerm_role_assignment.group"),
        ("role-scope", "azurerm_role_assignment.indirect"),
        ("role-scope", "azurerm_role_assignment.missing"),
    ]
    assert "azurerm_resource_group" in report.findings[0].reason
    assert "var" in report.findings[1].reason


def test_req_102_unknown_scope_inside_a_module_is_found(plan_check: ModuleType) -> None:
    """REQ-102.1: the configuration of a resource in a nested module is found by its address."""
    nested = plan(
        [
            change(
                "azurerm_role_assignment",
                "queue_sender",
                {},
                module_address="module.pipeline.module.queue",
            )
        ]
    )
    nested["configuration"]["root_module"]["module_calls"] = {
        "pipeline": {
            "module": {
                "module_calls": {
                    "queue": {
                        "module": {
                            "resources": [
                                configured(
                                    "azurerm_role_assignment",
                                    "queue_sender",
                                    "scope",
                                    ["azurerm_servicebus_queue.alerts.id"],
                                )
                            ]
                        }
                    }
                }
            }
        }
    }

    assert plan_check.check_plan(nested).findings == ()


def test_br8_1_nat_gateway_is_refused_unless_only_deleted(plan_check: ModuleType) -> None:
    """BR8.1 (REQ-020): a NAT gateway in the plan is refused; one the plan only deletes is not."""
    report = plan_check.check_plan(
        plan(
            [
                change("azurerm_nat_gateway", "egress", {"name": "nat"}),
                change("azurerm_nat_gateway", "kept", {"name": "nat"}, ["no-op"]),
                change("azurerm_nat_gateway", "leaving", None, ["delete"]),
                {"mode": "data", "type": "azurerm_nat_gateway", "name": "read", "change": {}},
            ]
        )
    )

    assert rules(report) == [
        ("no-nat-gateway", "azurerm_nat_gateway.egress"),
        ("no-nat-gateway", "azurerm_nat_gateway.kept"),
    ]


def test_req_152_output_holds_counts_and_results_but_no_passing_resource(
    plan_check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-152.1: the job log gets the counts and each rule's result, and nothing else from a
    plan that passes: no address, scope or ID."""
    good = tmp_path / "permanent.json"
    reader = "azurerm_user_assigned_identity.reader"
    good.write_text(
        json.dumps(
            plan(
                [change("azurerm_role_assignment", "vault_reader", {"scope": VAULT})],
                [
                    configured(
                        "azurerm_role_assignment",
                        "vault_reader",
                        "principal_id",
                        [f"{reader}.principal_id", reader],
                    )
                ],
            )
        ),
        encoding="utf-8",
    )

    status = plan_check.main([str(good)])

    output = capsys.readouterr().out
    assert status == 0
    # u3's lab-stop-roles adds a line of its own (tests/u3/test_check_plan_lab_stop.py).
    lines = [line for line in output.splitlines() if ": lab-stop-roles: " not in line]
    assert lines == [
        "permanent: 1 to add, 0 to change, 0 to destroy.",
        "permanent: no-nat-gateway: pass",
        "permanent: role-scope: pass",
    ]
    assert "subscriptions" not in output
    assert "vault_reader" not in output


def test_req_150_findings_and_errored_plans_fail_and_bad_input_is_a_usage_error(
    plan_check: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-150.1: a broken rule or an errored plan exits 1 and names the resource; a file that
    is missing, not JSON or not a plan exits 2."""
    bad = tmp_path / "lab.json"
    errored = plan([change("azurerm_nat_gateway", "egress", {"name": "nat"})])
    errored["errored"] = True
    bad.write_text(json.dumps(errored), encoding="utf-8")
    not_json = tmp_path / "broken.json"
    not_json.write_text("{", encoding="utf-8")
    not_plan = tmp_path / "state.json"
    not_plan.write_text("[]", encoding="utf-8")

    assert plan_check.main([str(bad)]) == 1
    output = capsys.readouterr().out
    assert "lab: plan: FAIL: (plan): Terraform marked this plan as errored" in output
    assert "lab: no-nat-gateway: FAIL: azurerm_nat_gateway.egress" in output
    assert "lab: role-scope: pass" in output

    for path in (tmp_path / "absent.json", not_json, not_plan):
        assert plan_check.main([str(path)]) == 2
        assert "check_plan:" in capsys.readouterr().err
