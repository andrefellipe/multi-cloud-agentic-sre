#!/usr/bin/env python3
"""Verify the walking skeleton on Azure end to end, read-only (plan Step 36, the checkpoint).

Run it from your admin terminal once you have set the demo flag
(``docs/runbooks/phase-1-skeleton.md``). It waits for the fault's incident to
end, then checks the skeleton acceptance scenario of ``functional-spec.md`` and
prints PASS or FAIL for each step:

3. AC2.6.1: the incident record was created within 60 seconds of the alert
   (REQ-120.1);
4. AC3.1.1: its session started within 120 seconds of the alert (REQ-120.2);
5. AC3.1.2: the session made one allowed ``k8s_read`` call, whose ReadCheck
   listed at least one pod, and the incident's trace in Application Insights
   shows that one call, the model calls and the session, by the incident ID on
   their spans (REQ-104);
6. the incident is escalated with ``skeleton_read_done``, and its session ended
   ``read_ok``;
7. AC3.1.3, BR7.1 to BR7.4, BR9.3: with the agent's Rancher token, 36 access
   reviews answer as expected: in the lab cluster, 16 answer no (8 checks in
   the demo namespace, then the same 8 cluster-wide); in Rancher's own cluster,
   18 answer no and 2 answer yes, the two cluster records the read server looks
   up (ADR-0008, REQ-050.1). The tool gateway's catalogue holds ``k8s_read``
   alone; the gateway refuses a tool outside it as ``not_in_catalogue``, and its
   decision record in Application Insights holds the refusal (REQ-102, REQ-110);
7. S16, BR9.2: no way around the gateway. A call to the read server without a
   token is refused with 401; the read server's authentication admits the
   gateway's identity and no other, not the agent's; and the agent's identity
   holds no role on the Key Vault that keeps the Rancher token, or on anything
   in it (REQ-103, REQ-109). The agent cannot be impersonated from your
   terminal, so this proves the two locks a direct call would meet, and that
   the door answers 401 without a key.

It changes nothing (BR7.3). It reads the incident container, the agent's
Rancher token, Application Insights through Log Analytics, and three Azure
Resource Manager records. An access review is a question that Kubernetes
answers and keeps no record of. The gateway refuses the unlisted tool before
anything sees the call, which carries no token and no arguments; the probe's
incident header is a random ``verify-`` ID, so its record is found and is never
mistaken for an incident's. It signs in as you, with your Azure CLI session,
because the coding agent may not read the token (BR7.4), and it never prints
the token, your domain, a subscription, tenant or object ID.

The settings come from the two layers' Terraform outputs, given one after the
other:

    uv run python -m tools.skeleton.verify \\
      --settings <(tools/tf.sh permanent output -json verify_configuration) \\
      --settings <(tools/tf.sh lab output -json verify_configuration) \\
      --since 2026-12-09T10:00:00Z

Exit status: 0 when every step passes, 1 when a step fails, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol, TextIO, cast

import httpx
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
from agents.investigator.k8s_read import TOOL_NAME
from agents.investigator.tool_gateway import INCIDENT_HEADER, MCP_PROTOCOL_VERSION

if TYPE_CHECKING:
    from azure.core.credentials import TokenCredential

TOOL_SPAN: Final = f"tool_call {TOOL_NAME}"
"""The span the session opens for each call of its tool (agents/investigator/k8s_read.py)."""
SESSION_SPAN: Final = "skeleton_session"
"""The span around the whole session (agents/session/session.py)."""
CHAT_SPAN_PREFIX: Final = "chat "
"""Each model call's span: ``chat <deployment>`` (agents/investigator/skeleton.py)."""
CATALOGUE: Final = (TOOL_NAME,)
"""The gateway's catalogue (C9, infra/azure/permanent/gateway.tf)."""
UNLISTED_TOOL: Final = "k8s_patch"
"""A write tool's name, which the catalogue leaves out (BR7.2)."""
PROBE_PREFIX: Final = "verify-"
RECORD_LIMIT: Final = timedelta(seconds=60)
SESSION_LIMIT: Final = timedelta(seconds=120)
LOCAL_CLUSTER: Final = "local"
"""Rancher's own cluster, by the ID Rancher gives it."""
RANCHER_NAMESPACE: Final = "cattle-system"
"""Where Rancher runs in its own cluster, with its Secrets."""
OTHER_CLUSTER: Final = "c-other"
"""A cluster record that is neither ``local`` nor the lab cluster's."""
REVIEWS_PATH: Final = "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
ARM: Final = "https://management.azure.com"
ARM_SCOPE: Final = f"{ARM}/.default"
LOG_ANALYTICS: Final = "https://api.loganalytics.io"
LOG_ANALYTICS_SCOPE: Final = f"{LOG_ANALYTICS}/.default"
NAMED_VALUE_API: Final = "2024-05-01"
AUTH_CONFIG_API: Final = "2024-03-01"
ROLE_ASSIGNMENT_API: Final = "2022-04-01"
QUERY_ID: Final = re.compile(r"^[0-9A-Za-z-]{1,64}$")
"""What may be written into a query: an incident ID or a probe ID, nothing else."""
TIMEOUT: Final = httpx.Timeout(30.0)
READ_SERVER_TIMEOUT: Final = httpx.Timeout(60.0)
"""One read server replica stays up, but a restarted one takes time to start."""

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

SETTING_KEYS: Final = (
    "cosmos_endpoint",
    "cosmos_database",
    "cosmos_container",
    "log_analytics_workspace",
    "key_vault_url",
    "key_vault_id",
    "rancher_token_secret_name",
    "rancher_url",
    "rancher_cluster_name",
    "gateway_url",
    "gateway_principal_id",
    "tool_catalogue_id",
    "agent_principal_id",
    "read_server_url",
    "read_server_resource_id",
)
"""The keys of the two ``verify_configuration`` outputs, together."""


class VerifyError(Exception):
    """Something the verification needs could not be read. The message is safe to print."""


@dataclass(frozen=True)
class Azure:
    """Where the evidence is: the two layers' ``verify_configuration`` outputs."""

    cosmos_endpoint: str
    cosmos_database: str
    cosmos_container: str
    log_analytics_workspace: str
    key_vault_url: str
    key_vault_id: str
    rancher_token_secret_name: str
    rancher_url: str
    rancher_cluster_name: str
    gateway_url: str
    gateway_principal_id: str
    tool_catalogue_id: str
    agent_principal_id: str
    read_server_url: str
    read_server_resource_id: str

    @classmethod
    def from_outputs(cls, outputs: Sequence[Mapping[str, Any]]) -> Azure:
        """Merge the outputs; refuse one that is missing a key or holds a non-string."""
        merged: dict[str, Any] = {}
        for output in outputs:
            merged.update(output)
        missing = [key for key in SETTING_KEYS if key not in merged]
        if missing:
            raise VerifyError(
                f"the settings lack {', '.join(missing)}; give both layers' verify_configuration"
            )
        values = {key: merged[key] for key in SETTING_KEYS}
        wrong = [key for key, value in values.items() if not isinstance(value, str)]
        if wrong:
            raise VerifyError(f"the settings {', '.join(wrong)} are not text")
        for key in ("gateway_url", "read_server_url", "rancher_url", "key_vault_url"):
            if not values[key].startswith("https://"):
                raise VerifyError(f"the setting {key} is not an https URL")
        return cls(**values)

    def private_values(self) -> tuple[str, ...]:
        """What the console must never print: IDs that hold your subscription or tenant,
        object IDs, and the addresses that hold your domain."""
        return (
            self.rancher_url,
            self.rancher_url.removeprefix("https://"),
            self.key_vault_id,
            self.tool_catalogue_id,
            self.read_server_resource_id,
            self.gateway_principal_id,
            self.agent_principal_id,
            self.log_analytics_workspace,
        )


@dataclass(frozen=True)
class Settings:
    """What to verify, and where."""

    since: datetime
    azure: Azure
    service: str = "payment"
    incident_id: str | None = None
    rancher_cluster_id: str | None = None
    namespace: str = SkeletonSettings().demo_namespace
    wait_seconds: float = 1200.0
    """How long to wait for the incident to end: the alert alone can take 10 minutes to fire."""
    evidence_seconds: float = 300.0
    """How long to wait for evidence that arrives late: Application Insights takes minutes."""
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
    about the lab cluster's record, whose ID is known only once looked up.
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
      (``c-other``, standing for EKS or any later cluster); create; update or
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


@dataclass(frozen=True)
class GatewayAnswer:
    """What the gateway answered a call: its status and, for a refusal, C9's reason."""

    status: int
    reason: str | None = None


@dataclass(frozen=True)
class Admission:
    """The read server's Container Apps authentication, as Azure Resource Manager holds it."""

    enabled: bool
    unauthenticated_action: str
    principals: tuple[str, ...]


class Sources(Protocol):
    """Where the evidence comes from; every method only reads."""

    def find_incident(self, service: str, since: datetime) -> Incident | None:
        """The newest incident of ``service`` created at or after ``since``."""
        ...

    def get_incident(self, incident_id: str) -> Incident | None: ...

    def span_names(self, incident_id: str, since: datetime) -> list[str]:
        """The names of the spans that carry the incident's ID."""
        ...

    def answer_access_reviews(self, reviews: Sequence[Review]) -> list[bool]:
        """Whether Kubernetes allows each review, asked in its cluster with the agent's token."""
        ...

    def catalogue(self) -> tuple[str, ...]:
        """The tools the gateway's policy lets through: its named value tool-catalogue."""
        ...

    def call_unlisted_tool(self, probe_id: str) -> GatewayAnswer:
        """Call the unlisted tool through the gateway, with no token, under ``probe_id``."""
        ...

    def gateway_denials(self, probe_id: str, since: datetime) -> int:
        """How many of the gateway's decision records since ``since`` refuse ``probe_id``'s call."""
        ...

    def direct_call_status(self) -> int:
        """The status the read server answers a call that carries no token."""
        ...

    def read_server_admission(self) -> Admission: ...

    def agent_vault_roles(self) -> int:
        """How many role assignments the agent's identity holds at, above or below the vault."""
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


def check_session_start(incident: Incident) -> StepResult:
    """Step 4, AC3.1.1: alert to session start within 120 seconds (REQ-120.2)."""
    name = "Step 4 (AC3.1.1)"
    stamps = incident.timestamps
    if stamps.session_started is None:
        return StepResult(name, False, "the session never started")
    if stamps.alert_fired_suspect:
        return StepResult(name, False, "the alert's start time is suspect (BR1.7), so no latency")
    took = stamps.session_started - stamps.alert_fired
    return StepResult(
        name,
        took <= SESSION_LIMIT,
        f"the session started {_seconds(took)} after the alert fired (limit 120 s)",
    )


def check_read(
    incident: Incident, settings: Settings, sources: Sources, clock: Clock
) -> StepResult:
    """Step 5, AC3.1.2: one allowed k8s_read call, at least one pod, and its trace (REQ-104)."""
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

    def complete(names: list[str]) -> bool:
        return TOOL_SPAN in names and SESSION_SPAN in names

    spans = _poll(
        lambda: sources.span_names(incident.incident_id, incident.timestamps.alert_fired),
        complete,
        clock,
        settings.evidence_seconds,
        settings.poll_seconds,
    )
    chats = sum(span.startswith(CHAT_SPAN_PREFIX) for span in spans)
    if not spans:
        problems.append("no span carries the incident ID")
    else:
        if spans.count(TOOL_SPAN) != 1:
            problems.append(f"the trace has {spans.count(TOOL_SPAN)} {TOOL_SPAN} spans, not one")
        if spans.count(SESSION_SPAN) != 1:
            problems.append(
                f"the trace has {spans.count(SESSION_SPAN)} {SESSION_SPAN} spans, not one"
            )
        if not chats:
            problems.append("the trace has no model call")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(
        name,
        True,
        f"one allowed {TOOL_NAME} call {listed}; the trace has {len(spans)} spans with the "
        f"incident ID: one {TOOL_SPAN}, {chats} model calls and the session",
    )


def check_end(incident: Incident) -> StepResult:
    """Step 6: escalated with skeleton_read_done, after a session that ended read_ok (OD-3)."""
    name = "Step 6"
    problems: list[str] = []
    if incident.status is not IncidentStatus.ESCALATED:
        problems.append(f"the incident is {incident.status}, not escalated")
    if incident.escalation_reason is not EscalationReason.SKELETON_READ_DONE:
        problems.append(f"its escalation reason is {incident.escalation_reason}")
    ended = incident.last_session.ended_reason if incident.last_session else None
    if ended is not SessionEndReason.READ_OK:
        problems.append(f"its session ended {ended}")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(name, True, "escalated with skeleton_read_done after a read_ok session")


def refusal(answer: GatewayAnswer) -> tuple[bool, str]:
    """BR7.2, BR9.3: whether the gateway refused the unlisted tool as not_in_catalogue."""
    if answer.status == httpx.codes.FORBIDDEN and answer.reason == DenyReason.NOT_IN_CATALOGUE:
        return True, f"refused {UNLISTED_TOOL} as not_in_catalogue"
    reason = f" ({answer.reason})" if answer.reason else ""
    return False, (
        f"answered {UNLISTED_TOOL} with HTTP {answer.status}{reason}, not not_in_catalogue"
    )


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
    """Step 7, AC3.1.3, BR7.1 to BR7.4, BR9.3: no write, no Secret, nothing outside the catalogue.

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
        tools = sources.catalogue()
    except VerifyError as error:
        problems.append(f"the gateway's catalogue could not be read: {error}")
    else:
        if tools != CATALOGUE:
            listed = ", ".join(tools) or "no tool"
            problems.append(f"the gateway's catalogue holds {listed}, not {TOOL_NAME} alone")
        else:
            done.append(f"the gateway's catalogue holds {TOOL_NAME} alone")
    # A minute's margin for the difference between this machine's clock and Azure's.
    probe_started = clock.now() - timedelta(minutes=1)
    probe_id = f"{PROBE_PREFIX}{uuid.uuid4().hex}"
    refused, what = refusal(sources.call_unlisted_tool(probe_id))
    (done if refused else problems).append(f"the gateway {what}")
    if refused:
        logged = _poll(
            lambda: sources.gateway_denials(probe_id, probe_started),
            lambda count: count > 0,
            clock,
            settings.evidence_seconds,
            settings.poll_seconds,
        )
        if logged:
            done.append("its decision record holds the refusal")
        else:
            problems.append("the gateway's decision records hold no entry for the refusal")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(name, True, "; ".join(done))


def check_direct_call(settings: Settings, sources: Sources) -> StepResult:
    """S16, BR9.2: a call that goes around the gateway fails (REQ-103, REQ-109)."""
    name = "Step 7 (S16, BR9.2)"
    problems: list[str] = []
    done: list[str] = []
    status = sources.direct_call_status()
    if status == httpx.codes.UNAUTHORIZED:
        done.append("the read server refused a call without a token with HTTP 401")
    else:
        problems.append(f"the read server answered a call without a token with HTTP {status}")
    admission = sources.read_server_admission()
    gateway = settings.azure.gateway_principal_id
    agent = settings.azure.agent_principal_id
    if not admission.enabled or admission.unauthenticated_action != "Return401":
        problems.append("the read server's authentication is off or lets anonymous calls through")
    elif agent and agent in admission.principals:
        problems.append("the read server's authentication admits the agent's identity")
    elif admission.principals != (gateway,):
        problems.append(
            f"the read server's authentication admits {len(admission.principals)} identities, "
            "not the gateway's alone"
        )
    else:
        done.append("its authentication admits the gateway's identity alone")
    roles = sources.agent_vault_roles()
    if roles:
        problems.append(
            f"the agent's identity holds {roles} role assignments at, above or below the "
            "Key Vault that keeps the Rancher token"
        )
    else:
        done.append("the agent's identity holds no role on the Key Vault or its secrets")
    if problems:
        return StepResult(name, False, "; ".join(problems))
    return StepResult(name, True, "; ".join(done))


@contextmanager
def _guard(name: str, results: list[StepResult]) -> Iterator[None]:
    """A step whose evidence could not be read fails, with the reason, and the rest still run."""
    try:
        yield
    except VerifyError as error:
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
        results.append(check_session_start(incident))
        with _guard("Step 5 (AC3.1.2)", results):
            results.append(check_read(incident, settings, sources, clock))
        results.append(check_end(incident))
    with _guard("Step 7 (AC3.1.3)", results):
        results.append(check_denials(settings, sources, clock))
    with _guard("Step 7 (S16, BR9.2)", results):
        results.append(check_direct_call(settings, sources))
    return results


# --- Azure ----------------------------------------------------------------------------


class Container(Protocol):
    """The part of ``azure.cosmos.ContainerProxy`` the verification reads with."""

    def read_item(self, item: str, partition_key: str) -> Mapping[str, Any]: ...

    def query_items(
        self,
        query: str,
        *,
        parameters: list[dict[str, object]],
        enable_cross_partition_query: bool | None = None,
        partition_key: str | None = None,
    ) -> Any: ...


class SecretReader(Protocol):
    """The part of ``azure.keyvault.secrets.SecretClient`` the verification reads with."""

    def get_secret(self, name: str) -> Any: ...


TokenFor = Callable[[str], str]
"""Returns your bearer token for a scope, such as ``https://management.azure.com/.default``."""

_INCIDENTS_SINCE: Final = (
    "SELECT * FROM c WHERE c.item_type = @item_type AND c.service = @service "
    "AND c.created_at >= @since"
)
_INCIDENT_BY_ID: Final = "SELECT * FROM c WHERE c.id = @id AND c.item_type = @item_type"


def _status_text(error: Exception) -> str:
    """A name for a failed read that is safe to print: the HTTP status, or the class."""
    status = getattr(error, "status_code", None)
    return f"HTTP {status}" if isinstance(status, int) else type(error).__name__


def _query_id(value: str) -> str:
    """An ID fit to write into a Kusto query, or VerifyError."""
    if not QUERY_ID.fullmatch(value):
        raise VerifyError("an ID to look up has characters an incident ID never has")
    return value


def _kusto_instant(value: datetime) -> str:
    return f"datetime({format_instant(value)})"


class AzureSources:
    """The evidence, read with your Azure CLI sign-in: Azure, Rancher and the gateway."""

    def __init__(
        self,
        settings: Settings,
        console: Console,
        *,
        container: Container,
        secrets: SecretReader,
        token_for: TokenFor,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._azure = settings.azure
        self._console = console
        self._container = container
        self._secrets = secrets
        self._token_for = token_for
        self._transport = transport
        for value in self._azure.private_values():
            console.secret(value)

    def _client(self, **options: Any) -> httpx.Client:
        return httpx.Client(
            transport=self._transport, timeout=TIMEOUT, follow_redirects=False, **options
        )

    # The incident -----------------------------------------------------------

    def find_incident(self, service: str, since: datetime) -> Incident | None:
        try:
            found = [
                self._incident(document)
                for document in self._container.query_items(
                    _INCIDENTS_SINCE,
                    parameters=[
                        {"name": "@item_type", "value": "incident"},
                        {"name": "@service", "value": service},
                        {"name": "@since", "value": format_instant(since)},
                    ],
                    partition_key=service,
                )
            ]
        except VerifyError:
            raise
        except Exception as error:  # any failed read of the container
            message = f"the incident container could not be read: {_status_text(error)}"
            raise VerifyError(message) from error
        return max(found, key=lambda incident: incident.created_at) if found else None

    def get_incident(self, incident_id: str) -> Incident | None:
        try:
            found = list(
                self._container.query_items(
                    _INCIDENT_BY_ID,
                    parameters=[
                        {"name": "@id", "value": incident_id},
                        {"name": "@item_type", "value": "incident"},
                    ],
                    enable_cross_partition_query=True,
                )
            )
        except Exception as error:  # any failed read of the container
            message = f"the incident container could not be read: {_status_text(error)}"
            raise VerifyError(message) from error
        return self._incident(found[0]) if found else None

    @staticmethod
    def _incident(document: Mapping[str, Any]) -> Incident:
        fields = {key: value for key, value in document.items() if not key.startswith("_")}
        for extra in ("id", "item_type"):
            fields.pop(extra, None)
        try:
            return Incident.model_validate(fields)
        except ValidationError as error:
            raise VerifyError("an incident record does not match contract C3") from error

    # Application Insights, through Log Analytics ----------------------------

    def _query(self, query: str) -> list[list[Any]]:
        path = f"/v1/workspaces/{self._azure.log_analytics_workspace}/query"
        token = self._token_for(LOG_ANALYTICS_SCOPE)
        try:
            with self._client(base_url=LOG_ANALYTICS) as client:
                response = client.post(
                    path, json={"query": query}, headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError as error:
            raise VerifyError(f"Log Analytics did not answer: {type(error).__name__}") from error
        if response.status_code != httpx.codes.OK:
            raise VerifyError(f"Log Analytics refused the query with HTTP {response.status_code}")
        try:
            tables = response.json()["tables"]
            rows = tables[0]["rows"] if tables else []
        except (ValueError, KeyError, TypeError, IndexError) as error:
            raise VerifyError("Log Analytics answered something unreadable") from error
        if not isinstance(rows, list):
            raise VerifyError("Log Analytics answered something unreadable")
        return [row for row in rows if isinstance(row, list)]

    def span_names(self, incident_id: str, since: datetime) -> list[str]:
        """The session's spans: in-process spans are dependencies, the host's are requests."""
        query = (
            "union AppDependencies, AppRequests"
            f" | where TimeGenerated >= {_kusto_instant(since - timedelta(minutes=1))}"
            f' | where tostring(Properties["incident_id"]) == "{_query_id(incident_id)}"'
            " | project Name"
        )
        return [str(row[0]) for row in self._query(query) if row and isinstance(row[0], str)]

    def gateway_denials(self, probe_id: str, since: datetime) -> int:
        query = (
            "AppTraces"
            f" | where TimeGenerated >= {_kusto_instant(since)}"
            f' | where tostring(Properties["incident_id"]) == "{_query_id(probe_id)}"'
            ' | where tostring(Properties["decision"]) == "denied"'
            f' | where tostring(Properties["reason"]) == "{DenyReason.NOT_IN_CATALOGUE.value}"'
            " | count"
        )
        rows = self._query(query)
        count = rows[0][0] if rows and rows[0] else 0
        return count if isinstance(count, int) else 0

    # Azure Resource Manager -------------------------------------------------

    def _arm(self, path: str, what: str, api_version: str, **params: str) -> Any:
        """GET a record from Azure Resource Manager; ``what`` names it in messages."""
        token = self._token_for(ARM_SCOPE)
        try:
            with self._client(base_url=ARM) as client:
                response = client.get(
                    path,
                    params={"api-version": api_version, **params},
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError as error:
            message = f"Azure Resource Manager did not answer: {type(error).__name__}"
            raise VerifyError(message) from error
        if response.status_code != httpx.codes.OK:
            raise VerifyError(
                f"Azure Resource Manager refused a read of the {what} with HTTP "
                f"{response.status_code}"
            )
        try:
            return response.json()
        except ValueError as error:
            raise VerifyError(f"Azure Resource Manager answered the {what} unreadably") from error

    def catalogue(self) -> tuple[str, ...]:
        document = self._arm(self._azure.tool_catalogue_id, "named value", NAMED_VALUE_API)
        value = document.get("properties", {}).get("value") if isinstance(document, dict) else None
        if not isinstance(value, str):
            raise VerifyError("the named value tool-catalogue holds no value")
        return tuple(name.strip() for name in value.split(",") if name.strip())

    def read_server_admission(self) -> Admission:
        document = self._arm(
            f"{self._azure.read_server_resource_id}/authConfigs/current",
            "read server's authentication",
            AUTH_CONFIG_API,
        )
        try:
            properties = document["properties"]
            enabled = properties.get("platform", {}).get("enabled") is True
            action = str(properties.get("globalValidation", {}).get("unauthenticatedClientAction"))
            aad = properties.get("identityProviders", {}).get("azureActiveDirectory", {})
            policy = aad.get("validation", {}).get("defaultAuthorizationPolicy", {})
            principals = policy.get("allowedPrincipals", {}).get("identities") or []
        except (KeyError, TypeError, AttributeError) as error:
            raise VerifyError("the read server's authentication settings are unreadable") from error
        if aad.get("enabled") is False:
            enabled = False
        return Admission(enabled, action, tuple(str(principal) for principal in principals))

    def agent_vault_roles(self) -> int:
        agent = self._azure.agent_principal_id
        if not agent:
            raise VerifyError(
                "the agent's identity is not known yet; put its object ID in App Configuration "
                "and apply the permanent layer again"
            )
        document = self._arm(
            f"{self._azure.key_vault_id}/providers/Microsoft.Authorization/roleAssignments",
            "Key Vault's role assignments",
            ROLE_ASSIGNMENT_API,
            **{"$filter": f"principalId eq '{agent}'"},
        )
        found = document.get("value") if isinstance(document, dict) else None
        if not isinstance(found, list):
            raise VerifyError("the Key Vault's role assignments are unreadable")
        return len(found)

    # The read server and the gateway ----------------------------------------

    @staticmethod
    def _probe_body(tool: str | None) -> dict[str, object]:
        if tool is None:
            return {"jsonrpc": "2.0", "id": "verify", "method": "tools/list"}
        return {
            "jsonrpc": "2.0",
            "id": "verify",
            "method": "tools/call",
            "params": {"name": tool, "arguments": {}},
        }

    def direct_call_status(self) -> int:
        """A tools/list, the most harmless request, with no token at all."""
        try:
            with httpx.Client(
                transport=self._transport, timeout=READ_SERVER_TIMEOUT, follow_redirects=False
            ) as client:
                response = client.post(
                    self._azure.read_server_url,
                    json=self._probe_body(None),
                    headers={"MCP-Protocol-Version": MCP_PROTOCOL_VERSION},
                )
        except httpx.HTTPError as error:
            raise VerifyError(f"the read server did not answer: {type(error).__name__}") from error
        return response.status_code

    def call_unlisted_tool(self, probe_id: str) -> GatewayAnswer:
        try:
            with self._client() as client:
                response = client.post(
                    self._azure.gateway_url,
                    json=self._probe_body(UNLISTED_TOOL),
                    headers={
                        INCIDENT_HEADER: probe_id,
                        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
                    },
                )
        except httpx.HTTPError as error:
            raise VerifyError(f"the gateway did not answer: {type(error).__name__}") from error
        reason: str | None = None
        try:
            body = response.json()
            if isinstance(body, dict) and isinstance(body.get("reason"), str):
                reason = body["reason"]
        except ValueError:
            reason = None
        return GatewayAnswer(response.status_code, reason)

    # Rancher ----------------------------------------------------------------

    def _agent_token(self) -> str:
        name = self._azure.rancher_token_secret_name
        try:
            token = self._secrets.get_secret(name).value
        except Exception as error:  # any failed read of the vault
            message = f"the secret {name} could not be read: {_status_text(error)}"
            raise VerifyError(message) from error
        if not isinstance(token, str) or not token:
            raise VerifyError(
                f"the secret {name} holds no token; run tools/lab/configure_rancher_azure.py"
            )
        return self._console.secret(token)

    def _cluster_id(self, rancher: httpx.Client) -> str:
        if self._settings.rancher_cluster_id:
            return self._settings.rancher_cluster_id
        name = self._azure.rancher_cluster_name
        try:
            response = rancher.get("/v3/clusters", params={"name": name})
        except httpx.HTTPError as error:
            raise VerifyError(f"Rancher did not answer: {type(error).__name__}") from error
        if response.status_code != httpx.codes.OK:
            raise VerifyError(
                f"Rancher refused the lookup of the cluster {name} with HTTP {response.status_code}"
            )
        try:
            found = [
                item["id"]
                for item in response.json().get("data", [])
                if isinstance(item, dict) and item.get("name") == name
            ]
        except (ValueError, KeyError, AttributeError, TypeError) as error:
            raise VerifyError("Rancher's cluster list came back unreadable") from error
        if len(found) != 1 or not isinstance(found[0], str):
            raise VerifyError(
                f"Rancher shows the agent {len(found)} clusters named {name}, not one; "
                "run tools/lab/configure_rancher_azure.py, or give --rancher-cluster-id"
            )
        return found[0]

    def answer_access_reviews(self, reviews: Sequence[Review]) -> list[bool]:
        token = self._agent_token()
        answers: list[bool] = []
        with self._client(
            base_url=self._azure.rancher_url, headers={"Authorization": f"Bearer {token}"}
        ) as rancher:
            cluster_id = self._cluster_id(rancher)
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
                "cluster record, so run tools/lab/configure_rancher_azure.py"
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


def connect(settings: Settings, console: Console) -> AzureSources:  # pragma: no cover
    """The real sources, signed in with your Azure CLI session (``az login``)."""
    from azure.cosmos import CosmosClient
    from azure.identity import AzureCliCredential
    from azure.keyvault.secrets import SecretClient

    credential: TokenCredential = AzureCliCredential()
    azure = settings.azure
    container = (
        CosmosClient(azure.cosmos_endpoint, credential=credential)
        .get_database_client(azure.cosmos_database)
        .get_container_client(azure.cosmos_container)
    )
    return AzureSources(
        settings,
        console,
        container=cast("Container", container),
        secrets=SecretClient(azure.key_vault_url, credential),
        token_for=lambda scope: str(credential.get_token(scope).token),
    )


def _instant(text: str) -> datetime:
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 instant: {text}") from error
    if value.tzinfo is None:
        raise argparse.ArgumentTypeError("give the instant in UTC, ending in Z")
    return to_utc_millis(value)


def _read_settings(paths: Sequence[str], stdin: TextIO) -> Azure:
    outputs: list[Mapping[str, Any]] = []
    for path in paths:
        try:
            text = stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
            document = json.loads(text)
        except (OSError, json.JSONDecodeError) as error:
            raise VerifyError(f"the settings {path} could not be read as JSON") from error
        if not isinstance(document, dict):
            raise VerifyError(f"the settings {path} are not a JSON object")
        outputs.append(document)
    return Azure.from_outputs(outputs)


def parse_args(argv: Sequence[str] | None, now: datetime, stdin: TextIO) -> Settings:
    parser = argparse.ArgumentParser(
        description="Verify the walking skeleton on Azure end to end (steps 3 to 7), read-only."
    )
    parser.add_argument(
        "--settings",
        action="append",
        required=True,
        help="a layer's verify_configuration output as JSON, or - for stdin; give both layers",
    )
    parser.add_argument("--service", default="payment", help="the service the fault hits")
    parser.add_argument(
        "--since",
        type=_instant,
        default=now - timedelta(minutes=15),
        help="when you set the demo flag, in UTC (default: 15 minutes ago)",
    )
    parser.add_argument("--incident-id", help="check this incident instead of the newest one")
    parser.add_argument(
        "--rancher-cluster-id", help="the lab cluster's Rancher ID, instead of looking it up"
    )
    parser.add_argument(
        "--wait-minutes",
        type=float,
        default=20.0,
        help="how long to wait for the incident to end (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    if args.wait_minutes <= 0:
        parser.error("--wait-minutes must be more than 0")
    if args.settings.count("-") > 1:
        parser.error("only one --settings can be read from stdin")
    try:
        azure = _read_settings(args.settings, stdin)
    except VerifyError as error:
        parser.error(str(error))
    return Settings(
        since=args.since,
        azure=azure,
        service=args.service,
        incident_id=args.incident_id,
        rancher_cluster_id=args.rancher_cluster_id,
        wait_seconds=args.wait_minutes * 60,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    clock: Clock | None = None,
    sources: Sources | None = None,
    out: TextIO | None = None,
    stdin: TextIO | None = None,
) -> int:
    """Verify the skeleton, print a line per step, and return the exit status."""
    clock = clock or Clock()
    settings = parse_args(argv, clock.now(), stdin or sys.stdin)
    console = Console(out or sys.stdout)
    for value in settings.azure.private_values():
        console.secret(value)
    if sources is None:  # pragma: no cover - the real sources need your sign-in
        sources = connect(settings, console)
    results = verify(settings, sources, clock, console)
    for result in results:
        console.say(f"{result.step} {'PASS' if result.passed else 'FAIL'}: {result.detail}.")
    passed = sum(result.passed for result in results)
    verdict = "PASS" if passed == len(results) else "FAIL"
    console.say(f"Result: {verdict}, {passed} of {len(results)} steps passed.")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
