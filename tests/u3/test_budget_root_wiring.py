"""The budget's own root, infra/azure/budget, and the permanent root's side of the move.

u3's ``infrastructure-specification.md``, "The budget's place (BR6.1)": the budget
moved unchanged from the permanent root into a root that no teardown plans (PR 4).
The permanent root forgets it with a ``removed`` block that destroys nothing. PR 4's
``import`` block took it over; PR 5 removes that block once the import was applied,
so in an empty subscription the root creates the budget, and the subscription comes
from a data source, so that no subscription ID is written in Git.

PR 5 adds the US$1 test budget (W8, BR6.3) beside the US$200 one, the same in
everything but its name and amount, until PR 16 removes it. The two budgets take
their four alerts from one local list, and each names its recipient.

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
BUDGET_TYPE = "azurerm_consumption_budget_subscription"
RESOURCE = f'resource "{BUDGET_TYPE}" "lab"'
TEST_RESOURCE = f'resource "{BUDGET_TYPE}" "test"'
ADDRESS = f"{BUDGET_TYPE}.lab"
BUDGET_NAME = "budget-sre-lab"
TEST_BUDGET_NAME = "budget-sre-lab-test"
BUDGET_VARIABLES = ("budget_amount_usd", "budget_start_date")

# u1's four alerts: 50%, 80% and 100% of actual spend, and the forecast at 100%.
ALERTS = [(50, "Actual"), (80, "Actual"), (100, "Actual"), (100, "Forecasted")]

# What a budget sets, by its path through the nested blocks, besides its name and amount.
SHARED_ATTRIBUTES = {
    "subscription_id",
    "time_grain",
    "time_period.start_date",
    'dynamic "notification".for_each',
    'dynamic "notification".content.enabled',
    'dynamic "notification".content.threshold',
    'dynamic "notification".content.threshold_type',
    'dynamic "notification".content.operator',
    'dynamic "notification".content.contact_emails',
    "lifecycle.ignore_changes",
}

GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
LOCK_PROVIDER = re.compile(r'^provider "([^"]+)" \{\n(.*?)^\}', re.MULTILINE | re.DOTALL)
STATIC_NOTIFICATION = re.compile(r"^\s*notification\s*\{", re.MULTILINE)
DYNAMIC_NOTIFICATION = re.compile(r'^\s*dynamic\s+"notification"\s*\{', re.MULTILINE)
IMPORT_BLOCK = re.compile(r"^\s*import\s*\{", re.MULTILINE)
RESOURCE_HEADER = re.compile(r'^resource "(\w+)" "(\w+)"', re.MULTILINE)
OTHER_HEADER = re.compile(r'^(module|data) "(\w+)"', re.MULTILINE)
ALERT = re.compile(r'\{\s*threshold\s*=\s*([0-9]+)\s*,\s*threshold_type\s*=\s*"(\w+)"\s*\}')
OPENING = re.compile(r'(\w+(?:\s+"[^"]+")*)\s*\{')
ASSIGNMENT = re.compile(r"(\w+)\s*=\s*(.+)")


def root_source(root: Path) -> str:
    """Every ``.tf`` file of a root, its modules left out, without comment lines."""
    return "\n".join(without_comments(text(path)) for path in sorted(root.glob("*.tf")))


def budget_resource(opening: str = RESOURCE) -> str:
    return block(without_comments(text(BUDGET / "budget.tf")), opening)


def attributes(body: str) -> dict[str, str]:
    """Every value a resource's body assigns, keyed by its path through the nested blocks, such
    as ``time_period.start_date``. A line that is neither an assignment nor a brace fails, so
    nothing in the body escapes the comparison."""
    path: list[str] = []
    found: dict[str, str] = {}
    for line in (raw.strip() for raw in body.splitlines()):
        if not line:
            continue
        if line == "}":
            assert path, "a closing brace with no block open"
            path.pop()
            continue
        opening = OPENING.fullmatch(line)
        if opening is not None:
            path.append(opening.group(1))
            continue
        assignment = ASSIGNMENT.fullmatch(line)
        assert assignment is not None, f"neither an assignment nor a brace: {line!r}"
        key = ".".join([*path, assignment.group(1)])
        assert key not in found, f"{key} is assigned twice"
        found[key] = assignment.group(2)
    assert path == [], "a block is left open"
    return found


def budget_alerts() -> list[tuple[int, str]]:
    """The alerts of the local list both budgets iterate, in their written order."""
    body = block(without_comments(text(BUDGET / "budget.tf")), "locals")
    listed = re.search(r"^\s*budget_alerts\s*=\s*\[(.*?)^\s*\]", body, re.MULTILINE | re.DOTALL)
    assert listed is not None, "budget_alerts is not a list in the locals block"
    items = listed.group(1)
    assert ALERT.sub("", items).replace(",", "").strip() == "", "the list holds only alerts"
    return [(int(threshold), kind) for threshold, kind in ALERT.findall(items)]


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


@pytest.mark.parametrize("opening", [RESOURCE, TEST_RESOURCE], ids=["budget", "test-budget"])
def test_req_130_the_budget_alerts_you_four_times(opening: str) -> None:
    """REQ-130: alerts at 50, 80 and 100 percent of actual spend, and one on the forecast, each
    enabled, at or over its threshold, to var.operator_email; all four come from the one list,
    so that the US$200 budget and the test budget cannot drift apart."""
    resource = budget_resource(opening)
    assert len(DYNAMIC_NOTIFICATION.findall(resource)) == 1
    assert STATIC_NOTIFICATION.search(resource) is None, "no notification besides the list's"
    dynamic = block(resource, 'dynamic "notification"')
    assert assigned(dynamic, "for_each") == "local.budget_alerts"
    content = block(dynamic, "content")
    assert assigned(content, "enabled") == "true"
    assert assigned(content, "threshold") == "notification.value.threshold"
    assert assigned(content, "threshold_type") == "notification.value.threshold_type"
    assert quoted(content, "operator") == "GreaterThanOrEqualTo"
    assert assigned(content, "contact_emails") == "[var.operator_email]"
    assert budget_alerts() == ALERTS


@pytest.mark.parametrize("opening", [RESOURCE, TEST_RESOURCE], ids=["budget", "test-budget"])
def test_req_130_the_budget_ignores_the_end_date_azure_fills_in(opening: str) -> None:
    """REQ-130: Azure sets an end date ten years out; the root does not fight it."""
    lifecycle = block(budget_resource(opening), "lifecycle")
    assert assigned(lifecycle, "ignore_changes") == "[time_period[0].end_date]"


def test_req_130_the_budget_root_declares_its_three_variables() -> None:
    """REQ-130: operator_email for the alerts, and the two budget values with their defaults."""
    declared = re.findall(r'^variable "(\w+)"', root_source(BUDGET), re.MULTILINE)
    assert sorted(declared) == sorted(["operator_email", *BUDGET_VARIABLES])
    email = variable(BUDGET, "operator_email")
    assert assigned(email, "sensitive") == "true"
    assert "default" not in email


# --- The test budget (PR 5, until PR 16) ------------------------------------------------


def test_req_130_the_test_budget_is_the_budget_but_for_its_name_and_amount() -> None:
    """REQ-130 (W8, BR6.3): attribute by attribute, the test budget has the US$200 budget's
    subscription, time grain, start date, alerts, recipient and ignored end date. Only its name,
    budget-sre-lab-test, and its amount, US$1 written as a value, differ."""
    budget = attributes(budget_resource(RESOURCE))
    test = attributes(budget_resource(TEST_RESOURCE))
    assert budget.pop("name") == f'"{BUDGET_NAME}"'
    assert budget.pop("amount") == "var.budget_amount_usd"
    assert test.pop("name") == f'"{TEST_BUDGET_NAME}"'
    assert test.pop("amount") == "1"
    assert set(budget) == SHARED_ATTRIBUTES
    assert test == budget


def test_req_130_the_test_budget_leaves_the_budget_at_its_address() -> None:
    """REQ-130, REQ-026.2: the US$200 budget keeps its address, so the test budget's plan adds
    one resource and changes, replaces or destroys none; neither budget is made by a module,
    count or for_each, which would give the US$200 budget a new address."""
    source = root_source(BUDGET)
    assert source.count(RESOURCE) == 1
    assert source.count(TEST_RESOURCE) == 1
    for opening in (RESOURCE, TEST_RESOURCE):
        assert {"count", "for_each"}.isdisjoint(attributes(budget_resource(opening)))
    assert re.search(r'^module "', source, re.MULTILINE) is None
    assert re.search(r"^\s*moved\s*\{", source, re.MULTILINE) is None


def test_req_130_the_budget_root_holds_two_budgets_and_nothing_that_bills() -> None:
    """REQ-130.4: the test budget itself costs nothing. The root holds the two subscription
    budgets, which have no charge (Infrastructure Design's cost table), and no other resource;
    its only data source reads the subscription."""
    source = root_source(BUDGET)
    assert sorted(RESOURCE_HEADER.findall(source)) == [(BUDGET_TYPE, "lab"), (BUDGET_TYPE, "test")]
    assert OTHER_HEADER.findall(source) == [("data", "azurerm_subscription")]


# --- The move: forgotten by the permanent root; no import left in the budget root ----------


def test_req_130_no_import_block_is_left_and_the_subscription_comes_from_a_data_source() -> None:
    """REQ-130: PR 4's import is applied and PR 5 removes its block, so in an empty subscription
    the root creates the budget instead of failing to import it. Both budgets take their
    subscription from the data source, never from a written-out ID."""
    for path in sorted(BUDGET.glob("*.tf")):
        assert IMPORT_BLOCK.search(without_comments(text(path))) is None, path.name
    source = root_source(BUDGET)
    assert re.search(r'^data "azurerm_subscription" "current" \{\}', source, re.MULTILINE)
    for opening in (RESOURCE, TEST_RESOURCE):
        subscription = assigned(budget_resource(opening), "subscription_id")
        assert subscription == "data.azurerm_subscription.current.id"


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
    assert BUDGET_TYPE not in source.replace(f"from = {ADDRESS}", "")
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
