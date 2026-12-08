# Foundry fixtures (Claude on Foundry, Anthropic Messages API)

Synthetic answers in the shape of Foundry's Anthropic endpoint
(`https://<resource>.services.ai.azure.com/anthropic/v1/messages`), written by hand
from the Messages API's documented format for the session's tests (plan Step 31).
No live answer was recorded for them: the lab's Foundry resource is created in plan
Step 33. Message IDs, tool-use IDs and token counts are made up.

- `tool-use-k8s-read.json`: the model calls `k8s_read` for `otel-demo`.
- `tool-use-other-namespace.json`: the model calls `k8s_read` for a namespace it may not read.
- `end-turn-no-call.json`: the model answers in text without calling the tool.
- `end-turn-claims-pods.json`: the model's text claims a pod count the tool never gave.
- `rate-limited.json`: Foundry's answer to a throttled call (HTTP 429).
- `unauthorized.json`: Foundry's answer to a call it refuses (HTTP 401).
