"""How CI's plan check reads the budget's move: three plans, a forget and an import (PR 4),
then the test budget (PR 5).

From PR 4 the terraform workflow plans a third root, infra/azure/budget, and hands
its plan to tools/ci/check_plan.py as ``budget.json`` beside ``lab.json`` and
``permanent.json``. During the move the permanent plan forgets the budget (the
``removed`` block, ``actions: ["forget"]``) and the budget plan imports it (the
``import`` block, ``no-op`` with ``importing``). In CI, whose operator_email is a
placeholder, the import comes with an update of the alert address instead. From
PR 5, with the import applied and its block gone, CI's budget plan creates the
test budget and updates the US$200 one's alert address.

These tests build those plans in the shape ``terraform show -json`` gives (format
1.2) and record what the check prints for each. Its count line counts only
create, update and delete, as Terraform's own summary does: neither the forget nor
an import without a change shows in it, and the rule lines are what show that the
plans pass. check_plan.py itself is not changed by PR 4.

The script is loaded from ``guardrail-staging/`` while a change to it waits there
to land, and from ``tools/ci/`` otherwise. All IDs are made up.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGED = REPO_ROOT / "guardrail-staging" / "tools" / "ci" / "check_plan.py"
LANDED = REPO_ROOT / "tools" / "ci" / "check_plan.py"
SETTINGS = REPO_ROOT / "infra" / "azure" / "lab-operations.json"

SUBSCRIPTION = "/subscriptions/11111111-1111-1111-1111-111111111111"
BUDGET_TYPE = "azurerm_consumption_budget_subscription"
ADDRESS = f"{BUDGET_TYPE}.lab"
BUDGET_ID = f"{SUBSCRIPTION}/providers/Microsoft.Consumption/budgets/budget-sre-lab"
RULE_LINES = ("no-nat-gateway: pass", "role-scope: pass", "lab-stop-roles: pass")
UNCOUNTED = "0 to add, 0 to change, 0 to destroy."


@pytest.fixture(scope="module")
def plan_check() -> ModuleType:
    """check_plan.py: the staged copy while one waits to land, else the landed script."""
    script = STAGED if STAGED.is_file() else LANDED
    spec = importlib.util.spec_from_file_location("u3_check_plan_budget", script)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {script}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def budget_values(email: str, name: str = "budget-sre-lab", amount: int = 200) -> dict[str, Any]:
    """The budget as the provider reads it: the alert address is all that varies here, besides
    the test budget's name and amount."""
    notification = {
        "enabled": True,
        "operator": "GreaterThanOrEqualTo",
        "contact_emails": [email],
        "contact_groups": [],
        "contact_roles": [],
    }
    return {
        "id": f"{SUBSCRIPTION}/providers/Microsoft.Consumption/budgets/{name}",
        "name": name,
        "subscription_id": SUBSCRIPTION,
        "amount": amount,
        "time_grain": "Monthly",
        "time_period": [{"start_date": "2026-12-01T00:00:00Z", "end_date": "2036-11-30T00:00:00Z"}],
        "notification": [
            {**notification, "threshold": threshold, "threshold_type": kind}
            for threshold, kind in (
                (50, "Actual"),
                (80, "Actual"),
                (100, "Actual"),
                (100, "Forecasted"),
            )
        ],
    }


def budget_change(
    actions: list[str], *, after_email: str | None, importing: bool
) -> dict[str, Any]:
    before = budget_values("operator@example.com")
    change: dict[str, Any] = {
        "actions": actions,
        "before": before,
        "after": None if after_email is None else budget_values(after_email),
        "after_unknown": {},
        "before_sensitive": {},
        "after_sensitive": {} if after_email is not None else False,
    }
    if importing:
        change["importing"] = {"id": BUDGET_ID}
    return {
        "address": ADDRESS,
        "mode": "managed",
        "type": BUDGET_TYPE,
        "name": "lab",
        "provider_name": "registry.terraform.io/hashicorp/azurerm",
        "change": change,
    }


def plan(changes: list[dict[str, Any]], resources: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "format_version": "1.2",
        "terraform_version": "1.17.1",
        "resource_changes": changes,
        "configuration": {"root_module": {"resources": resources}},
    }


def configured_budget() -> list[dict[str, Any]]:
    """The budget root's configuration: the budget and the subscription data source."""
    return [
        {
            "address": ADDRESS,
            "mode": "managed",
            "type": BUDGET_TYPE,
            "name": "lab",
            "expressions": {
                "name": {"constant_value": "budget-sre-lab"},
                "subscription_id": {
                    "references": [
                        "data.azurerm_subscription.current.id",
                        "data.azurerm_subscription.current",
                    ]
                },
            },
        },
        {
            "address": "data.azurerm_subscription.current",
            "mode": "data",
            "type": "azurerm_subscription",
            "name": "current",
            "expressions": {},
        },
    ]


def forget_plan() -> dict[str, Any]:
    """The permanent root's plan with the `removed` block: the budget forgotten, nothing else."""
    return plan([budget_change(["forget"], after_email=None, importing=False)], [])


def import_plan() -> dict[str, Any]:
    """The budget root's plan from your terminal: the import, with no change."""
    change = budget_change(["no-op"], after_email="operator@example.com", importing=True)
    return plan([change], configured_budget())


def ci_import_plan() -> dict[str, Any]:
    """The budget root's plan in CI: the import, and the placeholder address as an update."""
    change = budget_change(["update"], after_email="ci-placeholder@example.invalid", importing=True)
    return plan([change], configured_budget())


def ci_test_budget_plan() -> dict[str, Any]:
    """The budget root's plan in CI from PR 5: the test budget created, and the US$200 budget's
    placeholder address as an update; no import is left."""
    update = budget_change(
        ["update"], after_email="ci-placeholder@example.invalid", importing=False
    )
    created = budget_values("ci-placeholder@example.invalid", name="budget-sre-lab-test", amount=1)
    del created["id"]
    create = {
        "address": f"{BUDGET_TYPE}.test",
        "mode": "managed",
        "type": BUDGET_TYPE,
        "name": "test",
        "provider_name": "registry.terraform.io/hashicorp/azurerm",
        "change": {
            "actions": ["create"],
            "before": None,
            "after": created,
            "after_unknown": {"id": True},
            "before_sensitive": False,
            "after_sensitive": {},
        },
    }
    configured = configured_budget()
    expressions = {
        **configured[0]["expressions"],
        "name": {"constant_value": "budget-sre-lab-test"},
    }
    test_budget = {
        **configured[0],
        "address": f"{BUDGET_TYPE}.test",
        "name": "test",
        "expressions": expressions,
    }
    configured.insert(1, test_budget)
    return plan([update, create], configured)


def unchanged_plan() -> dict[str, Any]:
    return plan([], [])


def lines_for(root: str, count: str) -> list[str]:
    return [f"{root}: {count}", *(f"{root}: {line}" for line in RULE_LINES)]


def run_main(
    plan_check: ModuleType, tmp_path: Path, plans: dict[str, dict[str, Any]], capsys: Any
) -> tuple[int, list[str], str]:
    """Write each plan as ``<root>.json``, run the script's main on them in the given order, and
    return its status, its lines and its error output."""
    paths = []
    for root, content in plans.items():
        path = tmp_path / f"{root}.json"
        path.write_text(json.dumps(content), encoding="utf-8")
        paths.append(str(path))
    status = plan_check.main(["--settings", str(SETTINGS), *paths])
    captured = capsys.readouterr()
    return status, captured.out.splitlines(), captured.err


def test_req_130_a_third_plan_is_read_beside_the_other_two(
    plan_check: ModuleType, tmp_path: Path, capsys: Any
) -> None:
    """REQ-130, REQ-102.1, REQ-152.3: budget.json is read as the root `budget`, beside lab.json
    and permanent.json, in the workflow's order; the three plans of the move pass every rule,
    and their count lines show neither the import nor the forget."""
    plans = {"budget": import_plan(), "lab": unchanged_plan(), "permanent": forget_plan()}
    status, lines, error = run_main(plan_check, tmp_path, plans, capsys)
    assert (status, error) == (0, "")
    assert lines == [
        *lines_for("budget", UNCOUNTED),
        *lines_for("lab", UNCOUNTED),
        *lines_for("permanent", UNCOUNTED),
    ]


def test_req_026_the_forget_passes_every_rule_and_is_not_counted(
    plan_check: ModuleType, tmp_path: Path, capsys: Any
) -> None:
    """REQ-026.2, REQ-102.1: the permanent plan that forgets the budget passes every rule, alone
    or with the others; the forget is in no count, so its count line reads as no change."""
    assert plan_check.count_changes(forget_plan()) == (0, 0, 0)
    status, lines, _ = run_main(plan_check, tmp_path, {"permanent": forget_plan()}, capsys)
    assert status == 0
    assert lines == lines_for("permanent", UNCOUNTED)


def test_req_130_the_import_passes_every_rule_and_is_not_counted(
    plan_check: ModuleType, tmp_path: Path, capsys: Any
) -> None:
    """REQ-130, REQ-102.1: the budget plan that only imports passes every rule, without the
    permanent plan beside it; an import with no change is in no count."""
    assert plan_check.count_changes(import_plan()) == (0, 0, 0)
    status, lines, _ = run_main(plan_check, tmp_path, {"budget": import_plan()}, capsys)
    assert status == 0
    assert lines == lines_for("budget", UNCOUNTED)


def test_req_130_ci_sees_the_import_as_one_change(
    plan_check: ModuleType, tmp_path: Path, capsys: Any
) -> None:
    """REQ-130, REQ-102.1: in CI the placeholder address turns the import into an update, which
    the count line shows as one change; the rules still pass."""
    plans = {"budget": ci_import_plan(), "lab": unchanged_plan(), "permanent": forget_plan()}
    status, lines, _ = run_main(plan_check, tmp_path, plans, capsys)
    assert status == 0
    assert lines[0] == "budget: 0 to add, 1 to change, 0 to destroy."
    assert lines[1:4] == [f"budget: {line}" for line in RULE_LINES]


def test_req_130_ci_sees_the_test_budget_as_one_add_and_one_change(
    plan_check: ModuleType, tmp_path: Path, capsys: Any
) -> None:
    """REQ-130, REQ-102.1: from PR 5, CI's budget plan adds the test budget and, through the
    placeholder address, changes the US$200 budget; the count line shows both, and every rule
    passes for every root."""
    assert plan_check.count_changes(ci_test_budget_plan()) == (1, 1, 0)
    plans = {
        "budget": ci_test_budget_plan(),
        "lab": unchanged_plan(),
        "permanent": unchanged_plan(),
    }
    status, lines, error = run_main(plan_check, tmp_path, plans, capsys)
    assert (status, error) == (0, "")
    assert lines == [
        *lines_for("budget", "1 to add, 1 to change, 0 to destroy."),
        *lines_for("lab", UNCOUNTED),
        *lines_for("permanent", UNCOUNTED),
    ]


def test_req_026_a_budget_plan_that_deletes_is_counted(plan_check: ModuleType) -> None:
    """REQ-026.2: were the budget root ever to plan the budget's deletion, the count line would
    show it, so the plan run's lines are worth reading; the rules themselves do not refuse it."""
    deleting = plan([budget_change(["delete"], after_email=None, importing=False)], [])
    assert plan_check.count_changes(deleting) == (0, 0, 1)
    report = plan_check.check_plans({"budget": deleting})["budget"]
    assert report.findings == ()
    first = plan_check.report_lines("budget", report)[0]
    assert first == "budget: 0 to add, 0 to change, 1 to destroy."
