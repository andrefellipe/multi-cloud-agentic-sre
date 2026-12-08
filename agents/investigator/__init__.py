"""InvestigatorAgent, skeleton form (W3, BR5.1 to BR5.6, BR10.1): one read through the gateway.

- :mod:`agents.investigator.tool_gateway`: the tool gateway (API Management) as
  a one-request MCP client, called with the agent identity's Entra token (SD-4);
- :mod:`agents.investigator.k8s_read`: the one tool, k8s_read, and the ReadCheck
  it builds from the tool's response (BR5.5, BR5.6);
- :mod:`agents.investigator.skeleton`: the Agent Framework agent with its fixed
  instruction, its one tool, its step cap and its endings (BR5.1 to BR5.4).
"""
