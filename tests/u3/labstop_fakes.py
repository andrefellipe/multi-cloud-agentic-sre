"""Fakes for the stop job's tests: a clock, the Azure SDK's operation groups, and errors.

Nothing here reaches Azure. Each fake SDK method answers from a script, in
order, and records how it was called; an answer that is an exception is raised.
A method the job should not call does not exist on the fake, so calling one
fails the test.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from azure.core.exceptions import HttpResponseError, ServiceRequestError
from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.lab_operations import SETTINGS_FILE, JobSettings, LabOperations
from agents.labstop.client import Calls, Containers, LabStopClient

REPO_ROOT = Path(__file__).resolve().parents[2]

START = datetime(2026, 12, 28, 14, 0, 1, 250_000, tzinfo=UTC)
"""An ordinary hourly run's start: 14:00 UTC, well after the nightly time."""


def job_settings() -> JobSettings:
    """The real settings file's ``lab``, ``mark`` and ``job`` sections."""
    return LabOperations.from_file(REPO_ROOT / SETTINGS_FILE).job_settings()


class FakeClock:
    """A clock that moves only when the code sleeps, or when a test moves it."""

    def __init__(self, start: datetime = START) -> None:
        self.start = start
        self.elapsed = 0.0
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.elapsed)

    def monotonic(self) -> float:
        return self.elapsed

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.elapsed += seconds

    def advance(self, seconds: float) -> None:
        self.elapsed += seconds


class Script:
    """One SDK method's answers, in order; the last one repeats. Exceptions are raised."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.on_call: FakeClock | None = None
        self.takes = 0.0
        """Seconds each call takes on ``on_call``'s clock."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        if self.on_call is not None:
            self.on_call.advance(self.takes)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class FakeResponse:
    """What an SDK error keeps of the HTTP answer: status, headers and an ARM error body."""

    def __init__(
        self, status: int, code: str = "", headers: Mapping[str, str] | None = None
    ) -> None:
        self.status_code = status
        self.reason = "reason"
        self.headers = dict(headers or {})
        self.request = None
        body = {
            "error": {
                "code": code,
                "message": "The client with object id 00000000-0000-0000-0000-000000000000 "
                "has no authorization over /subscriptions/00000000-0000-0000-0000-000000000000",
            }
        }
        self._body = json.dumps(body)

    def text(self, encoding: str | None = None) -> str:
        return self._body

    def body(self) -> bytes:
        return self._body.encode()


def http_error(status: int, code: str = "Code", **headers: str) -> HttpResponseError:
    """An Azure SDK error for an HTTP ``status``, whose message carries IDs as Azure's do."""
    return HttpResponseError(response=FakeResponse(status, code, headers))


def cosmos_error(status: int) -> CosmosHttpResponseError:
    """A Cosmos DB error for an HTTP ``status``."""
    error: CosmosHttpResponseError = CosmosHttpResponseError(  # type: ignore[no-untyped-call]
        status_code=status, message="Entity with the specified id; ActivityId: 0000"
    )
    return error


def dropped() -> ServiceRequestError:
    """A connection that dropped before an answer."""
    return ServiceRequestError("Connection aborted by https://management.azure.com/subscriptions/x")


def group(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, id=f"/subscriptions/x/resourceGroups/{name}")


def resource(name: str, type_: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, type=type_, id=f"/subscriptions/x/{type_}/{name}")


def cluster(code: str | None) -> SimpleNamespace:
    """A managed cluster as the SDK returns it, with its power state."""
    power = None if code is None else SimpleNamespace(code=code)
    return SimpleNamespace(
        name="aks-sre-lab", properties=SimpleNamespace(power_state=power, fqdn="x.example")
    )


def instance_view(code: str | None) -> SimpleNamespace:
    """A virtual machine's instance view, with its provisioning and power statuses."""
    statuses = [SimpleNamespace(code="ProvisioningState/succeeded")]
    if code is not None:
        statuses.append(SimpleNamespace(code=code))
    return SimpleNamespace(statuses=statuses)


class FakeResourceGroups:
    def __init__(self, *answers: object) -> None:
        self.list = Script(*answers)


class FakeResources:
    def __init__(self, *answers: object) -> None:
        self.list_by_resource_group = Script(*answers)


class FakeClusters:
    def __init__(self, get: tuple[object, ...] = (), stop: tuple[object, ...] = ()) -> None:
        self.get = Script(*(get or (cluster("Running"),)))
        self.begin_stop = Script(*(stop or (None,)))


class FakeMachines:
    def __init__(self, view: tuple[object, ...] = (), deallocate: tuple[object, ...] = ()) -> None:
        self.instance_view = Script(*(view or (instance_view("PowerState/running"),)))
        self.begin_deallocate = Script(*(deallocate or (None,)))


class FakeContainer:
    def __init__(
        self,
        read: tuple[object, ...] = (),
        query: tuple[object, ...] = (),
        create: tuple[object, ...] = (),
    ) -> None:
        self.read_item = Script(*(read or ({},)))
        self.query_items = Script(*(query or ([],)))
        self.create_item = Script(*(create or ({},)))


class Azure:
    """The SDK fakes behind one :class:`LabStopClient`."""

    def __init__(self, clock: FakeClock | None = None) -> None:
        self.clock = clock or FakeClock()
        self.groups = FakeResourceGroups([])
        self.resources = FakeResources([])
        self.clusters = FakeClusters()
        self.machines = FakeMachines()
        self.incidents = FakeContainer(query=([0],))
        self.lease = FakeContainer()
        self.runs = FakeContainer()
        self.uniform: list[tuple[float, float]] = []

    def client(self, settings: JobSettings | None = None) -> LabStopClient:
        settings = settings or job_settings()

        def uniform(low: float, high: float) -> float:
            self.uniform.append((low, high))
            return high

        calls = Calls(
            settings.job.retry,
            monotonic=self.clock.monotonic,
            sleep=self.clock.sleep,
            uniform=uniform,
        )
        fake: Any = self
        return LabStopClient(
            settings=settings,
            resource_groups=fake.groups,
            resources=fake.resources,
            managed_clusters=fake.clusters,
            virtual_machines=fake.machines,
            containers=Containers(
                incidents=lambda: fake.incidents,
                lease=lambda: fake.lease,
                runs=lambda: fake.runs,
            ),
            calls=calls,
        )
