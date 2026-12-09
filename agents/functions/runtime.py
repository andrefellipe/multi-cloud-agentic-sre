"""What the four function apps share: telemetry, building a component once, plain answers."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

import azure.functions as func

from agents.contracts.settings import SettingsError
from agents.telemetry import Telemetry, configure_export, flush

SERVICE_BUS_CONNECTION = "ServiceBusConnection"
"""The trigger's connection name: the app settings that start with it name the
namespace and the managed identity (``ServiceBusConnection__fullyQualifiedNamespace``,
``__credential`` and ``__clientId``). There is no connection string."""

SITE_NAME_SETTING = "WEBSITE_SITE_NAME"
"""The app's own name, which the platform sets. The Functions host reports its
requests under it, and the app's metrics and logs take it as their role."""


def start_telemetry(environ: Mapping[str, str] | None = None) -> bool:
    """Export the app's metrics and ``sre`` logs to Application Insights (ADR-0024).

    Called once, when the host imports the app. It reads the
    ``APPLICATIONINSIGHTS_CONNECTION_STRING`` the host itself uses and signs in
    as ``AZURE_CLIENT_ID``. It names the role after the app
    (``WEBSITE_SITE_NAME``), as the host names its requests: on Functions, the
    distro's own resource detectors name no role, and the four apps would share
    ``unknown_service:python``. It never raises, so a missing setting cannot
    stop the host from indexing the functions; it is logged instead.
    """
    environ = os.environ if environ is None else environ
    site_name = environ.get(SITE_NAME_SETTING, "").strip()
    return configure_export(environ, service_name=site_name or None)


@contextmanager
def flushed() -> Iterator[None]:
    """Ends an invocation by exporting its telemetry, whatever the outcome.

    Metrics are kept in memory between exports, and an idle instance can be
    removed before the next one. The flush waits at most 2 seconds and never
    raises (ADR-0024).
    """
    try:
        yield
    finally:
        flush()


class Lazy[T]:
    """Builds a component at the first invocation, once per instance (PD-3).

    Building at import would stop the host from indexing the app's functions when
    a setting is missing, hiding the error. A build that fails is tried again at
    the next invocation, and the failure is logged with the setting's name.
    """

    def __init__(self, build: Callable[[], T], component: str) -> None:
        self._build = build
        self._component = component
        self._lock = threading.Lock()
        self._value: T | None = None

    def get(self) -> T:
        with self._lock:
            if self._value is None:
                try:
                    self._value = self._build()
                except Exception as error:
                    telemetry = Telemetry(self._component)
                    telemetry.count("StartupErrors")
                    telemetry.log(
                        # A SettingsError's text names the variable and never its value.
                        str(error) if isinstance(error, SettingsError) else "start-up failed",
                        level="ERROR",
                        outcome="failed",
                        reason="startup_failed",
                        error_class=type(error).__name__,
                    )
                    raise
            return self._value


def answer(status_code: int, outcome: str) -> func.HttpResponse:
    """A small JSON answer; it never carries anything of the request."""
    return func.HttpResponse(
        json.dumps({"outcome": outcome}), status_code=status_code, mimetype="application/json"
    )


def unavailable() -> func.HttpResponse:
    """The app could not start its component: the caller should try again."""
    return answer(503, "unavailable")
