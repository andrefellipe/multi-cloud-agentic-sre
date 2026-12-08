# Rancher fixtures (the read server's two calls)

Synthetic answers in the shape of Rancher 2.15's API, for the read server's tests
(LC19, plan Steps 30 and 31): the cluster lookup (`GET /v3/clusters?name=...`)
and Kubernetes' pod list through Rancher's proxy
(`GET /k8s/clusters/<id>/api/v1/namespaces/<namespace>/pods`). The cluster ID,
pod names and resource versions are made up; the bodies hold no address, node
name, identity or token. The pod list keeps only the fields the server reads,
and lists the pods out of name order on purpose.

- `clusters-aks-sre-lab.json`: the lookup of `aks-sre-lab`, one cluster.
- `pods-otel-demo.json`: three pods of `otel-demo`.
- `pods-forbidden.json`: Kubernetes' `Status` body for a refused list (HTTP 403).
