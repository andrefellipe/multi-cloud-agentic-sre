"""The coding agent's guard (CodingAgentGuard, unit u2).

The package judges one Claude Code tool call against the guard policy:

- ``model``: the guard's entities and the policy types (``entities.md``);
- ``policy``: loads and checks ``guard-policy.toml``;
- ``audit``: the one JSON line per block (SD-9);
- ``paths``: path normalisation and the protected set (SD-3);
- ``shell``: the shell analyser (SD-4);
- ``reasons``: the rule names and the fixed reason each gives (BR5.4);
- ``rules_paths``: protected paths and credential stores (BR1.1 to BR1.5);
- ``commands``: what a shell segment runs, and its verb words after its flags;
- ``rules_verbs``: the verb families (BR3.2 to BR3.5, BR3.7);
- ``rules_azure``: the Azure CLI read model (SD-5, BR3.8);
- ``rules_aws``: the AWS switch and its dormant read model (BR3.6, BR3.9);
- ``rules_credentials``: credential selection and stored-credential reads (BR4.4, BR4.6);
- ``rules_mcp``: the MCP allowlist (SD-6, BR2.1 to BR2.3);
- ``launchers``: what ``uv run``, ``uvx`` and a Python interpreter start, which the shell
  analyser nests for every rule, and what they finally run (u3's LSD-5, REQ-011.1);
- ``rules_allowlists``: the allow-list rules, the lab tool's among them (LSD-5, REQ-011.4);
- ``identity_file``: the local identity file (SD-7, BR4.2);
- ``verdicts``: the per-session identity verdicts (BR4.7, BR4.8);
- ``environment``: the guard's environment and the shell startup files (REQ-012.3);
- ``identity``: the identity checks and the per-session gate (BR4.1 to BR4.5);
- ``tools``: dispatch by tool type (SD-6);
- ``hookio``: the hook's input and its deny output (SD-14, BR5.4);
- ``selfcheck``: the interpreter check (REQ-005.2);
- ``main``: the sequence of SD-2.

It imports nothing outside the standard library, so it runs under ``-I -S``.
"""
