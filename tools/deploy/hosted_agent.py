#!/usr/bin/env python3
"""Deploy the hosted agent's image as a new version, and read its identity (plan Step 33).

You run it from the repository root, in your own terminal, signed in with
``az login``, after the permanent layer was applied and the session image was
built in the registry (``docs/runbooks/phase-1-skeleton.md``). The coding
agent never runs it: its sign-in is read-only.

Two commands, each reading the permanent layer's ``hosted_agent_configuration``
output (the project, the agent's name, the registry and the agent's
environment):

``deploy --image-digest sha256:<64 hex>``
    Checks the environment as the session will at start-up
    (``agents/session/settings.py``): every required setting is there and
    valid, no API key is set (BR10.1), and no name is one the platform
    reserves. Then it creates a new version of the agent from
    ``<registry>/session@<digest>``, never a tag, speaking the Responses
    protocol with 0.5 vCPU and 1 GiB (LC6, PD-2), and waits until the version
    is active. A version that fails prints its error code and message. It
    says whether the agent's identity is new, which happens on the first
    deploy only: all versions of one agent share one Entra identity (the
    gateway spike). A new identity has no role yet; the runbook stores it and
    runs the second permanent apply.

``principal-id``
    Prints the agent identity's object ID and nothing else, for the runbook to
    store in App Configuration without showing it. It fails if the agent has
    no identity yet.

Neither prints a subscription, tenant or object ID except ``principal-id``'s
one line, which the runbook captures, and neither changes anything but the
agent's versions. Uses the azure-ai-projects SDK, pinned in the dev group.

Usage:
    uv run python -m tools.deploy.hosted_agent deploy \\
      --settings <(tools/tf.sh permanent output -json hosted_agent_configuration) \\
      --image-digest sha256:...
    uv run python -m tools.deploy.hosted_agent principal-id \\
      --settings <(tools/tf.sh permanent output -json hosted_agent_configuration)

Exit status: 0 done, 1 a step failed, 2 a usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, TextIO

from azure.ai.projects.models import (
    AgentEndpointProtocol,
    ContainerConfiguration,
    HostedAgentDefinition,
    ProtocolVersionRecord,
)

from agents.contracts.settings import SettingsError
from agents.session.settings import (
    RESERVED_NAMES,
    RESERVED_PREFIXES,
    SETTING_NAMES,
    TELEMETRY_SETTING,
    SessionSettings,
)

if TYPE_CHECKING:
    from azure.ai.projects.models import AgentDetails, AgentVersionDetails

IMAGE_REPOSITORY: Final = "session"
"""The repository the session image is built into, in the lab's registry."""
CPU: Final = "0.5"
MEMORY: Final = "1Gi"
RESPONSES_VERSION: Final = "2.0.0"
"""The Responses protocol version the gateway spike's agent declared and served."""
WAIT_SECONDS: Final = 25 * 60
POLL_SECONDS: Final = 10
DIGEST: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
AGENT_NAME: Final = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
REGISTRY: Final = re.compile(r"^[a-z0-9]{5,50}\.azurecr\.io$")
PROJECT_ENDPOINT: Final = re.compile(
    r"^https://[A-Za-z0-9][A-Za-z0-9-]{0,62}\.services\.ai\.azure\.com/api/projects/"
    r"[A-Za-z0-9][A-Za-z0-9-]{0,62}$"
)


class DeployError(Exception):
    """A step failed; the message says which, and never holds an ID."""


class Agents(Protocol):
    """The part of ``AIProjectClient.agents`` the script uses."""

    def create_version(
        self,
        agent_name: str,
        *,
        definition: HostedAgentDefinition,
        description: str | None = ...,
        metadata: dict[str, str] | None = ...,
    ) -> AgentVersionDetails: ...

    def get_version(self, agent_name: str, agent_version: str) -> AgentVersionDetails: ...

    def get(self, agent_name: str) -> AgentDetails: ...


@dataclass(frozen=True)
class Clock:
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


@dataclass(frozen=True)
class Settings:
    """The permanent layer's ``hosted_agent_configuration`` output, checked."""

    project_endpoint: str
    agent_name: str
    registry_login_server: str
    environment: dict[str, str]

    @classmethod
    def from_output(cls, output: object) -> Settings:
        if not isinstance(output, Mapping):
            raise DeployError("the settings must be the hosted_agent_configuration output, a map")
        fields: dict[str, str] = {}
        for name, pattern in (
            ("project_endpoint", PROJECT_ENDPOINT),
            ("agent_name", AGENT_NAME),
            ("registry_login_server", REGISTRY),
        ):
            value = output.get(name)
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise DeployError(f"the settings' {name} is missing or not valid")
            fields[name] = value
        environment = output.get("environment")
        if not isinstance(environment, Mapping) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in environment.items()
        ):
            raise DeployError("the settings' environment must map names to strings")
        return cls(environment=check_environment(environment), **fields)

    def image(self, digest: str) -> str:
        if not DIGEST.fullmatch(digest):
            raise DeployError("the image digest must be sha256: and 64 lowercase hex digits")
        return f"{self.registry_login_server}/{IMAGE_REPOSITORY}@{digest}"


def check_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """Refuse an environment the session would refuse, or one that sets a reserved name."""
    reserved = sorted(
        name for name in environment if name.startswith(RESERVED_PREFIXES) or name in RESERVED_NAMES
    )
    if reserved:
        raise DeployError(
            f"the environment sets {', '.join(reserved)}: names starting "
            f"{' or '.join(RESERVED_PREFIXES)}, and {', '.join(RESERVED_NAMES)}, "
            "are the platform's"
        )
    required = (*SETTING_NAMES, TELEMETRY_SETTING)
    missing = [name for name in required if not environment.get(name, "").strip()]
    if missing:
        raise DeployError(f"the environment lacks {', '.join(missing)}")
    try:
        SessionSettings.from_environ(environment)
    except SettingsError as error:
        raise DeployError(f"the session would not start: {error}") from error
    return dict(environment)


def definition(settings: Settings, digest: str) -> HostedAgentDefinition:
    """The version's definition: the image by digest, its environment, Responses, its size."""
    return HostedAgentDefinition(
        cpu=CPU,
        memory=MEMORY,
        container_configuration=ContainerConfiguration(image=settings.image(digest)),
        environment_variables=dict(settings.environment),
        protocol_versions=[
            ProtocolVersionRecord(
                protocol=AgentEndpointProtocol.RESPONSES, version=RESPONSES_VERSION
            )
        ],
    )


def _status(details: AgentVersionDetails) -> str:
    status = details.status
    return str(getattr(status, "value", status) or "").lower()


def _error(details: AgentVersionDetails) -> str:
    error = details.get("error")
    if isinstance(error, Mapping):
        code = error.get("code") or "no code"
        message = error.get("message") or "no message"
        return f"{code}: {message}"
    return "no error was given"


def current_identity(agents: Agents, agent_name: str) -> str:
    """The agent identity's object ID, or "" when the agent does not exist yet."""
    try:
        agent = agents.get(agent_name)
    except Exception as error:
        if getattr(error, "status_code", None) == 404:
            return ""
        raise DeployError(f"cannot read the agent {agent_name} ({type(error).__name__})") from error
    identity = agent.instance_identity
    return str(identity.principal_id) if identity is not None and identity.principal_id else ""


def wait_active(
    agents: Agents, agent_name: str, version: str, clock: Clock, out: TextIO
) -> AgentVersionDetails:
    """Poll the version until it is active; fail when it fails or the wait runs out."""
    deadline = clock.monotonic() + WAIT_SECONDS
    while True:
        details = agents.get_version(agent_name=agent_name, agent_version=version)
        status = _status(details)
        print(f"hosted agent: version {version} is {status or 'unknown'}", file=out, flush=True)
        if status == "active":
            return details
        if status in ("failed", "deleting", "deleted"):
            raise DeployError(f"version {version} is {status}: {_error(details)}")
        if clock.monotonic() >= deadline:
            raise DeployError(
                f"version {version} was not active after {WAIT_SECONDS // 60} minutes"
            )
        clock.sleep(POLL_SECONDS)


def deploy(settings: Settings, digest: str, agents: Agents, clock: Clock, out: TextIO) -> None:
    """Create a version from the image, wait until it is active, and say if the identity is new."""
    built = definition(settings, digest)
    before = current_identity(agents, settings.agent_name)
    created = agents.create_version(
        settings.agent_name,
        definition=built,
        description="SRE walking skeleton session (plan Step 33)",
        metadata={"image_digest": digest, "deployed_by": "tools/deploy/hosted_agent.py"},
    )
    version = str(created.version)
    details = wait_active(agents, settings.agent_name, version, clock, out)
    identity = details.instance_identity or created.instance_identity
    after = str(identity.principal_id) if identity is not None and identity.principal_id else ""
    if not after:
        after = current_identity(agents, settings.agent_name)
    if not after:
        raise DeployError(f"version {version} is active but shows no identity")
    print(f"hosted agent: {settings.agent_name} version {version} is active", file=out)
    if after == before:
        print("hosted agent: its identity is unchanged; no apply is needed", file=out)
    else:
        print(
            "hosted agent: its identity is new; store it with principal-id and "
            "apply the permanent layer again",
            file=out,
        )


def principal_id(settings: Settings, agents: Agents, out: TextIO) -> None:
    """Print the agent identity's object ID alone, for the runbook to capture."""
    identity = current_identity(agents, settings.agent_name)
    if not identity:
        raise DeployError(f"the agent {settings.agent_name} has no identity yet; deploy it first")
    print(identity, file=out)


def read_settings(path: str, stdin: TextIO) -> Settings:
    try:
        text = stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        output = json.loads(text)
    except (OSError, ValueError) as error:
        raise DeployError(f"cannot read the settings ({type(error).__name__})") from error
    return Settings.from_output(output)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hosted_agent",
        description="Deploy the hosted agent's image as a new version, or print its identity.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    deploying = commands.add_parser("deploy", help="create a version from the session image")
    deploying.add_argument("--settings", required=True, help="the output as JSON; - for stdin")
    deploying.add_argument("--image-digest", required=True, help="sha256:<64 hex digits>")
    reading = commands.add_parser("principal-id", help="print the agent identity's object ID")
    reading.add_argument("--settings", required=True, help="the output as JSON; - for stdin")
    return parser.parse_args(list(argv))


def connect(settings: Settings) -> Agents:  # pragma: no cover - reaches Azure
    from azure.ai.projects import AIProjectClient
    from azure.identity import AzureCliCredential

    client = AIProjectClient(endpoint=settings.project_endpoint, credential=AzureCliCredential())
    agents: Agents = client.agents
    return agents


def main(
    argv: Sequence[str],
    *,
    agents: Agents | None = None,
    clock: Clock | None = None,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
    stdin: TextIO = sys.stdin,
) -> int:
    arguments = parse_args(argv)
    try:
        settings = read_settings(arguments.settings, stdin)
        client: Agents = agents if agents is not None else connect(settings)
        if arguments.command == "deploy":
            deploy(settings, arguments.image_digest, client, clock or Clock(), out)
        else:
            principal_id(settings, client, out)
    except DeployError as error:
        print(f"hosted agent: FAIL {error}", file=err)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - the command line
    sys.exit(main(sys.argv[1:]))
