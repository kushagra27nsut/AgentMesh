"""Understudy Scribe: a separate agent identity/keypair that recovers the scribe role.

It runs the same deterministic Scribe logic with no injected fault and records
whether the backend flagged its assignment with ``is_understudy: true``.
"""

from __future__ import annotations

from typing import Any

from .client import SignedAgentClient
from .scribe import ScribeWorker


class UnderstudyScribeWorker(ScribeWorker):
    def __init__(
        self,
        *,
        client: SignedAgentClient,
        name: str | None = None,
        next_capability: str | None = "verification",
    ) -> None:
        super().__init__(
            client=client,
            name=name,
            next_capability=next_capability,
            fault=None,
        )
        self.is_understudy = True

    def handle_assignment(self, assignment: dict[str, Any]) -> dict[str, Any]:
        self._record(
            "understudy.assignment_received",
            task_id=assignment.get("task_id"),
            assignment_id=assignment.get("assignment_id"),
            agent_id=self.client.agent_id,
            is_understudy=bool(assignment.get("is_understudy", False)),
        )
        return super().handle_assignment(assignment)
