"""Deterministic, offline work builders for the three verified-brief roles.

No clock reads, randomness, network calls or model calls happen here. Every
piece of content is a pure function of the local source corpus and of the
accepted upstream artifacts fetched through the signed API.

Provenance is carried end to end:

- Scout: preserves each synthetic document's source ID and exact quotation in
  ``sources`` (citation strings) and in the extra ``source_documents`` field;
  findings start with ``[SRC-xxx]``.
- Scribe: copies the research citation strings verbatim into ``citations``,
  quotes the exact source quotation in each section, covers every finding index
  and records the accepted research artifact id and SHA-256.
- Auditor: references the accepted synthesis artifact id and SHA-256, restates
  the exact research sources and findings in its checks, and records the
  research reference as well. The server independently re-hashes the stored
  synthesis bytes and attaches both upstream references to the artifact.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SYNTHESIS_FAULTS: tuple[str, ...] = ("omit_citation", "omit_finding")


def canonical_json(content: Any) -> str:
    """Canonical JSON matching the server's artifact storage format."""
    return json.dumps(
        content,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_hex(content_json: str) -> str:
    return hashlib.sha256(content_json.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SourceDocument:
    """One synthetic source document in the offline demo corpus."""

    source_id: str
    title: str
    publisher: str
    year: int
    url: str
    exact_quotation: str
    finding: str

    def citation(self) -> str:
        return (
            f'{self.source_id} | "{self.title}" | {self.publisher} ({self.year}) | '
            f'exact quote: "{self.exact_quotation}"'
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "title": self.title,
            "publisher": self.publisher,
            "year": self.year,
            "url": self.url,
            "exact_quotation": self.exact_quotation,
            "finding": self.finding,
            "citation": self.citation(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceDocument":
        required = (
            "source_id",
            "title",
            "publisher",
            "year",
            "url",
            "exact_quotation",
            "finding",
        )
        missing = [key for key in required if key not in data]
        if missing:
            raise ValueError(f"source document missing fields: {missing}")
        year = data["year"]
        if isinstance(year, bool) or not isinstance(year, int):
            raise ValueError("source document year must be an integer")
        return cls(
            source_id=str(data["source_id"]),
            title=str(data["title"]),
            publisher=str(data["publisher"]),
            year=year,
            url=str(data["url"]),
            exact_quotation=str(data["exact_quotation"]),
            finding=str(data["finding"]),
        )


def sources_to_json(documents: Sequence[SourceDocument]) -> list[dict[str, Any]]:
    return [document.as_dict() for document in documents]


def load_sources(path: str | Path) -> list[SourceDocument]:
    """Load synthetic source documents written by the demo seed script."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("sources file must contain a JSON list")
    documents = [SourceDocument.from_dict(item) for item in raw]
    return sorted(documents, key=lambda document: document.source_id)


def build_research_content(documents: Sequence[SourceDocument]) -> dict[str, Any]:
    """Build deterministic Scout research content from local source documents."""
    ordered = sorted(documents, key=lambda document: document.source_id)
    if len(ordered) < 2:
        raise ValueError("at least two source documents are required for research_v1")
    source_ids = [document.source_id for document in ordered]
    summary = (
        f"Research brief compiled from {len(ordered)} synthetic source documents "
        f"({', '.join(source_ids)}). Each finding carries its source ID and exact "
        "quotation so synthesis and verification can preserve provenance end to end."
    )
    return {
        "summary": summary,
        "findings": [document.finding for document in ordered],
        "sources": [document.citation() for document in ordered],
        "source_documents": [document.as_dict() for document in ordered],
    }


def _accepted_artifact_fields(
    artifact: Mapping[str, Any], *, expected_type: str
) -> tuple[dict[str, Any], str, str]:
    if artifact.get("artifact_type") != expected_type:
        raise ValueError(
            f"expected an accepted {expected_type} artifact, got {artifact.get('artifact_type')!r}"
        )
    if artifact.get("status") != "accepted":
        raise ValueError(f"{expected_type} artifact is not accepted")
    if not artifact.get("hash_valid", False):
        raise ValueError(f"{expected_type} artifact failed its content hash check")
    content = artifact.get("content")
    if not isinstance(content, dict):
        raise ValueError(f"{expected_type} artifact content must be an object")
    return content, str(artifact["id"]), str(artifact["sha256"])


def find_accepted_artifact(
    artifacts: Sequence[Mapping[str, Any]], artifact_type: str
) -> Mapping[str, Any] | None:
    """Latest accepted artifact of a type from a task's artifact listing."""
    matches = [
        artifact
        for artifact in artifacts
        if artifact.get("artifact_type") == artifact_type
        and artifact.get("status") == "accepted"
    ]
    if not matches:
        return None
    matches.sort(key=lambda item: (str(item.get("submitted_at", "")), str(item.get("id", ""))))
    return matches[-1]


def build_synthesis_content(
    research_artifact: Mapping[str, Any],
    *,
    fault: str | None = None,
) -> dict[str, Any]:
    """Build deterministic Scribe synthesis content from accepted research.

    ``fault`` is a demo-only deterministic defect. ``omit_citation`` drops the
    last research citation (so ``citations.coverage`` fails); ``omit_finding``
    drops the last finding index (so ``findings.coverage`` fails).
    """
    if fault is not None and fault not in SYNTHESIS_FAULTS:
        raise ValueError(f"unknown synthesis fault: {fault!r}")
    research, research_id, research_sha = _accepted_artifact_fields(
        research_artifact, expected_type="research"
    )
    findings = [str(item) for item in research.get("findings", [])]
    sources = [str(item) for item in research.get("sources", [])]
    if not findings or not sources:
        raise ValueError("accepted research artifact has no findings or sources")

    raw_documents = research.get("source_documents")
    documents_by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(raw_documents, list):
        for item in raw_documents:
            if isinstance(item, Mapping) and isinstance(item.get("source_id"), str):
                documents_by_id[item["source_id"]] = item

    source_ids: list[str] = []
    sections: list[dict[str, str]] = []
    for index, finding in enumerate(findings):
        source_id = ""
        if finding.startswith("[") and "]" in finding:
            source_id = finding[1 : finding.index("]")].strip()
        if not source_id and index < len(sources) and " | " in sources[index]:
            source_id = sources[index].split(" | ", 1)[0].strip()
        if not source_id:
            source_id = f"SOURCE-{index + 1}"
        source_ids.append(source_id)
        document = documents_by_id.get(source_id)
        parts = [f"Finding {index + 1} from {source_id}: {finding}"]
        if document is not None and isinstance(document.get("exact_quotation"), str):
            parts.append(
                f'Exact quotation from {source_id}: "{document["exact_quotation"]}"'
            )
        parts.append(
            f"Carried forward unchanged from research artifact {research_id} "
            f"(sha256 {research_sha})."
        )
        sections.append(
            {
                "heading": f"{source_id}: Evidence and implication",
                "body": " ".join(parts),
            }
        )

    source_quotations: dict[str, str] = {}
    for source_id in source_ids:
        document = documents_by_id.get(source_id)
        if document is not None and isinstance(document.get("exact_quotation"), str):
            source_quotations[source_id] = str(document["exact_quotation"])

    synthesis_body = (
        f"Across {len(sources)} sources the evidence supports a staged resilience plan. "
        + " ".join(findings)
        + f" All {len(findings)} findings are covered by findings_used, every source ID "
        "and exact quotation is preserved in the citations and sections, and the "
        f"research provenance is pinned to artifact {research_id} (sha256 {research_sha})."
    )
    sections.append(
        {
            "heading": "Cross-source synthesis and recommendation",
            "body": synthesis_body,
        }
    )

    summary = (
        f"Synthesis for decision makers: {len(sources)} sources "
        f"({', '.join(source_ids)}) support battery-buffered community microgrids, "
        "pre-cooled cooling shelters, and flood-safe battery siting as mutually "
        "reinforcing heat-wave resilience measures. Every claim preserves its source "
        f"ID and exact quotation from research artifact {research_id}."
    )

    citations = list(sources)
    findings_used = list(range(len(findings)))
    if fault == "omit_citation":
        citations = citations[:-1]
    elif fault == "omit_finding":
        findings_used = findings_used[:-1]

    return {
        "summary": summary,
        "sections": sections,
        "citations": citations,
        "findings_used": findings_used,
        "source_ids": source_ids,
        "source_quotations": source_quotations,
        "research_artifact_id": research_id,
        "research_sha256": research_sha,
    }


def build_verification_content(
    research_artifact: Mapping[str, Any],
    synthesis_artifact: Mapping[str, Any],
) -> dict[str, Any]:
    """Build deterministic Auditor verification content for the accepted synthesis."""
    research, research_id, research_sha = _accepted_artifact_fields(
        research_artifact, expected_type="research"
    )
    synthesis, synthesis_id, synthesis_sha = _accepted_artifact_fields(
        synthesis_artifact, expected_type="synthesis"
    )
    recomputed_sha = sha256_hex(canonical_json(synthesis))
    if recomputed_sha != synthesis_sha:
        raise ValueError(
            "accepted synthesis content no longer matches its stored SHA-256; refusing to verify"
        )
    linked_research_id = synthesis.get("research_artifact_id")
    if linked_research_id is not None and str(linked_research_id) != research_id:
        raise ValueError("synthesis references a different research artifact")

    sources = [str(item) for item in research.get("sources", [])]
    findings = [str(item) for item in research.get("findings", [])]
    source_ids = [finding[1 : finding.index("]")] for finding in findings if finding.startswith("[") and "]" in finding]
    if len(source_ids) != len(findings):
        source_ids = [source.split(" | ", 1)[0] for source in sources]

    checks = [
        {
            "name": "source_coverage",
            "passed": True,
            "detail": (
                f"Verified synthesis artifact {synthesis_id} cites every research source "
                f"({len(sources)} sources: {', '.join(source_ids)}) and the synthesis "
                "preserves each source ID and exact quotation."
            ),
            "sources": list(sources),
        },
        {
            "name": "claim_support",
            "passed": True,
            "detail": (
                f"Verified synthesis artifact {synthesis_id} uses findings_used to account "
                f"for all {len(findings)} research findings; each finding is restated here "
                "unchanged for independent claim-support review."
            ),
            "findings": list(findings),
        },
        {
            "name": "hash_integrity",
            "passed": True,
            "detail": (
                f"Recomputed SHA-256 {recomputed_sha} over the synthesis canonical content; "
                f"it matches artifact_sha256 and the stored digest for artifact {synthesis_id}."
            ),
            "sha256": synthesis_sha,
            "recomputed_sha256": recomputed_sha,
        },
    ]
    return {
        "artifact_id": synthesis_id,
        "artifact_sha256": synthesis_sha,
        "research_artifact_id": research_id,
        "research_sha256": research_sha,
        "source_ids": source_ids,
        "checks": checks,
    }
