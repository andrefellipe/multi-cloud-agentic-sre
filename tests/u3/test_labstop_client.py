"""The stop job's one client of Azure, ``agents/labstop/client.py`` (LSD-10, LRD-3; plan Step 21).

The client has exactly LSD-10's ten operations, and the job's modules call no
other SDK operation. Each call has LRD-3's retries: 3 attempts in all, only after
429, a 5xx status, a dropped connection or a timeout, with a jittered wait of 1
to 8 seconds, and none after the deadline. Underneath, the SDK clients retry
nothing and limit each request to 10 seconds. A refused read stays apart from an
absent resource. Every SDK client here is a fake, or is created without a call.
"""

from __future__ import annotations

import ast
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from azure.core.credentials import AccessToken
from azure.core.exceptions import ServiceResponseTimeoutError
from azure.cosmos import ContainerProxy, CosmosClient, DatabaseProxy
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.containerservice import ContainerServiceClient
from azure.mgmt.resource.resources import ResourceManagementClient

import agents.labstop.client as client_module
from agents.contracts.settings import SettingsError
from agents.labstop.client import (
    NEWEST_RECORD_QUERY,
    OPEN_SESSIONS_QUERY,
    OPERATIONS,
    SDK_CALLS,
    AbsentError,
    CallFailedError,
    Calls,
    ConflictError,
    DeadlineReachedError,
    LabCallError,
    LabStopClient,
    Opened,
    RefusedError,
    UnreadableError,
    connect,
)
from tests.u3.labstop_fakes import (
    REPO_ROOT,
    START,
    Azure,
    FakeClock,
    FakeContainer,
    FakeResourceGroups,
    FakeResources,
    Script,
    cluster,
    cosmos_error,
    dropped,
    group,
    http_error,
    instance_view,
    job_settings,
    resource,
)

DEADLINE = 120.0
JOB_MODULES = (
    *sorted((REPO_ROOT / "agents/labstop").glob("*.py")),
    REPO_ROOT / "agents/functions/labstop/function_app.py",
)
COSMOS_CLIENT_CALLS = frozenset({"get_database_client", "get_container_client"})
"""Opening a database and a container: no call to Azure, and no right of their own."""
SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
ENVIRON = {
    "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
    "COSMOS_ENDPOINT": "https://cosmos-example.documents.invalid:443/",
}


class Credential:
    """Stands in for the managed identity; no test asks it for a token."""

    def get_token(self, *scopes: str, **options: Any) -> AccessToken:
        raise AssertionError("no test signs in")


def sdk_operation_names() -> set[str]:
    """Every public method of the three management clients' operation groups and of the
    Cosmos DB client's classes."""
    names: set[str] = set()
    credential: Any = Credential()
    for sdk_client in (
        ResourceManagementClient(credential, SUBSCRIPTION),
        ContainerServiceClient(credential, SUBSCRIPTION),
        ComputeManagementClient(credential, SUBSCRIPTION),
    ):
        for group_of_operations in vars(sdk_client).values():
            if type(group_of_operations).__name__.endswith("Operations"):
                names |= {name for name in dir(group_of_operations) if not name.startswith("_")}
    for cosmos_class in (CosmosClient, DatabaseProxy, ContainerProxy):
        names |= {name for name in dir(cosmos_class) if not name.startswith("_")}
    return names


def called_attributes(path: Path) -> set[str]:
    """The name of each attribute the module calls: ``begin_stop`` in ``x.begin_stop()``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }


def test_req_152_client_has_exactly_lsd_10_operations() -> None:
    """REQ-131.8, REQ-152.3, LSD-10: list the groups and a group's resources; read the
    cluster and the host's instance view; ask the cluster to stop and the host to
    deallocate; read the lease; count open sessions; create a record and read the newest."""
    public = {name for name in dir(LabStopClient) if not name.startswith("_")}
    assert public == set(OPERATIONS)
    assert len(OPERATIONS) == 10


def test_req_152_job_modules_call_no_other_management_operation() -> None:
    """REQ-131.8, LSD-10: of every operation the SDKs offer, the job's modules call only
    LSD-10's; nothing starts, deletes, changes or registers anything."""
    offered = sdk_operation_names()
    assert {"begin_start", "begin_delete", "begin_create_or_update", "delete_item"} <= offered
    assert offered >= SDK_CALLS
    called: set[str] = set()
    for path in JOB_MODULES:
        called |= called_attributes(path)
    assert called & offered <= SDK_CALLS | COSMOS_CLIENT_CALLS
    assert SDK_CALLS - {"get"} <= called


def test_req_131_reads_return_names_types_and_power_states_only() -> None:
    """REQ-131.10, REQ-103.5: the reads keep names, types and power codes, never an ID;
    group names are folded, as Azure compares them without case."""
    azure = Azure()
    azure.groups = FakeResourceGroups([group("RG-SRE-LAB-ENV"), group("rg-sre-lab"), group("")])
    azure.resources = FakeResources(
        [resource("graf-sre-lab", "Microsoft.Dashboard/grafana"), resource("", "x/y")]
    )
    azure.clusters.get = Script(cluster("Running"))
    azure.machines.instance_view = Script(instance_view("PowerState/deallocated"))
    client = azure.client()

    assert client.list_groups(deadline=DEADLINE) == {"rg-sre-lab-env", "rg-sre-lab"}
    (found,) = client.list_group_resources("rg-sre-lab-env", deadline=DEADLINE)
    assert (found.name, found.type, found.resource_group) == (
        "graf-sre-lab",
        "Microsoft.Dashboard/grafana",
        "rg-sre-lab-env",
    )
    read_cluster = client.read_cluster(deadline=DEADLINE)
    assert read_cluster is not None
    assert (read_cluster.name, read_cluster.kind, read_cluster.power_code) == (
        "aks-sre-lab",
        "aks-cluster",
        "Running",
    )
    host = client.read_host(deadline=DEADLINE)
    assert host is not None
    assert (host.name, host.power_code, host.runs) == (
        "vm-sre-rancher",
        "PowerState/deallocated",
        False,
    )
    assert azure.clusters.get.calls == [(("rg-sre-lab-env", "aks-sre-lab"), {})]
    assert azure.machines.instance_view.calls == [(("rg-sre-lab-env", "vm-sre-rancher"), {})]


def test_req_131_absent_cluster_and_host_read_as_none_and_unknown_power_as_none() -> None:
    """REQ-131.10: a 404 is an absent resource; a power state Azure did not give is None."""
    azure = Azure()
    azure.clusters.get = Script(http_error(404, "ResourceNotFound"), cluster(None))
    azure.machines.instance_view = Script(http_error(404, "ResourceNotFound"), instance_view(None))
    client = azure.client()
    assert client.read_cluster(deadline=DEADLINE) is None
    assert client.read_host(deadline=DEADLINE) is None
    unknown = client.read_cluster(deadline=DEADLINE)
    assert unknown is not None
    assert unknown.power_code is None
    host = client.read_host(deadline=DEADLINE)
    assert host is not None
    assert host.power_code is None


def test_req_131_refused_read_is_kept_apart_from_an_absent_group() -> None:
    """REQ-131.10, REQ-131.11: a 403 is a refused read, never an absent group; a group the
    list does not hold is absent; a 404 on a group's resources is that group gone."""
    azure = Azure()
    azure.groups = FakeResourceGroups(http_error(403, "AuthorizationFailed"), [group("other")])
    azure.resources = FakeResources(
        http_error(403, "AuthorizationFailed"), http_error(404, "ResourceGroupNotFound")
    )
    client = azure.client()

    with pytest.raises(RefusedError) as refused:
        client.list_groups(deadline=DEADLINE)
    assert (refused.value.code, refused.value.status) == ("AuthorizationFailed", 403)
    assert "rg-sre-lab-env" not in client.list_groups(deadline=DEADLINE)
    with pytest.raises(RefusedError):
        client.list_group_resources("rg-sre-lab-env", deadline=DEADLINE)
    with pytest.raises(AbsentError) as absent:
        client.list_group_resources("rg-sre-lab-env", deadline=DEADLINE)
    assert absent.value.code == "ResourceGroupNotFound"
    assert len(azure.groups.list.calls) == 2
    assert len(azure.resources.list_by_resource_group.calls) == 2


def test_req_131_stops_are_asked_once_without_polling_azure() -> None:
    """REQ-131.3, LRD-2: the stop and the deallocation are sent once each, with Azure's own
    operation left unpolled; a 409, a stop already under way, counts as asked."""
    azure = Azure()
    azure.clusters.begin_stop = Script(None, http_error(409, "OperationNotAllowed"))
    azure.machines.begin_deallocate = Script(None, http_error(409, "OperationNotAllowed"))
    client = azure.client()

    assert client.stop_cluster(deadline=DEADLINE) == "asked"
    assert client.deallocate_host(deadline=DEADLINE) == "asked"
    assert client.stop_cluster(deadline=DEADLINE) == "under-way"
    assert client.deallocate_host(deadline=DEADLINE) == "under-way"
    assert azure.clusters.begin_stop.calls[0] == (
        ("rg-sre-lab-env", "aks-sre-lab"),
        {"polling": False},
    )
    assert azure.machines.begin_deallocate.calls[0] == (
        ("rg-sre-lab-env", "vm-sre-rancher"),
        {"polling": False},
    )


def test_req_131_stop_refused_raises_with_its_code() -> None:
    """REQ-131.11, REQ-103.5: a refused stop fails at once, with Azure's code and status only."""
    azure = Azure()
    azure.clusters.begin_stop = Script(http_error(403, "AuthorizationFailed"))
    with pytest.raises(RefusedError) as refused:
        azure.client().stop_cluster(deadline=DEADLINE)
    assert str(refused.value) == "AuthorizationFailed (403)"
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__
    assert len(azure.clusters.begin_stop.calls) == 1


@pytest.mark.parametrize(
    "transient",
    [
        http_error(429, "TooManyRequests"),
        http_error(500, "InternalServerError"),
        http_error(503, "ServiceUnavailable"),
        dropped(),
        ServiceResponseTimeoutError("read timed out"),
        cosmos_error(429),
    ],
)
def test_req_131_transient_errors_are_tried_three_times_in_all(transient: Exception) -> None:
    """REQ-131.11, LRD-3: 429, a 5xx status, a dropped connection or a timeout is tried
    again, after a jittered wait from 1 second, at most 3 attempts in all, the first included."""
    azure = Azure()
    azure.groups = FakeResourceGroups(transient, transient, [group("rg-sre-lab-env")])
    assert azure.client().list_groups(deadline=DEADLINE) == {"rg-sre-lab-env"}
    assert len(azure.groups.list.calls) == 3
    assert azure.uniform == [(1.0, 2.0), (1.0, 4.0)]
    assert azure.clock.sleeps == [2.0, 4.0]

    again = Azure()
    again.groups = FakeResourceGroups(transient)
    with pytest.raises(CallFailedError):
        again.client().list_groups(deadline=DEADLINE)
    assert len(again.groups.list.calls) == 3


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, CallFailedError),
        (401, RefusedError),
        (403, RefusedError),
        (404, AbsentError),
        (409, ConflictError),
        (412, CallFailedError),
    ],
)
def test_req_131_other_errors_fail_at_once(status: int, error_type: type[LabCallError]) -> None:
    """REQ-131.11, LRD-3: every other 4xx fails at once, without a second attempt."""
    azure = Azure()
    azure.groups = FakeResourceGroups(http_error(status))
    with pytest.raises(error_type) as failed:
        azure.client().list_groups(deadline=DEADLINE)
    assert failed.value.status == status
    assert len(azure.groups.list.calls) == 1
    assert azure.clock.sleeps == []


def test_req_131_a_non_http_azure_error_fails_at_once_with_its_class_name() -> None:
    """REQ-131.11, REQ-103.5: an Azure error with no status, such as a failed sign-in, is
    not tried again, and keeps only its class name."""
    from azure.core.exceptions import ClientAuthenticationError

    azure = Azure()
    azure.groups = FakeResourceGroups(ClientAuthenticationError("token for /subscriptions/x"))
    with pytest.raises(CallFailedError) as failed:
        azure.client().list_groups(deadline=DEADLINE)
    assert (failed.value.code, failed.value.status) == ("ClientAuthenticationError", None)
    assert len(azure.groups.list.calls) == 1


def test_req_131_retry_after_is_honoured_when_it_fits_the_deadline() -> None:
    """REQ-131.11, LRD-3: a ``Retry-After`` the service sends is waited, when it ends before
    the deadline; otherwise the jittered wait is used."""
    azure = Azure()
    azure.groups = FakeResourceGroups(
        http_error(429, **{"Retry-After": "5"}),
        http_error(429, **{"x-ms-retry-after-ms": "1500"}),
        [],
    )
    azure.client().list_groups(deadline=DEADLINE)
    assert azure.clock.sleeps == [5.0, 1.5]

    late = Azure()
    late.groups = FakeResourceGroups(http_error(503, **{"Retry-After": "600"}), [])
    late.client().list_groups(deadline=DEADLINE)
    assert late.clock.sleeps == [2.0]

    odd = Azure()
    odd.groups = FakeResourceGroups(
        http_error(503, **{"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}), []
    )
    odd.client().list_groups(deadline=DEADLINE)
    assert odd.clock.sleeps == [2.0]


def test_req_131_no_attempt_starts_after_the_deadline() -> None:
    """REQ-131.3, REQ-131.11, LPD-5: no attempt starts at or after the deadline, and no wait
    runs past it."""
    azure = Azure()
    azure.groups = FakeResourceGroups([])
    with pytest.raises(DeadlineReachedError):
        azure.client().list_groups(deadline=0.0)
    assert azure.groups.list.calls == []

    close = Azure()
    close.groups = FakeResourceGroups(http_error(503), [])
    close.clock.advance(DEADLINE - 1.5)
    with pytest.raises(DeadlineReachedError):
        close.client().list_groups(deadline=DEADLINE)
    assert len(close.groups.list.calls) == 1
    assert close.clock.sleeps == []


def test_req_131_jittered_wait_grows_from_the_base_up_to_the_cap() -> None:
    """REQ-131.11, LRD-3: the wait before retry n is drawn between 1 s and 1 x 2**n s,
    never above 8 s."""
    seen: list[tuple[float, float]] = []

    def uniform(low: float, high: float) -> float:
        seen.append((low, high))
        return low

    calls = Calls(job_settings().job.retry, uniform=uniform)
    assert [calls.wait_before(retry) for retry in (1, 2, 3, 4)] == [1.0, 1.0, 1.0, 1.0]
    assert seen == [(1.0, 2.0), (1.0, 4.0), (1.0, 8.0), (1.0, 8.0)]
    real = Calls(job_settings().job.retry)
    assert all(1.0 <= real.wait_before(2) <= 4.0 for _ in range(50))


def test_req_131_lease_is_read_by_its_id_and_judged() -> None:
    """REQ-131.12, LRD-8: the lease document ``lab`` by its partition key; no document means no
    lease; a document the job cannot judge is refused."""
    azure = Azure()
    azure.lease = FakeContainer(
        read=(
            {"id": "lab", "keepUntil": "2026-12-28T16:00:00.000Z", "setAt": "2026-12-28T14:00:00Z"},
            cosmos_error(404),
            {"id": "lab", "inProgress": "rebuild a1b2"},
        )
    )
    client = azure.client()
    lease = client.read_lease(deadline=DEADLINE)
    assert lease is not None
    assert lease.keep_until == START.replace(hour=16, minute=0, second=0, microsecond=0)
    assert client.read_lease(deadline=DEADLINE) is None
    with pytest.raises(UnreadableError):
        client.read_lease(deadline=DEADLINE)
    assert azure.lease.read_item.calls[0] == (("lab",), {"partition_key": "lab"})


def test_req_131_open_sessions_are_a_count_and_nothing_else() -> None:
    """REQ-131.10, BR3.2, REQ-103.5: the ledger is asked for a number only: incidents
    investigating whose session started within the stale-session limit."""
    azure = Azure()
    azure.incidents = FakeContainer(query=([2], [0, 1], [{"id": "x"}]))
    client = azure.client()
    since = START - timedelta(minutes=15)

    assert client.count_open_sessions(since=since, deadline=DEADLINE) == 2
    assert client.count_open_sessions(since=since, deadline=DEADLINE) == 1
    with pytest.raises(UnreadableError):
        client.count_open_sessions(since=since, deadline=DEADLINE)
    (query,), options = azure.incidents.query_items.calls[0]
    assert query == OPEN_SESSIONS_QUERY
    assert query.startswith("SELECT VALUE COUNT(1) FROM c WHERE")
    assert options == {
        "parameters": [
            {"name": "@item_type", "value": "incident"},
            {"name": "@status", "value": "investigating"},
            {"name": "@cutoff", "value": "2026-12-28T13:45:01.250Z"},
        ],
        "enable_cross_partition_query": True,
    }


def test_req_131_run_records_are_created_and_the_newest_state_read() -> None:
    """REQ-131.7, REQ-131.17, LSC-4: one create per record; a 409 is this run's own earlier
    attempt; the newest record that carries state is read with one query."""
    azure = Azure()
    azure.runs = FakeContainer(
        create=({}, cosmos_error(409)),
        query=(
            [
                {
                    "runAt": "2026-12-28T13:00:00.000Z",
                    "nightlyDue": False,
                    "nightlyRaisedFor": "2026-12-28T03:00:00.000Z",
                }
            ],
            [],
            [{"nightlyDue": "maybe"}],
        ),
    )
    client = azure.client()
    client.create_run_record({"id": "a"}, deadline=DEADLINE)
    client.create_run_record({"id": "a"}, deadline=DEADLINE)
    assert azure.runs.create_item.calls == [((), {"body": {"id": "a"}})] * 2

    state = client.read_newest_run_record(deadline=DEADLINE)
    assert state is not None
    assert not state.nightly_due
    assert client.read_newest_run_record(deadline=DEADLINE) is None
    with pytest.raises(UnreadableError):
        client.read_newest_run_record(deadline=DEADLINE)
    (query,), options = azure.runs.query_items.calls[0]
    assert query == NEWEST_RECORD_QUERY
    assert "TOP 1" in query
    assert "ORDER BY c.runAt DESC" in query
    assert options == {"parameters": [], "enable_cross_partition_query": True}


class RecordingCosmosClient:
    """Stands in for ``CosmosClient``, which reads the account when it is created."""

    created: ClassVar[list[RecordingCosmosClient]] = []

    def __init__(self, url: str, credential: Any, **options: Any) -> None:
        self.url, self.options = url, options
        self.opened: list[str] = []
        RecordingCosmosClient.created.append(self)

    def get_database_client(self, name: str) -> RecordingCosmosClient:
        self.opened.append(name)
        return self

    def get_container_client(self, name: str) -> FakeContainer:
        self.opened.append(name)
        return FakeContainer(query=([0],) if name == "incidents" else ([],))


def test_req_131_connect_sets_the_limits_of_lrd_3_on_every_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-131.11, REQ-152.2, LRD-3: each Resource Manager request is limited to 10 seconds
    and not retried underneath; the Cosmos DB client has no connection retry and its
    smallest throttling retry; every client signs in with the credential given, never a key."""
    monkeypatch.setattr(RecordingCosmosClient, "created", [])
    monkeypatch.setattr(client_module, "CosmosClient", RecordingCosmosClient)
    client = connect(ENVIRON, job_settings(), Credential())

    for name in ("_resource_groups", "_clusters", "_machines"):
        pipeline = getattr(client, name)._client._pipeline
        config = pipeline._transport.connection_config
        assert (config.timeout, config.read_timeout) == (10, 10)
        retries = [p for p in pipeline._impl_policies if type(p).__name__ == "RetryPolicy"]
        assert [policy.total_retries for policy in retries] == [0]
    assert RecordingCosmosClient.created == []

    later = time.monotonic() + 60
    assert client.count_open_sessions(since=START, deadline=later) == 0
    client.read_newest_run_record(deadline=later)
    (cosmos,) = RecordingCosmosClient.created
    assert cosmos.url == ENVIRON["COSMOS_ENDPOINT"]
    assert cosmos.options == {
        "connection_timeout": 10,
        "read_timeout": 10,
        "retry_total": 0,
        "retry_throttle_total": 1,
        "retry_throttle_backoff_max": 1,
    }
    assert cosmos.opened == ["sre", "incidents", "lab-stop-runs"]


def test_req_131_connect_reads_the_container_names_and_needs_its_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-152.2: the subscription and the endpoint are required; the database and the
    containers may be named by their settings."""
    monkeypatch.setattr(RecordingCosmosClient, "created", [])
    monkeypatch.setattr(client_module, "CosmosClient", RecordingCosmosClient)
    environ = {
        **ENVIRON,
        "COSMOS_DATABASE": "db",
        "COSMOS_CONTAINER": "inc",
        "LAB_LEASE_CONTAINER": "lease",
        "LAB_RUNS_CONTAINER": "runs",
    }
    client = connect(environ, job_settings(), Credential())
    client.read_lease(deadline=time.monotonic() + 60)
    assert RecordingCosmosClient.created[0].opened == ["db", "lease"]
    for missing in ("AZURE_SUBSCRIPTION_ID", "COSMOS_ENDPOINT"):
        with pytest.raises(SettingsError, match=missing):
            connect(
                {k: v for k, v in ENVIRON.items() if k != missing},
                job_settings(),
                Credential(),
            )


def test_req_131_cosmos_client_that_fails_to_open_fails_its_operation_and_opens_again() -> None:
    """REQ-131.11: creating the Cosmos DB client reads the account; a failure there fails the
    operation that needed it, with its retries, and the next use opens it again."""
    attempts: list[int] = []

    def open_container() -> FakeContainer:
        attempts.append(1)
        if len(attempts) < 3:
            raise dropped()
        return FakeContainer(query=([4],))

    azure = Azure()
    client = azure.client()
    opened = Opened(open_container)
    client._containers = client_module.Containers(incidents=opened, lease=opened, runs=opened)
    assert client.count_open_sessions(since=START, deadline=DEADLINE) == 4
    assert len(attempts) == 3
    assert client.count_open_sessions(since=START, deadline=DEADLINE) == 4
    assert len(attempts) == 3


def test_req_103_call_errors_carry_no_sdk_message() -> None:
    """REQ-103.5, LSD-7: the job's errors carry Azure's code and status, never the SDK's
    message, which holds IDs and request addresses."""
    clock = FakeClock()
    calls = Calls(job_settings().job.retry, monotonic=clock.monotonic, sleep=clock.sleep)
    for error in (http_error(403, "AuthorizationFailed"), http_error(503), dropped()):

        def fail(error: Exception = error) -> None:
            raise error

        with pytest.raises(LabCallError) as failed:
            calls.call(fail, deadline=1_000.0)
        assert "subscriptions" not in str(failed.value)
        assert "00000000" not in str(failed.value)
        assert failed.value.__cause__ is None
