"""Tests for the Fleet bundles, the demo's alert rules and the dashboard under platform/.

They read the files Fleet, Terraform and Grafana read, and check the things that
must agree across them: the five labels of contract C1 on every alert rule, the
cluster and cloud labels the lab puts on telemetry, and the metric allow-list.
Nothing is deployed and no cluster or cloud is called. CI renders the bundles
themselves (the platform-render workflow), and Azure evaluates the rules; the
last test runs promtool on the rule fixtures: always in CI, which installs it,
and on your machine where promtool is installed.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

PLATFORM = Path(__file__).resolve().parents[3] / "platform"
RULES_FILE = PLATFORM / "alerts" / "demo-fault.yaml"
RULE_FIXTURES = PLATFORM / "alerts" / "tests" / "demo-fault.test.yaml"
COLLECTOR_VALUES = PLATFORM / "otel-collector" / "values-azure.yaml"
OVERLAY = PLATFORM / "overlays" / "azure"
DASHBOARD = PLATFORM / "dashboards" / "skeleton.json"

# What infra/azure/permanent/monitoring.tf accepts from the rules file.
SEVERITIES = {"critical", "error", "warning", "info"}
SIMPLE_DURATION = re.compile(r"([0-9]+h)?([0-9]+m)?([0-9]+s)?")

SPAN_METRIC = re.compile(r"traces_span_metrics_[a-z_]+")
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def alert_rules() -> list[dict[str, Any]]:
    """Every rule of every group in the rules file, with its group's interval."""
    return [
        {**rule, "interval": group["interval"]}
        for group in load_yaml(RULES_FILE)["groups"]
        for rule in group["rules"]
    ]


def collector_config() -> dict[str, Any]:
    config: dict[str, Any] = load_yaml(COLLECTOR_VALUES)["alternateConfig"]
    return config


def lab_labels() -> dict[str, str]:
    """The cluster and cloud the Collector writes on logs and traces."""
    attributes = collector_config()["processors"]["resource/cluster"]["attributes"]
    return {attribute["key"]: attribute["value"] for attribute in attributes}


def scrape_job() -> dict[str, Any]:
    """The managed Prometheus add-on's one scrape job."""
    config_map = load_yaml(OVERLAY / "prometheus-scrape.yaml")
    jobs: list[dict[str, Any]] = yaml.safe_load(config_map["data"]["prometheus-config"])[
        "scrape_configs"
    ]
    assert len(jobs) == 1
    return jobs[0]


def kept_metrics_pattern() -> re.Pattern[str]:
    """The keep rule of the scrape job, as Prometheus anchors it."""
    (rule,) = scrape_job()["metric_relabel_configs"]
    assert rule["action"] == "keep"
    assert rule["source_labels"] == ["__name__"]
    return re.compile(rule["regex"])


def test_req_030_every_alert_rule_carries_the_five_c1_labels() -> None:
    """REQ-030, BR8.7: alertname, severity, service, cluster and cloud, and nothing else."""
    rules = alert_rules()
    assert rules, "the rules file holds no rule"
    for rule in rules:
        name = rule["alert"]
        # alertname is the rule's name; severity and service are set on the rule.
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", name)
        assert set(rule["labels"]) == {"severity", "service"}, name
        assert rule["labels"]["severity"] in SEVERITIES, name
        # cluster and cloud come from the series: every aggregation keeps both
        # and only them, so no other series label reaches the alert.
        groupings = re.findall(r"\bby\s*\(([^)]*)\)", rule["expr"])
        assert groupings, f"{name} aggregates nothing, so its labels are not fixed"
        for grouping in groupings:
            assert {label.strip() for label in grouping.split(",")} == {"cluster", "cloud"}, name
        assert not re.search(r"\bwithout\s*\(", rule["expr"]), name
        # Terraform turns these into ISO 8601 durations for Azure Monitor.
        for duration in (rule["for"], rule["interval"]):
            assert duration, name
            assert SIMPLE_DURATION.fullmatch(duration), f"{name}: {duration}"

    # The promtool fixtures expect exactly that label set on every fired alert
    # (promtool adds alertname itself).
    for case in load_yaml(RULE_FIXTURES)["tests"]:
        for check in case["alert_rule_test"]:
            for alert in check["exp_alerts"]:
                assert set(alert["exp_labels"]) == {"severity", "service", "cluster", "cloud"}


def test_req_024_telemetry_carries_the_lab_cluster_and_cloud() -> None:
    """REQ-024, BR8.6: metrics, logs and traces carry cluster and cloud=azure."""
    labels = lab_labels()
    assert labels == {"cluster": "aks-sre-lab", "cloud": "azure"}

    config = collector_config()
    pipelines = config["service"]["pipelines"]
    # Logs and traces get both labels as resource attributes before export.
    for signal in ("logs", "traces"):
        assert "resource/cluster" in pipelines[signal]["processors"]
        assert pipelines[signal]["exporters"] == ["azure_monitor"]
    # Metrics: the Collector sets cloud; the add-on sets cluster from the AKS
    # cluster's name, so the Collector must not set a second one.
    assert pipelines["metrics"]["exporters"] == ["prometheus"]
    assert config["exporters"]["prometheus"]["const_labels"] == {"cloud": labels["cloud"]}
    settings = load_yaml(OVERLAY / "prometheus-settings.yaml")["data"]
    assert 'cluster_alias = ""' in settings["prometheus-collector-settings"]

    # The rule fixtures feed series with those same labels, so what promtool
    # proves is what the lab produces.
    for case in load_yaml(RULE_FIXTURES)["tests"]:
        for series in case["input_series"]:
            assert f'cluster="{labels["cluster"]}"' in series["series"]
            assert f'cloud="{labels["cloud"]}"' in series["series"]


def test_req_130_2_only_allow_listed_metrics_reach_managed_prometheus() -> None:
    """REQ-130.2, SC-4: one allow-list, the same in the Collector and in the scrape job."""
    kept = kept_metrics_pattern()

    # What the Collector's own filter lets through, under the names its
    # Prometheus endpoint gives them.
    allow_list = collector_config()["processors"]["filter/metric_allow_list"]
    (condition,) = allow_list["metric_conditions"]
    allowed = set(re.findall(r'metric\.name != "([^"]+)"', condition))
    assert allowed == {"traces.span.metrics.calls", "traces.span.metrics.duration"}
    exposed = {
        "traces_span_metrics_calls_total",
        "traces_span_metrics_duration_milliseconds_bucket",
        "traces_span_metrics_duration_milliseconds_sum",
        "traces_span_metrics_duration_milliseconds_count",
    }
    for name in exposed:
        assert kept.fullmatch(name), name

    # Every metric an alert rule or a dashboard panel reads is kept.
    read = set(SPAN_METRIC.findall(RULES_FILE.read_text(encoding="utf-8")))
    read |= set(SPAN_METRIC.findall(DASHBOARD.read_text(encoding="utf-8")))
    assert read, "no rule or panel reads a span metric"
    assert read <= exposed

    # Nothing else is: not the scrape's own series, not the cluster's.
    for name in ("up", "target_info", "container_cpu_usage_seconds_total", "kube_pod_info"):
        assert not kept.fullmatch(name), name

    # The add-on scrapes the Collector every 60 s and none of its default targets.
    job = scrape_job()
    assert job["scrape_interval"] == "60s"
    assert job["static_configs"] == [
        {"targets": ["otel-collector.observability.svc.cluster.local:8889"]}
    ]
    assert load_yaml(COLLECTOR_VALUES)["ports"]["prometheus"]["servicePort"] == 8889
    settings = load_yaml(OVERLAY / "prometheus-settings.yaml")["data"]
    for section in ("cluster-metrics", "controlplane-metrics"):
        targets = yaml.safe_load(settings[section])["default-targets-scrape-enabled"]
        switches = re.findall(r"^\s*[\w-]+\s*=\s*(\w+)\s*$", targets, flags=re.MULTILINE)
        assert switches, section
        assert set(switches) == {"false"}, section


def test_req_130_2_logs_and_traces_are_cut_down_before_export() -> None:
    """REQ-130.2: traces sampled at 10% or less, logs at warning level and above only."""
    config = collector_config()
    pipelines = config["service"]["pipelines"]

    assert config["processors"]["probabilistic_sampler"]["sampling_percentage"] <= 10
    assert "probabilistic_sampler" in pipelines["traces"]["processors"]
    # The span metrics are made from every span, before the sampler.
    assert "probabilistic_sampler" not in pipelines["traces/span_metrics"]["processors"]

    assert config["processors"]["filter/warning_and_above"]["log_conditions"] == [
        "log.severity_number < SEVERITY_NUMBER_WARN"
    ]
    assert "filter/warning_and_above" in pipelines["logs"]["processors"]


def test_req_022_req_023_fleet_deploys_the_azure_overlay_and_the_demo_flags() -> None:
    """REQ-022, REQ-023: cloud=azure clusters get the overlay, which holds the demo's base flags."""
    for bundle, key in (("fleet.yaml", "kustomize"), ("otel-collector/fleet.yaml", "helm")):
        fleet = load_yaml(PLATFORM / bundle)
        targets = fleet["targetCustomizations"]
        assert [target["clusterSelector"]["matchLabels"] for target in targets] == [
            {"cloud": "azure"}
        ], bundle
        (target,) = targets
        folder = (PLATFORM / bundle).parent
        if key == "kustomize":
            assert (folder / target["kustomize"]["dir"] / "kustomization.yaml").is_file()
        else:
            for values_file in fleet["helm"]["valuesFiles"] + target["helm"]["valuesFiles"]:
                assert (folder / values_file).is_file(), values_file

    # The overlay builds on the shared base, whose one resource is the flags
    # ConfigMap generated from the file in Git, and adds only files that exist.
    overlay = load_yaml(OVERLAY / "kustomization.yaml")
    assert "../../base" in overlay["resources"]
    for resource in overlay["resources"]:
        assert (OVERLAY / resource).exists(), resource
    assert overlay["labels"] == [{"pairs": {"cloud": "azure"}}]
    base = load_yaml(PLATFORM / "base" / "kustomization.yaml")
    (generator,) = base["configMapGenerator"]
    assert generator["files"] == ["demo.flagd.json=flags/demo.flagd.json"]
    flags = json.loads((PLATFORM / "base" / "flags" / "demo.flagd.json").read_text("utf-8"))
    assert flags["flags"]["paymentFailure"]["defaultVariant"] == "off"

    # The AWS overlay and values are gone until Phase 5 brings EKS back.
    assert not (PLATFORM / "overlays" / "aws").exists()
    assert not (PLATFORM / "otel-collector" / "values-aws.yaml").exists()


def test_req_024_dashboard_and_bundles_hold_no_account_value() -> None:
    """REQ-024: one dashboard with the three rows, and nothing from the account in Git."""
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    rows = [panel["title"] for panel in dashboard["panels"] if panel["type"] == "row"]
    assert [title.split(" ")[0] for title in rows] == ["Demo,", "Pipeline", "Cost"]

    # Data sources and the subscription come from variables, never a fixed ID.
    variables = {variable["name"] for variable in dashboard["templating"]["list"]}
    assert {"prometheus", "azure_monitor", "subscription", "cluster", "cloud"} <= variables
    panels = [panel for panel in dashboard["panels"] if panel["type"] != "row"]
    assert len({panel["id"] for panel in dashboard["panels"]}) == len(dashboard["panels"])
    for panel in panels:
        assert panel["datasource"]["uid"] in {"${prometheus}", "${azure_monitor}"}, panel["title"]
        for target in panel["targets"]:
            assert target["datasource"] == panel["datasource"], panel["title"]

    # The connection string reaches the Collector from a Secret that is not in Git.
    env = {entry["name"]: entry for entry in load_yaml(COLLECTOR_VALUES)["extraEnvs"]}
    assert env["APPLICATIONINSIGHTS_CONNECTION_STRING"]["valueFrom"]["secretKeyRef"] == {
        "name": "otel-collector-azure",
        "key": "connection-string",
    }
    for path in sorted(PLATFORM.rglob("*")):
        if path.is_file() and path.suffix in {".yaml", ".yml", ".json"}:
            text = path.read_text(encoding="utf-8")
            assert not GUID.search(text), f"{path.name} holds a GUID"
            assert "InstrumentationKey=" not in text, path.name
            assert "/subscriptions/$subscription/" in text or "/subscriptions/" not in text, (
                path.name
            )


def test_req_030_promtool_passes_the_rule_fixtures() -> None:
    """REQ-030, BR8.7: the rules fire, wait and stay silent as the fixtures say.

    CI installs promtool (the python-quality workflow), so there a missing
    promtool is a failure, not a skip: the fixtures are always evaluated before
    a merge. On your own machine the test skips without it.
    """
    promtool = shutil.which("promtool")
    if promtool is None:
        if os.environ.get("CI"):
            pytest.fail("promtool is not on PATH, and CI must evaluate the rule fixtures")
        pytest.skip("promtool is not installed; the rule fixtures were not evaluated here")
    # A fixed argument list: the tool found on PATH and a file of this repository.
    result = subprocess.run(  # noqa: S603
        [promtool, "test", "rules", str(RULE_FIXTURES)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
