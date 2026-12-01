import asyncio

from agent_framework import Agent  # type: ignore[import-not-found]
from agent_framework.anthropic import AnthropicFoundryClient  # type: ignore[import-not-found]

calls: list[str] = []


def count_pods(namespace: str) -> int:
    """Return the number of pods running in a Kubernetes namespace."""
    calls.append(namespace)
    return 7


async def main() -> None:
    agent = Agent(
        client=AnthropicFoundryClient(),
        name="ModelTest",
        instructions="Use your tools to answer. Be brief.",
        tools=[count_pods],
    )
    result = await agent.run("How many pods run in the namespace otel-demo?")
    print("MAF tool calls:", calls)
    print("MAF answer:", result.text)


asyncio.run(main())
