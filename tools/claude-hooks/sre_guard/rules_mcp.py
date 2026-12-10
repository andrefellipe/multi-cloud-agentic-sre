"""The MCP allowlist (SD-6, BR2.1 to BR2.3, REQ-003.1).

An MCP call passes only when its server, the server's source and the tool are
all on the allowlist, by exact name; there are no wildcards. Anything else is
``mcp-not-allowlisted``. A listed tool marked as calling AWS is blocked as
``aws-not-in-scope`` while AWS is off (BR3.9); one marked as calling Azure (or
AWS, once on) needs that cloud's verdict, which ``main`` checks (BR2.3).

**The source.** Claude Code's hook input names the tool (``mcp__<server>__<tool>``)
but not where the server was configured, so the guard works the source out
itself, from what an agent cannot change:

- a server whose name starts ``claude_ai_`` is a claude.ai ``connector``, and
  one whose name starts ``plugin_`` comes from a ``plugin``: Claude Code gives
  those servers these prefixes;
- a server that the project's ``.mcp.json`` declares, a protected path, is a
  ``project`` server;
- any other server is a ``user`` server.

When ``.mcp.json`` cannot be read as JSON with an ``mcpServers`` table, no
server counts as a project server, so a listed project tool is blocked.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from sre_guard.model import Cloud, GuardPolicy, McpSource, Provider
from sre_guard.reasons import AWS_NOT_IN_SCOPE, MCP_NOT_ALLOWLISTED

MAX_MCP_JSON_BYTES = 256 * 1024
CONNECTOR_PREFIX = "claude_ai_"
PLUGIN_PREFIX = "plugin_"


def project_servers(project_root: str) -> frozenset[str]:
    """Return the server names the project's ``.mcp.json`` declares, or none if unreadable."""
    try:
        with (Path(project_root) / ".mcp.json").open("rb") as handle:
            raw = handle.read(MAX_MCP_JSON_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_MCP_JSON_BYTES else None
    except (OSError, ValueError):
        return frozenset()
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return frozenset(servers) if isinstance(servers, dict) else frozenset()


def server_source(server: str, declared: frozenset[str]) -> McpSource:
    """Return where a server comes from, as the guard can tell it (SD-6)."""
    if server.startswith(CONNECTOR_PREFIX):
        return McpSource.CONNECTOR
    if server.startswith(PLUGIN_PREFIX):
        return McpSource.PLUGIN
    if server in declared:
        return McpSource.PROJECT
    return McpSource.USER


@dataclass(frozen=True, slots=True)
class McpVerdict:
    """The rule that blocks an MCP call, or the provider whose verdict it needs."""

    rule: str | None
    provider: Provider | None = None


class McpRules:
    """The MCP allowlist of one policy."""

    def __init__(self, policy: GuardPolicy, project_root: str) -> None:
        self.policy = policy
        self.project_root = project_root
        self._declared: frozenset[str] | None = None

    def source(self, server: str) -> McpSource:
        if self._declared is None:
            self._declared = project_servers(self.project_root)
        return server_source(server, self._declared)

    def check(self, server: str, tool: str) -> McpVerdict:
        """Return the verdict on calling ``tool`` of ``server`` (BR2.1 to BR2.3)."""
        source = self.source(server)
        for ref in self.policy.mcp_allowlist:
            if (ref.server, ref.source, ref.tool) != (server, source, tool):
                continue
            if ref.cloud is Cloud.AWS:
                if not self.policy.aws_enabled:
                    return McpVerdict(AWS_NOT_IN_SCOPE)
                return McpVerdict(None, Provider.AWS)
            if ref.cloud is Cloud.AZURE:
                return McpVerdict(None, Provider.AZURE)
            return McpVerdict(None)
        return McpVerdict(MCP_NOT_ALLOWLISTED)
