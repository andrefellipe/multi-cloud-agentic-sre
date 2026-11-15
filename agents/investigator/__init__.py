"""InvestigatorAgent, skeleton form (W3, BR5.1 to BR5.6): one read through the Gateway.

- :mod:`agents.investigator.gateway`: the AgentCore Gateway as an MCP client,
  signed with the caller's AWS identity (SD-3);
- :mod:`agents.investigator.k8s_read`: the one tool, k8s_read, and the ReadCheck
  it builds from the tool's response (BR5.5, BR5.6);
- :mod:`agents.investigator.skeleton`: the Strands agent with its fixed
  instruction, its one tool and its step cap (BR5.1 to BR5.4).
"""
