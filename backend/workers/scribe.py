"""Scribe worker: builds synthesis_v1 content from accepted Scout research.

The optional ``fault`` parameter is demo-only and deterministic: the primary
Scribe is configured with ``fault="omit_citation"`` so it drops the final source
citation and the backend validator rejects it, triggering automatic rematching
of the understudy Scribe (a separate agent identity and keypair).
"""

from __future__ import annotations

from typing import Any

from .base import BaseWorker
from .client import SignedAgentClient
from .content import (
    SYNTHESIS_FAULTS,
    build_synthesis_content,
    find_accepted_artifact,
)


class ScribeWorker(BaseWorker):
    role = "scribe"

    def __init__(
        self,
        *,
        client: SignedAgentClient,
        name: str | None = None,
        next_capability: str | None = "verification",
        fault: str | None = None,
    ) -> None:
        super().__init__(client=client, name=name, next_capability=next_capability)
        if fault is not None and fault not in SYNTHESIS_FAULTS:
            raise ValueError(f"unknown synthesis fault: {fault!r}")
        self.fault = fault

    def handle_assignment(self, assignment: dict[str, Any]) -> dict[str, Any]:
        artifacts = self.client.list_task_artifacts(str(assignment["task_id"]))
        research = find_accepted_artifact(artifacts, "research")
        if research is None:
            return self._waiting(assignment, "research_not_ready")
        self.discover_once(assignment)
        content = build_synthesis_content(research, fault=self.fault)
        return self._submit(assignment, content)
