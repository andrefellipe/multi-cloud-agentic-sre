"""The scripted model and the stub Gateway of the session's tests (plan Step 35).

No test calls Bedrock or the Gateway (Bedrock model calls are blocked for the lab
account, and tests never call real cloud APIs):

- ``ScriptedModel`` is a Strands model that answers from a script, turn by turn,
  with the stream events Bedrock's ConverseStream produces: a tool call, text, or
  an error. It records what it was sent;
- ``StubGateway`` stands for the Gateway client: each call returns the next reply
  of its script, a recorded rancher-ai-mcp listing or an error result, or raises a
  GatewayError, and records the call.
"""

import copy
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from strands.models.model import Model

from agents.contracts.incident import ReadErrorKind
from agents.investigator.gateway import GatewayError, ToolReply

GATEWAY_TOOL = "k8s-read___listKubernetesResources"
CLUSTER_ID = "c-lab01"
NAMESPACE = "otel-demo"

JSON = dict[str, Any]


@dataclass(frozen=True)
class Turn:
    """One answer of the scripted model: some text, a k8s_read call, or both."""

    text: str | None = None
    namespace: str | None = None


def call_k8s_read(namespace: str = NAMESPACE, text: str | None = None) -> Turn:
    return Turn(text=text, namespace=namespace)


def say(text: str) -> Turn:
    return Turn(text=text)


class ScriptedModel(Model):
    """A Strands model that plays a script; after the script, it answers "Done."."""

    def __init__(self, turns: list[Turn | Exception]) -> None:
        self.turns = list(turns)
        self.requests: list[JSON] = []

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> JSON:
        return {"model_id": "scripted-small-model"}

    async def structured_output(
        self, output_model: Any, prompt: Any, system_prompt: str | None = None, **kwargs: Any
    ) -> AsyncIterator[JSON]:
        raise NotImplementedError("the skeleton asks for no structured output")
        yield {}  # makes this an async generator, as the interface wants

    async def stream(
        self,
        messages: Any,
        tool_specs: Any = None,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[JSON]:
        self.requests.append(
            {
                "messages": copy.deepcopy(messages),
                "tool_specs": copy.deepcopy(tool_specs),
                "system_prompt": system_prompt,
            }
        )
        turn = self.turns.pop(0) if self.turns else say("Done.")
        if isinstance(turn, Exception):
            raise turn
        yield {"messageStart": {"role": "assistant"}}
        if turn.text is not None:
            yield {"contentBlockDelta": {"delta": {"text": turn.text}}}
            yield {"contentBlockStop": {}}
        if turn.namespace is not None:
            tool_use = {"toolUseId": f"tooluse-{len(self.requests)}", "name": "k8s_read"}
            arguments = json.dumps({"namespace": turn.namespace})
            yield {"contentBlockStart": {"start": {"toolUse": tool_use}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": arguments}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"messageStop": {"stopReason": "end_turn"}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 100, "outputTokens": 20, "totalTokens": 120},
                "metrics": {"latencyMs": 5},
            }
        }

    def text_sent(self) -> str:
        """Everything the model was given: system prompts, messages and tool specs."""
        return json.dumps(self.requests, sort_keys=True, default=str)


@dataclass
class StubGateway:
    """The Gateway client for k8s_read: plays its replies and records each call."""

    replies: list[ToolReply | GatewayError] = field(default_factory=list)
    calls: list[tuple[str, JSON]] = field(default_factory=list)

    async def call_tool(self, name: str, arguments: Mapping[str, object]) -> ToolReply:
        self.calls.append((name, dict(arguments)))
        if not self.replies:
            raise GatewayError(ReadErrorKind.UNREACHABLE, "the script ran out")
        reply = self.replies.pop(0)
        if isinstance(reply, GatewayError):
            raise reply
        return reply
