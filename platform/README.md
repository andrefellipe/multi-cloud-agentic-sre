# platform

Fleet bundles that Rancher syncs from `main` to every cluster labelled `cloud=azure`: today that is the lab's AKS cluster. The agents' fix PRs land here.

| Path | What it is |
| --- | --- |
| `fleet.yaml`, `base/`, `overlays/azure/` | The root bundle: the demo's base feature flags, and on Azure the scrape job and settings of the AKS managed Prometheus add-on. |
| `otel-demo/` | The OpenTelemetry Demo, as a Helm chart pinned by version. |
| `otel-collector/` | The platform OpenTelemetry Collector. `values-azure.yaml` is what it does on Azure: span metrics for managed Prometheus, sampled traces and warning-level logs for Application Insights. |
| `alerts/` | The demo's alert rules. Fleet does not deploy them: Terraform reads the file and creates the rule group in Azure (`infra/azure/permanent/monitoring.tf`). `alerts/tests/` holds their promtool fixtures. |
| `dashboards/` | The Grafana dashboard, imported with the Azure CLI, not deployed by Fleet. |

One object on the cluster is not described here: the Secret `otel-collector-azure`, which holds the Collector's connection string. `tools/lab/configure_rancher_azure.py` creates it after each lab rebuild (ADR-0016).

CI renders every bundle on each pull request (`platform-render`) and checks that charts, images and actions are pinned.
