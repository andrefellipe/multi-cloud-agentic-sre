"""What the privileged gate reads from GitHub about a pull request, as data only.

The jobs of ``.github/workflows/guardrail-gate.yml`` run on ``pull_request_target``,
so they hold a token while they judge a pull request whose content is untrusted
(REQ-008.1, BR6.1). This module is their only way to GitHub:

- **Reads only.** :class:`GitHub` offers GET requests to ``https://api.github.com``
  with the job's token. It follows no redirect, so the token never reaches another
  host, and each request has a timeout and a size limit. The one writer is
  ``report_drift.py``, whose job reads no pull request: it adds its issue writes in a
  class of its own.
- **Whole lists or nothing.** A list is followed through every page by the ``Link``
  header. A page that cannot be read fails the check.
- **Data types.** :class:`PullRequestFacts`, :class:`ChangedFile`, :class:`LabelEvent`
  and :class:`CheckOutcome` follow ``functional-design/entities.md``.
  :class:`RoleFinding` holds the words of the read-only role check, for the check that
  finds them and the report that publishes them.

**Nothing from the pull request is printed.** The Actions runner reads workflow
commands from a step's output: ``::name::`` at the start of a line, and ``##[name]``
anywhere in one. So every line :func:`run_check` prints is fixed text of the gate, or
text from ``main``'s own files: no title, body, file name, label, login or response
body. :class:`CheckOutcome` refuses a line that could carry a command all the same,
and a fault the gate did not foresee is printed as its type only, with no message
and no traceback.

**It fails closed.** :class:`GateError` means a check could not be made, and
:func:`run_check` then ends with exit status 2, so the job fails.

Standard library only: the gate installs nothing.
"""

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from http.client import HTTPException
from typing import Any, Final, Protocol

API_URL: Final = "https://api.github.com/"
API_VERSION: Final = "2022-11-28"
TIMEOUT_SECONDS: Final = 20.0
PAGE_SIZE: Final = 100
MAX_PAGES: Final = 100
"""More pages than any list the gate reads should have. A longer list fails the check."""
MAX_RESPONSE_BYTES: Final = 32 * 1024 * 1024

BASE_BRANCH: Final = "main"
"""The gate judges a pull request against ``main`` only."""
FILE_LIMIT: Final = 3000
"""GitHub lists at most this many of a pull request's files, so a list this long may be cut."""

REPOSITORY: Final = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
NUMBER: Final = re.compile(r"[1-9][0-9]{0,9}")
COMMIT: Final = re.compile(r"[0-9a-f]{40}")
LINK: Final = re.compile(r'<([^<>]*)>\s*;\s*rel="([^"]*)"')
COMMAND_MARKS: Final = ("::", "##[")
"""What starts a workflow command in a step's output."""


class GateError(Exception):
    """A check could not be made. Its message is fixed text, with nothing from the PR in it."""


# --- The data types ----------------------------------------------------------------


class CheckStatus(StrEnum):
    PASS = "pass"  # noqa: S105 - the entity's value, not a password
    FAIL = "fail"


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    """A check's result: it fails when it has findings, and passes when it has none.

    ``note`` is added to the entity: it says in the log why a check passed. Findings
    and note are fixed text, or text of ``main``'s own files. One that could carry a
    workflow command, or that holds more than one line, is refused.
    """

    check: str
    findings: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        for line in (self.check, *self.findings, self.note):
            if not line.isprintable() or any(mark in line for mark in COMMAND_MARKS):
                raise GateError("a result line is not plain text")

    @property
    def status(self) -> CheckStatus:
        return CheckStatus.FAIL if self.findings else CheckStatus.PASS

    def lines(self) -> list[str]:
        """The lines printed for this result."""
        if self.findings:
            return [f"{self.check}: FAIL: {finding}" for finding in self.findings]
        return [f"{self.check}: pass: {self.note}" if self.note else f"{self.check}: pass"]


class RoleFinding(StrEnum):
    """Every finding ``read-only-role`` may print or publish, and nothing else (SD-11)."""

    ROLE_GRANTS_WRITE = "role-grants-write"
    ROLE_HAS_DATA_ACTIONS = "role-has-data-actions"
    SECRET_READ_NOT_EXCLUDED = "secret-read-not-excluded"  # noqa: S105 - a finding's name
    ROLE_TEXT_UNREADABLE = "role-text-unreadable"
    ASSIGNMENT_COUNT = "assignment-count"
    PRINCIPAL_NOT_USER = "principal-not-user"
    OTHER_ROLE = "other-role"
    GROUP_MEMBER = "group-member"
    DIRECTORY_ROLE = "directory-role"
    SIGN_IN_FAILED = "sign-in-failed"


class LabelAction(StrEnum):
    LABELED = "labeled"
    UNLABELED = "unlabeled"


@dataclass(frozen=True, slots=True)
class LabelEvent:
    """One time a label was added to the pull request or taken off it.

    ``actor_login`` is empty when GitHub names no actor, as for a deleted account.
    ``event_id`` is added to the entity: it orders two events of the same second.
    """

    action: LabelAction
    label: str
    actor_login: str
    created_at: datetime
    event_id: int


@dataclass(frozen=True, slots=True)
class ChangedFile:
    """One entry of the pull request's list of changed files."""

    filename: str
    previous_filename: str | None
    status: str

    @property
    def names(self) -> tuple[str, ...]:
        """Both names of the file: the one it has, and the one it had if it has moved."""
        if self.previous_filename is None:
            return (self.filename,)
        return (self.filename, self.previous_filename)


@dataclass(frozen=True, slots=True)
class PullRequestFacts:
    """What the gate reads about a pull request.

    ``changed_files`` and ``settings_content`` are None when the check did not read
    them, never when it read nothing. The entity's ``body`` is not here: it reaches
    ``check_pr_body.py`` through the environment only.
    """

    number: int
    author_login: str
    head_sha: str
    from_fork: bool
    changed_file_count: int
    labels: tuple[str, ...]
    label_events: tuple[LabelEvent, ...] = ()
    changed_files: tuple[ChangedFile, ...] | None = None
    settings_content: str | None = None


# --- The job's environment ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GateRequest:
    """Which pull request to judge, and the token to read it with."""

    repository: str
    owner: str
    number: int
    head_sha: str
    token: str = field(repr=False)


def read_request(environ: Mapping[str, str]) -> GateRequest:
    """Read and check the job's variables; a missing or malformed one fails the check.

    The runner sets ``GITHUB_REPOSITORY`` and ``GITHUB_REPOSITORY_OWNER``. The workflow
    sets ``GITHUB_TOKEN``, ``PR_NUMBER`` and ``PR_HEAD_SHA`` on the step.
    """

    def value(name: str) -> str:
        found = environ.get(name, "")
        if not found:
            raise GateError(f"the variable {name} is not set")
        return found

    def shaped(name: str, shape: re.Pattern[str]) -> str:
        found = value(name)
        if shape.fullmatch(found) is None:
            raise GateError(f"the variable {name} does not have the expected shape")
        return found

    repository = shaped("GITHUB_REPOSITORY", REPOSITORY)
    owner = value("GITHUB_REPOSITORY_OWNER")
    if owner != repository.split("/", 1)[0]:
        raise GateError("GITHUB_REPOSITORY_OWNER is not the owner in GITHUB_REPOSITORY")
    return GateRequest(
        repository=repository,
        owner=owner,
        number=int(shaped("PR_NUMBER", NUMBER)),
        head_sha=shaped("PR_HEAD_SHA", COMMIT),
        token=value("GITHUB_TOKEN"),
    )


# --- The client --------------------------------------------------------------------


class Opener(Protocol):
    """The one method the client uses of ``urllib.request.OpenerDirector``."""

    def open(
        self, fullurl: urllib.request.Request, data: None = None, timeout: float | None = None
    ) -> Any: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect, so the token is sent to the API's own host only."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def default_opener() -> Opener:
    """The opener the gate runs with: urllib's own, with redirects refused."""
    return urllib.request.build_opener(_NoRedirect())


class GitHub:
    """Reads one repository through GitHub's REST API.

    ``what`` names each read in an error message, so it is always fixed text.
    """

    def __init__(self, repository: str, token: str, opener: Opener) -> None:
        self._repository_url = f"{API_URL}repos/{repository}/"
        self._token = token
        self._opener = opener

    def get(self, path: str, what: str, **query: str | int) -> Any:
        """Return the JSON value at ``path`` in the repository."""
        return self._read(self._url(path, query), what)[0]

    def get_list(self, path: str, what: str, **query: str | int) -> list[dict[str, Any]]:
        """Return every entry of the list at ``path``, from all of its pages."""
        url: str | None = self._url(path, {**query, "per_page": PAGE_SIZE})
        entries: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            if url is None:
                return entries
            page, url = self._read(url, what)
            if not isinstance(page, list) or not all(isinstance(entry, dict) for entry in page):
                raise GateError(f"{what}: GitHub's answer is not a list of objects")
            entries.extend(page)
        if url is None:
            return entries
        raise GateError(f"{what}: the list has more than {MAX_PAGES} pages")

    def file_text(self, path: str, commit: str) -> str:
        """Return the file at ``path`` in ``commit`` as text. It is never written or run.

        GitHub follows a symbolic link to a file and answers with the target's content, as
        a program that opens the path would read it. A folder, a link to one, a file above
        1 MB, which comes with no content, and a missing file each fail the check.
        """
        found = self.get(f"contents/{urllib.parse.quote(path)}", path, ref=commit)
        if not isinstance(found, dict) or (found.get("type"), found.get("path")) != ("file", path):
            raise GateError(f"{path} is not a regular file at the pull request's head")
        content = found.get("content")
        if found.get("encoding") != "base64" or not isinstance(content, str):
            raise GateError(f"{path}: GitHub's answer holds no content")
        try:
            return base64.b64decode("".join(content.split()), validate=True).decode("utf-8")
        except ValueError:
            raise GateError(f"{path} is not UTF-8 text") from None

    def _url(self, path: str, query: Mapping[str, str | int]) -> str:
        text = urllib.parse.urlencode(query)
        return f"{self._repository_url}{path}" + (f"?{text}" if text else "")

    def _read(self, url: str, what: str) -> tuple[Any, str | None]:
        """Return the JSON at ``url`` and the URL of the next page, or raise GateError."""
        return self._send("GET", url, what)

    def _send(
        self, method: str, url: str, what: str, body: bytes | None = None
    ) -> tuple[Any, str | None]:
        """Send one request, and return its JSON answer and the next page's URL."""
        request = urllib.request.Request(  # noqa: S310 - every URL starts with API_URL
            url,
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "User-Agent": "guardrail-gate",
                "X-GitHub-Api-Version": API_VERSION,
            },
        )
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                link = response.headers.get("Link")
        except urllib.error.HTTPError as error:
            error.close()
            raise GateError(f"{what}: GitHub answered with status {int(error.code)}") from None
        except TimeoutError:
            raise GateError(f"{what}: GitHub did not answer in time") from None
        except (OSError, HTTPException):
            raise GateError(f"{what}: GitHub could not be reached") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise GateError(f"{what}: GitHub's answer is too large")
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            raise GateError(f"{what}: GitHub's answer is not JSON") from None
        return value, _next_page(link, what)


def _next_page(link: str | None, what: str) -> str | None:
    """Return the next page's URL from a ``Link`` header, or None on the last page."""
    if not link:
        return None
    pages = {relation: url for url, relation in LINK.findall(link)}
    if not pages:
        raise GateError(f"{what}: the Link header cannot be read")
    url = pages.get("next")
    if url is not None and not url.startswith(API_URL):
        raise GateError(f"{what}: the next page is not on GitHub's API")
    return url


# --- Reading a pull request --------------------------------------------------------


def _typed[T](entry: Mapping[str, Any], key: str, kind: type[T], what: str) -> T:
    """Return ``entry[key]`` when it has exactly the type ``kind``, or raise GateError."""
    value = entry.get(key)
    if type(value) is not kind:
        raise GateError(f"{what}: GitHub's answer has no valid {key}")
    return value


def read_pull_request(github: GitHub, request: GateRequest) -> PullRequestFacts:
    """Read the pull request itself: its head, its labels and its number of changed files.

    Fails when it does not target ``main``, or when its head is not the commit this run
    is for: the run for the newer commit decides then.
    """
    what = "the pull request"
    found = github.get(f"pulls/{request.number}", what)
    if not isinstance(found, dict) or found.get("number") != request.number:
        raise GateError(f"{what}: GitHub's answer is not this pull request")
    head = _typed(found, "head", dict, what)
    base = _typed(found, "base", dict, what)
    if _typed(base, "ref", str, what) != BASE_BRANCH:
        raise GateError(f"the pull request does not target {BASE_BRANCH}")
    head_sha = _typed(head, "sha", str, what)
    if head_sha != request.head_sha:
        raise GateError("the pull request's head is not the commit this run is for")
    head_repository = head.get("repo")  # None once a fork is deleted
    labels = _typed(found, "labels", list, what)
    if not all(isinstance(label, dict) for label in labels):
        raise GateError(f"{what}: GitHub's answer has no valid labels")
    return PullRequestFacts(
        number=request.number,
        author_login=_typed(_typed(found, "user", dict, what), "login", str, what),
        head_sha=head_sha,
        from_fork=not isinstance(head_repository, dict)
        or head_repository.get("full_name") != request.repository,
        changed_file_count=_typed(found, "changed_files", int, what),
        labels=tuple(_typed(label, "name", str, what) for label in labels),
    )


def read_label_events(github: GitHub, number: int) -> tuple[LabelEvent, ...]:
    """Read every ``labeled`` and ``unlabeled`` event of the pull request's timeline.

    The order is GitHub's, which it does not document: see :func:`latest_label_event`.
    The timeline's other entries, comments and commits among them, are skipped unread.
    """
    what = "the label events"
    events = []
    for entry in github.get_list(f"issues/{number}/timeline", what):
        action = entry.get("event")
        if action not in (LabelAction.LABELED.value, LabelAction.UNLABELED.value):
            continue
        try:
            created_at = datetime.fromisoformat(_typed(entry, "created_at", str, what))
        except ValueError:
            raise GateError(f"{what}: GitHub's answer has no valid created_at") from None
        if created_at.tzinfo is None:
            raise GateError(f"{what}: GitHub's answer has no valid created_at")
        actor = entry.get("actor")
        login = actor.get("login") if isinstance(actor, dict) else None
        events.append(
            LabelEvent(
                action=LabelAction(action),
                label=_typed(_typed(entry, "label", dict, what), "name", str, what),
                actor_login=login if isinstance(login, str) else "",
                created_at=created_at,
                event_id=_typed(entry, "id", int, what),
            )
        )
    return tuple(events)


def latest_label_event(events: tuple[LabelEvent, ...], label: str) -> LabelEvent | None:
    """Return the newest event of ``label`` by its time, then its ID, whatever their order."""
    of_label = [event for event in events if event.label == label]
    return max(of_label, key=lambda event: (event.created_at, event.event_id), default=None)


def read_changed_files(github: GitHub, facts: PullRequestFacts) -> tuple[ChangedFile, ...]:
    """Read the pull request's whole list of changed files, or fail (REQ-007.1, SD-11).

    Fails when a page cannot be read, when the list reaches GitHub's limit, and when its
    length differs from the pull request's own count.
    """
    what = "the changed files"
    files = []
    for entry in github.get_list(f"pulls/{facts.number}/files", what):
        status = _typed(entry, "status", str, what)
        previous = None
        if status == "renamed" or entry.get("previous_filename") is not None:
            previous = _typed(entry, "previous_filename", str, what)
        files.append(ChangedFile(_typed(entry, "filename", str, what), previous, status))
    if max(len(files), facts.changed_file_count) >= FILE_LIMIT:
        raise GateError(f"{what}: {FILE_LIMIT} or more, which is past what GitHub lists in full")
    if len(files) != facts.changed_file_count:
        raise GateError(f"{what}: the list does not match the pull request's own count")
    return tuple(files)


# --- Running a check ---------------------------------------------------------------


def run_check(check: str, judge: Callable[[], CheckOutcome]) -> int:
    """Run ``judge``, print its result and return the exit status.

    0 is a pass, 1 a finding, and 2 a check that could not be made.
    """
    try:
        outcome = judge()
    except GateError as error:
        print(f"{check}: FAIL: the check could not be made: {error}")
        return 2
    except Exception as error:
        # The message and the traceback could hold text of the pull request, so neither
        # is printed.
        print(f"{check}: FAIL: the check could not be made: {type(error).__name__}")
        return 2
    for line in outcome.lines():
        print(line)
    return 1 if outcome.status is CheckStatus.FAIL else 0
