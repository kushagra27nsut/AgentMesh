"""Auditor worker: builds verification_v1 content for the accepted synthesis."""

from __future__ import annotations

from typing import Any

from .base import BaseWorker
from .client import SignedAgentClient
from .content import build_verification_content, find_accepted_artifact


class AuditorWorker(BaseWorker):
    role = "auditor"

    def __init__(
        self,
        *,
        client: SignedAgentClient,
        name: str | None = None,
        next_capability: str | None = "research",
    ) -> None:
        super().__init__(client=client, name=name, next_capability=next_capability)

    def handle_assignment(self, assignment: dict[str, Any]) -> dict[str, Any]:
        artifacts = self.client.list_task_artifacts(str(assignment["task_id"]))
        research = find_accepted_artifact(artifacts, "research")
        if research is None:
            return self._waiting(assignment, "research_not_ready")
        synthesis = find_accepted_artifact(artifacts, "synthesis")
        if synthesis is None:
            return self._waiting(assignment, "synthesis_not_ready")
        self.discover_once(assignment)
        content = build_verification_content(
            research_artifact=research,
            synthesis_artifact=synthesis,
        )
        return self._submit(assignment, content)
