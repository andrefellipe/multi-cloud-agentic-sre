"""The coding agent's guard (CodingAgentGuard, unit u2).

The package judges one Claude Code tool call against the guard policy:

- ``model``: the guard's entities and the policy types (``entities.md``);
- ``policy``: loads and checks ``guard-policy.toml``;
- ``audit``: the one JSON line per block (SD-9);
- ``paths``: path normalisation and the protected set (SD-3);
- ``shell``: the shell analyser (SD-4);
- ``reasons``: the rule names and the fixed reason each gives (BR5.4);
- ``rules_paths``: protected paths and credential stores (BR1.1 to BR1.5);
- ``tools``: dispatch by tool type (SD-6);
- ``hookio``: the hook's input and its deny output (SD-14, BR5.4);
- ``selfcheck``: the interpreter check (REQ-005.2);
- ``main``: the sequence of SD-2.

It imports nothing outside the standard library, so it runs under ``-I -S``.
"""
