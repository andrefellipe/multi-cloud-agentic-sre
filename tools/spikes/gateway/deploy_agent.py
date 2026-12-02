#!/usr/bin/env python3
"""Gateway spike: create or delete the Foundry hosted agent (REQ-109, REQ-107).

Run from the repository root, in your own terminal, signed in with `az login`:

    uv run --no-project --python 3.12 --with azure-ai-projects==2.11.0 \
        --with azure-identity==1.27.1 python tools/spikes/gateway/deploy_agent.py create
    ... deploy_agent.py delete

`create` makes a new version of the agent `$AGENT` in the Foundry project, from the image digest
that `spike.sh agent-image` saved, waits until the version is `active` (or `failed`), and saves
the agent identity's object ID and client ID in the state file. It prints neither. `identities`
saves the object ID of every version's identity (AGENT_OIDS), so teardown can remove each one's
role assignments. `delete` does the same first, then removes the agent and all its versions,
ending any session (force). If the versions cannot be read, it deletes nothing.

Settings come from ~/sre-lab-gateway-spike/env and ~/sre-lab-gateway-spike/state, which the
shell scripts write. Uses the azure-ai-projects SDK 2.11.0 (Microsoft's "Deploy a hosted agent"
page, Python tab, 2026-11-24): HostedAgentDefinition, ContainerConfiguration and
ProtocolVersionRecord(RESPONSES, "2.0.0"); the identity is AgentVersionDetails.instance_identity.

Exit status: 0 done, 1 failed (the version's error code and message are printed), 2 usage.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from azure.ai.projects import AIProjectClient  # type: ignore[import-not-found]
from azure.ai.projects.models import (  # type: ignore[import-not-found]
    AgentEndpointProtocol,
    ContainerConfiguration,
    HostedAgentDefinition,
    ProtocolVersionRecord,
)
from azure.identity import AzureCliCredential  # type: ignore[import-not-found]

STATE_DIR = Path.home() / "sre-lab-gateway-spike"
WAIT_LIMIT_S = 25 * 60
POLL_S = 10


def read_settings() -> dict[str, str]:
    """KEY=VALUE lines of the env and state files; later files win."""
    settings: dict[str, str] = {}
    for name in ("env", "state"):
        path = STATE_DIR / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key and not key.startswith("#"):
                settings[key] = value.strip().strip('"')
    return settings


def save_state(updates: dict[str, str]) -> None:
    """Replace or add keys in the state file, readable only by you."""
    path = STATE_DIR / "state"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    kept = [line for line in lines if line.partition("=")[0] not in updates]
    kept.extend(f"{key}={value}" for key, value in updates.items())
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    path.chmod(0o600)


def need(settings: dict[str, str], *keys: str) -> list[str]:
    missing = [key for key in keys if not settings.get(key)]
    if missing:
        raise SystemExit(f"missing settings: {', '.join(missing)} (run the earlier spike.sh steps)")
    return [settings[key] for key in keys]


def project_client(settings: dict[str, str]) -> Any:
    foundry, project = need(settings, "FOUNDRY_NAME", "FOUNDRY_PROJECT")
    endpoint = f"https://{foundry}.services.ai.azure.com/api/projects/{project}"
    return AIProjectClient(endpoint=endpoint, credential=AzureCliCredential())


def definition(settings: dict[str, str]) -> Any:
    image, gateway, stub, audience, foundry, model = need(
        settings,
        "AGENT_IMAGE",
        "GATEWAY_MCP_URL",
        "STUB_MCP_URL",
        "TOOL_AUDIENCE",
        "FOUNDRY_NAME",
        "MODEL_DEPLOYMENT",
    )
    return HostedAgentDefinition(
        protocol_versions=[
            ProtocolVersionRecord(protocol=AgentEndpointProtocol.RESPONSES, version="2.0.0")
        ],
        cpu="0.5",
        memory="1Gi",
        container_configuration=ContainerConfiguration(image=image),
        environment_variables={
            "GATEWAY_MCP_URL": gateway,
            "STUB_MCP_URL": stub,
            "TOOL_AUDIENCE": audience,
            "SPIKE_FOUNDRY_RESOURCE": foundry,
            "MODEL_DEPLOYMENT": model,
            "PYTHONNOUSERSITE": "1",
        },
    )


def known_identities(settings: dict[str, str], new: list[str]) -> list[str]:
    """Every agent identity object ID seen so far, oldest first, without repeats."""
    seen = [oid for oid in settings.get("AGENT_OIDS", "").split(",") if oid]
    for candidate in [settings.get("AGENT_OID", ""), *new]:
        if candidate and candidate not in seen:
            seen.append(candidate)
    return seen


def version_identities(project: Any, agent: str) -> list[str]:
    """The identity object ID of each version of the agent; versions may not share one."""
    found: list[str] = []
    for item in project.agents.list_versions(agent_name=agent):
        identity = item.instance_identity
        if identity is None:
            details = project.agents.get_version(agent_name=agent, agent_version=str(item.version))
            identity = details.instance_identity
        if identity is not None and identity.principal_id:
            found.append(str(identity.principal_id))
    return found


def save_identities(settings: dict[str, str], project: Any, agent: str) -> bool:
    """Save AGENT_OIDS from the live versions. False means the agent is already gone."""
    try:
        found = version_identities(project, agent)
    except Exception as error:
        if getattr(error, "status_code", None) == 404:
            return False
        raise SystemExit(
            f"FAIL could not read the agent's versions ({type(error).__name__}); nothing deleted"
        ) from error
    known = known_identities(settings, found)
    save_state({"AGENT_OIDS": ",".join(known)})
    print(f"IDENTITIES {len(known)} saved for teardown.sh roles")
    return True


def wait_active(project: Any, agent: str, version: str) -> Any:
    deadline = time.monotonic() + WAIT_LIMIT_S
    while time.monotonic() < deadline:
        details = project.agents.get_version(agent_name=agent, agent_version=version)
        status = str(getattr(details.status, "value", details.status)).lower()
        print(f"version {version}: {status}", flush=True)
        if status == "active":
            return details
        if status == "failed":
            error = getattr(details, "error", None) or details.get("error")
            raise SystemExit(f"provisioning failed: {error}")
        time.sleep(POLL_S)
    raise SystemExit(f"version {version} was not active after {WAIT_LIMIT_S // 60} minutes")


def create(settings: dict[str, str]) -> None:
    (agent,) = need(settings, "AGENT")
    project = project_client(settings)
    created = project.agents.create_version(agent_name=agent, definition=definition(settings))
    version = str(created.version)
    details = wait_active(project, agent, version)
    identity = details.instance_identity
    if identity is None or not identity.principal_id or not identity.client_id:
        raise SystemExit("the version is active but shows no instance_identity; see README")
    save_state(
        {
            "AGENT_VERSION": version,
            "AGENT_OID": str(identity.principal_id),
            "AGENT_CLIENT_ID": str(identity.client_id),
            "AGENT_OIDS": ",".join(known_identities(settings, [str(identity.principal_id)])),
        }
    )
    print(f"CREATED {agent} version {version}; identity saved to the state file")


def identities(settings: dict[str, str], project: Any | None = None) -> None:
    (agent,) = need(settings, "AGENT")
    if not save_identities(settings, project or project_client(settings), agent):
        print(f"GONE {agent} does not exist; the saved identities are unchanged")


def delete(settings: dict[str, str], project: Any | None = None) -> None:
    (agent,) = need(settings, "AGENT")
    project = project or project_client(settings)
    if not save_identities(settings, project, agent):
        print(f"DELETED {agent} was already gone")
        return
    project.agents.delete(agent_name=agent, force=True)
    print(f"DELETED {agent}")


def main(argv: list[str]) -> int:
    commands = {"create": create, "identities": identities, "delete": delete}
    if len(argv) != 2 or argv[1] not in commands:
        print("usage: deploy_agent.py create|identities|delete", file=sys.stderr)
        return 2
    commands[argv[1]](read_settings())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
