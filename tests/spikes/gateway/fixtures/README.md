# Gateway spike fixtures

Recorded answers for `tests/spikes/gateway/test_probe.py`. No subscription, tenant, object or application IDs, addresses, domains or tokens are in them.

Both files were recorded from the live spike on 2026-12-02 (run 6 in `docs/evidence/gateway-spike/result.md`) by `probe.py --record`. They are the same as the copies in `docs/evidence/gateway-spike/`.

- `report-go.json` is the report the hosted agent's `SPIKE-CHECK all` returned when every criterion held. It is unchanged:
  - the answers to `k8s_read`, `tools/list` and `k8s_delete_pod` through the API Management gateway;
  - the two direct calls to the stub, refused by Container Apps authentication with an empty body.
- `responses-answer.json` is the hosted agent's raw Responses answer to the probe's question, with Claude's text. The response, message and session IDs are replaced with `..._LEFT_OUT`; nothing else is changed.
