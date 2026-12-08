"""Tests of tools/deploy/hosted_agent.py (plan Step 33): the hosted agent's versions.

The script runs against a fake of the SDK's ``agents`` operations that answers
with the SDK's own models, so the field names are the real ones. Nothing reaches
Azure. Every ID and address is a placeholder.
"""

import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from azure.ai.projects.models import (
    AgentDetails,
    AgentEndpointProtocol,
    AgentVersionDetails,
    HostedAgentDefinition,
)

from tools.deploy import hosted_agent

DIGEST = "sha256:" + "ab" * 32
AGENT_OID = "66666666-7777-8888-9999-aaaaaaaaaaaa"
NEW_OID = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
OUTPUT: dict[str, Any] = {
    "project_endpoint": "https://aif-sre-lab-test.services.ai.azure.com/api/projects/sre-lab-proj",
    "agent_name": "sre-skeleton",
    "registry_login_server": "acrsrelabtest.azurecr.io",
    "environment": {
        "SKELETON_MODEL_ID": "claude-haiku-5-5",
        "CLAUDE_FOUNDRY_RESOURCE": "aif-sre-lab-test",
        "GATEWAY_URL": "https://apim-sre-lab-test.azure-api.net/tools/mcp",
        "GATEWAY_AUDIENCE": "api://sre-lab-tool-gateway-test",
        "COSMOS_ENDPOINT": "https://cosmos-sre-lab-test.documents.azure.com:443/",
        "COSMOS_DATABASE": "sre",
        "COSMOS_CONTAINER": "incidents",
        "SRE_TELEMETRY_CONNECTION_STRING": "InstrumentationKey=placeholder",
    },
}


class NotFoundError(Exception):
    status_code = 404


class RefusedError(Exception):
    status_code = 403


@dataclass
class FakeAgents:
    """The SDK's agents operations: versions move through ``statuses``, one per read."""

    statuses: list[str] = field(default_factory=lambda: ["creating", "creating", "active"])
    identity: str = AGENT_OID
    exists: bool = True
    read_error: Exception | None = None
    error: dict[str, str] | None = None
    created: list[dict[str, Any]] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)

    def _identity(self) -> dict[str, str] | None:
        if not self.identity:
            return None
        return {"principal_id": self.identity, "client_id": "client-placeholder"}

    def get(self, agent_name: str) -> AgentDetails:
        self.reads.append(agent_name)
        if self.read_error is not None:
            raise self.read_error
        if not self.exists:
            raise NotFoundError("not found")
        return AgentDetails(
            {
                "object": "agent",
                "id": "agent-placeholder",
                "name": agent_name,
                "state": "enabled",
                "versions": {"latest": {"version": "3", "status": "active"}},
                "instance_identity": self._identity(),
            }
        )

    def create_version(
        self,
        agent_name: str,
        *,
        definition: HostedAgentDefinition,
        description: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> AgentVersionDetails:
        self.created.append(
            {
                "agent_name": agent_name,
                "definition": definition,
                "description": description,
                "metadata": metadata,
            }
        )
        self.exists = True
        return AgentVersionDetails(
            {"object": "agent.version", "version": "4", "status": "creating"}
        )

    def get_version(self, agent_name: str, agent_version: str) -> AgentVersionDetails:
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        details: dict[str, Any] = {
            "object": "agent.version",
            "name": agent_name,
            "version": agent_version,
            "status": status,
        }
        if status == "active" and self.identity:
            details["instance_identity"] = self._identity()
        if self.error is not None:
            details["error"] = self.error
        return AgentVersionDetails(details)


@dataclass
class FakeClock:
    ticks: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.ticks += seconds

    def clock(self) -> hosted_agent.Clock:
        return hosted_agent.Clock(sleep=self.sleep, monotonic=lambda: self.ticks)


def settings_file(folder: Path, **changes: Any) -> Path:
    output = {**OUTPUT, **changes}
    path = folder / "hosted_agent_configuration.json"
    path.write_text(json.dumps(output), encoding="utf-8")
    return path


def run(
    argv: list[str], agents: FakeAgents, clock: FakeClock | None = None, stdin: str = ""
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = hosted_agent.main(
        argv,
        agents=agents,
        clock=(clock or FakeClock()).clock(),
        out=out,
        err=err,
        stdin=io.StringIO(stdin),
    )
    return code, out.getvalue(), err.getvalue()


def test_req_107_deploy_creates_a_keyless_version_from_the_image_digest_and_waits(
    tmp_path: Path,
) -> None:
    """REQ-107, REQ-112.1, LC6: a version runs the session image by digest, with no key.

    The definition names ``<registry>/session@<digest>``, never a tag, speaks
    the Responses protocol 2.0.0 with 0.5 vCPU and 1 GiB, and carries the
    environment from Terraform's output as it is. The script waits, polling
    every 10 seconds, until the version is active, then says that the agent's
    identity is unchanged. On the first deploy the identity is new and it says
    so; the settings can come on stdin. No line holds an object ID.
    """
    agents, clock = FakeAgents(), FakeClock()
    arguments = ["deploy", "--settings", str(settings_file(tmp_path)), "--image-digest", DIGEST]
    code, out, err = run(arguments, agents, clock)

    assert (code, err) == (0, "")
    (created,) = agents.created
    assert created["agent_name"] == "sre-skeleton"
    assert created["metadata"] == {
        "image_digest": DIGEST,
        "deployed_by": "tools/deploy/hosted_agent.py",
    }
    definition = created["definition"]
    assert definition.as_dict() == {
        "kind": "hosted",
        "cpu": "0.5",
        "memory": "1Gi",
        "container_configuration": {"image": f"acrsrelabtest.azurecr.io/session@{DIGEST}"},
        "environment_variables": OUTPUT["environment"],
        "protocol_versions": [{"protocol": "responses", "version": "2.0.0"}],
    }
    assert definition.protocol_versions[0].protocol == AgentEndpointProtocol.RESPONSES
    assert clock.sleeps == [10, 10]
    assert out.splitlines() == [
        "hosted agent: version 4 is creating",
        "hosted agent: version 4 is creating",
        "hosted agent: version 4 is active",
        "hosted agent: sre-skeleton version 4 is active",
        "hosted agent: its identity is unchanged; no apply is needed",
    ]
    assert AGENT_OID not in out

    first = FakeAgents(statuses=["active"], exists=False)
    code, out, _ = run(
        ["deploy", "--settings", "-", "--image-digest", DIGEST], first, stdin=json.dumps(OUTPUT)
    )
    assert code == 0
    assert out.splitlines()[-1] == (
        "hosted agent: its identity is new; store it with principal-id and "
        "apply the permanent layer again"
    )
    assert AGENT_OID not in out


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ({"ANTHROPIC_FOUNDRY_API_KEY": "placeholder"}, "with its Entra token only"),
        ({"SKELETON_MODEL_ID": "claude-haiku-4-5"}, "must name a declared Claude deployment"),
        ({"GATEWAY_URL": ""}, "lacks GATEWAY_URL"),
        ({"FOUNDRY_PROJECT_ENDPOINT": "https://x.test"}, "sets FOUNDRY_PROJECT_ENDPOINT"),
        ({"AGENT_NAME": "x"}, "sets AGENT_NAME: names starting FOUNDRY_ or AGENT_"),
        ({"APPLICATIONINSIGHTS_AUTH_MODE": "Entra"}, "sets APPLICATIONINSIGHTS_AUTH_MODE"),
        ({"PORT": "8088"}, "sets PORT"),
        ({"SRE_TELEMETRY_CONNECTION_STRING": " "}, "lacks SRE_TELEMETRY_CONNECTION_STRING"),
        ({"GATEWAY_AUDIENCE": "sre-lab"}, "must be an application ID URI"),
    ],
)
def test_req_108_deploy_refuses_an_environment_the_session_would_refuse(
    tmp_path: Path, environment: dict[str, str], message: str
) -> None:
    """REQ-107, REQ-108, BR10.1, BR10.2: a bad environment is refused before anything is made.

    An API key, a model that is not a declared deployment, a missing setting
    (the telemetry setting included, REQ-104), a name the platform reserves or
    sets itself (Foundry refused a version that set
    ``APPLICATIONINSIGHTS_AUTH_MODE``), or an audience that is not an
    application ID URI stops the deploy with the reason, and no version is
    created.
    """
    agents = FakeAgents()
    changed = {**OUTPUT["environment"], **environment}
    path = settings_file(tmp_path, environment=changed)
    code, out, err = run(["deploy", "--settings", str(path), "--image-digest", DIGEST], agents)

    assert (code, out, agents.created) == (1, "", [])
    assert err.startswith("hosted agent: FAIL ")
    assert message in err


@pytest.mark.parametrize(
    ("changes", "digest", "message"),
    [
        ({}, "latest", "the image digest must be sha256:"),
        ({}, "sha256:" + "AB" * 32, "the image digest must be sha256:"),
        ({"registry_login_server": "docker.io"}, DIGEST, "registry_login_server is missing"),
        ({"agent_name": "-bad-"}, DIGEST, "agent_name is missing or not valid"),
        ({"project_endpoint": "http://x.test"}, DIGEST, "project_endpoint is missing"),
        ({"environment": {"SKELETON_MODEL_ID": 5}}, DIGEST, "must map names to strings"),
        ({"environment": None}, DIGEST, "must map names to strings"),
    ],
)
def test_req_112_deploy_refuses_a_tag_or_settings_that_are_not_the_output(
    tmp_path: Path, changes: dict[str, Any], digest: str, message: str
) -> None:
    """REQ-112.1: only an image by digest, from the lab's registry, with checked settings.

    A tag, an upper-case digest, a registry that is not an Azure Container
    Registry, an invalid agent name or project endpoint, or an environment that
    is not a map of strings is refused, and no version is created.
    """
    agents = FakeAgents()
    path = settings_file(tmp_path, **changes)
    code, _, err = run(["deploy", "--settings", str(path), "--image-digest", digest], agents)

    assert (code, agents.created) == (1, [])
    assert message in err


def test_req_107_deploy_fails_on_a_failed_slow_or_identityless_version(tmp_path: Path) -> None:
    """REQ-107, LC6: a version that does not become active, with its identity, fails the deploy.

    A failed version prints its error code and message; one still creating
    after 25 minutes, one that is being deleted, and one active without an
    identity each fail too. An agent that cannot be read fails before a version
    is created. Settings that are not JSON, or not a map, are refused.
    """
    path = str(settings_file(tmp_path))
    deploy = ["deploy", "--settings", path, "--image-digest", DIGEST]

    failed = FakeAgents(statuses=["failed"], error={"code": "ImagePullFailed", "message": "no"})
    code, _, err = run(deploy, failed)
    assert code == 1
    assert "version 4 is failed: ImagePullFailed: no" in err

    unexplained = FakeAgents(statuses=["deleting"])
    code, _, err = run(deploy, unexplained)
    assert code == 1
    assert "version 4 is deleting: no error was given" in err

    slow, clock = FakeAgents(statuses=["creating"]), FakeClock()
    code, _, err = run(deploy, slow, clock)
    assert code == 1
    assert "version 4 was not active after 25 minutes" in err
    assert sum(clock.sleeps) == 25 * 60

    no_identity = FakeAgents(statuses=["active"], identity="")
    code, _, err = run(deploy, no_identity)
    assert code == 1
    assert "version 4 is active but shows no identity" in err

    unreadable = FakeAgents(read_error=RefusedError("forbidden"))
    code, _, err = run(deploy, unreadable)
    assert (code, unreadable.created) == (1, [])
    assert "cannot read the agent sre-skeleton (RefusedError)" in err

    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    code, _, err = run(
        ["deploy", "--settings", str(tmp_path / "broken.json"), "--image-digest", DIGEST],
        FakeAgents(),
    )
    assert code == 1
    assert "cannot read the settings (JSONDecodeError)" in err
    code, _, err = run(
        ["deploy", "--settings", "-", "--image-digest", DIGEST], FakeAgents(), stdin="[]"
    )
    assert code == 1
    assert "the settings must be the hosted_agent_configuration output" in err


def test_req_103_principal_id_prints_the_identity_alone_and_fails_without_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-103, REQ-109: principal-id prints the agent's object ID on one line, for the runbook.

    The runbook captures the line and stores it, so the permanent layer can
    grant the identity its roles and the gateway can admit it. An agent not
    deployed yet, or without an identity, fails. Usage errors exit 2.
    """
    path = str(settings_file(tmp_path))
    agents = FakeAgents()
    code, out, err = run(["principal-id", "--settings", path], agents)
    assert (code, out, err) == (0, f"{AGENT_OID}\n", "")
    assert agents.created == []

    for missing in (FakeAgents(exists=False), FakeAgents(identity="")):
        code, out, err = run(["principal-id", "--settings", path], missing)
        assert (code, out) == (1, "")
        assert "the agent sre-skeleton has no identity yet; deploy it first" in err

    changed = FakeAgents(identity=NEW_OID)
    assert run(["principal-id", "--settings", path], changed)[1] == f"{NEW_OID}\n"

    for argv in ([], ["deploy", "--settings", path], ["principal-id"], ["remove"]):
        with pytest.raises(SystemExit) as usage:
            hosted_agent.main(argv, agents=FakeAgents())
        assert usage.value.code == 2
    capsys.readouterr()
