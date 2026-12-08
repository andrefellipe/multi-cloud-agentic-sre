"""k8s_read: the skeleton's one tool, which lists the pods of the demo namespace (BR5.1, BR5.5).

The model sees one tool, ``k8s_read``, with one argument, the namespace, which can
only be the demo namespace. Behind it, the call goes through the tool gateway
(LC7) to the one tool in its catalogue (C9, REQ-111.1): the read server's
``k8s_read`` (LC19), which lists the namespace's pods through Rancher's
Kubernetes proxy with the read-only ``sre-agent`` token. Rancher allows that
token get, list and watch only, never on Secrets (REQ-050.1).

A call that times out or cannot reach its target is tried again, twice at most,
each try within the gateway client's 30-second limit (BR5.5, C9). That holds
whether the gateway reports it or the read server does (Rancher unreachable or
slow). A refusal is not retried.

What was read is kept as data (BR5.6): the ReadCheck comes from the tool's
response, a :class:`~agents.contracts.k8s_read.PodListing`, never from the
model's text. It holds the pod count and the first 50 names in name order, or
the kind of error. The names are stored, never logged and never interpreted.
The model gets back only the count or the kind of error, so no text from the
cluster reaches it (REQ-054.1).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Protocol

from agent_framework import FunctionTool
from opentelemetry import trace
from pydantic import ValidationError

from agents.contracts.common import utc_now
from agents.contracts.incident import (
    DenyReason,
    ReadCheck,
    ReadErrorKind,
    ToolCallRecord,
    ToolDecision,
)
from agents.contracts.k8s_read import TOOL_NAME, PodListing
from agents.investigator.tool_gateway import GatewayError, ToolReply

__all__ = ["READ_ATTEMPTS", "TOOL_NAME", "K8sRead", "ToolCaller"]

READ_ATTEMPTS: Final = 3
"""BR5.5, C9: a read is tried once and retried at most twice."""

_RETRYABLE: Final = frozenset({ReadErrorKind.TIMEOUT, ReadErrorKind.UNREACHABLE})
_TRACER: Final = trace.get_tracer("agents.investigator")


class ToolCaller(Protocol):
    """Calls one tool through the gateway; :mod:`agents.investigator.tool_gateway` is the client."""

    async def call_tool(
        self, name: str, arguments: Mapping[str, object], *, incident_id: str | None = None
    ) -> ToolReply: ...


@dataclass(frozen=True)
class _Outcome:
    check: ReadCheck
    decision: ToolDecision
    deny_reason: DenyReason | None


@dataclass
class K8sRead:
    """The k8s_read tool of one session, and what it read (BR5.5, BR5.6)."""

    caller: ToolCaller
    namespace: str
    incident_id: str
    session_id: str
    clock: Callable[[], datetime] = utc_now
    monotonic: Callable[[], float] = time.monotonic
    pause: Callable[[float], Awaitable[None]] = asyncio.sleep
    attempts: int = READ_ATTEMPTS
    reads: list[ReadCheck] = field(default_factory=list)
    calls: list[ToolCallRecord] = field(default_factory=list)

    @property
    def parameters(self) -> dict[str, Any]:
        """The tool's one argument, which can only be the demo namespace."""
        return {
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

    def function_tool(self) -> FunctionTool:
        """This tool as the one Agent Framework tool the model sees (BR5.1)."""
        return FunctionTool(
            name=TOOL_NAME,
            description=(
                "List the pods of one Kubernetes namespace in the lab cluster, read-only. "
                "Returns how many pods the namespace holds."
            ),
            func=self.read,
            input_model=self.parameters,
        )

    @property
    def succeeded(self) -> ReadCheck | None:
        """The first successful read, if there was one."""
        return next((check for check in self.reads if check.succeeded), None)

    @property
    def evidence(self) -> ReadCheck | None:
        """What the incident keeps: the successful read, or else the last failed one."""
        return self.succeeded or (self.reads[-1] if self.reads else None)

    def allows(self, arguments: object) -> bool:
        """Whether a call's arguments name the demo namespace and nothing else."""
        if hasattr(arguments, "model_dump"):
            arguments = arguments.model_dump()
        return isinstance(arguments, Mapping) and dict(arguments) == {"namespace": self.namespace}

    def refuse(self) -> str:
        """Record a call for anything but the demo namespace, refused without a gateway call."""
        self._record(self.clock(), self.monotonic(), ToolDecision.DENIED, DenyReason.POLICY)
        return f"{TOOL_NAME} lists the pods of one namespace only."

    async def read(self, namespace: str) -> str:
        """Run one k8s_read call the model asked for, record it, and say only how it went."""
        if namespace != self.namespace:
            return self.refuse()
        started_at = self.clock()
        began = self.monotonic()
        with _TRACER.start_as_current_span(
            f"tool_call {TOOL_NAME}",
            attributes={
                "incident_id": self.incident_id,
                "session.id": self.session_id,
                "gen_ai.tool.name": TOOL_NAME,
            },
        ) as span:
            outcome = await self._read()
            span.set_attribute("sre.read.succeeded", outcome.check.succeeded)
            if outcome.check.error_kind is not None:
                span.set_attribute("sre.read.error_kind", outcome.check.error_kind.value)
        self.reads.append(outcome.check)
        self._record(started_at, began, outcome.decision, outcome.deny_reason)
        check = outcome.check
        if check.succeeded:
            return f"{TOOL_NAME} listed {check.item_count} pods in namespace {self.namespace}."
        return f"{TOOL_NAME} failed: {check.error_kind}."

    async def _read(self) -> _Outcome:
        outcome = _Outcome(self._failed(ReadErrorKind.UNREACHABLE), ToolDecision.ALLOWED, None)
        for attempt in range(1, self.attempts + 1):
            try:
                reply = await self.caller.call_tool(
                    TOOL_NAME, {"namespace": self.namespace}, incident_id=self.incident_id
                )
            except GatewayError as error:
                decision = ToolDecision.DENIED if error.deny_reason else ToolDecision.ALLOWED
                outcome = _Outcome(self._failed(error.kind), decision, error.deny_reason)
            else:
                outcome = _Outcome(self._check(reply), ToolDecision.ALLOWED, None)
            kind = outcome.check.error_kind
            if kind not in _RETRYABLE or attempt == self.attempts:
                break
            await self.pause(float(attempt))
        return outcome

    def _check(self, reply: ToolReply) -> ReadCheck:
        """The ReadCheck of the read server's answer, which must be a listing of this namespace."""
        try:
            listing = PodListing.model_validate_json(reply.text)
        except ValidationError:
            return self._failed(ReadErrorKind.INVALID_RESPONSE)
        if listing.namespace != self.namespace or (reply.is_error and listing.succeeded):
            return self._failed(ReadErrorKind.INVALID_RESPONSE)
        return listing.read_check(self.clock())

    def _failed(self, kind: ReadErrorKind) -> ReadCheck:
        return PodListing.failed(self.namespace, kind).read_check(self.clock())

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
