"""Tests for the identity bookkeeping in tools/spikes/gateway/deploy_agent.py (REQ-109).

Teardown removes each agent identity's role assignments, so the script must save the identity
of every agent version before it deletes the agent, and must delete nothing when it cannot.

The Azure SDK is not installed for tests: stand-in modules are put in place while the script
loads. No network and no cloud; the state file is written to a temporary folder.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
STAND_INS = {
    "azure": (),
    "azure.ai": (),
    "azure.ai.projects": ("AIProjectClient",),
    "azure.ai.projects.models": (
        "AgentEndpointProtocol",
        "ContainerConfiguration",
        "HostedAgentDefinition",
        "ProtocolVersionRecord",
    ),
    "azure.identity": ("AzureCliCredential",),
}


@pytest.fixture
def deploy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    for name, attributes in STAND_INS.items():
        stand_in = ModuleType(name)
        for attribute in attributes:
            setattr(stand_in, attribute, object)
        monkeypatch.setitem(sys.modules, name, stand_in)
    path = REPO / "tools/spikes/gateway/deploy_agent.py"
    spec = importlib.util.spec_from_file_location("gateway_deploy_agent", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    return module


class ServiceError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class FakeAgents:
    """The agent operations the script uses, over a fixed list of versions."""

    def __init__(self, identities: dict[str, str], error: Exception | None = None) -> None:
        self.identities = identities
        self.error = error
        self.listed_without_identity = {"2"}
        self.deleted: list[tuple[str, bool]] = []

    def _details(self, version: str, with_identity: bool) -> Any:
        identity = SimpleNamespace(principal_id=self.identities[version])
        return SimpleNamespace(
            version=version, instance_identity=identity if with_identity else None
        )

    def list_versions(self, agent_name: str) -> list[Any]:
        if self.error is not None:
            raise self.error
        return [self._details(v, v not in self.listed_without_identity) for v in self.identities]

    def get_version(self, agent_name: str, agent_version: str) -> Any:
        return self._details(agent_version, True)

    def delete(self, agent_name: str, force: bool) -> None:
        self.deleted.append((agent_name, force))


def _state(directory: Path) -> dict[str, str]:
    path = directory / "state"
    if not path.exists():
        return {}
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def test_req_109_delete_saves_every_versions_identity_before_deleting(
    deploy: ModuleType, tmp_path: Path
) -> None:
    """REQ-109: all version identities are saved, without repeats, then the agent is deleted."""
    agents = FakeAgents({"1": "oid-a", "2": "oid-b", "3": "oid-b", "4": "oid-c"})
    settings = {"AGENT": "sre-gw-spike", "AGENT_OID": "oid-c", "AGENT_OIDS": "oid-old"}

    deploy.delete(settings, SimpleNamespace(agents=agents))

    assert _state(tmp_path)["AGENT_OIDS"] == "oid-old,oid-c,oid-a,oid-b"
    assert agents.deleted == [("sre-gw-spike", True)]


def test_req_109_delete_removes_nothing_when_versions_cannot_be_read(
    deploy: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-109: an unreadable version list stops the delete; an agent already gone is fine."""
    broken = FakeAgents({"1": "oid-a"}, error=ServiceError(500))
    with pytest.raises(SystemExit, match="nothing deleted"):
        deploy.delete({"AGENT": "sre-gw-spike"}, SimpleNamespace(agents=broken))
    assert broken.deleted == []
    assert _state(tmp_path) == {}

    gone = FakeAgents({"1": "oid-a"}, error=ServiceError(404))
    deploy.delete({"AGENT": "sre-gw-spike", "AGENT_OIDS": "oid-a"}, SimpleNamespace(agents=gone))
    assert gone.deleted == []
    assert _state(tmp_path) == {}
    assert "already gone" in capsys.readouterr().out


def test_req_109_identities_command_saves_without_deleting(
    deploy: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-109: `identities` only records; it prints a count, never an object ID."""
    agents = FakeAgents({"1": "oid-a", "2": "oid-b"})

    deploy.identities({"AGENT": "sre-gw-spike"}, SimpleNamespace(agents=agents))

    assert _state(tmp_path)["AGENT_OIDS"] == "oid-a,oid-b"
    assert agents.deleted == []
    printed = capsys.readouterr().out
    assert "IDENTITIES 2 saved" in printed
    assert "oid-" not in printed
