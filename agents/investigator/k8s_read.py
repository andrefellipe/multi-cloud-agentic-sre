"""k8s_read: the skeleton's one tool, which lists the pods of the demo namespace (BR5.1, BR5.5).

The model sees one tool, ``k8s_read``, with one argument, the namespace, which can
only be the demo namespace. Behind it, the call goes through the Gateway to the
one tool in the Gateway's catalogue (C9, REQ-111.1): rancher-ai-mcp's
``listKubernetesResources``, for pods, in the lab cluster, whose Rancher ID comes
from configuration. Rancher allows the agent's token get, list and watch only,
never on Secrets (REQ-050.1), and the server registers only its read tools
(ADR-0002).

A call that times out or cannot reach its target is tried again, twice at most,
each try within the Gateway client's 30-second limit (BR5.5, C9). A refusal is not
retried.

What was read is kept as data (BR5.6): the ReadCheck comes from the tool's
response, never from the model's text. It holds the pod count and the first 50
names in name order, or the kind of error. The names are stored, never logged
and never interpreted. The model gets back only the count or the kind of error,
so no text from the cluster reaches it (REQ-054.1).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Protocol

from strands.tools.tools import PythonAgentTool
from strands.types.tools import ToolResult, ToolSpec, ToolUse

from agents.contracts.common import utc_now
from agents.contracts.incident import (
    MAX_READ_ITEM_NAMES,
    DenyReason,
    ReadCheck,
    ReadErrorKind,
    ToolCallRecord,
    ToolDecision,
)
from agents.investigator.gateway import GatewayError, ToolReply

TOOL_NAME: Final = "k8s_read"
"""The tool's name in contract C9 and on every ReadCheck and tool-call record."""

POD_KIND: Final = "Pod"
LIST_LIMIT: Final = 100
"""rancher-ai-mcp's page size; the demo namespace holds about 20 pods."""

READ_ATTEMPTS: Final = 3
"""BR5.5, C9: a read is tried once and retried at most twice."""

_RETRYABLE: Final = frozenset({ReadErrorKind.TIMEOUT, ReadErrorKind.UNREACHABLE})
_NO_RESOURCES: Final = "no resources found"
_DENIED_WORDS: Final = ("forbidden", "unauthorized", "cannot list", "cannot get", "access denied")
_TIMEOUT_WORDS: Final = ("timeout", "timed out", "deadline exceeded")
_UNREACHABLE_WORDS: Final = (
    "connection refused",
    "no such host",
    "unavailable",
    "eof",
    "connection reset",
    "internal error",
)


class ToolCaller(Protocol):
    """Calls one tool through the Gateway: :class:`agents.investigator.gateway.GatewayClient`."""

    async def call_tool(self, name: str, arguments: Mapping[str, object]) -> ToolReply: ...


class UnreadableListingError(ValueError):
    """The tool answered, but not with a list of pods."""


def pod_names(text: str) -> list[str]:
    """The pod names in rancher-ai-mcp's answer to ``listKubernetesResources``.

    Its JSON is ``{"llm": [...], "uiContext": [...]}``, where ``llm`` holds the
    resources as Kubernetes objects; or ``"no resources found"``; or, with a note,
    ``{"resources": ..., "note": ...}``. Anything else is unreadable.
    """
    try:
        document = json.loads(text)
    except ValueError as error:
        raise UnreadableListingError("not JSON") from error
    listing = document.get("llm") if isinstance(document, dict) else None
    if isinstance(listing, dict):
        listing = listing.get("resources")
    if listing == _NO_RESOURCES:
        return []
    if not isinstance(listing, list):
        raise UnreadableListingError("no resource list")
    names: list[str] = []
    for item in listing:
        metadata = item.get("metadata") if isinstance(item, dict) else None
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if not isinstance(name, str) or not name or item.get("kind", POD_KIND) != POD_KIND:
            raise UnreadableListingError("an entry is not a named pod")
        names.append(name)
    return names


def error_kind_of(text: str) -> ReadErrorKind:
    """The kind of a failure the server reported in its own words (``isError``)."""
    lowered = text.lower()
    if any(words in lowered for words in _DENIED_WORDS):
        return ReadErrorKind.DENIED
    if any(words in lowered for words in _TIMEOUT_WORDS):
        return ReadErrorKind.TIMEOUT
    if any(words in lowered for words in _UNREACHABLE_WORDS):
        return ReadErrorKind.UNREACHABLE
    return ReadErrorKind.INVALID_RESPONSE


@dataclass(frozen=True)
class _Outcome:
    check: ReadCheck
    decision: ToolDecision
    deny_reason: DenyReason | None


@dataclass
class K8sRead:
    """The k8s_read tool of one session, and what it read (BR5.5, BR5.6)."""

    caller: ToolCaller
    gateway_tool: str
    cluster_id: str
    namespace: str
    clock: Callable[[], datetime] = utc_now
    monotonic: Callable[[], float] = time.monotonic
    pause: Callable[[float], Awaitable[None]] = asyncio.sleep
    attempts: int = READ_ATTEMPTS
    reads: list[ReadCheck] = field(default_factory=list)
    calls: list[ToolCallRecord] = field(default_factory=list)

    @property
    def tool_spec(self) -> ToolSpec:
        """The one tool the model sees. Its only argument can only be the demo namespace."""
        return {
            "name": TOOL_NAME,
            "description": (
                "List the pods of one Kubernetes namespace in the lab cluster, read-only. "
                "Returns how many pods the namespace holds."
            ),
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "namespace": {
                            "type": "string",
                            "enum": [self.namespace],
                            "description": "The namespace whose pods to list.",
                        }
                    },
                    "required": ["namespace"],
                    "additionalProperties": False,
                }
            },
        }

    def agent_tool(self) -> PythonAgentTool:
        """This tool as a Strands agent tool."""
        return PythonAgentTool(TOOL_NAME, self.tool_spec, self.__call__)

    @property
    def succeeded(self) -> ReadCheck | None:
        """The first successful read, if there was one."""
        return next((check for check in self.reads if check.succeeded), None)

    @property
    def evidence(self) -> ReadCheck | None:
        """What the incident keeps: the successful read, or else the last failed one."""
        return self.succeeded or (self.reads[-1] if self.reads else None)

    async def __call__(self, tool_use: ToolUse, **_: Any) -> ToolResult:
        """Run one k8s_read call the model asked for, and record it."""
        started_at = self.clock()
        began = self.monotonic()
        arguments = tool_use.get("input")
        namespace = arguments.get("namespace") if isinstance(arguments, dict) else None
        if namespace != self.namespace:
            self._record(started_at, began, ToolDecision.DENIED, DenyReason.POLICY)
            return _result(tool_use, "error", f"{TOOL_NAME} lists the pods of one namespace only.")
        outcome = await self._read()
        self.reads.append(outcome.check)
        self._record(started_at, began, outcome.decision, outcome.deny_reason)
        check = outcome.check
        if check.succeeded:
            text = f"{TOOL_NAME} listed {check.item_count} pods in namespace {self.namespace}."
            return _result(tool_use, "success", text)
        return _result(tool_use, "error", f"{TOOL_NAME} failed: {check.error_kind}.")

    async def _read(self) -> _Outcome:
        arguments = {
            "cluster": self.cluster_id,
            "namespace": self.namespace,
            "kind": POD_KIND,
            "limit": LIST_LIMIT,
        }
        failure = GatewayError(ReadErrorKind.UNREACHABLE, "not tried")
        for attempt in range(1, self.attempts + 1):
            try:
                reply = await self.caller.call_tool(self.gateway_tool, arguments)
            except GatewayError as error:
                failure = error
                if error.kind not in _RETRYABLE or attempt == self.attempts:
                    break
                await self.pause(float(attempt))
                continue
            return _Outcome(self._check(reply), ToolDecision.ALLOWED, None)
        decision = ToolDecision.DENIED if failure.deny_reason else ToolDecision.ALLOWED
        return _Outcome(self._failed(failure.kind), decision, failure.deny_reason)

    def _check(self, reply: ToolReply) -> ReadCheck:
        if reply.is_error:
            return self._failed(error_kind_of(reply.text))
        try:
            names = sorted(pod_names(reply.text))
        except UnreadableListingError:
            return self._failed(ReadErrorKind.INVALID_RESPONSE)
        return ReadCheck(
            namespace=self.namespace,
            succeeded=True,
            item_count=len(names),
            item_names=tuple(names[:MAX_READ_ITEM_NAMES]),
            completed_at=self.clock(),
        )

    def _failed(self, kind: ReadErrorKind) -> ReadCheck:
        return ReadCheck(
            namespace=self.namespace, succeeded=False, error_kind=kind, completed_at=self.clock()
        )

    def _record(
        self,
        started_at: datetime,
        began: float,
        decision: ToolDecision,
        deny_reason: DenyReason | None,
    ) -> None:
        self.calls.append(
            ToolCallRecord(
                tool=TOOL_NAME,
                started_at=started_at,
                duration_ms=max(0, int((self.monotonic() - began) * 1000)),
                decision=decision,
                deny_reason=deny_reason,
            )
        )


def _result(tool_use: ToolUse, status: str, text: str) -> ToolResult:
    return {
        "toolUseId": tool_use["toolUseId"],
        "status": "success" if status == "success" else "error",
        "content": [{"text": text}],
    }
