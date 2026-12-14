"""Tests for tools/ci/check_read_only_role.py, the read-only-role check (plan Step 35).

The Terraform text starts as the repository's own file, and each case makes one edit to
it. ``FakeAzure`` stands in for ``az rest``: it answers from a small made-up tenant, where
each case changes one thing, and it fails the test on any call that is not a read it
knows. Every ID is made up, and no test reaches Azure, Graph or GitHub.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import check_read_only_role as role
import pytest
from check_read_only_role import AzAnswer
from gate_github import CheckOutcome, CheckStatus, GateError, RoleFinding, run_check

from tests.u2.gate_fakes import HEAD, INJECTION, FakeGitHub, environ
from tests.u2.support import (
    AGENT_OBJECT_ID,
    LEAK_MARKER,
    OTHER_GUID,
    REPO_ROOT,
    TENANT_ID,
    fake_cli,
)

ROLE_TEXT = (REPO_ROOT / role.ROLE_FILE).read_text(encoding="utf-8")
SECRET_READS = role.load_secret_reads(REPO_ROOT)

SUBSCRIPTION_ID = "0a0a0a0a-1b1b-4c2c-8d3d-4e4e4e4e4e4e"
SUBSCRIPTION = f"/subscriptions/{SUBSCRIPTION_ID}"
RESOURCE_GROUP = f"{SUBSCRIPTION}/resourceGroups/rg-example"
MANAGEMENT_GROUPS = "/providers/Microsoft.Management/managementGroups/"
ROLE_GUID = "12121212-3434-4565-8787-909090909090"
OTHER_ROLE_GUID = "21212121-4343-4656-8878-090909090909"
GROUP_ID = "31313131-5353-4757-8979-191919191919"
PARENT_GROUP = "example-parent"

LICENCE_REFUSAL = (
    'ERROR: Bad Request({"error":{"code":"AadPremiumLicenseRequired","message":"The tenant '
    'needs to have Microsoft Entra ID P2 or Microsoft Entra ID Governance license."}})\n'
)
OTHER_REFUSAL = (
    'ERROR: Forbidden({"error":{"code":"Authorization_RequestDenied","message":"'
    f'{LEAK_MARKER} AadPremiumLicenseRequired {AGENT_OBJECT_ID}"}}}})\n'
)


def assigned(
    scope: str = SUBSCRIPTION,
    *,
    number: int = 1,
    guid: str = ROLE_GUID,
    principal: str = AGENT_OBJECT_ID,
    kind: str = "User",
) -> dict[str, Any]:
    """One role assignment, in the shape Azure's API gives it."""
    return {
        "id": f"{scope}{role.AUTHORIZATION}/roleAssignments/{number:08d}-0000-4000-8000-{'0' * 12}",
        "properties": {
            "roleDefinitionId": f"{SUBSCRIPTION}{role.AUTHORIZATION}/roleDefinitions/{guid}",
            "principalId": principal,
            "principalType": kind,
            "scope": scope,
        },
    }


def defined(**changes: Any) -> dict[str, Any]:
    """The live role definition, as Terraform would have applied the repository's file."""
    facts = role.parse_role_text(ROLE_TEXT)
    permissions = {
        "actions": list(facts.actions),
        "notActions": list(facts.not_actions),
        "dataActions": [],
        "notDataActions": [],
    }
    scopes = changes.pop("assignableScopes", [SUBSCRIPTION])
    return {
        "name": ROLE_GUID,
        "properties": {
            "roleName": role.ROLE_NAME,
            "type": "CustomRole",
            "assignableScopes": scopes,
            "permissions": [permissions | changes],
        },
    }


@dataclass
class FakeAzure:
    """A made-up tenant behind ``az rest``. Each test changes only the part it is about.

    ``faults`` maps the end of a read's path to the answer that replaces the real one.
    Lists come ``page_size`` entries at a time, with the service's own next-page field.
    """

    definitions: list[dict[str, Any]] = field(default_factory=lambda: [defined()])
    assignments: list[dict[str, Any]] = field(default_factory=lambda: [assigned()])
    groups: dict[str, list[str]] = field(default_factory=lambda: {GROUP_ID: [OTHER_GUID]})
    visibility: str | None = None
    directory_roles: list[dict[str, Any]] = field(default_factory=list)
    eligible_roles: list[dict[str, Any]] = field(default_factory=list)
    chain: list[str] = field(default_factory=lambda: [PARENT_GROUP, TENANT_ID])
    faults: dict[str, AzAnswer] = field(default_factory=dict)
    page_size: int = 100
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, arguments: Sequence[str]) -> AzAnswer:
        assert arguments[0] == "rest"
        assert arguments[-2:] == ["--output", "json"]
        self.calls.append(list(arguments))
        options = dict(zip(arguments[1::2], arguments[2::2], strict=True))
        parts = urlsplit(options["--url"])
        for ending, answer in self.faults.items():
            if parts.path.endswith(ending):
                return answer
        if options["--method"] == "post":
            return self._ancestors(options["--url"], options["--body"])
        assert set(options) == {"--method", "--url", "--output"}
        assert options["--method"] == "get"
        query = {name: values[-1] for name, values in parse_qs(parts.query).items()}
        service = f"{parts.scheme}://{parts.netloc}"
        if service == role.ARM:
            assert query["api-version"] == "2022-04-01"
            entries = self._azure(parts.path, query.get("$filter"))
        else:
            assert service == "https://graph.microsoft.com"
            entries = self._graph(parts.path, query)
        start = int(query.get("start", "0"))
        page: dict[str, Any] = {"value": entries[start : start + self.page_size]}
        if start + self.page_size < len(entries):
            joined = "&" if parts.query else "?"
            following = f"{options['--url']}{joined}start={start + self.page_size}"
            page["nextLink" if service == role.ARM else "@odata.nextLink"] = following
        return said(page)

    def _ancestors(self, url: str, body: str) -> AzAnswer:
        """The one POST: Resource Graph's query for the subscription's management groups."""
        assert url == role.RESOURCE_GRAPH
        sent = json.loads(body)
        assert sent["subscriptions"] == [SUBSCRIPTION_ID]
        assert "managementGroupAncestorsChain" in sent["query"]
        names = [{"name": name, "displayName": LEAK_MARKER} for name in self.chain]
        return said({"resultTruncated": "false", "data": [{"tenant": TENANT_ID, "chain": names}]})

    def _azure(self, path: str, chosen: str | None) -> list[dict[str, Any]]:
        if path == f"{SUBSCRIPTION}{role.AUTHORIZATION}/roleDefinitions":
            assert chosen == f"roleName eq '{role.ROLE_NAME}'"
            return self.definitions
        scope = path.removesuffix(f"{role.AUTHORIZATION}/roleAssignments")
        assert scope != path, f"unexpected read: {path}"
        # Azure may add what a scope inherits. The check must not rely on it, so this does not.
        here = [each for each in self.assignments if each["properties"]["scope"].startswith(scope)]
        if scope != SUBSCRIPTION:
            assert chosen == "atScope()"
            return here
        if chosen is None:
            return here
        assert chosen == f"assignedTo('{AGENT_OBJECT_ID}')"
        holders = {AGENT_OBJECT_ID, *(g for g, users in self.groups.items() if self._holds(users))}
        return [each for each in here if each["properties"]["principalId"] in holders]

    @staticmethod
    def _holds(users: list[str]) -> bool:
        return AGENT_OBJECT_ID in [user.lower() for user in users]

    def _graph(self, path: str, query: dict[str, str]) -> list[dict[str, Any]]:
        if path == "/v1.0/groups":
            return [{"id": name, "visibility": self.visibility} for name in self.groups]
        if path.startswith("/v1.0/groups/"):
            group = path.removeprefix("/v1.0/groups/").removesuffix("/members")
            return [{"@odata.type": "#microsoft.graph.user", "id": u} for u in self.groups[group]]
        assert query["$filter"] == f"principalId eq '{AGENT_OBJECT_ID}'"
        directory = "/v1.0/roleManagement/directory/"
        if path == f"{directory}roleAssignments":
            return self.directory_roles
        assert path == f"{directory}roleEligibilityScheduleInstances", f"unexpected read: {path}"
        return self.eligible_roles


def said(value: object) -> AzAnswer:
    return AzAnswer(0, json.dumps(value), "")


def refused(error: str) -> AzAnswer:
    return AzAnswer(1, "", error)


def signed_in(event: str = "schedule", /, **changes: str | None) -> dict[str, str]:
    """The job's variables after a sign-in, on ``event``."""
    values: dict[str, str | None] = {
        "GITHUB_EVENT_NAME": event,
        "AZURE_LOGIN": "success",
        "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION_ID,
        **changes,
    }
    return environ(**values)


def judged(azure: FakeAzure, variables: dict[str, str] | None = None) -> CheckOutcome:
    """Judge ``main``'s own text and the fake tenant."""
    return role.judge(variables or signed_in(), FakeGitHub(), azure, REPO_ROOT)


# The role as text ------------------------------------------------------------------


def test_the_repositorys_own_role_passes_as_text() -> None:
    """REQ-013.1: today's file has the fixed shape, reads only, and excludes every secret read."""
    facts = role.parse_role_text(ROLE_TEXT)
    assert facts.actions == ("*/read",)
    assert facts.data_actions == ()
    assert set(SECRET_READS) <= set(facts.not_actions)
    assert role.text_findings(ROLE_TEXT, SECRET_READS) == set()


@pytest.mark.parametrize(
    ("old", "new", "finding"),
    [
        ('"*/read",', '"*/read",\n      "Microsoft.Web/sites/write",', "role-grants-write"),
        ('"*/read",', '"*",', "role-grants-write"),
        ('"*/read",', '"*/read", "Microsoft.Storage/storageAccounts/*",', "role-grants-write"),
        (
            "data_actions = []",
            'data_actions = ["Microsoft.KeyVault/vaults/secrets/getSecret/action"]',
            "role-has-data-actions",
        ),
        *(
            (f'      "{operation}",\n', "", "secret-read-not-excluded")
            for operation in SECRET_READS
        ),
        ('= "User"', '= "ServicePrincipal"', "principal-not-user"),
        ('= "User"', '= "Group"', "principal-not-user"),
    ],
)
def test_each_violation_in_the_text_is_found(old: str, new: str, finding: str) -> None:
    """REQ-013.1: a write, a data action, a missing exclusion or another principal is named."""
    assert old in ROLE_TEXT
    assert role.text_findings(ROLE_TEXT.replace(old, new, 1), SECRET_READS) == {finding}


SCOPE = "  scope       = data.azurerm_subscription.current.id\n"
PERMISSIONS = "  permissions {\n"
LAST_LINE = '  principal_type     = "User"\n}\n'


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # An expression where a literal list belongs.
        ("data_actions = []", "data_actions = var.data_actions"),
        ("data_actions = []", 'data_actions = concat([], ["x"])'),
        ('"*/read",', '"${var.action}",'),
        ('"*/read",', "local.action,"),
        ('"*/read",', '"%{ if true }*%{ endif }/read",'),
        ('"*/read",', '"\\u002a/read",'),
        ('"*/read",', "<<EOT\n*/read\nEOT\n"),
        # Something more than the shape has, or less.
        (PERMISSIONS, '  dynamic "permissions" {\n'),
        (PERMISSIONS, "  count = 0\n" + PERMISSIONS),
        (PERMISSIONS, PERMISSIONS + "    not_data_actions = []\n"),
        (PERMISSIONS, PERMISSIONS + "    actions = []\n"),
        (PERMISSIONS, PERMISSIONS + "    inner {\n    }\n"),
        (PERMISSIONS, "  permissions {\n  }\n" + PERMISSIONS),
        (SCOPE, ""),
        (LAST_LINE, LAST_LINE + 'resource "azurerm_role_assignment" "second" {\n}\n'),
        (LAST_LINE, LAST_LINE + "/* a comment that another reader may end elsewhere */\n"),
        (LAST_LINE, '  principal_type     = "User"\n'),
        # Another name, scope or principal.
        (f'"{role.ROLE_NAME}"', '"another-role"'),
        (SCOPE, "  scope = data.azurerm_management_group.parent.id\n"),
        ("[data.azurerm_subscription.current.id]", '["/"]'),
        (
            "[data.azurerm_subscription.current.id]",
            "[data.azurerm_subscription.current.id, data.azurerm_management_group.parent.id]",
        ),
        ("= var.coding_agent_object_id", f'= "{AGENT_OBJECT_ID}"'),
        ("= var.coding_agent_object_id", "= local.coding_agent_object_id"),
        ('= "User"', "= var.principal_type"),
        # Text that only looks the same.
        ('"*/read",', '"*/re\u0430d",'),
        ('"*/read",', '# a comment\r      "*",\n      "*/read",'),
    ],
)
def test_any_other_shape_is_unreadable(old: str, new: str) -> None:
    """REQ-013.1: the parser refuses what it does not know, and never guesses at it."""
    assert old in ROLE_TEXT
    found = role.text_findings(ROLE_TEXT.replace(old, new, 1), SECRET_READS)
    assert found == {RoleFinding.ROLE_TEXT_UNREADABLE}


@pytest.mark.parametrize("text", ["", "}", "=" * 50, "a {\n" * 5000, INJECTION])
def test_a_text_that_is_no_role_is_unreadable(text: str) -> None:
    """REQ-013.1: an empty, broken or hostile file is a finding, not a crash."""
    assert role.text_findings(text, SECRET_READS) == {RoleFinding.ROLE_TEXT_UNREADABLE}


def test_a_pull_request_is_judged_by_its_own_text() -> None:
    """REQ-013.1, REQ-008.1: the head's file is read as data, and main's live role still counts."""
    widened = ROLE_TEXT.replace('"*/read"', '"*"')
    github = FakeGitHub(contents={role.ROLE_FILE: widened})
    azure = FakeAzure(assignments=[])
    outcome = role.judge(signed_in("pull_request_target"), github, azure, REPO_ROOT)
    assert outcome.findings == ("role-grants-write", "assignment-count")
    assert github.requests[-1].full_url.endswith(f"{role.ROLE_FILE}?ref={HEAD}")


def test_main_is_judged_only_where_there_is_no_pull_request(tmp_path: Path) -> None:
    """REQ-013.1: the schedule and a manual run read main's file; any other event is refused."""
    github = FakeGitHub()
    for event in ("schedule", "workflow_dispatch"):
        assert role.role_text(signed_in(event), github, REPO_ROOT) == ROLE_TEXT
    assert github.requests == []
    for event in ("pull_request", "push", ""):
        with pytest.raises(GateError, match="no role text"):
            role.role_text(signed_in(event), github, REPO_ROOT)
    with pytest.raises(GateError, match="cannot be read"):
        role.role_text(signed_in(), github, tmp_path)
    with pytest.raises(GateError, match="status 404"):
        role.role_text(signed_in("pull_request_target"), github, REPO_ROOT)


# The live role ----------------------------------------------------------------------


def test_a_role_that_only_reads_passes_and_says_what_graph_said() -> None:
    """REQ-013.1: the pass tells apart no eligible role and a tenant that cannot have one."""
    with_licence = judged(FakeAzure())
    assert with_licence.status is CheckStatus.PASS
    assert with_licence.note == "the role only reads; the user has no eligible directory role"
    refusal = {"/roleEligibilityScheduleInstances": refused(LICENCE_REFUSAL)}
    without = judged(FakeAzure(faults=refusal))
    assert without.status is CheckStatus.PASS
    assert without.note.endswith("no licence for eligible directory roles, so none exists")


@pytest.mark.parametrize(
    ("azure", "findings"),
    [
        (FakeAzure(definitions=[defined(actions=["*"])]), ["role-grants-write"]),
        (FakeAzure(definitions=[defined(dataActions=["*"])]), ["role-has-data-actions"]),
        (FakeAzure(definitions=[defined(notActions=[])]), ["secret-read-not-excluded"]),
        # The role is not there, as before Terraform applies it.
        (FakeAzure(definitions=[], assignments=[]), ["assignment-count"]),
        (FakeAzure(assignments=[]), ["assignment-count"]),
        (
            FakeAzure(assignments=[assigned(), assigned(number=2, principal=OTHER_GUID)]),
            ["assignment-count"],
        ),
        (FakeAzure(assignments=[assigned(RESOURCE_GROUP)]), ["assignment-count"]),
        (
            FakeAzure(definitions=[defined(assignableScopes=[SUBSCRIPTION, RESOURCE_GROUP])]),
            ["assignment-count"],
        ),
        (FakeAzure(assignments=[assigned(kind="ServicePrincipal")]), ["principal-not-user"]),
        (FakeAzure(assignments=[assigned(kind="Group")]), ["principal-not-user"]),
        (FakeAzure(assignments=[assigned(kind="ForeignGroup")]), ["principal-not-user"]),
        # Another role: at a resource group, at each management group, and through a group.
        *(
            (
                FakeAzure(
                    assignments=[assigned(), assigned(scope, number=2, guid=OTHER_ROLE_GUID)]
                ),
                ["other-role"],
            )
            for scope in (
                SUBSCRIPTION,
                RESOURCE_GROUP,
                f"{MANAGEMENT_GROUPS}{PARENT_GROUP}",
                f"{MANAGEMENT_GROUPS}{TENANT_ID}",
            )
        ),
        (
            FakeAzure(
                assignments=[
                    assigned(),
                    assigned(number=2, guid=OTHER_ROLE_GUID, principal=GROUP_ID, kind="Group"),
                ],
                groups={GROUP_ID: [AGENT_OBJECT_ID]},
            ),
            ["other-role", "group-member"],
        ),
        (FakeAzure(groups={GROUP_ID: [OTHER_GUID, AGENT_OBJECT_ID.upper()]}), ["group-member"]),
        (FakeAzure(directory_roles=[{"id": "x"}]), ["directory-role"]),
        (FakeAzure(eligible_roles=[{"id": "x"}]), ["directory-role"]),
    ],
)
def test_each_live_violation_is_found(azure: FakeAzure, findings: list[str]) -> None:
    """REQ-013.1: drift in the role, its assignment or its user is named, and nothing else is."""
    assert list(judged(azure).findings) == findings


def test_an_assignment_of_another_principal_is_no_finding() -> None:
    """REQ-013.1: other people's roles and groups in the tenant are not this check's business."""
    others = [
        assigned(scope, number=number, guid=OTHER_ROLE_GUID, principal=OTHER_GUID, kind=kind)
        for number, (scope, kind) in enumerate(
            [(SUBSCRIPTION, "Group"), (f"{MANAGEMENT_GROUPS}{PARENT_GROUP}", "User")], start=2
        )
    ]
    assert judged(FakeAzure(assignments=[assigned(), *others])).findings == ()


def test_every_page_of_every_list_is_read() -> None:
    """REQ-013.1: a violation on the last page of a list is found like one on the first."""
    crowd = [assigned(number=n, guid=OTHER_ROLE_GUID, principal=OTHER_GUID) for n in range(2, 7)]
    groups = {f"{n:08d}-0000-4000-8000-{'1' * 12}": [OTHER_GUID] * 5 for n in range(5)}
    groups[GROUP_ID] = [*[OTHER_GUID] * 4, AGENT_OBJECT_ID]
    extra = assigned(RESOURCE_GROUP, number=9, guid=OTHER_ROLE_GUID)
    azure = FakeAzure(assignments=[*crowd, assigned(), extra], groups=groups, page_size=1)
    assert judged(azure).findings == ("other-role", "group-member")


# What is no answer -------------------------------------------------------------------

ANCESTORS = "/resources"
ELIGIBLE = "/roleEligibilityScheduleInstances"
ASSIGNMENTS = f"{role.AUTHORIZATION}/roleAssignments"
ELSEWHERE = {"value": [], "nextLink": "https://example.invalid/x"}


def without_permissions() -> dict[str, Any]:
    """The live role definition with an empty list where its permissions belong."""
    definition = defined()
    definition["properties"]["permissions"] = []
    return definition


def ancestors(**changes: Any) -> AzAnswer:
    """Resource Graph's answer, with ``changes`` made to it."""
    rows = [{"tenant": TENANT_ID, "chain": [{"name": TENANT_ID}]}]
    return said({"resultTruncated": "false", "data": rows} | changes)


@pytest.mark.parametrize(
    ("azure", "what"),
    [
        # Any error from Graph but the licence one, and that one from any other read.
        (FakeAzure(faults={ELIGIBLE: refused(OTHER_REFUSAL)}), "the user's eligible directory"),
        (FakeAzure(faults={ELIGIBLE: refused("ERROR: x")}), "the user's eligible directory"),
        (FakeAzure(faults={ELIGIBLE: refused("")}), "the user's eligible directory roles"),
        (
            FakeAzure(faults={ELIGIBLE: refused('ERROR: Bad Request({"error":"x"})')}),
            "the user's eligible directory roles",
        ),
        (
            FakeAzure(faults={ELIGIBLE: refused(LICENCE_REFUSAL.replace("Required", "Needed"))}),
            "the user's eligible directory roles",
        ),
        (
            FakeAzure(faults={"directory/roleAssignments": refused(LICENCE_REFUSAL)}),
            "the user's directory roles",
        ),
        (FakeAzure(faults={"/groups": refused(LICENCE_REFUSAL)}), "the tenant's groups"),
        (FakeAzure(faults={"/members": refused(OTHER_REFUSAL)}), "a group's members"),
        (FakeAzure(faults={"/roleDefinitions": refused(OTHER_REFUSAL)}), "the role definition"),
        (
            FakeAzure(faults={SUBSCRIPTION + ASSIGNMENTS: refused(OTHER_REFUSAL)}),
            "the role's assignments",
        ),
        (
            FakeAzure(faults={TENANT_ID + ASSIGNMENTS: refused(OTHER_REFUSAL)}),
            "the role assignments at a management group",
        ),
        (FakeAzure(faults={ANCESTORS: refused(OTHER_REFUSAL)}), "the management groups above"),
        # An answer that is cut short, or is not one.
        (FakeAzure(faults={ANCESTORS: ancestors(resultTruncated="true")}), "expected shape"),
        (FakeAzure(faults={ANCESTORS: ancestors(data=[])}), "expected shape"),
        (
            FakeAzure(faults={ANCESTORS: ancestors(data=[{"tenant": TENANT_ID, "chain": None}])}),
            "expected shape",
        ),
        (FakeAzure(chain=[PARENT_GROUP]), "does not reach the tenant's root"),
        (FakeAzure(chain=["../../x", TENANT_ID]), "expected shape"),
        (FakeAzure(faults={"/roleDefinitions": AzAnswer(0, "", "")}), "not JSON"),
        (FakeAzure(faults={"/roleDefinitions": said([])}), "expected shape"),
        (FakeAzure(faults={"/groups": said({"value": [{"id": None}]})}), "expected shape"),
        (FakeAzure(faults={"/members": said({"value": ["x"]})}), "expected shape"),
        (FakeAzure(faults={"/roleDefinitions": said(ELSEWHERE)}), "not on the same service"),
        (FakeAzure(definitions=[defined(actions=None)]), "expected shape"),
        (FakeAzure(definitions=[defined(), defined()]), "expected shape"),
        (FakeAzure(definitions=[without_permissions()]), "expected shape"),
        # A list that this identity cannot see all of.
        (FakeAzure(visibility="HiddenMembership"), "hides its members"),
    ],
)
def test_a_read_that_gives_no_full_answer_fails_the_check(
    azure: FakeAzure, what: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-013.1: a refused, cut or odd read fails, and its text never reaches the log."""
    assert run_check(role.CHECK, lambda: judged(azure)) == 2
    printed = capsys.readouterr()
    assert printed.out.startswith("read-only-role: FAIL: the check could not be made: ")
    assert what in printed.out
    assert printed.err == ""
    for private in (LEAK_MARKER, AGENT_OBJECT_ID, SUBSCRIPTION_ID, TENANT_ID, "RequestDenied"):
        assert private not in printed.out


def test_a_list_that_never_ends_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """REQ-013.1: the pages of one list are bounded."""
    monkeypatch.setattr(role, "MAX_PAGES", 3)
    azure = FakeAzure(groups={GROUP_ID: [OTHER_GUID] * 4}, page_size=1)
    with pytest.raises(GateError, match="a group's members: the list has more than 3 pages"):
        judged(azure)


def test_a_list_that_lacks_the_roles_own_assignment_is_not_believed() -> None:
    """REQ-013.1: a filter that answers with nothing must not read as "no other role"."""

    def forgetful(arguments: Sequence[str]) -> AzAnswer:
        if any("assignedTo" in each for each in arguments):
            return said({"value": []})
        return FakeAzure()(arguments)

    with pytest.raises(GateError, match="lacks the role's own assignment"):
        role.judge(signed_in(), FakeGitHub(), forgetful, REPO_ROOT)


# The sign-in, the output and az itself ---------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"AZURE_LOGIN": "failure"},
        {"AZURE_LOGIN": "skipped"},
        {"AZURE_LOGIN": ""},
        {"AZURE_LOGIN": None},
        {"AZURE_SUBSCRIPTION_ID": ""},
        {"AZURE_SUBSCRIPTION_ID": None},
        {"AZURE_SUBSCRIPTION_ID": f"{SUBSCRIPTION_ID}/../x"},
    ],
)
def test_a_missing_secret_or_a_failed_sign_in_is_a_finding(changes: dict[str, str | None]) -> None:
    """REQ-013.1, REQ-152.1: with no sign-in the check fails, and asks Azure nothing."""
    azure = FakeAzure()
    assert judged(azure, signed_in(**changes)).findings == ("sign-in-failed",)
    assert azure.calls == []


def test_the_findings_reach_the_log_and_the_jobs_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-013.1: report-drift gets the words the log has, in the list's own order."""
    output = tmp_path / "output"
    output.write_text("earlier=1\n", encoding="utf-8")
    azure = FakeAzure(
        definitions=[defined(actions=["*"])],
        directory_roles=[{"id": LEAK_MARKER}],
        groups={GROUP_ID: [AGENT_OBJECT_ID]},
    )
    variables = signed_in(GITHUB_OUTPUT=str(output))

    def check() -> CheckOutcome:
        return role.publish(judged(azure, variables), variables)

    assert run_check(role.CHECK, check) == 1
    words = ["role-grants-write", "group-member", "directory-role"]
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"read-only-role: FAIL: {word}" for word in words]
    written = output.read_text(encoding="utf-8")
    assert written == f"earlier=1\nfindings={' '.join(words)}\n"


@pytest.mark.parametrize("path", [None, "", "missing/output"])
def test_a_result_that_cannot_be_published_fails(path: str | None, tmp_path: Path) -> None:
    """REQ-013.1: report-drift must never take a lost result for a pass."""
    variables = {} if path is None else {"GITHUB_OUTPUT": path and str(tmp_path / path)}
    with pytest.raises(GateError, match=r"OUTPUT is not set|output cannot be written"):
        role.publish(CheckOutcome(role.CHECK), variables)


def test_a_policy_without_secret_reads_fails_the_check(tmp_path: Path, policy_text: str) -> None:
    """REQ-013.1: an empty list of secret reads is no reason to pass."""
    policy = tmp_path / role.POLICY
    policy.parent.mkdir(parents=True)
    with pytest.raises(GateError, match="cannot be read"):
        role.load_secret_reads(tmp_path)
    policy.write_text(re.sub(r', armOperation = "[^"]*"', "", policy_text), "utf-8")
    with pytest.raises(GateError, match="names no Azure operation"):
        role.load_secret_reads(tmp_path)


@pytest.fixture
def az(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Path]:
    """Put a fake ``az`` on an otherwise empty PATH, beside a variable it must not get."""

    def install(**parts: Any) -> Path:
        record = tmp_path / "record"
        fake_cli(tmp_path / "bin" / "az", record=record, **parts)
        return record

    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("AZURE_CORE_ONLY_SHOW_ERRORS", "no")
    return install


def test_az_runs_quietly_and_its_streams_are_captured(
    az: Callable[..., Path], capfd: pytest.CaptureFixture[str]
) -> None:
    """REQ-013.1: what az prints reaches neither the log nor a repr."""
    record = az(stdout=LEAK_MARKER, stderr=LEAK_MARKER, status=3)
    answer = role.run_az(["rest", "--method", "get"])
    assert (answer.status, answer.output, answer.error) == (3, LEAK_MARKER, LEAK_MARKER)
    assert LEAK_MARKER not in repr(answer)
    printed = capfd.readouterr()
    assert (printed.out, printed.err) == ("", "")
    assert record.read_text("utf-8").splitlines()[:5] == [
        "rest",
        "--method",
        "get",
        "AZURE_CORE_COLLECT_TELEMETRY=no",
        "AZURE_CORE_ONLY_SHOW_ERRORS=yes",
    ]


def test_an_az_that_is_missing_broken_or_slow_fails_the_check(
    az: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ-013.1: the CLI's own faults stop the check, and it waits for a bounded time."""
    with pytest.raises(GateError, match="not on this runner"):
        role.run_az(["rest"])
    az()
    (tmp_path / "bin" / "az").write_text("#!/missing/interpreter\n", "utf-8")
    with pytest.raises(GateError, match="could not be run"):
        role.run_az(["rest"])
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setattr(role, "TIMEOUT_SECONDS", 0.2)
    az(sleep=5)
    with pytest.raises(GateError, match="in time"):
        role.run_az(["rest"])
