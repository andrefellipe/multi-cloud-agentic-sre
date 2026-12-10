"""Tests for the MCP allowlist (SD-6, BR2.1 to BR2.3, REQ-003.1).

A call passes only when its server, the server's source and the tool are all
listed, by exact name. The source comes from the server's name prefix and the
project's ``.mcp.json``, which the tests write under ``tmp_path``.
"""

import dataclasses
import json
from pathlib import Path

import pytest
from sre_guard.model import Cloud, GuardPolicy, McpSource, McpToolRef, Outcome, Provider
from sre_guard.reasons import AWS_NOT_IN_SCOPE, MCP_NOT_ALLOWLISTED
from sre_guard.rules_mcp import (
    MAX_MCP_JSON_BYTES,
    McpRules,
    McpVerdict,
    project_servers,
    server_source,
)
from sre_guard.tools import HookCall

from tests.u2.support import SESSION, judge_for, write_mcp_json


@pytest.mark.parametrize(
    ("server", "source"),
    [
        ("claude_ai_Gmail", McpSource.CONNECTOR),
        ("claude_ai_context7", McpSource.CONNECTOR),
        ("plugin_docs_context7", McpSource.PLUGIN),
        ("context7", McpSource.PROJECT),
        ("Context7", McpSource.USER),
        ("other", McpSource.USER),
    ],
)
def test_req_003_1_server_source(server: str, source: McpSource) -> None:
    """The source comes from the name prefix, then the project's .mcp.json (SD-6, REQ-003.1)."""
    assert server_source(server, frozenset({"context7"})) is source


@pytest.mark.parametrize(
    ("content", "servers"),
    [
        (json.dumps({"mcpServers": {"context7": {}, "aws-iac": {}}}), {"context7", "aws-iac"}),
        (json.dumps({"mcpServers": []}), set()),
        (json.dumps(["context7"]), set()),
        ("example\n", set()),
        (b"\xff\xfe".decode("latin-1"), set()),
    ],
    ids=["declared", "not-a-table", "not-an-object", "not-json", "not-utf8"],
)
def test_req_003_1_project_servers(project: Path, content: str, servers: set[str]) -> None:
    """Only a readable .mcp.json with an mcpServers table declares servers (REQ-003.1)."""
    (project / ".mcp.json").write_text(content, "latin-1")
    assert project_servers(str(project)) == servers


def test_req_003_1_project_servers_missing_or_too_large(project: Path) -> None:
    """A missing or oversized .mcp.json declares no server (REQ-003.1)."""
    (project / ".mcp.json").unlink()
    assert project_servers(str(project)) == frozenset()
    padding = " " * MAX_MCP_JSON_BYTES
    (project / ".mcp.json").write_text('{"mcpServers": {"context7": {}}}' + padding, "utf-8")
    assert project_servers(str(project)) == frozenset()


TOOL_CASES = [
    ("context7", "resolve-library-id", None),
    ("context7", "query-docs", None),
    ("context7", "get-library-docs", MCP_NOT_ALLOWLISTED),
    ("context7", "Query-Docs", MCP_NOT_ALLOWLISTED),
    ("claude_ai_context7", "query-docs", MCP_NOT_ALLOWLISTED),
    ("plugin_context7_context7", "query-docs", MCP_NOT_ALLOWLISTED),
    ("aws-iac", "search_cdk_documentation", MCP_NOT_ALLOWLISTED),
    ("aws-mcp", "call_aws", MCP_NOT_ALLOWLISTED),
    ("aws-pricing", "get_pricing", MCP_NOT_ALLOWLISTED),
    ("aws-serverless", "sam_deploy", MCP_NOT_ALLOWLISTED),
    ("claude_ai_Gmail", "send_message", MCP_NOT_ALLOWLISTED),
]


@pytest.mark.parametrize(("server", "tool", "rule"), TOOL_CASES)
def test_req_003_1_repository_allowlist(
    policy: GuardPolicy, project: Path, server: str, tool: str, rule: str | None
) -> None:
    """Only context7's two documentation tools, from the project, pass (BR2.2, REQ-003.1)."""
    write_mcp_json(project, "context7", "aws-iac", "aws-mcp", "aws-pricing", "aws-serverless")
    assert McpRules(policy, str(project)).check(server, tool) == McpVerdict(rule)


def test_req_003_1_undeclared_context7_is_a_user_server(policy: GuardPolicy, project: Path) -> None:
    """A context7 that .mcp.json does not declare is a user server, so it blocks (REQ-003.1)."""
    write_mcp_json(project, "other")
    assert McpRules(policy, str(project)).check("context7", "query-docs").rule == (
        MCP_NOT_ALLOWLISTED
    )


def _with_tools(policy: GuardPolicy, aws_enabled: bool) -> GuardPolicy:
    tools = (
        McpToolRef("azure-docs", McpSource.PROJECT, "list-groups", "Test only.", Cloud.AZURE),
        McpToolRef("aws-docs", McpSource.PROJECT, "list-buckets", "Test only.", Cloud.AWS),
    )
    return dataclasses.replace(
        policy, mcp_allowlist=(*policy.mcp_allowlist, *tools), aws_enabled=aws_enabled
    )


def test_req_003_1_cloud_tools_need_a_verdict_or_are_out_of_scope(
    policy: GuardPolicy, project: Path
) -> None:
    """A tool calling Azure needs the Azure verdict; one calling AWS waits for AWS (BR2.3)."""
    write_mcp_json(project, "azure-docs", "aws-docs")
    off = McpRules(_with_tools(policy, aws_enabled=False), str(project))
    assert off.check("azure-docs", "list-groups") == McpVerdict(None, Provider.AZURE)
    assert off.check("aws-docs", "list-buckets") == McpVerdict(AWS_NOT_IN_SCOPE)
    on = McpRules(_with_tools(policy, aws_enabled=True), str(project))
    assert on.check("aws-docs", "list-buckets") == McpVerdict(None, Provider.AWS)


def test_req_003_1_the_judge_reports_server_tool_and_provider(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """An allowed MCP call keeps its server and tool, and names the provider (REQ-003.1)."""
    write_mcp_json(project, "context7", "azure-docs")
    judge = judge_for(_with_tools(policy, aws_enabled=False), project, home)
    docs = judge.assess(HookCall(SESSION, "mcp__context7__query-docs", str(project), {}))
    assert docs.decision.outcome is Outcome.ALLOW
    assert (docs.decision.mcp_server, docs.decision.mcp_tool) == ("context7", "query-docs")
    assert docs.providers == ()
    azure = judge.assess(HookCall(SESSION, "mcp__azure-docs__list-groups", str(project), {}))
    assert azure.providers == (Provider.AZURE,)
    blocked = judge.assess(HookCall(SESSION, "mcp__context7__other", str(project), {}))
    assert blocked.decision.rule == MCP_NOT_ALLOWLISTED
    assert (blocked.decision.mcp_server, blocked.decision.mcp_tool) == ("context7", "other")


def test_req_003_1_mcp_json_is_read_once(policy: GuardPolicy, project: Path) -> None:
    """The judge reads .mcp.json once per call it judges (REQ-003.1)."""
    write_mcp_json(project)
    rules = McpRules(policy, str(project))
    assert rules.source("context7") is McpSource.PROJECT
    (project / ".mcp.json").unlink()
    assert rules.source("context7") is McpSource.PROJECT
