"""Tests of the agent runtime's entry point, ``main.py``.

AgentCore Runtime starts ``opentelemetry-instrument main.py`` at the root of the
runtime package (``infra/aws/permanent/session.tf``). Run as the main module,
``main.py`` serves the app; imported, it serves nothing. Nothing is served here:
the server's start is replaced by a recorder.
"""

import runpy
from typing import Any

import pytest

from agents.session import app as runtime_app


def test_req_034_main_serves_the_app_only_when_run_as_the_main_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-034, PD-2: AgentCore's start serves the app; an import of main.py does not."""
    served: list[str] = []
    monkeypatch.setattr(runtime_app, "serve", lambda: served.append("serve"))

    runpy.run_module("agents.session.main", run_name="agents.session.main")
    assert served == []

    runpy.run_module("agents.session.main", run_name="__main__")
    assert served == ["serve"]


def test_req_034_the_app_listens_on_every_interface_on_agentcores_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-034: AgentCore Runtime reaches the agent through the microVM's network
    interface, not its loopback, so the app listens on every interface, port 8080."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(runtime_app.app, "run", lambda **kwargs: calls.append(kwargs))

    runtime_app.serve()

    assert calls == [{"port": 8080, "host": "0.0.0.0"}]  # noqa: S104 - the expected bind address
