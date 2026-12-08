"""The answer of the ``k8s_read`` tool: one pod listing, defined once for both sides (LC19, BR5.6).

The read server (:mod:`agents.read_server`) writes a :class:`PodListing` as the
text of its MCP tool result, and the session's tool
(:mod:`agents.investigator.k8s_read`) reads it back with the same model and
turns it into the incident's ReadCheck. Neither side parses Kubernetes or
Rancher JSON of the other's making.

The listing holds the namespace, the pod count and the first
``MAX_READ_ITEM_NAMES`` (50) pod names in name order; or, when the read failed,
the kind of failure. The names are data: they are stored on the incident,
never logged, never interpreted and never given to the model, which gets only
the count or the error kind (BR5.6, REQ-054.1). A name that is not a valid
Kubernetes object name is refused, so a server answer cannot smuggle free text
into the incident through this field.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from agents.contracts.common import ContractModel
from agents.contracts.incident import MAX_READ_ITEM_NAMES, ReadCheck, ReadErrorKind
from agents.contracts.settings import KubernetesName

__all__ = ["MAX_READ_ITEM_NAMES", "TOOL_NAME", "PodListing", "PodName"]

TOOL_NAME: Final = "k8s_read"
"""The tool's name in contract C9, in the gateway's catalogue and on every ReadCheck."""

PodName = Annotated[
    str,
    Field(min_length=1, max_length=253, pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$"),
]
"""A pod's name: a DNS subdomain, at most 253 characters."""


class PodListing(ContractModel):
    """One ``k8s_read`` answer: the pods of one namespace, or why there are none."""

    schema_version: Literal[1] = 1
    tool: Literal["k8s_read"] = TOOL_NAME
    namespace: KubernetesName
    resource: Literal["pods"] = "pods"
    succeeded: bool
    item_count: int | None = Field(default=None, ge=0)
    item_names: tuple[PodName, ...] = Field(default=(), max_length=MAX_READ_ITEM_NAMES)
    error_kind: ReadErrorKind | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """A success has a count and sorted names; a failure has an error kind and nothing else."""
        if self.succeeded:
            if self.item_count is None or self.error_kind is not None:
                raise ValueError("a successful listing has a count and no error kind")
            if len(self.item_names) > self.item_count:
                raise ValueError("a listing names more pods than it counts")
            if list(self.item_names) != sorted(self.item_names):
                raise ValueError("a listing's names are in name order")
        elif self.error_kind is None or self.item_count is not None or self.item_names:
            raise ValueError("a failed listing has an error kind and no count or names")
        return self

    @classmethod
    def listed(cls, namespace: str, names: list[str] | tuple[str, ...]) -> PodListing:
        """The listing of ``names``: all counted, the first 50 in name order kept."""
        ordered = sorted(names)
        return cls(
            namespace=namespace,
            succeeded=True,
            item_count=len(ordered),
            item_names=tuple(ordered[:MAX_READ_ITEM_NAMES]),
        )

    @classmethod
    def failed(cls, namespace: str, kind: ReadErrorKind) -> PodListing:
        """A read that failed, by its kind."""
        return cls(namespace=namespace, succeeded=False, error_kind=kind)

    def read_check(self, completed_at: datetime) -> ReadCheck:
        """The incident's ReadCheck for this listing (BR5.6)."""
        return ReadCheck(
            namespace=self.namespace,
            succeeded=self.succeeded,
            item_count=self.item_count,
            item_names=self.item_names,
            error_kind=self.error_kind,
            completed_at=completed_at,
        )
