# infra

Terraform root modules. Claude proposes changes and CI plans them with a read-only identity; a human applies, with `tools/tf.sh`.

| Path | What it is |
| --- | --- |
| `azure/bootstrap.sh` | Run once by the owner: the Terraform state store, the read-only plan identity for CI and the resource providers |
| `azure/permanent/` | What survives a lab teardown: DNS zone, Key Vaults, identities, Entra applications, the telemetry stores and alert rules |
| `azure/budget/` | The US$200 budget and its alerts, in a root of their own since u3 so that no teardown can remove them |
| `azure/lab/` | What costs money by the hour and is torn down between sessions: network, AKS, the Rancher VM, Managed Grafana |
| `aws/dns/` | One Route 53 record set that delegates the lab's subdomain to Azure DNS |
| `aws/bootstrap/`, `aws/permanent/`, `aws/lab/`, `aws/dashboards/` | The AWS build of November 2026. Nothing from it is deployed; it is removed in a coming pull request (ADR-0018) |

The lab runs in East US 2. An EKS cluster joins in Phase 5.
