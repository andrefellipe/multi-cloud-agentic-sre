"""Contract C1: the alert notification that reaches the lab topic.

On Azure the action group ``ag-lab-alerts`` sends each alert as one notification
in Azure Monitor's common alert schema. The intake reads it in two steps, so the
dead-letter record says what was wrong:

1. :class:`CommonAlertNotification`: the schema marker and the two objects every
   notification carries, still unread (BR1.2);
2. :class:`CommonAlert`: the rule, the condition, the start time and the
   Prometheus labels (BR1.3).

:meth:`AlertRecord.from_common_alert` then normalizes it to what the skeleton
keeps. The common alert schema carries no Prometheus fingerprint, so
:func:`derive_fingerprint` builds one from the alert rule's resource ID and the
alert's labels (BR2.1); the firing and the resolved notification of one alert
therefore share it. The mapping follows the documented schema; assumption A-01
stays open until a real notification from the lab is recorded as a fixture.

The Alertmanager shape of the AWS build is kept below until the last AWS module
that reads it is removed (plan Step 37). The legacy intake reads it in two steps,
so that one bad alert never blocks the others:

1. :class:`NotificationEnvelope`: the notification's status and its non-empty
   list of alerts, still unread (BR1.2);
2. :class:`AlertPayload`: each alert on its own, with its fingerprint, its start
   time and the five labels the skeleton keeps (BR1.3).

:class:`AlertRecord` is one alert as the intake keeps it: the labels cut to 256
characters (BR1.4), its own status or the notification's (BR1.6), a flag on a
start time that cannot be right (BR1.7), and its idempotency key (BR2.1).
:class:`AlertNotification` is the whole message as C1 defines it, for the JSON
Schema export.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Final, Literal, Self

from pydantic import AliasChoices, Field, JsonValue, model_validator

from agents.contracts.common import ContractModel, Instant, NonEmptyStr, format_instant

LABEL_MAX_LENGTH: Final = 256
"""BR1.4: a kept label longer than this is cut to this many characters."""

KEPT_LABELS: Final = ("alertname", "severity", "service", "cluster", "cloud")
"""BR1.3, BR1.4, BR8.7: the labels every alert must carry, and the only ones kept."""

SUSPECT_AFTER_RECEIPT: Final = timedelta(minutes=5)
"""BR1.7: a start time further than this after the intake received the alert is suspect."""

SUSPECT_BEFORE: Final = datetime(2000, 1, 1, tzinfo=UTC)
"""BR1.7: a start time before this is suspect."""

KEY_PREFIX_LENGTH: Final = 12
"""OD-1: logs carry the first 12 characters of the idempotency key, never the labels."""

KeptLabel = Annotated[str, Field(min_length=1, max_length=LABEL_MAX_LENGTH)]


class AlertStatus(StrEnum):
    FIRING = "firing"
    RESOLVED = "resolved"


class AlertLabels(ContractModel):
    """The five labels every alert carries (BR8.7). Any other label is ignored (BR1.4).

    An empty value counts as a missing label (BR1.3).
    """

    alertname: NonEmptyStr
    severity: NonEmptyStr
    service: NonEmptyStr
    cluster: NonEmptyStr
    cloud: NonEmptyStr


class AlertPayload(ContractModel):
    """One alert of a notification (contract C1). Annotations and other fields are ignored."""

    labels: AlertLabels
    starts_at: Instant = Field(alias="startsAt")
    fingerprint: NonEmptyStr
    status: AlertStatus | None = None


class AlertNotification(ContractModel):
    """A whole alert notification, as contract C1 defines it."""

    receiver: NonEmptyStr
    status: AlertStatus
    alerts: tuple[AlertPayload, ...] = Field(min_length=1)


class NotificationEnvelope(ContractModel):
    """The first step of reading a notification: its status and its alerts, still unread.

    A message that is not JSON, or lacks the status or a non-empty list of alerts,
    fails here and is dead-lettered whole (BR1.2). Each alert is then read on its
    own with :class:`AlertPayload` (BR1.3).
    """

    status: AlertStatus
    alerts: tuple[JsonValue, ...] = Field(min_length=1)


class MonitorCondition(StrEnum):
    """``essentials.monitorCondition`` of the common alert schema."""

    FIRED = "Fired"
    RESOLVED = "Resolved"

    @property
    def status(self) -> AlertStatus:
        return AlertStatus.FIRING if self is MonitorCondition.FIRED else AlertStatus.RESOLVED


class CommonAlertData(ContractModel):
    """The two objects of a common-schema notification, still unread."""

    essentials: dict[str, JsonValue]
    alert_context: dict[str, JsonValue] = Field(alias="alertContext")


class CommonAlertNotification(ContractModel):
    """The first step of reading an Azure Monitor notification (BR1.2).

    A message that is not JSON, is not in the common alert schema, or lacks its
    essentials or its alert context fails here and is dead-lettered whole.
    """

    schema_id: Literal["azureMonitorCommonAlertSchema"] = Field(alias="schemaId")
    data: CommonAlertData


class CommonAlertEssentials(ContractModel):
    """The essentials the skeleton reads; every other field is ignored (BR1.4)."""

    alert_rule: NonEmptyStr = Field(alias="alertRule")
    monitor_condition: MonitorCondition = Field(alias="monitorCondition")
    fired_date_time: Instant = Field(alias="firedDateTime")
    alert_rule_id: NonEmptyStr | None = Field(
        default=None, validation_alias=AliasChoices("alertRuleId", "alertRuleID")
    )


class PrometheusAlertContext(ContractModel):
    """The alert context of a managed Prometheus alert: its labels and its rule group."""

    labels: dict[str, str]
    rule_group: NonEmptyStr | None = Field(default=None, alias="ruleGroup")


class CommonAlert(ContractModel):
    """One Azure Monitor alert, read from a :class:`CommonAlertNotification` (BR1.3)."""

    essentials: CommonAlertEssentials
    context: PrometheusAlertContext
    labels: AlertLabels

    @classmethod
    def from_notification(cls, notification: CommonAlertNotification) -> CommonAlert:
        """Read the alert; raises ``pydantic.ValidationError`` when a needed value is missing.

        That covers the start time, the rule's resource ID (without it there is no
        fingerprint) and the five labels of BR8.7.
        """
        context = PrometheusAlertContext.model_validate(notification.data.alert_context)
        return cls(
            essentials=CommonAlertEssentials.model_validate(notification.data.essentials),
            context=context,
            labels=AlertLabels.model_validate(context.labels),
        )

    @model_validator(mode="after")
    def _rule_is_identified(self) -> Self:
        if self.context.rule_group is None and self.essentials.alert_rule_id is None:
            raise ValueError("the notification names neither its rule group nor its alert rule ID")
        return self

    @property
    def rule_resource_id(self) -> str:
        """The resource ID of the alert's rule, in lower case.

        A managed Prometheus alert names its rule group in the alert context; any
        other alert carries ``alertRuleId``. Azure resource IDs do not depend on
        case, and Azure does not always write them the same way, so the ID is
        compared and hashed in lower case.
        """
        rule = self.context.rule_group or self.essentials.alert_rule_id
        if rule is None:  # refused by the validator above
            raise ValueError("the alert has no rule resource ID")
        return rule.lower()

    @property
    def fingerprint(self) -> str:
        return derive_fingerprint(self.rule_resource_id, self.context.labels)


def derive_fingerprint(rule_resource_id: str, labels: Mapping[str, str]) -> str:
    """BR2.1: the fingerprint of an Azure Monitor alert, which carries none of its own.

    sha256 of the alert rule's resource ID and every Prometheus label of the alert,
    sorted by name, as a compact JSON array. The firing and the resolved
    notification of one alert carry the same rule and labels, so they share it.
    """
    material = json.dumps(
        [rule_resource_id.lower(), sorted(labels.items())],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def idempotency_key(fingerprint: str, starts_at: datetime, status: AlertStatus) -> str:
    """BR2.1: the key of one alert notification, from its fingerprint, start time and status.

    The three values are hashed as a compact JSON array, so no two different
    combinations can produce the same text. The start time is hashed in its
    instant form (``format_instant``), so it does not depend on how the message
    wrote it.
    """
    material = json.dumps(
        [fingerprint, format_instant(starts_at), status.value],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def is_suspect_start(starts_at: datetime, received_at: datetime) -> bool:
    """BR1.7: whether a start time is too far in the future, or before 2000."""
    return starts_at > received_at + SUSPECT_AFTER_RECEIPT or starts_at < SUSPECT_BEFORE


class AlertRecord(ContractModel):
    """One alert as the intake keeps it, ready for the ledger (BR1.3 to BR1.7, BR2.1)."""

    idempotency_key: NonEmptyStr
    fingerprint: NonEmptyStr
    starts_at: Instant
    starts_at_suspect: bool
    status: AlertStatus
    alertname: KeptLabel
    severity: KeptLabel
    service: KeptLabel
    cluster: KeptLabel
    cloud: KeptLabel
    truncated_labels: tuple[str, ...] = ()

    @property
    def key_prefix(self) -> str:
        """The part of the key that logs may carry (OD-1)."""
        return self.idempotency_key[:KEY_PREFIX_LENGTH]

    @classmethod
    def from_payload(
        cls, payload: AlertPayload, notification_status: AlertStatus, received_at: datetime
    ) -> AlertRecord:
        """Reduce one C1 alert to what the skeleton keeps.

        - BR1.4: the five labels are kept, each cut to 256 characters, and every
          cut label is named in ``truncated_labels``.
        - BR1.6: the alert's own status, or the notification's when it has none.
        - BR1.7: the start time is kept, and flagged when it cannot be right.
        - BR2.1: the key comes from the fingerprint, the start time and the status.
        """
        status = payload.status or notification_status
        return cls._build(
            payload.labels, payload.fingerprint, payload.starts_at, status, received_at
        )

    @classmethod
    def from_common_alert(cls, alert: CommonAlert, received_at: datetime) -> AlertRecord:
        """Normalize one Azure Monitor alert to what the skeleton keeps (C1, A-01).

        The same rules as :meth:`from_payload`; the fingerprint is derived
        (BR2.1), the start time is ``firedDateTime``, which a resolved
        notification repeats, and the status comes from ``monitorCondition``.
        """
        essentials = alert.essentials
        return cls._build(
            alert.labels,
            alert.fingerprint,
            essentials.fired_date_time,
            essentials.monitor_condition.status,
            received_at,
        )

    @classmethod
    def _build(
        cls,
        labels: AlertLabels,
        fingerprint: str,
        starts_at: datetime,
        status: AlertStatus,
        received_at: datetime,
    ) -> AlertRecord:
        kept: dict[str, str] = {}
        truncated: list[str] = []
        for name in KEPT_LABELS:
            value: str = getattr(labels, name)
            if len(value) > LABEL_MAX_LENGTH:
                value = value[:LABEL_MAX_LENGTH]
                truncated.append(name)
            kept[name] = value
        return cls(
            idempotency_key=idempotency_key(fingerprint, starts_at, status),
            fingerprint=fingerprint,
            starts_at=starts_at,
            starts_at_suspect=is_suspect_start(starts_at, received_at),
            status=status,
            alertname=kept["alertname"],
            severity=kept["severity"],
            service=kept["service"],
            cluster=kept["cluster"],
            cloud=kept["cloud"],
            truncated_labels=tuple(truncated),
        )
