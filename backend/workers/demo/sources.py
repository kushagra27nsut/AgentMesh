"""Deterministic synthetic source corpus for the M4 verified-brief demo.

These documents are fictional and offline. They exist so the Scout, Scribe and
Auditor produce reproducible work without network access or model calls. Each
document has a stable source ID, an exact quotation that every downstream
artifact must preserve verbatim, and a finding the synthesis must account for.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from ..content import SourceDocument, sources_to_json

DEMO_TASK_TITLE = "Heat-Wave Resilience Verified Brief"
DEMO_TASK_DESCRIPTION = (
    "Using the offline synthetic source corpus, produce a verified brief on "
    "municipal heat-wave resilience. Preserve every source ID and exact "
    "quotation from research through synthesis and verification."
)
DEMO_ACCEPT_REASON = (
    "Verified brief accepted after the primary Scribe's citation gap and "
    "independent Understudy Scribe recovery."
)

SYNTHETIC_SOURCES: tuple[SourceDocument, ...] = (
    SourceDocument(
        source_id="SRC-001",
        title="Cooling Center Utilization During Peak Heat Events",
        publisher="Riverbend Public Health Institute",
        year=2025,
        url="https://synthetic.example/riverbend/cooling-centers-2025",
        exact_quotation=(
            "Pre-cooled community cooling centers cut heat-related emergency "
            "visits by 31 percent during three-day heat waves."
        ),
        finding=(
            "[SRC-001] Pre-cooling community cooling centers reduced "
            "heat-related emergency visits by 31 percent across three-day heat "
            "waves, according to the Riverbend Public Health Institute (2025)."
        ),
    ),
    SourceDocument(
        source_id="SRC-002",
        title="Battery-Buffered Microgrids for Resilient Clinics",
        publisher="Lakeline Energy Lab",
        year=2024,
        url="https://synthetic.example/lakeline/clinic-microgrids-2024",
        exact_quotation=(
            "Clinics with 24 hours of battery backup maintained continuous "
            "refrigeration and telemetry throughout a 52-hour grid outage."
        ),
        finding=(
            "[SRC-002] Clinics with 24 hours of battery backup sustained "
            "refrigeration and telemetry through a 52-hour outage in Lakeline "
            "Energy Lab's 2024 field study."
        ),
    ),
    SourceDocument(
        source_id="SRC-003",
        title="Flood-Safe Siting of Community Battery Storage",
        publisher="Cedar County Resilience Office",
        year=2026,
        url="https://synthetic.example/cedar-county/battery-siting-2026",
        exact_quotation=(
            "Elevating community battery enclosures 1.2 meters above base flood "
            "elevation prevented flood ingress in all 14 modeled scenarios."
        ),
        finding=(
            "[SRC-003] Raising community battery enclosures 1.2 meters above "
            "base flood elevation prevented flood ingress in all 14 Cedar County "
            "(2026) modeled scenarios."
        ),
    ),
)


def synthetic_documents() -> list[SourceDocument]:
    """Return a fresh ordered copy of the built-in synthetic corpus."""
    return sorted(SYNTHETIC_SOURCES, key=lambda document: document.source_id)


def write_sources(
    output_dir: str | Path, documents: Sequence[SourceDocument] | None = None
) -> Path:
    """Write synthetic sources as deterministic JSON and return the file path."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "sources.json"
    chosen = list(documents) if documents is not None else synthetic_documents()
    ordered = sorted(chosen, key=lambda document: document.source_id)
    path.write_text(
        json.dumps(sources_to_json(ordered), indent=2, sort_keys=True, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    return path
