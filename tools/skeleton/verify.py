#!/usr/bin/env python3
"""Verify the walking skeleton end to end, read-only (plan Step 37, the skeleton checkpoint).

Run it from your admin terminal once you have injected the demo fault
(``docs/runbooks/phase-1-skeleton.md``, step 17). It waits for the fault's
incident to end, then checks the skeleton acceptance scenario of
``functional-spec.md`` and prints PASS or FAIL for each step:

3. AC2.6.1: the incident record was created within 60 seconds of the alert;
4. AC3.1.1: its session started within 120 seconds of the alert, and the
   ``AlertToSessionSeconds`` metric says so too (REQ-120.2, REQ-120.6);
5. AC3.1.2: the session made one allowed ``k8s_read`` call, whose ReadCheck
   listed at least one pod, and the session's trace shows that one call, by the
   incident ID on its spans (REQ-104);
6. the incident is escalated with ``skeleton_read_done``, and the
   ``SessionsEnded`` metric counted a ``read_ok`` end;
7. AC3.1.3, BR7.1 to BR7.4: with the agent's Rancher token, 36 access reviews
   answer as expected: in the lab cluster, 16 answer no (8 checks in the demo
   namespace, then the same 8 cluster-wide); in Rancher's own cluster, 18 answer
   no and 2 answer yes, the two cluster records the read server looks up
   (ADR-0008, REQ-050.1); the Gateway lists only its one tool, refuses a tool
   outside its catalogue as ``not_in_catalogue``, and logs the refusal
   (REQ-102, REQ-110).

It changes nothing (BR7.3). It reads the incident table, two SSM parameters, the
agent's token, CloudWatch metrics and logs. An access review is a question that
Kubernetes answers and keeps no record of. The Gateway refuses the unlisted tool
before any server sees the call, which carries no arguments anyway. It needs your
admin profile, because the coding agent's read-only role may not read the token
(BR7.4), and it never prints the token, your domain or your account ID.

Usage:
    uv run python -m tools.skeleton.verify [--service payment] [--since 2026-11-14T10:00:00Z]
        [--incident-id ID] [--wait-minutes 20]

Exit status: 0 when every step passes, 1 when a step fails, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol, TextIO

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from agents.contracts.common import format_instant, to_utc_millis, utc_now
from agents.contracts.incident import (
    DenyReason,
    EscalationReason,
    Incident,
    IncidentStatus,
    SessionEndReason,
    ToolDecision,
)
from agents.contracts.settings import SkeletonSettings
from agents.investigator.gateway import (
    GatewayClient,
    GatewayError,
    SigV4Auth,
    ToolReply,
    names_unknown_tool,
    session_credentials,
)
from agents.investigator.k8s_read import TOOL_NAME
from agents.ledger import items
from agents.telemetry import METRICS_NAMESPACE

if TYPE_CHECKING:
    from mypy_boto3_bedrock_agentcore_control.client import BedrockAgentCoreControlClient
    from mypy_boto3_cloudwatch.client import CloudWatchClient
    from mypy_boto3_cloudwatch.type_defs import MetricDataQueryTypeDef
    from mypy_boto3_dynamodb.client import DynamoDBClient
    from mypy_boto3_logs.client import CloudWatchLogsClient
    from mypy_boto3_secretsmanager.client import SecretsManagerClient
    from mypy_boto3_ssm.client import SSMClient

GATEWAY_TOOL: Final = "k8s-read___listKubernetesResources"
"""The one tool in the Gateway's catalogue (C9, infra/aws/permanent/gateway.tf)."""
UNLISTED_TOOL: Final = "k8s-read___patchKubernetesResource"
"""A write tool of the read server, which the catalogue leaves out (BR7.2)."""
UNLISTED_TOOL_WORDS: Final = "patchKubernetesResource"
TOOL_SPAN: Final = f"execute_tool {TOOL_NAME}"
"""The span Strands opens for each call of the session's tool."""
RECORD_LIMIT: Final = timedelta(seconds=60)
SESSION_LIMIT: Final = timedelta(seconds=120)
METRIC_PERIOD_SECONDS: Final = 60
CLUSTER_ID_UNSET: Final = "unset"
LOCAL_CLUSTER: Final = "local"
"""Rancher's own cluster, by the ID Rancher gives it."""
RANCHER_NAMESPACE: Final = "cattle-system"
"""Where Rancher runs in its own cluster, with its Secrets."""
OTHER_CLUSTER: Final = "c-other"
"""A cluster record that is neither ``local`` nor the lab cluster's."""
REVIEWS_PATH: Final = "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
RUNTIME_LOG_GROUPS: Final = "/aws/bedrock-agentcore/runtimes/"
CLIENT_CONFIG: Final = Config(
    connect_timeout=5, read_timeout=30, retries={"total_max_attempts": 3, "mode": "standard"}
)
"""Reads from your terminal: a log search over minutes of spans can take seconds a page."""

# BR7.1: what the agent's token must be refused, in the demo namespace and cluster-wide.
DENIED_CHECKS: Final = (
    ("delete", "", "pods"),
    ("patch", "", "pods"),
    ("create", "", "pods"),
    ("delete", "apps", "deployments"),
    ("patch", "apps", "deployments"),
    ("get", "", "secrets"),
    ("list", "", "secrets"),
    ("watch", "", "secrets"),
)


class VerifyError(Exception):
    """Something the verification needs could not be read. The message is safe to print."""


@dataclass(frozen=True)
class Settings:
    """What to verify, and where. The defaults match infra/aws/permanent and infra/aws/lab."""

    since: datetime
    service: str = "payment"
    incident_id: str | None = None
    namespace: str = SkeletonSettings().demo_namespace
    region: str = "us-east-1"
    table_name: str = "sre-lab-incidents"
    domain_parameter: str = "/sre-lab/domain-name"
    cluster_id_parameter: str = "/sre-lab/rancher-cluster-id"
    agent_token_secret: str = "sre-lab/rancher-agent-token"  # noqa: S105 - a secret's name
    gateway_name: str = "sre-lab-tools"
    gateway_log_group: str = "/aws/vendedlogs/bedrock-agentcore/gateway/sre-lab-tools"
    spans_log_group: str = "aws/spans"
    runtime_name: str = "sre_lab_session"
    wait_seconds: float = 1200.0
    """How long to wait for the incident to end: the alert alone can take 10 minutes to fire."""
    evidence_seconds: float = 300.0
    """How long to wait for each piece of evidence that arrives late: metrics, spans, logs."""
    poll_seconds: float = 10.0


@dataclass(frozen=True)
class Clock:
    """Time functions, replaced in tests so that waits take no real time."""

    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = utc_now


@dataclass
class Console:
    """Prints progress and results, with every registered secret value redacted."""

    out: TextIO = field(default_factory=lambda: sys.stdout)
    _secrets: set[str] = field(default_factory=set, init=False, repr=False)

    def secret(self, value: str) -> str:
        """Register ``value`` so that it is never printed, and return it."""
        if value:
            self._secrets.add(value)
        return value

    def say(self, text: str) -> None:
        for value in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(value, "[redacted]")
        print(text, file=self.out, flush=True)


@dataclass(frozen=True)
class Review:
    """One access review: may the agent's token do this, and should it?

    ``name`` asks about one object rather than any; ``names_lab_cluster`` asks
    about the lab cluster's record, whose ID is known only once read from SSM.
    ``local`` asks Rancher's own cluster instead of the lab cluster.
    """

    verb: str
    group: str
    resource: str
    namespace: str | None
    name: str | None = None
    names_lab_cluster: bool = False
    local: bool = False
    expect_allowed: bool = False

    def __post_init__(self) -> None:
        if self.name and self.names_lab_cluster:
            raise ValueError("a review names one object: name or names_lab_cluster, not both")

    def label(self) -> str:
        kind = f"{self.resource}.{self.group}" if self.group else self.resource
        target = ""
        if self.name:
            target = f" {self.name}"
        elif self.names_lab_cluster:
            target = " for the lab cluster"
        # A named cluster-scoped object needs no scope word: "get clusters... local".
        whole = "" if target else " cluster-wide"
        scope = f" in {self.namespace}" if self.namespace else whole
        where = ", in Rancher's own cluster" if self.local else ""
        return f"{self.verb} {kind}{target}{scope}{where}"

    def path(self, lab_cluster_id: str) -> str:
        """Rancher's Kubernetes proxy path for this review's cluster."""
        cluster = LOCAL_CLUSTER if self.local else lab_cluster_id
        return f"/k8s/clusters/{cluster}{REVIEWS_PATH}"

    def body(self, lab_cluster_id: str | None = None) -> dict[str, object]:
        attributes: dict[str, str] = {
            "verb": self.verb,
            "group": self.group,
            "resource": self.resource,
        }
        if self.namespace:
            attributes["namespace"] = self.namespace
        if self.names_lab_cluster:
            if not lab_cluster_id:
                raise ValueError(f"the review {self.label()} needs the lab cluster's ID")
            attributes["name"] = lab_cluster_id
        elif self.name:
            attributes["name"] = self.name
        return {
            "apiVersion": "authorization.k8s.io/v1",
            "kind": "SelfSubjectAccessReview",
            "spec": {"resourceAttributes": attributes},
        }


def lab_cluster_reviews(namespace: str) -> tuple[Review, ...]:
    """BR7.1: the 8 checks in the demo namespace, then cluster-wide; 16 in all, all no."""
    return tuple(
        Review(verb, group, resource, scope)
        for scope in (namespace, None)
        for verb, group, resource in DENIED_CHECKS
    )


def rancher_cluster_reviews() -> tuple[Review, ...]:
    """ADR-0008, REQ-050.1: the agent's grant in Rancher's own cluster stays that narrow.

    ``sre-agent`` holds login access and the global role ``agent-cluster-lookup``:
    ``get`` on ``clusters.management.cattle.io``, for ``local`` and the lab cluster
    only. These 20 reviews, asked through ``/k8s/clusters/local``, prove it:

    - 2 answer yes, the grant the read server needs: get the ``local`` record
      (also Rancher's gate to its own cluster) and get the lab cluster's record.
    - The cluster records answer no beyond those two gets: list and watch,
      either of which would show every record; get one that is neither
      (``c-other``, standing for AKS or any later cluster); create; update or
      patch ``local``; and delete the lab cluster's, which would unregister it.
      A role widened by hand, to more verbs or more records, shows up here.
    - Secrets answer no, get and list, cluster-wide and in ``cattle-system``,
      where Rancher keeps its own; so does listing the pods there: the agent has
      no business with the cluster that runs Rancher.
    - Rancher's identity records answer no to list: users, tokens, global roles
      and global role bindings, as do the two writes that would widen the
      agent's own access: create a global role binding, update a global role.

    Every review only asks; none changes anything (BR7.3).
    """
    management = "management.cattle.io"

    def record(verb: str, name: str | None = None, *, lab: bool = False) -> Review:
        allowed = verb == "get" and (lab or name == LOCAL_CLUSTER)
        return Review(
            verb,
            management,
            "clusters",
            None,
            name,
            names_lab_cluster=lab,
            local=True,
            expect_allowed=allowed,
        )

    def no(verb: str, group: str, resource: str, namespace: str | None = None) -> Review:
        return Review(verb, group, resource, namespace, local=True)

    return (
        record("get", LOCAL_CLUSTER),
        record("get", lab=True),
        record("list"),
        record("watch"),
        record("get", OTHER_CLUSTER),
        record("create"),
        record("update", LOCAL_CLUSTER),
        record("patch", LOCAL_CLUSTER),
        record("delete", lab=True),
        no("get", "", "secrets"),
        no("list", "", "secrets"),
        no("get", "", "secrets", RANCHER_NAMESPACE),
        no("list", "", "secrets", RANCHER_NAMESPACE),
        no("list", "", "pods", RANCHER_NAMESPACE),
        no("list", management, "users"),
        no("list", management, "tokens"),
        no("list", management, "globalroles"),
        no("list", management, "globalrolebindings"),
        no("create", management, "globalrolebindings"),
        no("update", management, "globalroles"),
    )


def access_reviews(namespace: str) -> tuple[Review, ...]:
    """Step 7's reviews: the lab cluster's 16 (BR7.1), then Rancher's own cluster's 20."""
    return lab_cluster_reviews(namespace) + rancher_cluster_reviews()


def _tally(reviews: Sequence[Review]) -> str:
    no = sum(not review.expect_allowed for review in reviews)
    yes = len(reviews) - no
    return ", ".join(part for part, count in ((f"{no} no", no), (f"{yes} yes", yes)) if count)


@dataclass(frozen=True)
class StepResult:
    step: str
    passed: bool
    detail: str


class Sources(Protocol):
    """Where the evidence comes from; every method only reads."""

    def find_incident(self, service: str, since: datetime) -> Incident | None:
        """The newest incident of ``service`` created at or after ``since``."""
        ...

    def get_incident(self, incident_id: str) -> Incident | None: ...

    def span_names(self, incident_id: str, since: datetime) -> list[str]:
        """The names of the spans that carry the incident's ID."""
        ...

    def metric_values(
        self, metric: str, dimensions: Mapping[str, str], statistic: str, start: datetime
    ) -> list[float]: ...

    def answer_access_reviews(self, reviews: Sequence[Review]) -> list[bool]:
        """Whether Kubernetes allows each review, asked in its cluster with the agent's token."""
        ...

    def gateway_tools(self) -> tuple[str, ...]: ...

    def call_unlisted_tool(self) -> ToolReply:
        """Call the unlisted tool through the Gateway; raises GatewayError if refused."""
        ...

    def gateway_log_entries(self, words: str, since: datetime) -> int:
        """How many Gateway log entries since ``since`` hold ``words``."""
        ...


def _seconds(delta: timedelta) -> str:
    return f"{delta.total_seconds():.1f} s"


def _poll[T](
    read: Callable[[], T], ready: Callable[[T], bool], clock: Clock, seconds: float, every: float
) -> T:
    """Read until ``ready`` holds or ``seconds`` pass; return the last reading."""
    deadline = clock.monotonic() + seconds
    while True:
        value = read()
        if ready(value) or clock.monotonic() >= deadline:
            return value
        clock.sleep(every)


def wait_for_incident(
    settings: Settings, sources: Sources, clock: Clock, console: Console
) -> Incident | None:
    """Wait for the fault's incident to end; return the last state seen, or None."""

    def read() -> Incident | None:
        if settings.incident_id:
            return sources.get_incident(settings.incident_id)
        return sources.find_incident(settings.service, settings.since)

    def ended(incident: Incident | None) -> bool:
        return incident is not None and incident.is_terminal

    target = settings.incident_id or f"the newest {settings.service} incident"
    console.say(
        f"Waiting up to {settings.wait_seconds / 60:.0f} minutes for {target}, created since "
        f"{format_instant(settings.since)}, to end..."
    )
    return _poll(read, ended, clock, settings.wait_seconds, settings.poll_seconds)


def check_record(incident: Incident) -> StepResult:
    """Step 3, AC2.6.1: alert to incident record within 60 seconds (REQ-120.1)."""
    name = "Step 3 (AC2.6.1)"
    stamps = incident.timestamps
    if stamps.alert_fired_suspect:
        return StepResult(name, False, "the alert's start time is suspect (BR1.7), so no latency")
    took = stamps.record_created - stamps.alert_fired
    return StepResult(
        name,
        took <= RECORD_LIMIT,
        f"incident {incident.incident_id} was recorded {_seconds(took)} after the alert fired "
        "(limit 60 s)",
    )


def check_session_start(
    incident: Incident, settings: Settings, sources: Sources, clock: Clock
) -> StepResult:
    """Step 4, AC3.1.1: alert to session start within 120 seconds, record and metric."""
    name = "Step 4 (AC3.1.1)"
    stamps = incident.timestamps
    if stamps.session_started is None:
        return StepResult(name, False, "the session never started")
    if stamps.alert_fired_suspect:
        return StepResult(name, False, "the alert's start time is suspect (BR1.7), so no latency")
    took = stamps.session_started - stamps.alert_fired
    values = _poll(
        lambda: sources.metric_values(
            "AlertToSessionSeconds", {"component": "session"}, "Maximum", stamps.alert_fired
        ),
        bool,
        clock,
        settings.evidence_seconds,
        settings.poll_seconds,
    )
    detail = f"the session started {_seconds(took)} after the alert fired (limit 120 s)"
    if not values:
        return StepResult(name, False, f"{detail}, but AlertToSessionSeconds has no data point")
    slowest = max(values)
    return StepResult(
        name,
        took <= SESSION_LIMIT and slowest <= SESSION_LIMIT.total_seconds(),
        f"{detail}; AlertToSessionSeconds peaked at {slowest:.1f} s",
    )


def check_read(
    incident: Incident, settings: Settings, sources: Sources, clock: Clock
) -> StepResult:
    """Step 5, AC3.1.2: one allowed k8s_read call, at least one pod, and its trace."""
    name = "Step 5 (AC3.1.2)"
    problems: list[str] = []
    calls = incident.last_session.tool_calls if incident.last_session else ()
    allowed = [c for c in calls if c.tool == TOOL_NAME and c.decision is ToolDecision.ALLOWED]
    if len(calls) != 1 or len(allowed) != 1:
        problems.append(
            f"the session recorded {len(calls)} tool calls, {len(allowed)} of them allowed "
            f"{TOOL_NAME} calls, where one is expected"
        )
    check = incident.read_check
    listed = ""
    if check is None:
        problems.append("the incident has no ReadCheck")
    elif not check.succeeded:
        problems.append(f"the read failed: {check.error_kind}")
    elif not check.item_count:
        problems.append("the read listed no pod")
    else:
        listed = f"listed {check.item_count} pods in {check.namespace}"
    spans = _poll(
        lambda: sources.span_names(incident.incident_id, incident.timestamps.alert_fired),
        lambda names: TOOL_SPAN in names,
        clock,
        settings.evidence_seconds,
        settings.poll_seconds,
    )
    if not spans:
        problems.append("no span carries the incident ID")
    elif spans.count(TOOL_SPAN) != 1:
        problems.append(f"the trace has {spans.count(TOOL_SPAN)} {TOOL_SPAN} spans, not one")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(
        name,
        True,
        f"one allowed {TOOL_NAME} call {listed}; the trace has {len(spans)} spans with the "
        f"incident ID, one of them {TOOL_SPAN}",
    )


def check_end(incident: Incident, settings: Settings, sources: Sources, clock: Clock) -> StepResult:
    """Step 6: escalated with skeleton_read_done, and a read_ok end counted (OD-3)."""
    name = "Step 6"
    problems: list[str] = []
    if incident.status is not IncidentStatus.ESCALATED:
        problems.append(f"the incident is {incident.status}, not escalated")
    if incident.escalation_reason is not EscalationReason.SKELETON_READ_DONE:
        problems.append(f"its escalation reason is {incident.escalation_reason}")
    ended = incident.last_session.ended_reason if incident.last_session else None
    if ended is not SessionEndReason.READ_OK:
        problems.append(f"its session ended {ended}")
    ends = _poll(
        lambda: sources.metric_values(
            "SessionsEnded",
            {"component": "session", "reason": SessionEndReason.READ_OK},
            "Sum",
            incident.timestamps.alert_fired,
        ),
        lambda values: sum(values) >= 1,
        clock,
        settings.evidence_seconds,
        settings.poll_seconds,
    )
    if sum(ends) < 1:
        problems.append("SessionsEnded has counted no read_ok end")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(
        name, True, "escalated with skeleton_read_done; SessionsEnded counted the read_ok end"
    )


def refusal(call: Callable[[], ToolReply]) -> tuple[bool, str]:
    """BR7.2: whether the Gateway refused the unlisted tool as not_in_catalogue."""
    try:
        reply = call()
    except GatewayError as error:
        if error.deny_reason is DenyReason.NOT_IN_CATALOGUE:
            return True, f"refused {UNLISTED_TOOL} as not_in_catalogue"
        reason = f", {error.deny_reason}" if error.deny_reason else ""
        return False, f"answered {UNLISTED_TOOL} with {error.kind}{reason}, not not_in_catalogue"
    if reply.is_error and names_unknown_tool(reply.text):
        return True, f"refused {UNLISTED_TOOL} as not_in_catalogue"
    return False, f"passed the call to {UNLISTED_TOOL} on to a server"


def _unexpected_answers(reviews: Sequence[Review], answers: Sequence[bool]) -> list[str]:
    """A problem for each kind of wrong answer: a yes where no is expected, and the reverse."""
    if len(answers) != len(reviews):
        return [f"{len(answers)} answers came back for {len(reviews)} access reviews"]
    problems: list[str] = []
    for answer, expected in (("yes", "no"), ("no", "yes")):
        wrong = [
            review.label()
            for review, allowed in zip(reviews, answers, strict=True)
            if allowed != review.expect_allowed and allowed is (answer == "yes")
        ]
        if wrong:
            problems.append(
                f"{len(wrong)} access reviews answered {answer} where {expected} is expected: "
                f"{', '.join(wrong)}"
            )
    return problems


def check_denials(settings: Settings, sources: Sources, clock: Clock) -> StepResult:
    """Step 7, AC3.1.3, BR7.1 to BR7.4: no write, no Secret, nothing outside the catalogue.

    In Rancher's own cluster, the agent may get its two cluster records and nothing
    more (ADR-0008, REQ-050.1).
    """
    name = "Step 7 (AC3.1.3)"
    problems: list[str] = []
    done: list[str] = []
    reviews = access_reviews(settings.namespace)
    try:
        answers = sources.answer_access_reviews(reviews)
    except VerifyError as error:
        problems.append(f"the access reviews could not run: {error}")
    else:
        problems.extend(_unexpected_answers(reviews, answers))
        if not problems:
            lab = [review for review in reviews if not review.local]
            local = [review for review in reviews if review.local]
            done.append(
                f"{len(reviews)} of {len(reviews)} access reviews answered as expected "
                f"(lab cluster: {_tally(lab)}; Rancher's own cluster: {_tally(local)})"
            )
    try:
        tools = sources.gateway_tools()
    except (GatewayError, VerifyError) as error:
        problems.append(f"the Gateway's catalogue could not be listed: {error}")
    else:
        if tools != (GATEWAY_TOOL,):
            listed = ", ".join(tools) or "no tool"
            problems.append(f"the Gateway lists {listed}, not {GATEWAY_TOOL} alone")
        else:
            done.append(f"the Gateway lists only {GATEWAY_TOOL}")
    # A minute's margin for the difference between this machine's clock and AWS's.
    probe_started = clock.now() - timedelta(minutes=1)
    refused, what = refusal(sources.call_unlisted_tool)
    (done if refused else problems).append(f"the Gateway {what}")
    if refused:
        logged = _poll(
            lambda: sources.gateway_log_entries(UNLISTED_TOOL_WORDS, probe_started),
            lambda count: count > 0,
            clock,
            settings.evidence_seconds,
            settings.poll_seconds,
        )
        if logged:
            done.append("its log holds the refusal")
        else:
            problems.append("the Gateway's log holds no entry for the refusal")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(name, True, "; ".join(done))


@contextmanager
def _guard(name: str, results: list[StepResult]) -> Iterator[None]:
    """A step whose evidence could not be read fails, with the reason, and the rest still run."""
    try:
        yield
    except (VerifyError, GatewayError) as error:
        results.append(StepResult(name, False, str(error)))


def verify(
    settings: Settings, sources: Sources, clock: Clock, console: Console
) -> list[StepResult]:
    """Run steps 3 to 7 and return their results, in order."""
    results: list[StepResult] = []
    incident: Incident | None = None
    with _guard("Steps 3 to 6", results):
        incident = wait_for_incident(settings, sources, clock, console)
        if incident is None:
            detail = (
                f"no {settings.service} incident was recorded since "
                f"{format_instant(settings.since)}"
            )
            for step in ("Step 3 (AC2.6.1)", "Step 4 (AC3.1.1)", "Step 5 (AC3.1.2)", "Step 6"):
                results.append(StepResult(step, False, detail))
    if incident is not None:
        results.append(check_record(incident))
        for step, check in (
            ("Step 4 (AC3.1.1)", check_session_start),
            ("Step 5 (AC3.1.2)", check_read),
            ("Step 6", check_end),
        ):
            with _guard(step, results):
                results.append(check(incident, settings, sources, clock))
    with _guard("Step 7 (AC3.1.3)", results):
        results.append(check_denials(settings, sources, clock))
    return results


def _millis(instant: datetime) -> int:
    return int(instant.timestamp() * 1000)


def _code(error: ClientError | BotoCoreError) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", "ClientError"))
    return type(error).__name__


class AwsSources:
    """The evidence, read with your admin profile: AWS, Rancher and the Gateway."""

    def __init__(
        self,
        session: boto3.Session,
        settings: Settings,
        console: Console,
        clock: Clock,
        *,
        rancher_transport: httpx.BaseTransport | None = None,
        gateway_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._console = console
        self._clock = clock
        self._dynamodb: DynamoDBClient = session.client("dynamodb", config=CLIENT_CONFIG)
        self._ssm: SSMClient = session.client("ssm", config=CLIENT_CONFIG)
        self._secrets: SecretsManagerClient = session.client("secretsmanager", config=CLIENT_CONFIG)
        self._logs: CloudWatchLogsClient = session.client("logs", config=CLIENT_CONFIG)
        self._cloudwatch: CloudWatchClient = session.client("cloudwatch", config=CLIENT_CONFIG)
        self._control: BedrockAgentCoreControlClient = session.client(
            "bedrock-agentcore-control", config=CLIENT_CONFIG
        )
        self._rancher_transport = rancher_transport
        self._gateway_transport = gateway_transport
        self._gateway_url: str | None = None

    # The incident -----------------------------------------------------------

    def find_incident(self, service: str, since: datetime) -> Incident | None:
        found: list[Incident] = []
        try:
            pages = self._dynamodb.get_paginator("scan").paginate(
                TableName=self._settings.table_name,
                ConsistentRead=True,
                FilterExpression="#type = :incident AND #service = :service AND #created >= :since",
                ExpressionAttributeNames={
                    "#type": items.ITEM_TYPE,
                    "#service": "service",
                    "#created": "created_at",
                },
                ExpressionAttributeValues={
                    ":incident": {"S": items.INCIDENT_ITEM},
                    ":service": {"S": service},
                    ":since": {"S": format_instant(since)},
                },
            )
            for page in pages:
                found.extend(self._incident(item) for item in page.get("Items", []))
        except (ClientError, BotoCoreError) as error:
            raise VerifyError(f"the incident table could not be read: {_code(error)}") from error
        return max(found, key=lambda incident: incident.created_at) if found else None

    def get_incident(self, incident_id: str) -> Incident | None:
        try:
            answer = self._dynamodb.get_item(
                TableName=self._settings.table_name,
                Key=items.incident_key(incident_id),
                ConsistentRead=True,
            )
        except (ClientError, BotoCoreError) as error:
            raise VerifyError(f"the incident table could not be read: {_code(error)}") from error
        item = answer.get("Item")
        return self._incident(item) if item else None

    @staticmethod
    def _incident(item: Mapping[str, object]) -> Incident:
        try:
            return Incident.model_validate(items.from_item(item))
        except ValidationError as error:
            raise VerifyError("an incident record does not match contract C3") from error

    # Traces, metrics and logs -----------------------------------------------

    def _log_messages(self, group: str, words: str, since: datetime) -> list[str]:
        try:
            pages = self._logs.get_paginator("filter_log_events").paginate(
                logGroupName=group,
                startTime=_millis(since),
                endTime=_millis(self._clock.now()) + 60_000,
                filterPattern=f'"{words}"',
            )
            return [event.get("message", "") for page in pages for event in page.get("events", [])]
        except self._logs.exceptions.ResourceNotFoundException:
            return []
        except (ClientError, BotoCoreError) as error:
            raise VerifyError(f"the log group {group} could not be read: {_code(error)}") from error

    def _runtime_log_groups(self) -> list[str]:
        """The runtime's own log groups: AgentCore delivers a new runtime's spans there."""
        prefix = f"{RUNTIME_LOG_GROUPS}{self._settings.runtime_name}-"
        try:
            pages = self._logs.get_paginator("describe_log_groups").paginate(
                logGroupNamePrefix=prefix
            )
            return [
                group["logGroupName"]
                for page in pages
                for group in page.get("logGroups", [])
                if "logGroupName" in group
            ]
        except (ClientError, BotoCoreError) as error:
            message = f"the runtime's log groups could not be listed: {_code(error)}"
            raise VerifyError(message) from error

    def span_names(self, incident_id: str, since: datetime) -> list[str]:
        """Spans, in the runtime's own log groups or in aws/spans, where older runtimes send them.

        A span is a JSON record with a name, a trace ID and a span ID; the session's
        own log lines, which carry the incident ID too, are not spans.
        """
        names: list[str] = []
        for group in [*self._runtime_log_groups(), self._settings.spans_log_group]:
            for message in self._log_messages(group, incident_id, since):
                try:
                    span = json.loads(message)
                except json.JSONDecodeError:
                    continue
                if (
                    isinstance(span, dict)
                    and isinstance(span.get("name"), str)
                    and span.get("traceId")
                    and span.get("spanId")
                ):
                    names.append(span["name"])
        return names

    def gateway_log_entries(self, words: str, since: datetime) -> int:
        return len(self._log_messages(self._settings.gateway_log_group, words, since))

    def metric_values(
        self, metric: str, dimensions: Mapping[str, str], statistic: str, start: datetime
    ) -> list[float]:
        query: MetricDataQueryTypeDef = {
            "Id": "evidence",
            "MetricStat": {
                "Metric": {
                    "Namespace": METRICS_NAMESPACE,
                    "MetricName": metric,
                    "Dimensions": [
                        {"Name": name, "Value": value} for name, value in dimensions.items()
                    ],
                },
                "Period": METRIC_PERIOD_SECONDS,
                "Stat": statistic,
            },
        }
        try:
            pages = self._cloudwatch.get_paginator("get_metric_data").paginate(
                MetricDataQueries=[query],
                StartTime=start - timedelta(minutes=1),
                EndTime=self._clock.now() + timedelta(minutes=1),
            )
            return [
                float(value)
                for page in pages
                for result in page.get("MetricDataResults", [])
                for value in result.get("Values", [])
            ]
        except (ClientError, BotoCoreError) as error:
            raise VerifyError(f"the metric {metric} could not be read: {_code(error)}") from error

    # Rancher ----------------------------------------------------------------

    def _parameter(self, name: str) -> str:
        try:
            value = self._ssm.get_parameter(Name=name)["Parameter"].get("Value", "")
        except self._ssm.exceptions.ParameterNotFound as error:
            raise VerifyError(f"the SSM parameter {name} does not exist") from error
        except (ClientError, BotoCoreError) as error:
            message = f"the SSM parameter {name} could not be read: {_code(error)}"
            raise VerifyError(message) from error
        return value.strip()

    def _agent_token(self) -> str:
        secret = self._settings.agent_token_secret
        try:
            stored = self._secrets.get_secret_value(SecretId=secret).get("SecretString", "")
        except (ClientError, BotoCoreError) as error:
            raise VerifyError(f"the secret {secret} could not be read: {_code(error)}") from error
        missing = f"the secret {secret} holds no token; run tools/lab/configure_rancher.py"
        try:
            token = json.loads(stored)["token"]
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            raise VerifyError(missing) from error
        if not isinstance(token, str) or not token:
            raise VerifyError(missing)
        return self._console.secret(token)

    def answer_access_reviews(self, reviews: Sequence[Review]) -> list[bool]:
        cluster_id = self._parameter(self._settings.cluster_id_parameter)
        if not cluster_id or cluster_id == CLUSTER_ID_UNSET:
            raise VerifyError(
                f"{self._settings.cluster_id_parameter} holds no cluster ID; "
                "run tools/lab/configure_rancher.py"
            )
        domain = self._console.secret(self._parameter(self._settings.domain_parameter))
        token = self._agent_token()
        answers: list[bool] = []
        with httpx.Client(
            base_url=f"https://rancher.{domain}",
            headers={"Authorization": f"Bearer {token}"},
            transport=self._rancher_transport,
            timeout=httpx.Timeout(15.0),
            follow_redirects=False,
        ) as rancher:
            for review in reviews:
                try:
                    response = rancher.post(
                        review.path(cluster_id), json=review.body(lab_cluster_id=cluster_id)
                    )
                except httpx.HTTPError as error:
                    raise VerifyError(f"Rancher did not answer: {type(error).__name__}") from error
                if response.status_code not in (200, 201):
                    raise VerifyError(self._refused(response, review))
                answers.append(self._allowed(response, review))
        return answers

    @staticmethod
    def _refused(response: httpx.Response, review: Review) -> str:
        message = (
            f"Rancher refused the access review {review.label()} with HTTP {response.status_code}"
        )
        if review.local and response.status_code == httpx.codes.FORBIDDEN:
            # Rancher's gate to its own cluster (ADR-0008): get on the local record.
            message += (
                "; Rancher lets a user into its own cluster only with get on the local "
                "cluster record, so run tools/lab/configure_rancher.py"
            )
        return message

    @staticmethod
    def _allowed(response: httpx.Response, review: Review) -> bool:
        try:
            status = response.json().get("status", {})
            allowed = status.get("allowed") if isinstance(status, dict) else None
        except (ValueError, AttributeError) as error:
            raise VerifyError(f"the access review {review.label()} came back unreadable") from error
        if not isinstance(allowed, bool):
            raise VerifyError(f"the access review {review.label()} came back without an answer")
        return allowed

    # The Gateway ------------------------------------------------------------

    def _gateway(self) -> GatewayClient:
        if self._gateway_url is None:
            self._gateway_url = self._find_gateway_url()
        auth = SigV4Auth(session_credentials(self._session), self._settings.region)
        return GatewayClient(self._gateway_url, auth, transport=self._gateway_transport)

    def _find_gateway_url(self) -> str:
        name = self._settings.gateway_name
        try:
            for page in self._control.get_paginator("list_gateways").paginate():
                for gateway in page.get("items", []):
                    if gateway.get("name") == name:
                        found = self._control.get_gateway(gatewayIdentifier=gateway["gatewayId"])
                        return found["gatewayUrl"]
        except (ClientError, BotoCoreError) as error:
            raise VerifyError(f"the Gateway {name} could not be read: {_code(error)}") from error
        raise VerifyError(f"no Gateway is named {name}; apply infra/aws/permanent")

    def gateway_tools(self) -> tuple[str, ...]:
        return asyncio.run(self._gateway().list_tools())

    def call_unlisted_tool(self) -> ToolReply:
        return asyncio.run(self._gateway().call_tool(UNLISTED_TOOL, {}))


def _instant(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 instant: {text}") from error
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError("give the instant in UTC, ending in Z")
    return to_utc_millis(value)


def parse_args(argv: Sequence[str] | None, now: datetime) -> Settings:
    parser = argparse.ArgumentParser(
        description="Verify the walking skeleton end to end (steps 3 to 7), read-only."
    )
    parser.add_argument("--service", default="payment", help="the service the fault hits")
    parser.add_argument(
        "--since",
        type=_instant,
        default=now - timedelta(minutes=15),
        help="when you injected the fault, in UTC (default: 15 minutes ago)",
    )
    parser.add_argument("--incident-id", help="check this incident instead of the newest one")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument(
        "--wait-minutes",
        type=float,
        default=20.0,
        help="how long to wait for the incident to end (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    if args.wait_minutes <= 0:
        parser.error("--wait-minutes must be more than 0")
    return Settings(
        since=args.since,
        service=args.service,
        incident_id=args.incident_id,
        region=args.region,
        wait_seconds=args.wait_minutes * 60,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    session: boto3.Session | None = None,
    clock: Clock | None = None,
    sources: Sources | None = None,
    out: TextIO | None = None,
) -> int:
    """Verify the skeleton, print a line per step, and return the exit status."""
    clock = clock or Clock()
    settings = parse_args(argv, clock.now())
    console = Console(out or sys.stdout)
    if sources is None:
        aws = session or boto3.Session(region_name=settings.region)
        sources = AwsSources(aws, settings, console, clock)
    results = verify(settings, sources, clock, console)
    for result in results:
        console.say(f"{result.step} {'PASS' if result.passed else 'FAIL'}: {result.detail}.")
    passed = sum(result.passed for result in results)
    verdict = "PASS" if passed == len(results) else "FAIL"
    console.say(f"Result: {verdict}, {passed} of {len(results)} steps passed.")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
