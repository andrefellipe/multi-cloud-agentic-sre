"""Tests for tools/spikes/gateway/probe.py against recorded responses (REQ-109, REQ-100,
REQ-102, REQ-050).

No network and no cloud: the checks read recorded agent reports and Responses API answers
(fixtures/README.md says where each comes from), and the kill-switch loop runs on a fake clock.
"""

import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load() -> ModuleType:
    path = REPO / "tools/spikes/gateway/probe.py"
    spec = importlib.util.spec_from_file_location("gateway_probe", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe = _load()


def _report() -> dict[str, Any]:
    report: dict[str, Any] = json.loads((FIXTURES / "report-go.json").read_text())
    return copy.deepcopy(report)


def _answer() -> str:
    text: str = probe.output_text(json.loads((FIXTURES / "responses-answer.json").read_text()))
    return text


class FakeGateway:
    """A gateway whose reads turn denied a set time after the switch goes on."""

    def __init__(self, effect_after_s: float | None) -> None:
        self.now = 0.0
        self.effect_after_s = effect_after_s
        self.switched_on_at: float | None = None
        self.calls: list[str] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def switch(self, state: str) -> float:
        self.calls.append(state)
        self.now += 5.0  # the switch command itself takes time
        self.switched_on_at = self.now - 5.0 if state == "on" else None
        return 5.0

    def read_once(self) -> Any:
        self.now += 1.0  # one round trip through the agent
        on = self.switched_on_at is not None
        if on and self.effect_after_s is not None:
            assert self.switched_on_at is not None
            if self.now - self.switched_on_at >= self.effect_after_s:
                return probe.Outcome("denied", "kill_switch", 403)
        return probe.Outcome("allowed", "", 200)


def test_req_109_denied_tool_is_refused_by_policy_while_k8s_read_works() -> None:
    """REQ-109, BR9.1: k8s_delete_pod denied (not_in_catalogue) and hidden; k8s_read works."""
    result = probe.check_denied_tool(_report())
    assert result.passed, result.detail
    assert "not_in_catalogue" in result.detail

    leaked = _report()
    leaked["gateway_denied_tool"] = {
        "status": 200,
        "body": '{"jsonrpc":"2.0","id":1,"result":{"content":[],"isError":false}}',
    }
    assert not probe.check_denied_tool(leaked).passed

    unfiltered = _report()
    unfiltered["gateway_tools_list"]["body"] = json.dumps(
        {"result": {"tools": [{"name": "k8s_read"}, {"name": "k8s_delete_pod"}]}}
    )
    assert not probe.check_denied_tool(unfiltered).passed


def test_req_100_kill_switch_passes_when_denied_within_60_s_and_restored() -> None:
    """REQ-100: denial measured from the start of the switch command, then reads come back."""
    gateway = FakeGateway(effect_after_s=24.0)
    run = probe.measure_kill_switch(gateway.read_once, gateway.switch, gateway.clock, gateway.sleep)
    result = probe.check_kill_switch(run)
    assert result.passed, result.detail
    assert gateway.calls == ["on", "off"]
    denied_at = next(t for t, o in run.samples if o.kind == "denied")
    assert 24.0 <= denied_at <= 30.0
    assert "denied after" in result.detail
    assert run.restored_after_s is not None


def test_req_100_kill_switch_fails_when_slower_than_60_s_and_still_switches_off() -> None:
    """REQ-100: a switch that never takes effect fails, and the probe still turns it off."""
    gateway = FakeGateway(effect_after_s=None)
    run = probe.measure_kill_switch(gateway.read_once, gateway.switch, gateway.clock, gateway.sleep)
    result = probe.check_kill_switch(run)
    assert not result.passed
    assert "never denied" in result.detail
    assert gateway.calls[-1] == "off"

    late = FakeGateway(effect_after_s=75.0)
    late_run = probe.measure_kill_switch(late.read_once, late.switch, late.clock, late.sleep)
    assert not probe.check_kill_switch(late_run).passed


def test_req_102_direct_calls_around_the_gateway_are_denied() -> None:
    """REQ-102, REQ-109, BR9.2: the agent identity and an anonymous caller cannot reach the stub."""
    from_here = {"status": 401, "body": ""}
    result = probe.check_no_bypass(_report(), from_here)
    assert result.passed, result.detail

    bypass = _report()
    bypass["direct_with_agent_token"] = copy.deepcopy(bypass["gateway_allowed_read"])
    assert not probe.check_no_bypass(bypass, from_here).passed
    assert not probe.check_no_bypass(_report(), {"status": 0, "error": "ConnectError"}).passed


def test_req_050_allowed_read_works_for_the_agent_code_and_for_claude() -> None:
    """REQ-050, REQ-107: the agent identity's read returns the pods, and Claude names them all."""
    result = probe.check_allowed_read(_report(), _answer())
    assert result.passed, result.detail
    assert "3 pods" in result.detail

    assert not probe.check_allowed_read(_report(), "I could not reach the tool.").passed
    no_token = _report()
    no_token["identity"] = "error:ClientAuthenticationError"
    assert not probe.check_allowed_read(no_token, _answer()).passed


def test_req_109_probe_reads_settings_answers_and_gateway_denials() -> None:
    """REQ-109: settings files, Responses answers and non-JSON denials are read correctly."""
    settings = probe.parse_settings('# comment\nAGENT=sre-gw-spike\n\nAPIM="apim-sre-gw-abc123"\n')
    assert settings == {"AGENT": "sre-gw-spike", "APIM": "apim-sre-gw-abc123"}

    assert "flagd-6c9f848b4f-dh7vc" in _answer()
    assert probe.output_text({"output_text": "plain"}) == "plain"

    validate_failure = {"status": 401, "body": "denied: caller is not the agent identity"}
    assert probe.classify(validate_failure) == probe.Outcome("denied", "unauthenticated", 401)
    rpc_error = {"status": 200, "body": '{"jsonrpc":"2.0","id":1,"error":{"code":-32601}}'}
    assert probe.classify(rpc_error).kind == "error"

    report = probe.parse_report(json.dumps(_report()))
    assert report["identity"] == "ok"
    with pytest.raises(probe.ProbeError):
        probe.parse_report("The pods are fine.")


def test_req_050_allowed_read_reports_why_claudes_call_failed() -> None:
    """REQ-050: a failed model call fails the check and its MODEL-ERROR text is in the detail."""
    error = "MODEL-ERROR ToolException: Failed to create MCP session <- ModuleNotFoundError: mcp"
    result = probe.check_allowed_read(_report(), error)
    assert not result.passed
    assert "named 0 of 3 pods" in result.detail
    assert "ModuleNotFoundError: mcp" in result.detail

    assert "MODEL-ERROR" not in probe.check_allowed_read(_report(), _answer()).detail


def test_req_109_record_keeps_raw_answers_only_when_asked(tmp_path: Path) -> None:
    """REQ-109: --record saves what the checks judged; without it nothing is written."""
    probe.save_record(None, "report.json", _report())
    assert list(tmp_path.iterdir()) == []

    target = tmp_path / "record"
    probe.save_record(target, "report.json", _report())
    assert json.loads((target / "report.json").read_text()) == _report()

    gateway = FakeGateway(effect_after_s=24.0)
    run = probe.measure_kill_switch(gateway.read_once, gateway.switch, gateway.clock, gateway.sleep)
    probe.save_record(target, "kill-switch-named-value.json", probe.asdict(run))
    saved = json.loads((target / "kill-switch-named-value.json").read_text())
    assert saved["before"] == {"kind": "allowed", "reason": "", "status": 200}
    assert saved["samples"][-1][1]["reason"] == "kill_switch"
    assert saved["restored_after_s"] is not None
