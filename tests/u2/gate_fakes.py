"""A fake GitHub for the tests of the privileged gate, in place of urllib's opener.

``FakeGitHub`` answers the gate's GET requests from plain Python values, in the
shapes GitHub's REST API documents (version 2022-11-28): the pull request, its
changed files, its timeline, and a file's contents. Lists come in pages with a
``Link`` header whose URLs name the repository by its number, as GitHub's do. It
fails the test on any other request, so nothing reaches a network.

Every login, repository, commit and token here is made up.
"""

import base64
import io
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import Message
from json import dumps
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

OWNER = "example-owner"
REPOSITORY = "example-owner/example-repo"
AGENT = "example-agent-bot"
NUMBER = 7
HEAD = "0123456789abcdef0123456789abcdef01234567"
NEWER_HEAD = "fedcba9876543210fedcba9876543210fedcba98"
TOKEN = "made-up-token"  # noqa: S105 - not a credential
LABEL = "guardrail-change"

API = "https://api.github.com"
REPOSITORY_PATH = f"/repos/{REPOSITORY}/"
NUMBERED_PATH = "/repositories/1000001/"
"""How GitHub's own page links name a repository."""

INJECTION = "::set-output name=x::y\n::add-mask::z ##[set-env name=x]y"
"""Pull request text that carries workflow commands. It must never reach a log."""


def environ(**changes: str | None) -> dict[str, str]:
    """The variables a gate job has, with ``changes`` made; None leaves one out."""
    values: dict[str, str | None] = {
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_REPOSITORY_OWNER": OWNER,
        "GITHUB_TOKEN": TOKEN,
        "PR_NUMBER": str(NUMBER),
        "PR_HEAD_SHA": HEAD,
        **changes,
    }
    return {name: value for name, value in values.items() if value is not None}


def changed(filename: str, status: str = "modified", previous: str | None = None) -> dict[str, Any]:
    """One entry of the pull request's changed files."""
    entry: dict[str, Any] = {
        "sha": "1" * 40,
        "filename": filename,
        "status": status,
        "additions": 1,
        "deletions": 1,
        "changes": 2,
        "patch": f"@@ -1 +1 @@\n-{INJECTION}\n+{INJECTION}",
    }
    if previous is not None:
        entry["previous_filename"] = previous
    return entry


def label_event(
    actor: str | None,
    second: int = 0,
    *,
    action: str = "labeled",
    label: str = LABEL,
    event_id: int | None = None,
) -> dict[str, Any]:
    """One labelled or unlabelled event, ``second`` seconds past a fixed minute."""
    return {
        "id": 5000 + second if event_id is None else event_id,
        "event": action,
        "actor": None if actor is None else {"login": actor, "type": "User"},
        "created_at": f"2026-01-02T03:04:{second:02d}Z",
        "label": {"name": label, "color": "ededed"},
        "performed_via_github_app": None,
    }


def comment() -> dict[str, Any]:
    """A timeline entry that is no label event, holding text that must not be printed."""
    return {"id": 4000, "event": "commented", "actor": {"login": AGENT}, "body": INJECTION}


def commit_entry() -> dict[str, Any]:
    """A timeline entry for a commit, which has no id, actor or created_at."""
    return {"event": "committed", "sha": HEAD, "message": INJECTION}


@dataclass
class FakeGitHub:
    """Answers the gate's reads. Each test changes only the part it is about.

    ``faults`` maps a path below the repository, such as ``pulls/7/files``, or one of
    its pages, such as ``pulls/7/files?page=2``, to what happens instead of an answer:
    an exception to raise, an HTTP status to answer with, or the bytes to return.
    ``on_files_read`` is merged into the pull request once its files have been listed,
    as when someone pushes while the gate reads.
    """

    files: list[dict[str, Any]] = field(default_factory=lambda: [changed("docs/notes.md")])
    labels: list[str] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    contents: dict[str, str] = field(default_factory=dict)
    pull: dict[str, Any] = field(default_factory=dict)
    faults: dict[str, Exception | int | bytes] = field(default_factory=dict)
    on_files_read: dict[str, Any] = field(default_factory=dict)
    requests: list[urllib.request.Request] = field(default_factory=list)
    timeouts: list[float | None] = field(default_factory=list)

    def open(
        self, fullurl: urllib.request.Request, data: None = None, timeout: float | None = None
    ) -> "FakeResponse":
        assert data is None
        assert fullurl.get_method() == "GET"
        self.requests.append(fullurl)
        self.timeouts.append(timeout)
        parts = urlsplit(fullurl.full_url)
        assert f"{parts.scheme}://{parts.netloc}" == API
        path = parts.path
        for prefix in (REPOSITORY_PATH, NUMBERED_PATH):
            path = path.removeprefix(prefix)
        query = {name: values[-1] for name, values in parse_qs(parts.query).items()}
        page = int(query.get("page", "1"))
        fault = self.faults.get(f"{path}?page={page}", self.faults.get(path))
        if isinstance(fault, Exception):
            raise fault
        if isinstance(fault, int):
            body = io.BytesIO(INJECTION.encode())
            raise urllib.error.HTTPError(fullurl.full_url, fault, INJECTION, Message(), body)
        if isinstance(fault, bytes):
            return FakeResponse(fault)
        return self._answer(unquote(path), query, page)

    def _answer(self, path: str, query: Mapping[str, str], page: int) -> "FakeResponse":
        if path == f"pulls/{NUMBER}":
            return FakeResponse(dumps(self._pull_request()).encode())
        if path.startswith("contents/"):
            return self._file(path.removeprefix("contents/"), query["ref"])
        lists = {f"pulls/{NUMBER}/files": self.files, f"issues/{NUMBER}/timeline": self.timeline}
        assert path in lists, f"unexpected request: {path}"
        size = int(query["per_page"])
        entries = lists[path][(page - 1) * size : page * size]
        last = max(1, -(-len(lists[path]) // size))
        if lists[path] is self.files and page == last:
            self.pull |= self.on_files_read
        if page >= last:
            return FakeResponse(dumps(entries).encode())
        url = f"{API}{NUMBERED_PATH}{path}?per_page={size}&page="
        link = f'<{url}{page + 1}>; rel="next", <{url}{last}>; rel="last"'
        return FakeResponse(dumps(entries).encode(), link)

    def _pull_request(self) -> dict[str, Any]:
        return {
            "number": NUMBER,
            "title": INJECTION,
            "body": INJECTION,
            "user": {"login": AGENT, "type": "User"},
            "head": {"ref": "feat/example", "sha": HEAD, "repo": {"full_name": REPOSITORY}},
            "base": {"ref": "main", "sha": "2" * 40, "repo": {"full_name": REPOSITORY}},
            "labels": [{"name": name, "color": "ededed"} for name in self.labels],
            "changed_files": len(self.files),
            **self.pull,
        }

    def _file(self, path: str, ref: str) -> "FakeResponse":
        if ref != HEAD or path not in self.contents:
            raise urllib.error.HTTPError(path, 404, "Not Found", Message(), io.BytesIO(b"{}"))
        return FakeResponse(dumps(file_answer(path, self.contents[path])).encode())


def file_answer(path: str, text: str) -> dict[str, Any]:
    """GitHub's answer for a file: its content in base64, broken into lines."""
    return {
        "type": "file",
        "encoding": "base64",
        "size": len(text.encode()),
        "path": path,
        "content": base64.encodebytes(text.encode()).decode("ascii"),
    }


class FakeResponse:
    """What urllib's opener returns: a context manager with headers and a body."""

    def __init__(self, body: bytes, link: str | None = None) -> None:
        self._body = io.BytesIO(body)
        self.headers = Message()
        if link is not None:
            self.headers["Link"] = link

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_: object) -> None:
        self._body.close()

    def read(self, size: int) -> bytes:
        return self._body.read(size)
