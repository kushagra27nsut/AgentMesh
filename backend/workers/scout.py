"""Scout worker: turns the offline synthetic source corpus into research_v1 content."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import BaseWorker
from .client import SignedAgentClient
from .content import SourceDocument, build_research_content, load_sources


class ScoutWorker(BaseWorker):
    role = "scout"

    def __init__(
        self,
        *,
        client: SignedAgentClient,
        sources_path: str | Path,
        name: str | None = None,
        next_capability: str | None = "synthesis",
    ) -> None:
        super().__init__(client=client, name=name, next_capability=next_capability)
        self.sources_path = Path(sources_path)
        self.sources: list[SourceDocument] = load_sources(self.sources_path)
        self._research_content = build_research_content(self.sources)

    @property
    def research_content(self) -> dict[str, Any]:
        return self._research_content

    def handle_assignment(self, assignment: dict[str, Any]) -> dict[str, Any]:
        self.discover_once(assignment)
        return self._submit(assignment, self._research_content)
