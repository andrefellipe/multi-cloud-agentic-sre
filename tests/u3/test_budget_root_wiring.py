"""The budget's own root, infra/azure/budget, and the permanent root's side of the move (PR 4).

u3's ``infrastructure-specification.md``, "The budget's place (BR6.1)": the budget
moves unchanged from the permanent root into a root that no teardown plans. The
permanent root forgets it with a ``removed`` block that destroys nothing, and the
budget root takes it over with an ``import`` block whose ID is built from a data
source, so that no subscription ID is written in Git.

These tests read the Terraform as text, the way u1's wiring tests do
(``tests/u1/infra/terraform_text.py``); ``terraform validate`` in CI judges the rest.
"""

import re
from pathlib import Path

import pytest

from tests.u1.infra.terraform_text import (
    AZURE,
    PERMANENT,
    assigned,
    block,
    quoted,
    text,
    without_comments,
)

BUDGET = AZURE / "budget"
RESOURCE = 'resource "azurerm_consumption_budget_subscription" "lab"'
ADDRESS = "azurerm_consumption_budget_subscription.lab"
BUDGET_NAME = "budget-sre-lab"
BUDGET_VARIABLES = ("budget_amount_usd", "budget_start_date")

GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
LOCK_PROVIDER = re.compile(r'^provider "([^"]+)" \{\n(.*?)^\}', re.MULTILINE | re.DOTALL)
STATIC_NOTIFICATION = re.compile(r"^\s*notification\s*\{", re.MULTILINE)
DYNAMIC_NOTIFICATION = re.compile(r'^\s*dynamic\s+"notification"\s*\{', re.MULTILINE)


def root_source(root: Path) -> str:
    """Every ``.tf`` file of a root, its modules left out, without comment lines."""
    return "\n".join(without_comments(text(path)) for path in sorted(root.glob("*.tf")))


def budget_resource() -> str:
    return block(without_comments(text(BUDGET / "budget.tf")), RESOURCE)


def variable(root: Path, name: str) -> str:
    return block(without_comments(text(root / "variables.tf")), f'variable "{name}"')


def terraform_block(root: Path) -> str:
    return block(without_comments(text(root / "versions.tf")), "terraform")


def required_providers(root: Path) -> dict[str, tuple[str, str]]:
    """Each provider's local name, with its source and its version, from ``versions.tf``."""
    body = block(terraform_block(root), "required_providers")
    providers: dict[str, tuple[str, str]] = {}
    for found in re.finditer(r"^\s*(\w+)\s*=\s*\{(.*?)\}", body, re.MULTILINE | re.DOTALL):
        providers[found.group(1)] = (
            quoted(found.group(2), "source"),
            quoted(found.group(2), "version"),
        )
    return providers


def locked(root: Path) -> dict[str, tuple[str, str, list[str]]]:
    """Each locked provider, with its version, its constraints and its hashes."""
    providers: dict[str, tuple[str, str, list[str]]] = {}
    for found in LOCK_PROVIDER.finditer(text(root / ".terraform.lock.hcl")):
        body = found.group(2)
        hashes = re.findall(r'"((?:h1|zh):[^"]+)"', body)
        providers[found.group(1)] = (quoted(body, "version"), quoted(body, "constraints"), hashes)
    return providers


# --- The budget, moved unchanged ------------------------------------------------------


def test_req_130_the_budget_keeps_its_amount_and_start_date() -> None:
    """REQ-130: US$200 a month, from the same start date, as the permanent root had it."""
    assert assigned(variable(BUDGET, "budget_amount_usd"), "default") == "200"
    assert quoted(variable(BUDGET, "budget_start_date"), "default") == "2026-12-01T00:00:00Z"
    resource = budget_resource()
    assert quoted(resource, "name") == BUDGET_NAME
    assert assigned(resource, "amount") == "var.budget_amount_usd"
    assert quoted(resource, "time_grain") == "Monthly"
    assert assigned(block(resource, "time_period"), "start_date") == "var.budget_start_date"
    assert assigned(resource, "subscription_id") == "data.azurerm_subscription.current.id"


def test_req_130_the_budget_alerts_you_four_times() -> None:
    """REQ-130: alerts at 50, 80 and 100 percent of actual spend, and one on the forecast."""
    resource = budget_resource()
    dynamic = block(resource, 'dynamic "notification"')
    assert assigned(dynamic, "for_each") == "toset([50, 80, 100])"
    actual = block(dynamic, "content")
    assert assigned(actual, "threshold") == "notification.value"
    static = list(STATIC_NOTIFICATION.finditer(resource))
    assert len(static) == 1, "one notification besides the dynamic block"
    assert len(DYNAMIC_NOTIFICATION.findall(resource)) == 1
    forecast = block(resource[static[0].start() :], "notification")
    assert assigned(forecast, "threshold") == "100"
    for notification, kind in ((actual, "Actual"), (forecast, "Forecasted")):
        assert assigned(notification, "enabled") == "true"
        assert quoted(notification, "threshold_type") == kind
        assert quoted(notification, "operator") == "GreaterThanOrEqualTo"
        assert assigned(notification, "contact_emails") == "[var.operator_email]"


def test_req_130_the_budget_ignores_the_end_date_azure_fills_in() -> None:
    """REQ-130: Azure sets an end date ten years out; the root does not fight it."""
    lifecycle = block(budget_resource(), "lifecycle")
    assert assigned(lifecycle, "ignore_changes") == "[time_period[0].end_date]"


def test_req_130_the_budget_root_declares_its_three_variables() -> None:
    """REQ-130: operator_email for the alerts, and the two budget values with their defaults."""
    declared = re.findall(r'^variable "(\w+)"', root_source(BUDGET), re.MULTILINE)
    assert sorted(declared) == sorted(["operator_email", *BUDGET_VARIABLES])
    email = variable(BUDGET, "operator_email")
    assert assigned(email, "sensitive") == "true"
    assert "default" not in email


# --- The move: forgotten by the permanent root, imported by the budget root ----------------


def test_req_026_the_budget_root_imports_the_budget_by_a_built_id() -> None:
    """REQ-026.2, REQ-130: the import names the budget's address, and its ID comes from the
    subscription data source and the budget's own name, never from a written-out ID."""
    source = root_source(BUDGET)
    assert source.count("import {") == 1
    imported = block(source, "import {")
    assert assigned(imported, "to") == ADDRESS
    assert assigned(imported, "id") == (
        '"${data.azurerm_subscription.current.id}'
        f'/providers/Microsoft.Consumption/budgets/{BUDGET_NAME}"'
    )
    assert re.search(r'^data "azurerm_subscription" "current" \{\}', source, re.MULTILINE)


def test_req_026_the_permanent_root_forgets_the_budget_and_destroys_nothing() -> None:
    """REQ-026.2: a `removed` block with destroy = false, so the permanent root lets go of the
    budget and leaves it in Azure."""
    source = root_source(PERMANENT)
    assert source.count("removed {") == 1
    removed = block(source, "removed {")
    assert assigned(removed, "from") == ADDRESS
    assert assigned(block(removed, "lifecycle"), "destroy") == "false"


def test_req_026_the_permanent_root_no_longer_holds_the_budget() -> None:
    """REQ-026.2: no budget resource and neither budget variable is left in the permanent root,
    which keeps operator_email for its other alerts."""
    source = root_source(PERMANENT)
    assert "azurerm_consumption_budget_subscription" not in source.replace(f"from = {ADDRESS}", "")
    for name in BUDGET_VARIABLES:
        assert f'variable "{name}"' not in source
        assert f"var.{name}" not in source
    assert 'variable "operator_email"' in source


def test_req_130_no_identifier_or_address_is_written_in_the_budget_root() -> None:
    """REQ-130: the budget root names no subscription, tenant or object ID and no email address,
    comments included."""
    for path in sorted(BUDGET.glob("*.tf")):
        content = text(path)
        assert GUID.search(content) is None, path.name
        assert EMAIL.search(content) is None, path.name


# --- State and pins ------------------------------------------------------------------------


def test_req_130_the_budget_root_keeps_a_third_state_file() -> None:
    """REQ-130: budget.tfstate, beside the other two, in the same container."""
    budget = block(terraform_block(BUDGET), 'backend "azurerm"')
    permanent = block(terraform_block(PERMANENT), 'backend "azurerm"')
    assert quoted(budget, "key") == "budget.tfstate"
    assert quoted(permanent, "key") == "permanent.tfstate"
    for name in ("resource_group_name", "container_name"):
        assert quoted(budget, name) == quoted(permanent, name)
    assert assigned(budget, "use_azuread_auth") == assigned(permanent, "use_azuread_auth") == "true"
    assert "storage_account_name" not in budget


def test_req_112_the_budget_root_pins_what_the_permanent_root_pins() -> None:
    """REQ-112.2: the same Terraform version and, for each provider it declares, the same source
    and exact version as the permanent root."""
    assert assigned(terraform_block(BUDGET), "required_version") == assigned(
        terraform_block(PERMANENT), "required_version"
    )
    budget = required_providers(BUDGET)
    permanent = required_providers(PERMANENT)
    assert list(budget) == ["azurerm"]
    for name, (source, version) in budget.items():
        assert (source, version) == permanent[name]
        assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "an exact version"


@pytest.mark.parametrize("provider", ["registry.terraform.io/hashicorp/azurerm"])
def test_req_112_the_budget_lock_holds_the_permanent_roots_hashes(provider: str) -> None:
    """REQ-112.2: the committed lock file locks the same version with the same hashes, for both
    platforms, as the permanent root's."""
    budget = locked(BUDGET)
    permanent = locked(PERMANENT)
    assert list(budget) == [provider]
    version, constraints, hashes = budget[provider]
    assert (version, constraints, hashes) == permanent[provider]
    assert sum(item.startswith("h1:") for item in hashes) == 2, "linux_amd64 and darwin_arm64"
    assert required_providers(BUDGET)["azurerm"][1] == version
