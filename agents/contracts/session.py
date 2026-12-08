"""Contracts C4 (session start) and C5 (agent result envelope).

C4 is the message the intake puts on the session-start queue (PD-1), with the
incident's ID and its ``service`` partition key; the session starter hands it to
the agent runtime. C5 is the
envelope every agent role returns to AgentSession: u1 owns the envelope, and each
role's unit owns its payload, so the payload is kept as plain JSON here.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal, Self

from pydantic import Field, JsonValue, model_validator

from agents.contracts.common import ContractModel, Instant, NonEmptyStr
from agents.contracts.incident import ToolCallRecord

RUNTIME_SESSION_PREFIX: Final = "sre-lab-incident-"


def runtime_session_id(incident_id: str) -> str:
    """The agent runtime session of an incident: one per incident (C4, BR4.4).

    The session starter sends every start for an incident to this session, so a
    repeated start reaches the session that may already be running. A Foundry
    hosted agent takes a session ID (``agent_session_id``) of 8 to 128 ASCII
    letters, digits, underscores and hyphens; with an incident ID, a ULID of 26,
    this one has 43.
    """
    return f"{RUNTIME_SESSION_PREFIX}{incident_id}"


class StartStatus(StrEnum):
    ACCEPTED = "accepted"
    IGNORED = "ignored"


START_STATUS_KEY: Final = "sre_session_start"
START_REASON_KEY: Final = "sre_session_start_reason"


class SessionStartAnswer(ContractModel):
    """The hosted agent's answer to a start (PD-2), the same model on both sides.

    The hosted agent decides it before its Responses answer is created, and puts
    it in that answer's ``metadata`` (a map of strings); the session starter reads
    it back from the answer to its ``background`` request. ``ignored`` carries the
    reason, such as ``session_already_started`` (BR4.4).
    """

    status: StartStatus
    reason: NonEmptyStr | None = None

    def metadata(self) -> dict[str, str]:
        """The answer as Responses metadata."""
        found = {START_STATUS_KEY: self.status.value}
        if self.reason is not None:
            found[START_REASON_KEY] = self.reason
        return found

    @classmethod
    def from_metadata(cls, metadata: object) -> SessionStartAnswer:
        """The answer in a Responses ``metadata`` map; ValueError when it holds none."""
        if not isinstance(metadata, dict) or START_STATUS_KEY not in metadata:
            raise ValueError("the answer carries no session start status")
        return cls.model_validate(
            {"status": metadata[START_STATUS_KEY], "reason": metadata.get(START_REASON_KEY)}
        )


class SessionKind(StrEnum):
    INCIDENT = "incident"
    VERIFIER = "verifier"


class SessionStartRequest(ContractModel):
    """C4: asks the agent runtime to start a session for an incident.

    ``service`` is the incident's partition key in the incident store (PD-1): with
    it the starter and the session read the incident with a point read. The ledger
    sets it on every request it records. It stays optional in the model until the
    AWS session and replay tool, which build requests without it, are ported; the
    Azure starter refuses a request that lacks it.
    """

    schema_version: Literal[1]
    incident_id: NonEmptyStr
    service: NonEmptyStr | None = None
    kind: SessionKind
    requested_at: Instant
    attempt: int = Field(default=1, ge=1, le=3)
    merge_commit_sha: NonEmptyStr | None = None

    @model_validator(mode="after")
    def _merge_commit_for_verifier_only(self) -> Self:
        verifier = self.kind is SessionKind.VERIFIER
        if verifier != (self.merge_commit_sha is not None):
            raise ValueError("merge_commit_sha is required for a verifier session, and only then")
        return self


class AgentRole(StrEnum):
    TRIAGE = "triage"
    INVESTIGATOR = "investigator"
    REMEDIATOR = "remediator"
    REVIEWER = "reviewer"
    VERIFIER = "verifier"


class AgentOutcome(StrEnum):
    OK = "ok"
    ESCALATE = "escalate"
    DENIED = "denied"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ERROR = "error"


class AgentResult(ContractModel):
    """C5: what an agent role returns to AgentSession.

    AgentSession validates every result against this envelope, and treats an
    invalid one as ``outcome=error``. The role payloads (triage, investigation,
    remediation, review, verification) belong to u5, u6 and u7.
    """

    schema_version: Literal[1] = 1
    role: AgentRole
    incident_id: NonEmptyStr
    outcome: AgentOutcome
    payload: dict[str, JsonValue] | None = None
    tool_calls: tuple[ToolCallRecord, ...] = ()
    tokens_used: int = Field(default=0, ge=0)
    steps_used: int = Field(default=0, ge=0)
