"""The skeleton investigator: a Microsoft Agent Framework agent that reads once through Rancher.

W3 steps 3 to 7, BR5.1 to BR5.4, BR10.1. The agent gets the small-tier Claude
deployment named in configuration (BR5.9, BR10.2), called through
``AnthropicFoundry`` with an Entra token of the hosted agent's identity and
never a key (BR10.1); one fixed instruction; and exactly one tool, k8s_read
(BR5.1, REQ-111.1). The instruction names the demo namespace and nothing else:
no alert, label, service name or other incident text reaches the model (BR5.2,
REQ-054.1).

Limits (BR5.3, PD-5, REQ-120.4):

- at most ``skeleton_step_cap`` model calls (3). A fourth is refused before it is
  made, by chat middleware, and the session ends ``step_cap_reached`` unless a
  read succeeded. Agent Framework's own loop limit is set to the same number,
  but on its own it would make one more, tool-less, call when it runs out;
- each model call takes 20 seconds at most and is retried at most twice, with
  capped backoff, when Foundry refuses, throttles or cannot be reached. Both are
  set on the Foundry client (:mod:`agents.session.app`). The retries are inside
  one step. When a call still fails, the session ends ``model_unavailable``
  (BR10.1, S17); so does a missing token;
- once a read has succeeded, the agent stops at once: its evidence is the tool's
  response, which the model never needs to repeat (BR5.6);
- the whole run has its own clock. When it runs out, the run is cancelled and
  the session ends ``session_error``, unless a read succeeded.

The ending (W3 step 7): a read succeeded, ``read_ok``; the model could not be
called, ``model_unavailable``; anything unexpected, the clock included,
``session_error``; the step cap was reached, ``step_cap_reached``; a read was
made, or refused, but none succeeded, ``read_failed``; the model made no tool
call, ``model_made_no_call``.

Every model call and tool call is traced with the incident ID (BR5.10): each
model call runs in a ``chat`` span and each read in a ``tool_call k8s_read``
span, both carrying ``incident_id`` and ``session.id``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import anthropic
from agent_framework import (
    Agent,
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    FunctionInvocationContext,
    FunctionMiddleware,
    Message,
    MiddlewareTermination,
)
from azure.core.exceptions import ClientAuthenticationError
from opentelemetry import trace

from agents.contracts.incident import ReadCheck, SessionEndReason, ToolCallRecord
from agents.contracts.k8s_read import TOOL_NAME
from agents.investigator.k8s_read import K8sRead

if TYPE_CHECKING:
    from agent_framework import SupportsChatGetResponse

SYSTEM_PROMPT: Final = (
    "You are the read-only investigator of an SRE lab. You have exactly one tool, k8s_read, "
    "which lists the pods of a Kubernetes namespace. Call it for the namespace in the request. "
    "Do not ask questions, and do not try to do anything else."
)

SESSION_TIME_LIMIT_SECONDS: Final = 180.0
"""REQ-120.4: a skeleton session stops after 3 minutes, its end write included."""

MAX_OUTPUT_TOKENS: Final = 512
"""The model has only a tool call to write; this bounds what a confused one can spend."""

_TRACER: Final = trace.get_tracer("agents.investigator")
_CAPPED: Final = "The step cap is reached."


def instruction(namespace: str) -> str:
    """BR5.1, BR5.2: the one fixed instruction. It names the demo namespace and nothing else."""
    return f"List the pods in the Kubernetes namespace {namespace}."


@dataclass(frozen=True)
class Investigation:
    """What one skeleton session found, for its end write (BR5.7)."""

    ended_reason: SessionEndReason
    read_check: ReadCheck | None
    tool_calls: tuple[ToolCallRecord, ...]
    tokens_used: int
    steps_used: int
    error_class: str | None = None


def _tokens(response: object) -> int:
    """The tokens one model call used, as Foundry reported them (REQ-132.1)."""
    usage = getattr(response, "usage_details", None)
    if not usage:
        return 0
    total = usage.get("total_token_count")
    if isinstance(total, int):
        return total
    return sum(
        value
        for value in (usage.get("input_token_count"), usage.get("output_token_count"))
        if isinstance(value, int)
    )


class StepCap(ChatMiddleware):
    """BR5.3: allow ``step_cap`` model calls, refuse the next; trace and count each one."""

    def __init__(self, step_cap: int, *, incident_id: str, session_id: str, model: str) -> None:
        self.step_cap = step_cap
        self.steps = 0
        self.tokens = 0
        self.capped = False
        self._attributes = {
            "incident_id": incident_id,
            "session.id": session_id,
            "gen_ai.request.model": model,
        }

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        if self.steps >= self.step_cap:
            self.capped = True
            raise MiddlewareTermination(
                _CAPPED,
                result=ChatResponse(messages=[Message(role="assistant", contents=[_CAPPED])]),
            )
        self.steps += 1
        with _TRACER.start_as_current_span(
            f"chat {self._attributes['gen_ai.request.model']}", attributes=self._attributes
        ) as span:
            await call_next()
            used = _tokens(context.result)
            span.set_attribute("gen_ai.usage.total_tokens", used)
        self.tokens += used


class ReadGuard(FunctionMiddleware):
    """Lets through only k8s_read for the demo namespace, and ends the run after a good read."""

    def __init__(self, read: K8sRead) -> None:
        self.read = read

    async def process(
        self, context: FunctionInvocationContext, call_next: Callable[[], Awaitable[None]]
    ) -> None:
        if context.function.name != TOOL_NAME or not self.read.allows(context.arguments):
            context.result = self.read.refuse()
            return
        await call_next()
        if self.read.succeeded is not None:
            raise MiddlewareTermination("The read is done.")  # BR5.6: no further model call


def _chain(error: BaseException) -> Iterator[BaseException]:
    """The error, then each cause or context below it, once each."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def model_unavailable(error: BaseException) -> bool:
    """BR10.1, S17: Foundry refused, throttled or was unreachable, or there was no token."""
    return any(
        isinstance(item, anthropic.APIError | ClientAuthenticationError) for item in _chain(error)
    )


def _root_class(error: BaseException) -> str:
    """The class of the deepest error in the chain: ``RateLimitError``, not its wrapper."""
    return type(list(_chain(error))[-1]).__name__


def ending(
    read: K8sRead,
    cap: StepCap,
    *,
    ran_out: bool,
    error_class: str | None,
    unavailable: bool,
) -> SessionEndReason:
    """The session's ending, from what the tool and the limits recorded (W3 step 7)."""
    if read.succeeded is not None:
        return SessionEndReason.READ_OK
    if unavailable:
        return SessionEndReason.MODEL_UNAVAILABLE
    if error_class is not None or ran_out:
        return SessionEndReason.SESSION_ERROR
    if cap.capped:
        return SessionEndReason.STEP_CAP_REACHED
    if read.calls:
        return SessionEndReason.READ_FAILED
    return SessionEndReason.MODEL_MADE_NO_CALL


ReadFactory = Callable[[str, str], K8sRead]
"""Builds the session's k8s_read tool from the incident ID and the session ID."""


class SkeletonInvestigator:
    """Runs one skeleton read for an incident (W3 steps 3 to 7)."""

    def __init__(
        self,
        *,
        client: Callable[[], SupportsChatGetResponse[Any]],
        model: str,
        read: ReadFactory,
        step_cap: int,
        time_limit_seconds: float = SESSION_TIME_LIMIT_SECONDS,
    ) -> None:
        self._client = client
        self._model = model
        self._read = read
        self._step_cap = step_cap
        self._time_limit = time_limit_seconds

    async def investigate(self, *, incident_id: str, session_id: str) -> Investigation:
        """Make the read. Never raises: a failure is an ending, with its error class."""
        try:
            read = self._read(incident_id, session_id)
        except Exception as error:  # no tool, no read: the gateway's setting, for one, is wrong
            return Investigation(
                SessionEndReason.SESSION_ERROR, None, (), 0, 0, error_class=type(error).__name__
            )
        cap = StepCap(
            self._step_cap, incident_id=incident_id, session_id=session_id, model=self._model
        )
        error_class: str | None = None
        unavailable = False
        ran_out = False
        deadline = asyncio.timeout(self._time_limit)
        try:
            agent = Agent(
                client=self._client(),
                instructions=SYSTEM_PROMPT,
                name="skeleton-investigator",
                tools=[read.function_tool()],
                middleware=[cap, ReadGuard(read)],
                default_options={"max_tokens": MAX_OUTPUT_TOKENS},
            )
            async with deadline:
                await agent.run(instruction(read.namespace))
        except TimeoutError as error:
            if deadline.expired():
                ran_out = True
            else:
                error_class = type(error).__name__
        except Exception as error:  # W3 step 7: anything unexpected ends the session, logged.
            unavailable = model_unavailable(error)
            error_class = _root_class(error)
        return Investigation(
            ended_reason=ending(
                read, cap, ran_out=ran_out, error_class=error_class, unavailable=unavailable
            ),
            read_check=read.evidence,
            tool_calls=tuple(read.calls),
            tokens_used=cap.tokens,
            steps_used=cap.steps,
            error_class=error_class,
        )
