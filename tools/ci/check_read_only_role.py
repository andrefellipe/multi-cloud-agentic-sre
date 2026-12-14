"""The ``read-only-role`` check: the coding agent's Azure role still only reads.

REQ-013.1, BR6.8 and SD-11. The job runs ``main``'s copy of this script on
``pull_request_target``, every day, and on a manual run::

    python3 tools/ci/check_read_only_role.py

It judges the role twice, and fails on what it finds in either place:

1. **As text.** ``infra/azure/permanent/coding_agent_role.tf``, read at the pull
   request's head as data, or from ``main`` on the schedule and on a manual run. A
   narrow parser accepts the file's fixed shape alone. A variable, a function, another
   block or an attribute it does not know makes the text ``role-text-unreadable``.
2. **Live,** once ``azure/login`` has signed in as the role-check identity. The role
   definition of that name, its one assignment, and everything else the user of that
   assignment holds: other Azure roles from the management groups above the subscription
   down to its resources, groups, and Entra directory roles, active or eligible.

The role itself passes when every action ends in ``/read``, it has no data actions, and
its ``not_actions`` name every Azure operation in the guard policy's ``secretReads``.

**What it says.** The findings are the words of ``RoleFinding`` and nothing else:

- ``role-grants-write``, ``role-has-data-actions``, ``secret-read-not-excluded``: the
  role, as text or live;
- ``role-text-unreadable``: the Terraform file does not have its fixed shape;
- ``assignment-count``: the live role is missing, is not assigned exactly once, or is
  assigned or assignable elsewhere than at the subscription;
- ``principal-not-user``: it is assigned to something other than a user;
- ``other-role``, ``group-member``, ``directory-role``: what else the user holds;
- ``sign-in-failed``: ``azure/login`` did not sign in, or the subscription's ID is missing.

They go to the log, and to the job's output for ``report_drift.py``. An ID, a name, the
pull request's text and Azure's own answers stay in memory: ``az`` is run with both its
streams captured, and neither is ever printed.

**It fails closed.** A read that is refused, is cut short or has an unexpected shape means
that the check could not be made. The log then names the read in fixed text, and the job
fails with no finding. One refusal is an answer: Microsoft Graph's licence error for the
eligible directory roles means that the tenant cannot hold any, and a pass says so.

Exit status: 0 pass, 1 a finding, 2 the check could not be made. The job fails on 1 and 2.
Standard library only.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, NoReturn

from gate_github import (
    CheckOutcome,
    GateError,
    GitHub,
    Opener,
    RoleFinding,
    default_opener,
    read_pull_request,
    read_request,
    run_check,
)

ROOT: Final = Path(__file__).resolve().parents[2]
"""The checkout this script is in. In the gate's jobs that is ``main``."""
sys.path.insert(0, str(ROOT / "tools" / "claude-hooks"))

from sre_guard.policy import PolicyError, load_policy  # noqa: E402 - its folder is added above

CHECK: Final = "read-only-role"
POLICY: Final = "tools/claude-hooks/guard-policy.toml"
ROLE_FILE: Final = "infra/azure/permanent/coding_agent_role.tf"
ROLE_NAME: Final = "sre-lab-coding-agent-read-only"

PULL_REQUEST: Final = "pull_request_target"
ON_MAIN: Final = ("schedule", "workflow_dispatch")

ARM: Final = "https://management.azure.com"
GRAPH: Final = "https://graph.microsoft.com/v1.0"
NEXT_PAGE: Final = {ARM: "nextLink", GRAPH: "@odata.nextLink"}
"""The field that holds the URL of a list's next page, for each service."""
AUTHORIZATION: Final = "/providers/Microsoft.Authorization"
AUTHORIZATION_VERSION: Final = "2022-04-01"
RESOURCE_GRAPH: Final = f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version=2021-03-01"
ANCESTORS_QUERY: Final = (
    "resourcecontainers | where type =~ 'microsoft.resources/subscriptions' "
    "| project tenant = tenantId, chain = properties.managementGroupAncestorsChain"
)
LICENCE_ERROR: Final = "AadPremiumLicenseRequired"
"""What Graph answers for eligible roles in a tenant with no licence that has them."""
HIDDEN_MEMBERSHIP: Final = "HiddenMembership"
"""A group whose members the identity's ``GroupMember.Read.All`` does not let it list."""

MAX_PAGES: Final = 100
TIMEOUT_SECONDS: Final = 60.0
AZ_VARIABLES: Final = ("HOME", "PATH", "AZURE_CONFIG_DIR")
"""All that ``az`` gets of the job's environment."""
AZ_SETTINGS: Final = {"AZURE_CORE_ONLY_SHOW_ERRORS": "yes", "AZURE_CORE_COLLECT_TELEMETRY": "no"}

GUID: Final = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
MANAGEMENT_GROUP: Final = re.compile(r"[A-Za-z0-9_().-]{1,90}")


# --- The data types ----------------------------------------------------------------


class RoleSource(StrEnum):
    PR_TERRAFORM = "pr-terraform"
    LIVE = "live"


class PrincipalType(StrEnum):
    USER = "User"
    SERVICE_PRINCIPAL = "ServicePrincipal"
    GROUP = "Group"
    OTHER = "Other"


@dataclass(frozen=True, slots=True)
class RoleAssignmentFact:
    """Who the role is assigned to, and how much else that principal holds: never an ID.

    The counts are read from Azure and Graph. They stay 0 for the Terraform text.
    """

    principal_type: PrincipalType
    other_role_count: int = 0
    group_count: int = 0
    directory_role_count: int = 0


@dataclass(frozen=True, slots=True)
class ReadOnlyRoleFacts:
    """What the check reads about the role, from the Terraform text or from Azure."""

    source: RoleSource
    actions: tuple[str, ...]
    not_actions: tuple[str, ...]
    data_actions: tuple[str, ...]
    assignments: tuple[RoleAssignmentFact, ...]


def role_findings(facts: ReadOnlyRoleFacts, secret_reads: Sequence[str]) -> set[RoleFinding]:
    """Return what is wrong with the role, given the operations it must exclude."""
    excluded = {operation.casefold() for operation in facts.not_actions}
    broken = {
        RoleFinding.ROLE_GRANTS_WRITE: any(
            not action.casefold().endswith("/read") for action in facts.actions
        ),
        RoleFinding.ROLE_HAS_DATA_ACTIONS: bool(facts.data_actions),
        RoleFinding.SECRET_READ_NOT_EXCLUDED: any(
            operation.casefold() not in excluded for operation in secret_reads
        ),
        RoleFinding.ASSIGNMENT_COUNT: len(facts.assignments) != 1,
        RoleFinding.PRINCIPAL_NOT_USER: any(
            each.principal_type is not PrincipalType.USER for each in facts.assignments
        ),
        RoleFinding.OTHER_ROLE: any(each.other_role_count for each in facts.assignments),
        RoleFinding.GROUP_MEMBER: any(each.group_count for each in facts.assignments),
        RoleFinding.DIRECTORY_ROLE: any(each.directory_role_count for each in facts.assignments),
    }
    return {finding for finding, found in broken.items() if found}


# --- The role as text --------------------------------------------------------------


class UnreadableRoleError(Exception):
    """The Terraform text does not have the file's fixed shape. It carries none of it."""


@dataclass(frozen=True, slots=True)
class Reference:
    """A bare name in the text, such as ``var.coding_agent_object_id``."""

    path: str


type Value = str | Reference | tuple[str | Reference, ...]


@dataclass(frozen=True, slots=True)
class Block:
    """A block of the text: its type and labels, its attributes, and the blocks in it."""

    header: tuple[str, ...]
    attributes: Mapping[str, Value]
    blocks: tuple["Block", ...]


TOKEN: Final = re.compile(
    r"""
      (?P<skip>[ ]+|\#[^\n]*)          # spaces, or a comment to the end of its line
    | (?P<line>\n)
    | (?P<text>"[^"\\$%\n]*")          # a string with no template and no escape in it
    | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
    | (?P<mark>[{}\[\]=,])
    """,
    re.VERBOSE,
)

DEFINITION: Final = ("resource", "azurerm_role_definition", "coding_agent_read_only")
ASSIGNMENT: Final = ("resource", "azurerm_role_assignment", "coding_agent_read_only")
SUBSCRIPTION: Final = Reference("data.azurerm_subscription.current.id")
ROLE_REFERENCE: Final = Reference(
    "azurerm_role_definition.coding_agent_read_only.role_definition_resource_id"
)
VARIABLE: Final = re.compile(r"var\.[a-z_]+")


class _Reader:
    """Reads blocks of attributes from the text, and refuses everything else.

    Terraform's language has more: expressions, templates, functions, heredocs. None of
    them has a token here, so a text that uses one is unreadable and never misread.
    """

    def __init__(self, text: str) -> None:
        if not text.isascii() or not text.replace("\n", "").isprintable():
            raise UnreadableRoleError
        self._tokens: list[tuple[str, str]] = []
        place = 0
        while place < len(text):
            found = TOKEN.match(text, place)
            if found is None or found.lastgroup is None:
                raise UnreadableRoleError
            if found.lastgroup != "skip":
                self._tokens.append((found.lastgroup, found[0]))
            place = found.end()
        self._tokens.append(("line", "\n"))
        self._at = 0

    def blocks(self) -> list[Block]:
        """Return the blocks of the whole text."""
        found = []
        self._skip_lines()
        while self._at < len(self._tokens):
            found.append(self._block((self._take("name"),), nested=False))
            self._skip_lines()
        return found

    def _block(self, header: tuple[str, ...], *, nested: bool) -> Block:
        while self._next("text"):
            header = (*header, self._take("text")[1:-1])
        self._mark("{")
        self._take("line")
        attributes: dict[str, Value] = {}
        blocks: list[Block] = []
        self._skip_lines()
        while not self._next("mark"):
            name = self._take("name")
            if self._next("mark", "="):
                self._mark("=")
                if name in attributes:
                    raise UnreadableRoleError
                attributes[name] = self._value()
                self._take("line")
            elif nested:
                raise UnreadableRoleError
            else:
                blocks.append(self._block((name,), nested=True))
            self._skip_lines()
        self._mark("}")
        self._take("line")
        return Block(header, attributes, tuple(blocks))

    def _value(self) -> Value:
        if not self._next("mark"):
            return self._item()
        self._mark("[")
        items: list[str | Reference] = []
        self._skip_lines()
        while not self._next("mark"):
            items.append(self._item())
            self._skip_lines()
            if not self._next("mark", ","):
                break
            self._mark(",")
            self._skip_lines()
        self._mark("]")
        return tuple(items)

    def _item(self) -> str | Reference:
        if self._next("text"):
            return self._take("text")[1:-1]
        return Reference(self._take("name"))

    def _next(self, kind: str, text: str | None = None) -> bool:
        """Say whether the next token is of this kind, and is ``text`` where one is given."""
        if self._at >= len(self._tokens):
            return False
        found = self._tokens[self._at]
        return found[0] == kind and text in (None, found[1])

    def _take(self, kind: str) -> str:
        if not self._next(kind):
            raise UnreadableRoleError
        self._at += 1
        return self._tokens[self._at - 1][1]

    def _mark(self, text: str) -> None:
        if self._take("mark") != text:
            raise UnreadableRoleError

    def _skip_lines(self) -> None:
        while self._next("line"):
            self._at += 1


def parse_role_text(text: str) -> ReadOnlyRoleFacts:
    """Read the role from its Terraform text, or raise UnreadableRoleError.

    The text holds one role definition and one assignment of it, each with exactly the
    attributes below. The subscription is the definition's scope, its only assignable
    scope and the assignment's scope. The permissions are literal lists. The principal's
    ID comes from a variable, so it is never in the repository.
    """
    blocks = _Reader(text).blocks()
    by_header = {block.header: block for block in blocks}
    if len(blocks) != 2 or set(by_header) != {DEFINITION, ASSIGNMENT}:
        raise UnreadableRoleError
    definition, assignment = by_header[DEFINITION], by_header[ASSIGNMENT]
    if len(definition.blocks) != 1 or definition.blocks[0].header != ("permissions",):
        raise UnreadableRoleError
    description = definition.attributes.get("description")
    principal_id = assignment.attributes.get("principal_id")
    principal_type = assignment.attributes.get("principal_type")
    if (
        not isinstance(description, str)
        or not isinstance(principal_id, Reference)
        or VARIABLE.fullmatch(principal_id.path) is None
        or not isinstance(principal_type, str)
        or definition.attributes
        != {
            "name": ROLE_NAME,
            "scope": SUBSCRIPTION,
            "description": description,
            "assignable_scopes": (SUBSCRIPTION,),
        }
        or assignment.attributes
        != {
            "scope": SUBSCRIPTION,
            "role_definition_id": ROLE_REFERENCE,
            "principal_id": principal_id,
            "principal_type": principal_type,
        }
        or assignment.blocks
    ):
        raise UnreadableRoleError
    permissions = definition.blocks[0].attributes
    if set(permissions) != {"actions", "not_actions", "data_actions"}:
        raise UnreadableRoleError
    return ReadOnlyRoleFacts(
        source=RoleSource.PR_TERRAFORM,
        actions=_literals(permissions["actions"]),
        not_actions=_literals(permissions["not_actions"]),
        data_actions=_literals(permissions["data_actions"]),
        assignments=(RoleAssignmentFact(_principal_type(principal_type)),),
    )


def _literals(value: Value) -> tuple[str, ...]:
    """Return a list whose every item is a literal string."""
    if not isinstance(value, tuple):
        raise UnreadableRoleError
    texts = tuple(item for item in value if isinstance(item, str))
    if len(texts) != len(value):
        raise UnreadableRoleError
    return texts


def _principal_type(value: object) -> PrincipalType:
    """Return the principal type that ``value`` names; a missing or unknown one is OTHER."""
    return next((each for each in PrincipalType if each.value == value), PrincipalType.OTHER)


def text_findings(text: str, secret_reads: Sequence[str]) -> set[RoleFinding]:
    """Judge the role's Terraform text."""
    try:
        facts = parse_role_text(text)
    except UnreadableRoleError:
        return {RoleFinding.ROLE_TEXT_UNREADABLE}
    return role_findings(facts, secret_reads)


def role_text(environ: Mapping[str, str], opener: Opener, root: Path) -> str:
    """Return the Terraform text to judge: the pull request's, or ``main``'s."""
    event = environ.get("GITHUB_EVENT_NAME", "")
    if event == PULL_REQUEST:
        request = read_request(environ)
        github = GitHub(request.repository, request.token, opener)
        return github.file_text(ROLE_FILE, read_pull_request(github, request).head_sha)
    if event not in ON_MAIN:
        raise GateError("this event has no role text to check")
    try:
        return (root / ROLE_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise GateError(f"main's {ROLE_FILE} cannot be read") from None


# --- Azure and Microsoft Graph, through az rest --------------------------------------


@dataclass(frozen=True, slots=True)
class AzAnswer:
    """What one ``az`` call gave. Its texts can hold an ID, so they stay out of any repr."""

    status: int
    output: str = field(repr=False)
    error: str = field(repr=False)


type AzRunner = Callable[[Sequence[str]], AzAnswer]


def run_az(arguments: Sequence[str]) -> AzAnswer:
    """Run ``az`` with these arguments and no shell, and capture all that it prints."""
    path = shutil.which("az")
    if path is None:
        raise GateError("the Azure CLI is not on this runner")
    env = {name: os.environ[name] for name in AZ_VARIABLES if name in os.environ}
    try:
        done = subprocess.run(  # noqa: S603 - the runner's own az, with arguments built here
            [path, *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=env | AZ_SETTINGS,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GateError("the Azure CLI did not answer in time") from None
    except OSError:
        raise GateError("the Azure CLI could not be run") from None
    return AzAnswer(
        done.returncode,
        done.stdout.decode("utf-8", errors="replace"),
        done.stderr.decode("utf-8", errors="replace"),
    )


class ReadFailedError(GateError):
    """``az rest`` failed. ``code`` is the service's error code, kept for comparing only."""

    def __init__(self, what: str, code: str | None) -> None:
        super().__init__(f"{what}: the read failed")
        self.code = code


def _error_code(printed: str) -> str | None:
    """Return the error code in what ``az rest`` printed, if there is one.

    ``az`` prints ``ERROR: <the status's reason>(<the service's answer>)``, and both Azure
    and Graph answer ``{"error": {"code": ..., "message": ...}}``.
    """
    start, end = printed.find("({"), printed.rfind("})")
    if not 0 <= start < end:
        return None
    try:
        error = json.loads(printed[start + 1 : end + 1])["error"]
        code = error["code"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return code if isinstance(code, str) else None


class Azure:
    """Reads Azure and Microsoft Graph with the sign-in that ``azure/login`` left.

    ``what`` names each read in an error message, so it is always fixed text.
    """

    def __init__(self, run: AzRunner) -> None:
        self._run = run

    def get_list(
        self, service: str, path: str, what: str, query: Mapping[str, str]
    ) -> list[dict[str, Any]]:
        """Return every entry of the list at ``path``, from all of its pages."""
        text = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
        url = f"{service}{path}" + (f"?{text}" if text else "")
        entries: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            page = self._rest(["--method", "get", "--url", url], what)
            entries.extend(_objects(page, "value", what))
            following = page.get(NEXT_PAGE[service])
            if following in (None, ""):
                return entries
            if not isinstance(following, str) or not following.startswith(f"{service}/"):
                raise GateError(f"{what}: the next page is not on the same service")
            url = following
        raise GateError(f"{what}: the list has more than {MAX_PAGES} pages")

    def management_groups(self, subscription_id: str) -> list[str]:
        """Return the names of the management groups above the subscription, the root included.

        Resource Graph takes its query in a POST. It is a read, and the only one here that is
        not a GET: the GET that gives the chain needs the right to read management groups too.
        """
        what = "the management groups above the subscription"
        body = {
            "subscriptions": [subscription_id],
            "query": ANCESTORS_QUERY,
            "options": {"resultFormat": "objectArray"},
        }
        answer = self._rest(
            ["--method", "post", "--url", RESOURCE_GRAPH, "--body", json.dumps(body)], what
        )
        rows = _objects(answer, "data", what)
        if len(rows) != 1 or answer.get("resultTruncated") != "false":
            _unexpected(what)
        names = [_text(group, "name", what) for group in _objects(rows[0], "chain", what)]
        if any(MANAGEMENT_GROUP.fullmatch(name) is None for name in names):
            _unexpected(what)
        # The root group's ID is the tenant's, so a chain without it has been cut.
        if _text(rows[0], "tenant", what).casefold() not in {name.casefold() for name in names}:
            raise GateError(f"{what}: the chain does not reach the tenant's root")
        return names

    def _rest(self, arguments: Sequence[str], what: str) -> dict[str, Any]:
        """Run one ``az rest`` and return the JSON object it prints."""
        answer = self._run(["rest", *arguments, "--output", "json"])
        if answer.status != 0:
            raise ReadFailedError(what, _error_code(answer.error))
        try:
            value = json.loads(answer.output)
        except (ValueError, RecursionError):
            raise GateError(f"{what}: the answer is not JSON") from None
        return value if isinstance(value, dict) else _unexpected(what)


def _unexpected(what: str) -> NoReturn:
    raise GateError(f"{what}: the answer does not have the expected shape")


def _object(entry: Mapping[str, Any], key: str, what: str) -> dict[str, Any]:
    value = entry.get(key)
    return value if isinstance(value, dict) else _unexpected(what)


def _objects(entry: Mapping[str, Any], key: str, what: str) -> list[dict[str, Any]]:
    value = entry.get(key)
    if not isinstance(value, list) or not all(isinstance(each, dict) for each in value):
        _unexpected(what)
    return value


def _text(entry: Mapping[str, Any], key: str, what: str) -> str:
    value = entry.get(key)
    return value if isinstance(value, str) and value else _unexpected(what)


def _texts(entry: Mapping[str, Any], key: str, what: str) -> tuple[str, ...]:
    value = entry.get(key)
    if not isinstance(value, list) or not all(isinstance(each, str) for each in value):
        _unexpected(what)
    return tuple(value)


def _guid(text: str, what: str) -> str:
    """Return ``text`` in lower case when it is a GUID: the services vary in how they write one."""
    return text.lower() if GUID.fullmatch(text) else _unexpected(what)


# --- The live role and its user -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class RoleDefinition:
    """The live role definition. ``guid`` is the last part of its ID."""

    guid: str
    actions: tuple[str, ...]
    not_actions: tuple[str, ...]
    data_actions: tuple[str, ...]
    assignable_scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Assignment:
    """One live role assignment, with its IDs in lower case."""

    id: str
    scope: str
    role_guid: str
    principal_id: str
    principal_type: PrincipalType


def read_definition(azure: Azure, subscription: str) -> RoleDefinition | None:
    """Return the role definition of the fixed name, or None when Azure has none.

    Azure keeps custom role names unique in a tenant, so two of them are an odd answer.
    """
    what = "the role definition"
    query = {"api-version": AUTHORIZATION_VERSION, "$filter": f"roleName eq '{ROLE_NAME}'"}
    entries = azure.get_list(ARM, f"{subscription}{AUTHORIZATION}/roleDefinitions", what, query)
    named = [
        entry
        for entry in entries
        if _text(_object(entry, "properties", what), "roleName", what).casefold() == ROLE_NAME
    ]
    if not named:
        return None
    if len(named) != 1:
        _unexpected(what)
    properties = _object(named[0], "properties", what)
    permissions = _objects(properties, "permissions", what)
    if len(permissions) != 1:
        _unexpected(what)
    return RoleDefinition(
        guid=_guid(_text(named[0], "name", what), what),
        actions=_texts(permissions[0], "actions", what),
        not_actions=_texts(permissions[0], "notActions", what),
        data_actions=_texts(permissions[0], "dataActions", what),
        assignable_scopes=_texts(properties, "assignableScopes", what),
    )


def read_assignments(azure: Azure, scope: str, what: str, chosen: str = "") -> list[Assignment]:
    """Return the role assignments that Azure lists at ``scope``, with ``chosen`` as filter."""
    query = {"api-version": AUTHORIZATION_VERSION} | ({"$filter": chosen} if chosen else {})
    found = []
    for entry in azure.get_list(ARM, f"{scope}{AUTHORIZATION}/roleAssignments", what, query):
        properties = _object(entry, "properties", what)
        role = _text(properties, "roleDefinitionId", what).rsplit("/", 1)[-1]
        principal_type = properties.get("principalType")
        found.append(
            Assignment(
                id=_text(entry, "id", what).lower(),
                scope=_text(properties, "scope", what).lower(),
                role_guid=_guid(role, what),
                principal_id=_guid(_text(properties, "principalId", what), what),
                principal_type=_principal_type(principal_type),
            )
        )
    return found


def count_other_roles(azure: Azure, subscription_id: str, own: Assignment) -> int:
    """Count the user's Azure roles besides its own one, directly or through a group."""
    subscription = f"/subscriptions/{subscription_id}"
    what = "the user's Azure roles in the subscription"
    held = {
        each.id
        for each in read_assignments(azure, subscription, what, f"assignedTo('{own.principal_id}')")
    }
    if own.id not in held:
        raise GateError(f"{what}: the list lacks the role's own assignment")
    what = "the role assignments at a management group"
    for group in azure.management_groups(subscription_id):
        scope = f"/providers/Microsoft.Management/managementGroups/{group}"
        held |= {
            each.id
            for each in read_assignments(azure, scope, what, "atScope()")
            if each.principal_id == own.principal_id
        }
    return len(held - {own.id})


def count_groups(azure: Azure, user: str) -> int:
    """Count the tenant's groups that hold the user as a direct member.

    A user in a nested group is a direct member of that group, which is in the list too.
    """
    count = 0
    query = {"$select": "id,visibility", "$top": "999"}
    for group in azure.get_list(GRAPH, "/groups", "the tenant's groups", query):
        if group.get("visibility") == HIDDEN_MEMBERSHIP:
            raise GateError("the tenant's groups: one hides its members from this check")
        group_id = _guid(_text(group, "id", "the tenant's groups"), "the tenant's groups")
        what = "a group's members"
        members = azure.get_list(GRAPH, f"/groups/{group_id}/members", what, {})
        count += user in {_text(member, "id", what).lower() for member in members}
    return count


def count_directory_roles(azure: Azure, user: str) -> tuple[int, bool]:
    """Count the user's directory roles, and say whether the tenant can have eligible ones."""
    query = {"$filter": f"principalId eq '{user}'"}
    roles = "/roleManagement/directory"
    active = azure.get_list(GRAPH, f"{roles}/roleAssignments", "the user's directory roles", query)
    try:
        eligible = azure.get_list(
            GRAPH,
            f"{roles}/roleEligibilityScheduleInstances",
            "the user's eligible directory roles",
            query,
        )
    except ReadFailedError as error:
        if error.code != LICENCE_ERROR:
            raise
        return len(active), False
    return len(active) + len(eligible), True


NO_ELIGIBLE_ROLES: Final = {
    True: "the user has no eligible directory role",
    False: "Graph says the tenant has no licence for eligible directory roles, so none exists",
}


def live_findings(
    azure: Azure, subscription_id: str, secret_reads: Sequence[str]
) -> tuple[set[RoleFinding], str]:
    """Judge the live role and its user. Also return what Graph said of eligible roles."""
    subscription = f"/subscriptions/{subscription_id}"
    definition = read_definition(azure, subscription)
    if definition is None:
        return {RoleFinding.ASSIGNMENT_COUNT}, ""
    assignments = [
        each
        for each in read_assignments(azure, subscription, "the role's assignments")
        if each.role_guid == definition.guid
    ]
    facts = [RoleAssignmentFact(each.principal_type) for each in assignments]
    note = ""
    if [each.principal_type for each in facts] == [PrincipalType.USER]:
        user = assignments[0].principal_id
        other_roles = count_other_roles(azure, subscription_id, assignments[0])
        groups = count_groups(azure, user)
        directory_roles, licensed = count_directory_roles(azure, user)
        facts = [RoleAssignmentFact(PrincipalType.USER, other_roles, groups, directory_roles)]
        note = NO_ELIGIBLE_ROLES[licensed]
    found = role_findings(
        ReadOnlyRoleFacts(
            source=RoleSource.LIVE,
            actions=definition.actions,
            not_actions=definition.not_actions,
            data_actions=definition.data_actions,
            assignments=tuple(facts),
        ),
        secret_reads,
    )
    scopes = [*definition.assignable_scopes, *(each.scope for each in assignments)]
    if any(scope.casefold() != subscription for scope in scopes):
        found.add(RoleFinding.ASSIGNMENT_COUNT)
    return found, note


# --- The check ---------------------------------------------------------------------


def load_secret_reads(root: Path) -> tuple[str, ...]:
    """Return the Azure operation of every secret read in ``main``'s policy that has one."""
    try:
        policy = load_policy(root / POLICY)
    except PolicyError:
        raise GateError(f"main's {POLICY} cannot be read") from None
    operations = tuple(ref.arm_operation for ref in policy.secret_reads if ref.arm_operation)
    if not operations:
        raise GateError(f"main's {POLICY} names no Azure operation that reads a secret")
    return operations


def judge(environ: Mapping[str, str], opener: Opener, run: AzRunner, root: Path) -> CheckOutcome:
    """Judge the role's text, then the live role if the job has signed in to Azure.

    The workflow sets ``AZURE_LOGIN`` to the result of its ``azure/login`` step. A missing
    secret makes that step fail, and leaves ``AZURE_SUBSCRIPTION_ID`` empty.
    """
    secret_reads = load_secret_reads(root)
    found = text_findings(role_text(environ, opener, root), secret_reads)
    note = ""
    subscription_id = environ.get("AZURE_SUBSCRIPTION_ID", "")
    if environ.get("AZURE_LOGIN") != "success" or GUID.fullmatch(subscription_id) is None:
        found.add(RoleFinding.SIGN_IN_FAILED)
    else:
        live, note = live_findings(Azure(run), subscription_id.lower(), secret_reads)
        found |= live
    ordered = tuple(finding for finding in RoleFinding if finding in found)
    return CheckOutcome(CHECK, ordered, note=f"the role only reads; {note}")


def publish(outcome: CheckOutcome, environ: Mapping[str, str]) -> CheckOutcome:
    """Write the findings to the step's output, for the job that reports drift."""
    path = environ.get("GITHUB_OUTPUT", "")
    if not path:
        raise GateError("the variable GITHUB_OUTPUT is not set")
    try:
        with open(path, "a", encoding="utf-8") as output:
            output.write(f"findings={' '.join(outcome.findings)}\n")
    except OSError:
        raise GateError("the step's output cannot be written") from None
    return outcome


def main() -> int:
    return run_check(
        CHECK, lambda: publish(judge(os.environ, default_opener(), run_az, ROOT), os.environ)
    )


if __name__ == "__main__":
    raise SystemExit(main())
