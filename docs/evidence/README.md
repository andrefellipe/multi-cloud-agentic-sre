# Evidence

Records that show the method was followed. Commit them, and never edit them by hand after the fact.

| Path | Written by | Shows |
| --- | --- | --- |
| `hook-audit.jsonl` | `tools/claude-hooks/guard.py` (before it, the retired `guard-bash.sh`) | Tool calls the coding agent's guard blocked: the time, the tool type and the rule, never the call itself |
| `rulesets/` | You, exported from GitHub | Branch rules and their history |
| `telemetry/` | You (Phase 0, spike C onward) | Claude Code telemetry samples, metrics only |
| `spike-a/` | Claude, from the runs of Phase 0's spike A, which you ran | `rancher-ai-mcp` called directly (A4) and through AgentCore Gateway (A5) |
| `spike-b/` | Claude, from the run of Phase 0's spike B, which you ran | A pod in AKS assuming an IAM role with its own service-account token, with no AWS keys |
| `azure-model-test/` | Claude, from the Azure model test, which you ran | Claude on Microsoft Foundry deployed and called with a key, with Entra ID, and through Microsoft Agent Framework (ADR-0013) |
| `gateway-spike/` | Claude, from the runs of the gateway spike, which you ran | API Management Consumption as the agents' tool gateway: the four go/no-go checks of contract C9, with the kill-switch timings (ADR-0014) |
| `scorecards/` | Evaluation harness (Phase 4 onward) | Agent scores per release |
| `compliance/` | CI script (Phase 4 onward) | Share of PRs that met every rule |

AI-DLC keeps its own audit trail in `aidlc/spaces/default/intents/<intent-id>/audit/`.
