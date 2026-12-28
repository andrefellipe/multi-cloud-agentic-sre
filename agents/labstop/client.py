"""The stop job's one client of Azure (security design LSD-10, reliability design LRD-3).

:class:`LabStopClient` has exactly ten operations, and the job reaches Azure only
through them. Each SDK call, and the right or data role it needs:

- ``list_groups``: ``resource_groups.list``; ``resourceGroups/read``.
- ``list_group_resources``: ``resources.list_by_resource_group``;
  ``resourceGroups/resources/read``.
- ``read_cluster``: ``managed_clusters.get``; ``managedClusters/read``.
- ``read_host``: ``virtual_machines.instance_view``; ``virtualMachines/instanceView/read``.
- ``stop_cluster``: ``managed_clusters.begin_stop``; ``managedClusters/stop/action``.
- ``deallocate_host``: ``virtual_machines.begin_deallocate``;
  ``virtualMachines/deallocate/action``.
- ``read_lease``: ``read_item`` on ``lab-lease``; ``lab-lease-reader``.
- ``count_open_sessions``: a count with ``query_items`` on ``incidents``; u1's
  ``ledger-reader``.
- ``create_run_record``: ``create_item`` on ``lab-stop-runs``; ``lab-run-writer``.
- ``read_newest_run_record``: a ``TOP 1`` ``query_items`` on ``lab-stop-runs``;
  ``lab-run-writer``.

The role is the control (LSD-2); this client is the second line, so a bug cannot
even try anything else. The two stop requests are sent once, with Azure's own
operation left unpolled (``polling=False``): the run confirms them by reading the
power states (LRD-2).

**Retries (LRD-3).** Every operation goes through :class:`Calls`: at most the
policy's attempts (3), the first included, and only after HTTP 429, a 5xx
status, a dropped connection or a timeout. The wait before a retry is jittered,
from the policy's base (1 s) up to a ceiling that doubles with each retry and
never passes its cap (8 s). A ``Retry-After`` the service sends is honoured when
it ends before the deadline. No attempt starts at or after the deadline: the
call then raises :class:`DeadlineReachedError`. Every other answer fails at once:
401 and 403 are :class:`RefusedError`, 404 is :class:`AbsentError`, 409 is
:class:`ConflictError`.

**The clients underneath** retry nothing themselves: the Resource Manager
clients have ``retry_total=0``, and each request is limited to the job's call
timeout (10 s) for its connection and for each read. The Cosmos DB client has no
connection retry, and its throttling retry, which cannot be switched off, is at
its minimum: one, waiting at most 1 s, as u1's ledger has it (``agents/azure.py``).

**Errors** keep Azure's error code and the HTTP status for the tests, and never
an SDK message, which carries request addresses with the subscription in them
(LSD-7). The run turns them into its own codes.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast

from azure.core.exceptions import (
    AzureError,
    HttpResponseError,
    ServiceRequestError,
    ServiceResponseError,
)
from azure.cosmos import CosmosClient, DatabaseProxy
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.containerservice import ContainerServiceClient
from azure.mgmt.resource.resources import ResourceManagementClient
from pydantic import ValidationError

from agents.contracts.common import format_instant
from agents.contracts.lab_operations import JobSettings, RetryPolicy
from agents.contracts.settings import require_setting
from agents.labstop.model import (
    LEASE_ID,
    POWER_STATE_PREFIX,
    CarriedState,
    ComputeResource,
    LabResource,
    LeaseDocument,
)

if TYPE_CHECKING:
    from azure.core.credentials import TokenCredential

OPERATIONS: Final = (
    "list_groups",
    "list_group_resources",
    "read_cluster",
    "read_host",
    "stop_cluster",
    "deallocate_host",
    "read_lease",
    "count_open_sessions",
    "create_run_record",
    "read_newest_run_record",
)
"""LSD-10's operations, the only public methods of :class:`LabStopClient`."""

SDK_CALLS: Final = frozenset(
    {
        "list",
        "list_by_resource_group",
        "get",
        "instance_view",
        "begin_stop",
        "begin_deallocate",
        "read_item",
        "query_items",
        "create_item",
    }
)
"""The only SDK operations the job's modules call."""

DEFAULT_DATABASE: Final = "sre"
DEFAULT_INCIDENTS: Final = "incidents"
DEFAULT_LEASE: Final = "lab-lease"
DEFAULT_RUNS: Final = "lab-stop-runs"

INCIDENT_ITEM: Final = "incident"
INVESTIGATING: Final = "investigating"

OPEN_SESSIONS_QUERY: Final = (
    "SELECT VALUE COUNT(1) FROM c WHERE c.item_type = @item_type"
    " AND c.status = @status AND c.timestamps.session_started >= @cutoff"
)
"""The ledger's open sessions (BR3.2): a number, never an incident's ID or text."""

NEWEST_RECORD_QUERY: Final = (
    "SELECT TOP 1 c.runAt, c.nightlyDue, c.nightlyDueSince, c.nightlyRaisedFor,"
    " c.labLastRunningAt FROM c WHERE IS_DEFINED(c.nightlyRaisedFor) ORDER BY c.runAt DESC"
)
"""The newest record that carries the job's state (LSC-4). One whose run could not read
the records before it carries none, and is passed over."""

_RETRY_AFTER_HEADERS: Final = (
    ("retry-after-ms", 0.001),
    ("x-ms-retry-after-ms", 0.001),
    ("retry-after", 1.0),
)


class LabCallError(Exception):
    """A call of the job's client that did not succeed. Its text is a code, never an SDK message."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code if status is None else f"{code} ({status})")
        self.code = code
        self.status = status


class RefusedError(LabCallError):
    """Azure refused the call: 401 or 403. A refused read is not an absent resource."""


class AbsentError(LabCallError):
    """What the call names does not exist: 404."""


class ConflictError(LabCallError):
    """409: for a stop, one is already under way (LRD-2)."""


class CallFailedError(LabCallError):
    """Any other failure, or a transient one that lasted through every attempt."""


class DeadlineReachedError(LabCallError):
    """No attempt could start before the deadline (LRD-3, LPD-5)."""

    def __init__(self) -> None:
        super().__init__("deadline-reached")


class UnreadableError(LabCallError):
    """A document the job read but cannot judge, such as a lease in a shape it does not know."""

    def __init__(self) -> None:
        super().__init__("invalid-document")


def _azure_code(error: AzureError) -> str:
    """Azure's error code, such as ``AuthorizationFailed``, or the error's class name."""
    found = getattr(getattr(error, "error", None), "code", None)
    if isinstance(found, str) and found and found.isascii() and len(found) <= 100:
        return found
    return type(error).__name__


def _status(error: AzureError) -> int | None:
    status = getattr(error, "status_code", None)
    return status if isinstance(status, int) else None


def is_transient(error: AzureError) -> bool:
    """HTTP 429, a 5xx status, a dropped connection or a timeout (LRD-3)."""
    if isinstance(error, ServiceRequestError | ServiceResponseError):
        return True
    if type(error).__name__ == "CosmosClientTimeoutError":
        return True
    status = _status(error)
    return (
        isinstance(error, HttpResponseError)
        and status is not None
        and (status == 429 or status >= 500)
    )


def retry_after(error: AzureError) -> float | None:
    """The seconds the service asked to wait, when it said so in seconds or milliseconds."""
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    if not isinstance(headers, Mapping):
        return None
    lowered = {str(name).lower(): value for name, value in headers.items()}
    for name, unit in _RETRY_AFTER_HEADERS:
        value = lowered.get(name)
        if value is None:
            continue
        try:
            seconds = float(value) * unit
        except (TypeError, ValueError):
            return None
        return seconds if seconds >= 0 else None
    return None


def as_call_error(error: AzureError) -> LabCallError:
    """The job's error for an Azure error that is not tried again."""
    status = _status(error)
    code = _azure_code(error)
    if status in (401, 403):
        return RefusedError(code, status)
    if status == 404:
        return AbsentError(code, status)
    if status == 409:
        return ConflictError(code, status)
    return CallFailedError(code, status)


@dataclass
class Calls:
    """LRD-3's retries around one call, on a clock that tests can replace."""

    policy: RetryPolicy
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    uniform: Callable[[float, float], float] = field(
        default_factory=lambda: random.SystemRandom().uniform
    )

    def wait_before(self, retry: int) -> float:
        """The jittered wait before retry ``retry`` (1, 2...): base to base x 2**retry, capped."""
        base = float(self.policy.backoff_base_seconds)
        ceiling = min(float(self.policy.backoff_max_seconds), base * 2**retry)
        return self.uniform(base, ceiling)

    def call[T](self, operation: Callable[[], T], *, deadline: float) -> T:
        """Run ``operation``, trying it again as LRD-3 allows, never starting after ``deadline``."""
        attempt = 1
        while True:
            if self.monotonic() >= deadline:
                raise DeadlineReachedError
            try:
                return operation()
            except AzureError as error:
                if not is_transient(error):
                    raise as_call_error(error) from None
                if attempt >= self.policy.attempts:
                    raise CallFailedError(_azure_code(error), _status(error)) from None
                asked = retry_after(error)
                wait = self.wait_before(attempt)
                if asked is not None and self.monotonic() + asked < deadline:
                    wait = asked
                if self.monotonic() + wait >= deadline:
                    raise DeadlineReachedError from None
                self.sleep(wait)
                attempt += 1


class _Named(Protocol):
    @property
    def name(self) -> str | None: ...


class _GenericResource(_Named, Protocol):
    @property
    def type(self) -> str | None: ...


class ResourceGroupsApi(Protocol):
    """The part of ``ResourceManagementClient.resource_groups`` the job uses."""

    def list(self) -> Iterable[_Named]: ...


class ResourcesApi(Protocol):
    """The part of ``ResourceManagementClient.resources`` the job uses."""

    def list_by_resource_group(self, resource_group_name: str) -> Iterable[_GenericResource]: ...


class ManagedClustersApi(Protocol):
    """The part of ``ContainerServiceClient.managed_clusters`` the job uses."""

    def get(self, resource_group_name: str, resource_name: str) -> Any: ...

    def begin_stop(self, resource_group_name: str, resource_name: str, *, polling: bool) -> Any: ...


class VirtualMachinesApi(Protocol):
    """The part of ``ComputeManagementClient.virtual_machines`` the job uses."""

    def instance_view(self, resource_group_name: str, vm_name: str) -> Any: ...

    def begin_deallocate(self, resource_group_name: str, vm_name: str, *, polling: bool) -> Any: ...


class ContainerApi(Protocol):
    """The part of ``azure.cosmos.ContainerProxy`` the job uses."""

    def read_item(self, item: str, partition_key: str) -> Mapping[str, Any]: ...

    def query_items(
        self,
        query: str,
        *,
        parameters: list[dict[str, Any]],
        enable_cross_partition_query: bool,
    ) -> Iterable[Any]: ...

    def create_item(self, body: dict[str, Any]) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class Containers:
    """The three Cosmos DB containers, each opened at its first use (see :func:`connect`)."""

    incidents: Callable[[], ContainerApi]
    lease: Callable[[], ContainerApi]
    runs: Callable[[], ContainerApi]


StopAnswer = Literal["asked", "under-way"]
"""``under-way`` when Azure answered 409, a stop already in progress: it counts as asked."""


def _cluster_power_code(cluster: Any) -> str | None:
    properties = getattr(cluster, "properties", None)
    power_state = getattr(properties, "power_state", None)
    code = getattr(power_state, "code", None)
    return None if code is None else str(code)


def _host_power_code(view: Any) -> str | None:
    for status in getattr(view, "statuses", None) or ():
        code = getattr(status, "code", None)
        if isinstance(code, str) and code.startswith(POWER_STATE_PREFIX):
            return code
    return None


class LabStopClient:
    """The job's ten operations on Azure (LSD-10), each with LRD-3's retries."""

    def __init__(
        self,
        *,
        settings: JobSettings,
        resource_groups: ResourceGroupsApi,
        resources: ResourcesApi,
        managed_clusters: ManagedClustersApi,
        virtual_machines: VirtualMachinesApi,
        containers: Containers,
        calls: Calls,
    ) -> None:
        self._lab = settings.lab
        self._resource_groups = resource_groups
        self._resources = resources
        self._clusters = managed_clusters
        self._machines = virtual_machines
        self._containers = containers
        self._calls = calls

    def list_groups(self, *, deadline: float) -> frozenset[str]:
        """The names of the subscription's resource groups, folded to lower case."""
        return self._calls.call(
            lambda: frozenset(
                group.name.casefold() for group in self._resource_groups.list() if group.name
            ),
            deadline=deadline,
        )

    def list_group_resources(self, group: str, *, deadline: float) -> tuple[LabResource, ...]:
        """Each resource of ``group``: its name and type only."""
        return self._calls.call(
            lambda: tuple(
                LabResource(name=found.name, type=found.type, resource_group=group)
                for found in self._resources.list_by_resource_group(group)
                if found.name and found.type
            ),
            deadline=deadline,
        )

    def read_cluster(self, *, deadline: float) -> ComputeResource | None:
        """The cluster and its power state, or None when it does not exist."""
        try:
            cluster = self._calls.call(
                lambda: self._clusters.get(self._lab.groups.env, self._lab.cluster),
                deadline=deadline,
            )
        except AbsentError:
            return None
        return ComputeResource(self._lab.cluster, "aks-cluster", _cluster_power_code(cluster))

    def read_host(self, *, deadline: float) -> ComputeResource | None:
        """The Rancher host and its power state, from its instance view, or None when absent."""
        try:
            view = self._calls.call(
                lambda: self._machines.instance_view(self._lab.groups.env, self._lab.host),
                deadline=deadline,
            )
        except AbsentError:
            return None
        return ComputeResource(self._lab.host, "virtual-machine", _host_power_code(view))

    def stop_cluster(self, *, deadline: float) -> StopAnswer:
        """Ask the cluster to stop, once, without polling Azure's operation (LRD-2)."""
        try:
            self._calls.call(
                lambda: self._clusters.begin_stop(
                    self._lab.groups.env, self._lab.cluster, polling=False
                ),
                deadline=deadline,
            )
        except ConflictError:
            return "under-way"
        return "asked"

    def deallocate_host(self, *, deadline: float) -> StopAnswer:
        """Ask the host to deallocate, once, without polling Azure's operation (LRD-2)."""
        try:
            self._calls.call(
                lambda: self._machines.begin_deallocate(
                    self._lab.groups.env, self._lab.host, polling=False
                ),
                deadline=deadline,
            )
        except ConflictError:
            return "under-way"
        return "asked"

    def read_lease(self, *, deadline: float) -> LeaseDocument | None:
        """The lease document ``lab``, or None when there is none: then nothing holds the lab up.

        A document the job cannot judge raises :class:`UnreadableError`.
        """
        try:
            document = self._calls.call(
                lambda: self._containers.lease().read_item(LEASE_ID, partition_key=LEASE_ID),
                deadline=deadline,
            )
        except AbsentError:
            return None
        try:
            return LeaseDocument.model_validate(dict(document))
        except ValidationError:
            raise UnreadableError from None

    def count_open_sessions(self, *, since: datetime, deadline: float) -> int:
        """How many incidents are investigating with a session started at or after ``since``."""
        parameters: list[dict[str, Any]] = [
            {"name": "@item_type", "value": INCIDENT_ITEM},
            {"name": "@status", "value": INVESTIGATING},
            {"name": "@cutoff", "value": format_instant(since)},
        ]
        counts = self._calls.call(
            lambda: list(
                self._containers.incidents().query_items(
                    OPEN_SESSIONS_QUERY,
                    parameters=parameters,
                    enable_cross_partition_query=True,
                )
            ),
            deadline=deadline,
        )
        if not all(type(count) is int and count >= 0 for count in counts):
            raise UnreadableError
        return sum(counts)

    def create_run_record(self, document: dict[str, Any], *, deadline: float) -> None:
        """Write the run's record. Its ID is the run's start, so a 409 can only be this run's
        own earlier attempt, which reached the container before its answer was lost."""
        try:
            self._calls.call(
                lambda: self._containers.runs().create_item(body=document), deadline=deadline
            )
        except ConflictError:
            return

    def read_newest_run_record(self, *, deadline: float) -> CarriedState | None:
        """The state the newest record carries (LSC-4), or None before the first record."""
        found = self._calls.call(
            lambda: list(
                self._containers.runs().query_items(
                    NEWEST_RECORD_QUERY, parameters=[], enable_cross_partition_query=True
                )
            ),
            deadline=deadline,
        )
        if not found:
            return None
        try:
            return CarriedState.model_validate(found[0])
        except ValidationError:
            raise UnreadableError from None


class Opened[T]:
    """Opens something at its first use, and keeps it for the rest of the run.

    Creating the Cosmos DB client reads the account, which is a call to Azure: done
    here, inside an operation, it fails as that operation, with its retries. A
    failed opening is tried again at the next use.
    """

    def __init__(self, open_it: Callable[[], T]) -> None:
        self._open = open_it
        self._value: T | None = None

    def __call__(self) -> T:
        if self._value is None:
            self._value = self._open()
        return self._value


def connect(
    environ: Mapping[str, str],
    settings: JobSettings,
    credential: TokenCredential,
    *,
    calls: Calls | None = None,
) -> LabStopClient:
    """The job's client, for one run (LPD-6), signed in with ``credential``.

    App settings: ``AZURE_SUBSCRIPTION_ID`` and ``COSMOS_ENDPOINT``; optionally
    ``COSMOS_DATABASE``, ``COSMOS_CONTAINER``, ``LAB_LEASE_CONTAINER`` and
    ``LAB_RUNS_CONTAINER`` (``sre``, ``incidents``, ``lab-lease``, ``lab-stop-runs``).
    Creating the Resource Manager clients makes no call; the Cosmos DB client is
    created at the first operation that needs it.
    """
    subscription = require_setting(environ, "AZURE_SUBSCRIPTION_ID")
    endpoint = require_setting(environ, "COSMOS_ENDPOINT")
    timeout = settings.job.call_timeout_seconds
    limits: dict[str, Any] = {
        "connection_timeout": timeout,
        "read_timeout": timeout,
        "retry_total": 0,
    }
    resource_manager = ResourceManagementClient(credential, subscription, **limits)
    container_service = ContainerServiceClient(credential, subscription, **limits)
    compute = ComputeManagementClient(credential, subscription, **limits)

    def database() -> DatabaseProxy:
        client = CosmosClient(
            endpoint,
            credential,
            connection_timeout=timeout,
            read_timeout=timeout,
            retry_total=0,
            retry_throttle_total=1,
            retry_throttle_backoff_max=1,
        )
        name = environ.get("COSMOS_DATABASE", "").strip() or DEFAULT_DATABASE
        return client.get_database_client(name)

    opened_database = Opened(database)

    def container(setting: str, default: str) -> Opened[ContainerApi]:
        name = environ.get(setting, "").strip() or default
        return Opened(lambda: cast("ContainerApi", opened_database().get_container_client(name)))

    return LabStopClient(
        settings=settings,
        resource_groups=resource_manager.resource_groups,
        resources=resource_manager.resources,
        managed_clusters=container_service.managed_clusters,
        virtual_machines=compute.virtual_machines,
        containers=Containers(
            incidents=container("COSMOS_CONTAINER", DEFAULT_INCIDENTS),
            lease=container("LAB_LEASE_CONTAINER", DEFAULT_LEASE),
            runs=container("LAB_RUNS_CONTAINER", DEFAULT_RUNS),
        ),
        calls=calls or Calls(settings.job.retry),
    )
