"""The adapter seam between the session starter and the Foundry hosted agent (LC6).

The starter depends only on the :class:`~agents.starter.starter.SessionRuntime`
port. The client that calls the hosted agent's endpoint with the starter's
managed identity is built with the session itself, in the next pull request of
this unit (plan Steps 30 to 33), because the endpoint, its request shape and its
answer are defined there.

TODO(plan Step 32): replace the body of :meth:`HostedAgentRuntime.start_session`
with the call to the hosted agent (20-second timeout, RD-3), returning
``accepted`` or ``ignored`` from its answer. Rationale for shipping the seam
first: the starter's rules (BR4.4, BR4.5) and its queue behaviour are complete
and tested against the port, and nothing here pretends to start a session.

Until then every start is refused with ``hosted_agent_not_connected``. That is
the truth about the system at this point, and it is safe: the starter counts the
failure, the queue keeps the request and dead-letters it after its deliveries
(BR4.5), the incident stays open, and nothing is lost.
"""

from __future__ import annotations

from typing import Final

from agents.contracts.session import SessionStartRequest
from agents.starter.starter import SessionRuntimeError, StartAnswer

NOT_CONNECTED: Final = "hosted_agent_not_connected"


class HostedAgentRuntime:
    """SessionRuntime for the Foundry hosted agent. Not connected yet: see the module text."""

    def start_session(self, request: SessionStartRequest, session_id: str) -> StartAnswer:
        raise SessionRuntimeError(NOT_CONNECTED)
