"""The skeleton investigator: a Strands agent that reads once through Rancher (W3, BR5.1 to BR5.4).

The agent gets the small-tier model named in configuration (BR5.9), one fixed
instruction and exactly one tool, k8s_read (BR5.1, REQ-111.1). The instruction
names the demo namespace and nothing else: no alert, label, service name or
other incident text reaches the model (BR5.2, REQ-054.1).

Limits (BR5.3, PD-5, REQ-120.4):

- at most ``skeleton_step_cap`` model calls (3). A fourth is cancelled before it
  is made, and the session ends ``step_cap_reached`` unless a read succeeded;
- each model call takes 20 seconds at most, set on the model's client, and the
  agent itself retries none, so the cap bounds them;
- once a read has succeeded, the agent stops at once: its evidence is the tool's
  response, which the model never needs to repeat (BR5.6);
- the whole run has its own clock. When it runs out, the agent is cancelled and
  the session ends ``session_error``, unless a read succeeded.

The ending (BR5.4, functional-spec.md W3 step 7):

- a read succeeded: ``read_ok``;
- the step cap was reached: ``step_cap_reached``;
- a read was made, or refused, but none succeeded: ``read_failed``;
- the model made no tool call: ``model_made_no_call``;
- anything unexpected, the clock included: ``session_error``.

Every model call and tool call is traced with the incident ID (BR5.10): the agent
carries ``incident_id`` and ``session.id`` as trace attributes, which Strands puts
on its agent, cycle, model and tool spans.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from strands import Agent
from strands.hooks import AfterToolsEvent, BeforeModelCallEvent, HookProvider, HookRegistry
from strands.models.model import Model

from agents.contracts.incident import ReadCheck, SessionEndReason, ToolCallRecord
from agents.investigator.k8s_read import K8sRead

SYSTEM_PROMPT: Final = (
    "You are the read-only investigator of an SRE lab. You have exactly one tool, k8s_read, "
    "which lists the pods of a Kubernetes namespace. Call it for the namespace in the request. "
    "Do not ask questions, and do not try to do anything else."
)

SESSION_TIME_LIMIT_SECONDS: Final = 180.0
"""REQ-120.4: a skeleton session stops after 3 minutes, its end write included."""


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


class SkeletonLimits(HookProvider):
    """The step cap, and the stop once a read has succeeded."""

    def __init__(self, step_cap: int, read: K8sRead) -> None:
        self.step_cap = step_cap
        self.read = read
        self.steps = 0
        self.capped = False

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self.before_model_call)
        registry.add_callback(AfterToolsEvent, self.after_tools)

    def before_model_call(self, event: BeforeModelCallEvent) -> None:
        """BR5.3: allow ``step_cap`` model calls, and cancel the next one."""
        if self.steps >= self.step_cap:
            self.capped = True
            event.cancel = "The step cap is reached."
            return
        self.steps += 1

    def after_tools(self, event: AfterToolsEvent) -> None:
        """BR5.6: once a read has succeeded, end the turn without another model call."""
        if self.read.succeeded is not None:
            event.end_turn = "The read is done."


class _Clock:
    """Cancels the agent when the session's time runs out."""

    def __init__(self, agent: Agent, seconds: float) -> None:
        self.ran_out = False
        self._agent = agent
        self._timer = threading.Timer(seconds, self._run_out)
        self._timer.daemon = True

    def _run_out(self) -> None:
        self.ran_out = True
        self._agent.cancel(message="The session's time ran out.")

    def __enter__(self) -> _Clock:
        self._timer.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._timer.cancel()


def ending(
    read: K8sRead, limits: SkeletonLimits, *, ran_out: bool, error_class: str | None
) -> SessionEndReason:
    """The session's ending, from what the tool and the limits recorded (W3 step 7)."""
    if read.succeeded is not None:
        return SessionEndReason.READ_OK
    if error_class is not None or ran_out:
        return SessionEndReason.SESSION_ERROR
    if limits.capped:
        return SessionEndReason.STEP_CAP_REACHED
    if read.calls:
        return SessionEndReason.READ_FAILED
    return SessionEndReason.MODEL_MADE_NO_CALL


def tokens_used(agent: Agent) -> int:
    """The tokens the session's model calls used, as the model reported them (REQ-132.1)."""
    usage = agent.event_loop_metrics.accumulated_usage
    return int(usage.get("totalTokens", 0))


class SkeletonInvestigator:
    """Runs one skeleton read for an incident (W3 steps 3 to 7)."""

    def __init__(
        self,
        *,
        model: Callable[[], Model],
        read: Callable[[], K8sRead],
        step_cap: int,
        time_limit_seconds: float = SESSION_TIME_LIMIT_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._read = read
        self._step_cap = step_cap
        self._time_limit = time_limit_seconds
        self._monotonic = monotonic

    def investigate(self, *, incident_id: str, session_id: str) -> Investigation:
        """Make the read. Never raises: a failure is an ending, with its error class."""
        try:
            read = self._read()
        except Exception as error:  # no tool, no read: the cluster's ID, for one, is missing
            return Investigation(
                SessionEndReason.SESSION_ERROR, None, (), 0, 0, error_class=type(error).__name__
            )
        limits = SkeletonLimits(self._step_cap, read)
        error_class: str | None = None
        ran_out = False
        agent: Agent | None = None
        try:
            agent = Agent(
                model=self._model(),
                tools=[read.agent_tool()],
                system_prompt=SYSTEM_PROMPT,
                callback_handler=None,
                hooks=[limits],
                retry_strategy=None,
                trace_attributes={"incident_id": incident_id, "session.id": session_id},
                name="skeleton-investigator",
            )
            with _Clock(agent, self._time_limit) as clock:
                agent(instruction(read.namespace))
            ran_out = clock.ran_out
        except Exception as error:  # W3 step 7: anything unexpected ends the session, logged.
            error_class = type(error).__name__
        return Investigation(
            ended_reason=ending(read, limits, ran_out=ran_out, error_class=error_class),
            read_check=read.evidence,
            tool_calls=tuple(read.calls),
            tokens_used=tokens_used(agent) if agent is not None else 0,
            steps_used=limits.steps,
            error_class=error_class,
        )
