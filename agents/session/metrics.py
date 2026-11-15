"""The agent runtime's metrics, written with PutMetricData (OD-3).

The functions write embedded-metric lines to their logs, which Lambda turns into
metrics. The agent runtime's standard output reaches CloudWatch Logs too, but
nothing documents that AgentCore Runtime extracts embedded metrics from it, so the
runtime writes its metrics through the CloudWatch API instead: same namespace,
same names, same dimensions (``component``, and ``reason`` where OD-3 lists it).

A metric that cannot be written is logged and dropped: it never fails a session.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from botocore.exceptions import BotoCoreError, ClientError

from agents.telemetry import METRICS_NAMESPACE, Telemetry

if TYPE_CHECKING:
    from mypy_boto3_cloudwatch.client import CloudWatchClient
    from mypy_boto3_cloudwatch.type_defs import DimensionTypeDef

Unit = Literal["Count", "Seconds"]
_COUNT: Final = "Count"
_SECONDS: Final = "Seconds"


class CloudWatchMetrics:
    """The metrics of one component of the agent runtime: ``session`` or ``ledger``."""

    def __init__(
        self,
        client: CloudWatchClient,
        component: str,
        *,
        namespace: str = METRICS_NAMESPACE,
        telemetry: Telemetry | None = None,
    ) -> None:
        self._client = client
        self._component = component
        self._namespace = namespace
        self._telemetry = telemetry or Telemetry(component)

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None:
        """Count ``value`` occurrences of ``metric``, by ``reason`` when one is given."""
        self._put(metric, float(value), _COUNT, reason)

    def seconds(self, metric: str, value: float) -> None:
        """Record a duration in seconds, such as AlertToSessionSeconds."""
        self._put(metric, value, _SECONDS, None)

    def _put(self, metric: str, value: float, unit: Unit, reason: str | None) -> None:
        dimensions: list[DimensionTypeDef] = [{"Name": "component", "Value": self._component}]
        if reason is not None:
            dimensions.append({"Name": "reason", "Value": reason})
        try:
            self._client.put_metric_data(
                Namespace=self._namespace,
                MetricData=[
                    {"MetricName": metric, "Dimensions": dimensions, "Value": value, "Unit": unit}
                ],
            )
        except (ClientError, BotoCoreError) as error:
            code = (
                str(error.response.get("Error", {}).get("Code", "ClientError"))
                if isinstance(error, ClientError)
                else type(error).__name__
            )
            self._telemetry.log(
                "metric not written", level="WARNING", outcome="dropped", error_class=code
            )
