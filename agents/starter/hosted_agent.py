"""The adapter between the session starter and the Foundry hosted agent (LC6, PD-2, RD-3).

:class:`HostedAgentRuntime` starts a session with one call to the hosted agent's
Responses endpoint::

    POST {project endpoint}/agents/{agent}/endpoint/protocols/openai/responses?api-version=v1

signed with an Entra token of the starter's managed identity for
``https://ai.azure.com/.default``; the identity holds Foundry Agent Consumer on
the agent. The body carries the SessionStartRequest as the input text, the
incident's own session as ``agent_session_id`` (so a repeated start reaches the
session that may already be running, RD-2), and ``background: true``: the
hosted agent answers once it has checked the incident and recorded
``session_started``, and makes the read after that (:mod:`agents.session.app`).
The answer's ``metadata`` carries the hosted agent's decision, read with the
same model that wrote it (:class:`agents.contracts.session.SessionStartAnswer`).

The call takes 20 seconds at most (RD-3), a cold start included. Anything but
an ``accepted`` or ``ignored`` answer is a refused start, raised as
SessionRuntimeError with a short code: ``http_<status>``, ``timeout``,
``response_failed`` (the hosted agent could not record the start), and so on.
The starter then counts it and leaves the message to the queue (BR4.5).

Settings, both or neither: ``HOSTED_AGENT_PROJECT_ENDPOINT`` (the Foundry
project's endpoint, ``https://<resource>.services.ai.azure.com/api/projects/<project>``)
and ``HOSTED_AGENT_NAME``. Until the hosted agent is deployed and they are set
(plan Step 33), every start is refused with ``hosted_agent_not_connected``: the
starter counts the failure, the queue keeps the request and dead-letters it after
its deliveries (BR4.5), the incident stays open, and nothing is lost.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Final
from urllib.parse import quote

import httpx

from agents.contracts.session import SessionStartAnswer, SessionStartRequest, StartStatus
from agents.contracts.settings import SettingsError
from agents.starter.starter import SessionRuntimeError, StartAnswer

if TYPE_CHECKING:
    from azure.core.credentials import TokenCredential

NOT_CONNECTED: Final = "hosted_agent_not_connected"
START_TIMEOUT_SECONDS: Final = 20.0
"""RD-3: the call to start a session takes 20 seconds at most."""

AGENT_SCOPE: Final = "https://ai.azure.com/.default"
API_VERSION: Final = "v1"
ENDPOINT_SETTING: Final = "HOSTED_AGENT_PROJECT_ENDPOINT"
NAME_SETTING: Final = "HOSTED_AGENT_NAME"
_REFUSED_STATUSES: Final = frozenset({"failed", "cancelled", "incomplete"})


def _token(credential: TokenCredential) -> Callable[[], str]:
    def token() -> str:
        return str(credential.get_token(AGENT_SCOPE).token)

    return token


class HostedAgentRuntime:
    """SessionRuntime for the Foundry hosted agent's Responses endpoint."""

    def __init__(
        self,
        responses_url: str | None,
        token: Callable[[], str] | None,
        *,
        timeout_seconds: float = START_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if responses_url is not None and not responses_url.startswith("https://"):
            raise SettingsError(f"the environment variable {ENDPOINT_SETTING} must be an https URL")
        self._url = responses_url
        self._token = token
        self._timeout = timeout_seconds
        self._transport = transport

    @classmethod
    def from_environ(
        cls,
        environ: Mapping[str, str],
        credential: TokenCredential,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> HostedAgentRuntime:
        """The runtime the settings name, or a not-connected one when neither is set.

        ``transport`` replaces the network in tests.
        """
        endpoint = environ.get(ENDPOINT_SETTING, "").strip().rstrip("/")
        name = environ.get(NAME_SETTING, "").strip()
        if not endpoint and not name:
            return cls(None, None)
        for setting, value in ((ENDPOINT_SETTING, endpoint), (NAME_SETTING, name)):
            if not value:
                raise SettingsError(f"the environment variable {setting} is not set")
        url = f"{endpoint}/agents/{quote(name, safe='')}/endpoint/protocols/openai/responses"
        return cls(url, _token(credential), transport=transport)

    def start_session(self, request: SessionStartRequest, session_id: str) -> StartAnswer:
        """Start the session in the background, and return the hosted agent's decision."""
        if self._url is None or self._token is None:
            raise SessionRuntimeError(NOT_CONNECTED)
        try:
            token = self._token()
        except Exception as error:  # no token, no call
            raise SessionRuntimeError(f"no_token:{type(error).__name__}") from error
        body = {
            "input": request.model_dump_json(),
            "background": True,
            "agent_session_id": session_id,
        }
        try:
            with httpx.Client(
                transport=self._transport, timeout=httpx.Timeout(self._timeout)
            ) as client:
                response = client.post(
                    self._url,
                    params={"api-version": API_VERSION},
                    json=body,
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.TimeoutException as error:
            raise SessionRuntimeError("timeout") from error
        except httpx.TransportError as error:
            raise SessionRuntimeError(type(error).__name__) from error
        if response.status_code != 200:
            raise SessionRuntimeError(f"http_{response.status_code}")
        try:
            document = response.json()
            status = document.get("status")
            if status in _REFUSED_STATUSES:
                raise SessionRuntimeError(f"response_{status}")
            answer = SessionStartAnswer.from_metadata(document.get("metadata"))
        except (ValueError, AttributeError) as error:
            raise SessionRuntimeError("invalid_answer") from error
        if answer.status is StartStatus.ACCEPTED:
            return StartAnswer("accepted")
        return StartAnswer("ignored", answer.reason)
