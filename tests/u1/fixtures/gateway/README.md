# Gateway fixtures

`list-pods-otel-demo.json` is a real answer, not a hand-written one. On 2026-11-18 a session's own Gateway client and `k8s_read` tool listed the pods of `otel-demo` through the Gateway `sre-lab-tools`, its target `k8s-read` and rancher-ai-mcp `v1.2.0-alpha.5`, as `sre-agent`, on the lab's EKS cluster (Rancher cluster `c-mprrf`; each rebuild gets a new ID).

The answer listed 25 pods. The fixture keeps the three the tests name, `checkout`, `flagd` and `payment`, in both `llm` and `uiContext`, in the order the server gave them, and is pretty-printed. Nothing else is changed: each pod object is as the server returned it.

Before it was committed, the answer was checked for the account ID, the lab's domain, email addresses, access keys, Rancher tokens and private keys: it holds none. Its IP addresses and node names are the lab VPC's private range, `10.40.0.0/16`.

To record a new one, rebuild the lab, list the pods through the Gateway the same way, scan the answer the same way, and keep the same three pods.
