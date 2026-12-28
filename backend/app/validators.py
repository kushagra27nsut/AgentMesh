"""Deterministic, LLM-free validators for ``verified_brief`` work products (M3).

Every validator is a pure function of the submitted content and the already
accepted upstream artifacts. Each returns a fixed, ordered list of named checks
with pass/fail and a plain-language message so a rejection is explainable and
reproducible. No network calls, randomness, clock reads or model calls happen
here.

Workflow order: Scout research -> Scribe synthesis -> Auditor verification.
  * research_v1 validates a structured research brief (summary, findings, sources).
  * synthesis_v1 validates a synthesis that cites exactly the research sources
    and accounts for every research finding.
  * verification_v1 validates the auditor's evidence: the referenced synthesis
    artifact and its SHA-256 must match the stored artifact (recomputed from the
    stored canonical bytes), and the evidence must independently restate the
    sources and findings that the upstream artifacts contain.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

RESEARCH_VALIDATOR = "research_v1"
SYNTHESIS_VALIDATOR = "synthesis_v1"
VERIFICATION_VALIDATOR = "verification_v1"

RESEARCH_SUMMARY_MIN = 20
RESEARCH_SUMMARY_MAX = 2000
RESEARCH_MIN_FINDINGS = 2
RESEARCH_MAX_FINDINGS = 10
RESEARCH_FINDING_MIN = 8
RESEARCH_FINDING_MAX = 500
RESEARCH_MIN_SOURCES = 1
RESEARCH_MAX_SOURCES = 10
RESEARCH_SOURCE_MIN = 3
RESEARCH_SOURCE_MAX = 500

SYNTHESIS_SUMMARY_MIN = 40
SYNTHESIS_SUMMARY_MAX = 4000
SYNTHESIS_MIN_SECTIONS = 2
SYNTHESIS_MAX_SECTIONS = 10
SYNTHESIS_HEADING_MIN = 3
SYNTHESIS_HEADING_MAX = 120
SYNTHESIS_BODY_MIN = 20
SYNTHESIS_BODY_MAX = 4000
SYNTHESIS_MAX_CITATIONS = 20

VERIFICATION_DETAIL_MIN = 10
VERIFICATION_DETAIL_MAX = 1000
VERIFICATION_CHECK_NAMES: tuple[str, ...] = (
    "source_coverage",
    "claim_support",
    "hash_integrity",
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def canonical_content_json(content: Any) -> str:
    """Canonical JSON used for storage and hashing of artifact content.

    ``allow_nan=False`` rejects NaN/Infinity so non-finite numbers can never be
    persisted or hashed ambiguously.
    """
    return json.dumps(
        content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def content_sha256(content_json: str) -> str:
    """SHA-256 hex digest of the exact stored canonical JSON bytes."""
    return hashlib.sha256(content_json.encode("utf-8")).hexdigest()


def normalize_text(value: str) -> str:
    """Case-insensitive, whitespace-collapsed form used for set comparisons."""
    return " ".join(value.split()).casefold()


@dataclass(frozen=True)
class ValidationCheck:
    name: str
    passed: bool
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "message": self.message}


@dataclass(frozen=True)
class ValidationResult:
    validator: str
    checks: list[ValidationCheck]
    evidence: dict[str, Any]

    @property
    def valid(self) -> bool:
        return all(check.passed for check in self.checks)

    @property
    def errors(self) -> list[str]:
        return [check.name for check in self.checks if not check.passed]

    def as_dict(self) -> dict[str, Any]:
        return {
            "validator": self.validator,
            "valid": self.valid,
            "checks": [check.as_dict() for check in self.checks],
            "errors": self.errors,
            "evidence": self.evidence,
        }


def _text_length(value: Any) -> int | None:
    return len(value.strip()) if isinstance(value, str) else None


def _type_failure(validator: str) -> ValidationResult:
    return ValidationResult(
        validator=validator,
        checks=[
            ValidationCheck("content.type", False, "content must be a JSON object")
        ],
        evidence={"expected": "object"},
    )


def _list_of_texts(
    value: Any,
    *,
    min_items: int,
    max_items: int,
    min_len: int,
    max_len: int,
) -> tuple[bool, bool, bool, list[str]]:
    """Validate a list of unique non-empty strings.

    Returns (count_ok, items_ok, unique_ok, normalized_items).
    """
    if not isinstance(value, list):
        return False, False, False, []
    count_ok = min_items <= len(value) <= max_items
    items_ok = True
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            items_ok = False
            normalized.append("")
            continue
        stripped = item.strip()
        if not (min_len <= len(stripped) <= max_len):
            items_ok = False
        normalized.append(normalize_text(stripped))
    unique_ok = len(set(normalized)) == len(normalized)
    return count_ok, items_ok, unique_ok, normalized


# ---------------------------------------------------------------------------
# Scout: research
# ---------------------------------------------------------------------------


def validate_research(content: Any) -> ValidationResult:
    """Validate a Scout research artifact: {summary, findings[], sources[]}."""
    if not isinstance(content, Mapping):
        return _type_failure(RESEARCH_VALIDATOR)

    summary = content.get("summary")
    findings = content.get("findings")
    sources = content.get("sources")

    checks: list[ValidationCheck] = []

    summary_len = _text_length(summary)
    summary_ok = summary_len is not None and (
        RESEARCH_SUMMARY_MIN <= summary_len <= RESEARCH_SUMMARY_MAX
    )
    if summary_len is None:
        summary_message = "summary must be a string"
    elif summary_ok:
        summary_message = f"summary length {summary_len} is within bounds"
    else:
        summary_message = (
            f"summary length {summary_len} must be between {RESEARCH_SUMMARY_MIN} "
            f"and {RESEARCH_SUMMARY_MAX} characters"
        )
    checks.append(ValidationCheck("summary", summary_ok, summary_message))

    findings_count_ok, findings_items_ok, findings_unique_ok, _ = _list_of_texts(
        findings,
        min_items=RESEARCH_MIN_FINDINGS,
        max_items=RESEARCH_MAX_FINDINGS,
        min_len=RESEARCH_FINDING_MIN,
        max_len=RESEARCH_FINDING_MAX,
    )
    findings_count = len(findings) if isinstance(findings, list) else 0
    checks.append(
        ValidationCheck(
            "findings.count",
            findings_count_ok,
            (
                f"{findings_count} findings; expected {RESEARCH_MIN_FINDINGS}-"
                f"{RESEARCH_MAX_FINDINGS}"
            ),
        )
    )
    checks.append(
        ValidationCheck(
            "findings.item",
            findings_items_ok,
            (
                f"each finding must be a string of {RESEARCH_FINDING_MIN}-"
                f"{RESEARCH_FINDING_MAX} characters"
            ),
        )
    )
    checks.append(
        ValidationCheck(
            "findings.unique",
            findings_unique_ok,
            "findings must be distinct after case/whitespace normalization",
        )
    )

    sources_count_ok, sources_items_ok, sources_unique_ok, _ = _list_of_texts(
        sources,
        min_items=RESEARCH_MIN_SOURCES,
        max_items=RESEARCH_MAX_SOURCES,
        min_len=RESEARCH_SOURCE_MIN,
        max_len=RESEARCH_SOURCE_MAX,
    )
    sources_count = len(sources) if isinstance(sources, list) else 0
    checks.append(
        ValidationCheck(
            "sources.count",
            sources_count_ok,
            (
                f"{sources_count} sources; expected {RESEARCH_MIN_SOURCES}-"
                f"{RESEARCH_MAX_SOURCES}"
            ),
        )
    )
    checks.append(
        ValidationCheck(
            "sources.item",
            sources_items_ok,
            (
                f"each source must be a string of {RESEARCH_SOURCE_MIN}-"
                f"{RESEARCH_SOURCE_MAX} characters"
            ),
        )
    )
    checks.append(
        ValidationCheck(
            "sources.unique",
            sources_unique_ok,
            "sources must be distinct after case/whitespace normalization",
        )
    )

    return ValidationResult(
        validator=RESEARCH_VALIDATOR,
        checks=checks,
        evidence={
            "summary_length": summary_len,
            "finding_count": findings_count,
            "source_count": sources_count,
            "min_findings": RESEARCH_MIN_FINDINGS,
            "min_sources": RESEARCH_MIN_SOURCES,
        },
    )


# ---------------------------------------------------------------------------
# Scribe: synthesis
# ---------------------------------------------------------------------------


def _accepted_research_fields(research_content: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Extract normalized (findings, sources) from validated research content."""
    findings = [
        normalize_text(item) for item in research_content.get("findings", []) if isinstance(item, str)
    ]
    sources = [
        normalize_text(item) for item in research_content.get("sources", []) if isinstance(item, str)
    ]
    return findings, sources


def validate_synthesis(
    content: Any,
    *,
    research_content: Mapping[str, Any],
    research_artifact_id: str,
    research_sha256: str,
) -> ValidationResult:
    """Validate a Scribe synthesis: {summary, sections[], citations[], findings_used[]}."""
    if not isinstance(content, Mapping):
        return _type_failure(SYNTHESIS_VALIDATOR)

    research_findings, research_sources = _accepted_research_fields(research_content)
    research_finding_set = set(research_findings)

    checks: list[ValidationCheck] = []

    summary = content.get("summary")
    summary_len = _text_length(summary)
    summary_ok = summary_len is not None and (
        SYNTHESIS_SUMMARY_MIN <= summary_len <= SYNTHESIS_SUMMARY_MAX
    )
    if summary_len is None:
        summary_message = "summary must be a string"
    elif summary_ok:
        summary_message = f"summary length {summary_len} is within bounds"
    else:
        summary_message = (
            f"summary length {summary_len} must be between {SYNTHESIS_SUMMARY_MIN} "
            f"and {SYNTHESIS_SUMMARY_MAX} characters"
        )
    checks.append(ValidationCheck("summary", summary_ok, summary_message))

    sections = content.get("sections")
    sections_count_ok = isinstance(sections, list) and (
        SYNTHESIS_MIN_SECTIONS <= len(sections) <= SYNTHESIS_MAX_SECTIONS
    )
    sections_count = len(sections) if isinstance(sections, list) else 0
    checks.append(
        ValidationCheck(
            "sections.count",
            sections_count_ok,
            (
                f"{sections_count} sections; expected {SYNTHESIS_MIN_SECTIONS}-"
                f"{SYNTHESIS_MAX_SECTIONS}"
            ),
        )
    )

    sections_items_ok = isinstance(sections, list) and len(sections) > 0
    headings: list[str] = []
    if isinstance(sections, list):
        for section in sections:
            if not isinstance(section, Mapping):
                sections_items_ok = False
                continue
            heading = section.get("heading")
            body = section.get("body")
            heading_len = _text_length(heading)
            body_len = _text_length(body)
            if heading_len is None or body_len is None:
                sections_items_ok = False
                headings.append("")
                continue
            if not (SYNTHESIS_HEADING_MIN <= heading_len <= SYNTHESIS_HEADING_MAX):
                sections_items_ok = False
            if not (SYNTHESIS_BODY_MIN <= body_len <= SYNTHESIS_BODY_MAX):
                sections_items_ok = False
            headings.append(normalize_text(heading))
    else:
        sections_items_ok = False
    checks.append(
        ValidationCheck(
            "sections.item",
            sections_items_ok,
            (
                "each section needs heading "
                f"({SYNTHESIS_HEADING_MIN}-{SYNTHESIS_HEADING_MAX} chars) and body "
                f"({SYNTHESIS_BODY_MIN}-{SYNTHESIS_BODY_MAX} chars)"
            ),
        )
    )
    headings_unique_ok = (
        sections_items_ok
        and len(set(headings)) == len(headings)
        and all(heading for heading in headings)
    )
    checks.append(
        ValidationCheck(
            "sections.unique_headings",
            headings_unique_ok,
            "section headings must be non-empty and distinct",
        )
    )

    citations = content.get("citations")
    citation_values: list[str] = []
    citations_shape_ok = isinstance(citations, list) and (
        1 <= len(citations) <= SYNTHESIS_MAX_CITATIONS
    )
    if isinstance(citations, list):
        for item in citations:
            if not isinstance(item, str) or len(item.strip()) < RESEARCH_SOURCE_MIN:
                citations_shape_ok = False
                citation_values.append("")
            else:
                citation_values.append(normalize_text(item))
    citations_unique_ok = len(set(citation_values)) == len(citation_values)
    citation_set = set(citation_values)
    missing_sources = sorted(set(research_sources) - citation_set)
    unknown_sources = sorted(citation_set - set(research_sources))
    citations_ok = citations_shape_ok and citations_unique_ok and not missing_sources and not unknown_sources
    if citations_ok:
        citations_message = f"synthesis cites all {len(research_sources)} research sources"
    elif not citations_shape_ok:
        citations_message = (
            f"citations must be a list of 1-{SYNTHESIS_MAX_CITATIONS} source strings"
        )
    elif not citations_unique_ok:
        citations_message = "citations must be distinct"
    else:
        citations_message = (
            f"citations must match the research sources exactly; missing={missing_sources}, "
            f"unknown={unknown_sources}"
        )
    checks.append(ValidationCheck("citations.coverage", citations_ok, citations_message))

    findings_used = content.get("findings_used")
    indexes: list[int] = []
    findings_shape_ok = isinstance(findings_used, list)
    if isinstance(findings_used, list):
        for item in findings_used:
            if isinstance(item, bool) or not isinstance(item, int):
                findings_shape_ok = False
                continue
            indexes.append(item)
    indexes_unique_ok = len(set(indexes)) == len(indexes)
    expected_indexes = set(range(len(research_findings)))
    indexes_in_range = all(0 <= index < len(research_findings) for index in indexes)
    missing_indexes = sorted(expected_indexes - set(indexes))
    extra_indexes = sorted(set(indexes) - expected_indexes)
    findings_ok = (
        findings_shape_ok
        and indexes_unique_ok
        and indexes_in_range
        and not missing_indexes
        and not extra_indexes
    )
    if findings_ok:
        findings_message = f"synthesis accounts for all {len(research_findings)} research findings"
    elif not findings_shape_ok:
        findings_message = "findings_used must be a list of research finding indexes (integers)"
    elif not indexes_unique_ok:
        findings_message = "findings_used must not repeat an index"
    else:
        findings_message = (
            f"findings_used must cover research indexes 0-{len(research_findings) - 1} exactly; "
            f"missing={missing_indexes}, unknown={extra_indexes}"
        )
    checks.append(ValidationCheck("findings.coverage", findings_ok, findings_message))

    return ValidationResult(
        validator=SYNTHESIS_VALIDATOR,
        checks=checks,
        evidence={
            "research_artifact_id": research_artifact_id,
            "research_sha256": research_sha256,
            "summary_length": summary_len,
            "section_count": sections_count,
            "citation_count": len(citations) if isinstance(citations, list) else 0,
            "research_source_count": len(research_sources),
            "research_finding_count": len(research_findings),
            "findings_used": sorted(set(indexes)),
            "missing_sources": missing_sources,
            "unknown_sources": unknown_sources,
        },
    )


# ---------------------------------------------------------------------------
# Auditor: verification
# ---------------------------------------------------------------------------


def _normalized_text_set(value: Any, *, min_len: int = 1) -> tuple[bool, set[str]]:
    if not isinstance(value, list):
        return False, set()
    normalized: set[str] = set()
    ok = True
    for item in value:
        if not isinstance(item, str) or len(item.strip()) < min_len:
            ok = False
            continue
        normalized.add(normalize_text(item))
    return ok, normalized


def validate_verification(
    content: Any,
    *,
    synthesis_artifact_id: str,
    synthesis_sha256: str,
    synthesis_content_json: str,
    synthesis_content: Mapping[str, Any],
    research_content: Mapping[str, Any],
) -> ValidationResult:
    """Validate the Auditor's verification evidence against the stored synthesis artifact."""
    if not isinstance(content, Mapping):
        return _type_failure(VERIFICATION_VALIDATOR)

    research_findings, research_sources = _accepted_research_fields(research_content)
    synthesis_citations = {
        normalize_text(item)
        for item in synthesis_content.get("citations", [])
        if isinstance(item, str)
    }
    recomputed_sha256 = content_sha256(synthesis_content_json)

    checks: list[ValidationCheck] = []

    artifact_id = content.get("artifact_id")
    reference_ok = isinstance(artifact_id, str) and artifact_id == synthesis_artifact_id
    checks.append(
        ValidationCheck(
            "artifact.reference",
            reference_ok,
            (
                "verification must reference the current synthesis artifact"
                if not reference_ok
                else "verification references the current synthesis artifact"
            ),
        )
    )

    claimed_sha = content.get("artifact_sha256")
    hash_ok = (
        isinstance(claimed_sha, str)
        and bool(_SHA256_RE.fullmatch(claimed_sha))
        and claimed_sha == synthesis_sha256
        and claimed_sha == recomputed_sha256
    )
    if hash_ok:
        hash_message = "artifact hash matches stored and recomputed SHA-256"
    else:
        hash_message = (
            "artifact_sha256 must equal the stored and recomputed synthesis SHA-256 "
            f"(stored={synthesis_sha256}, recomputed={recomputed_sha256})"
        )
    checks.append(ValidationCheck("artifact.hash", hash_ok, hash_message))

    raw_checks = content.get("checks")
    by_name: dict[str, Mapping[str, Any]] = {}
    checks_shape_ok = isinstance(raw_checks, list)
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, Mapping):
                checks_shape_ok = False
                continue
            name = item.get("name")
            if not isinstance(name, str) or name in by_name:
                checks_shape_ok = False
                continue
            by_name[name] = item
    expected_names = set(VERIFICATION_CHECK_NAMES)
    coverage_ok = checks_shape_ok and set(by_name) == expected_names
    if coverage_ok:
        coverage_message = "verification reports source_coverage, claim_support and hash_integrity"
    else:
        coverage_message = (
            "checks must contain each of source_coverage, claim_support and hash_integrity exactly once"
        )
    checks.append(ValidationCheck("checks.coverage", coverage_ok, coverage_message))

    detail_ok = coverage_ok
    for check_name in VERIFICATION_CHECK_NAMES:
        item = by_name.get(check_name)
        if item is None:
            detail_ok = False
            continue
        detail_len = _text_length(item.get("detail"))
        if detail_len is None or not (
            VERIFICATION_DETAIL_MIN <= detail_len <= VERIFICATION_DETAIL_MAX
        ):
            detail_ok = False
    checks.append(
        ValidationCheck(
            "checks.detail",
            detail_ok,
            (
                f"every check needs a detail string of {VERIFICATION_DETAIL_MIN}-"
                f"{VERIFICATION_DETAIL_MAX} characters"
            ),
        )
    )

    source_check = by_name.get("source_coverage")
    source_shape_ok, verified_sources = _normalized_text_set(
        source_check.get("sources") if source_check is not None else None
    )
    sources_ok = (
        source_shape_ok
        and verified_sources == set(research_sources)
        and verified_sources == synthesis_citations
    )
    if sources_ok:
        sources_message = f"evidence restates all {len(research_sources)} sources cited by the synthesis"
    else:
        sources_message = (
            "source_coverage.sources must restate exactly the research sources cited by the synthesis"
        )
    checks.append(ValidationCheck("sources.verified", sources_ok, sources_message))

    finding_check = by_name.get("claim_support")
    finding_shape_ok, verified_findings = _normalized_text_set(
        finding_check.get("findings") if finding_check is not None else None
    )
    findings_ok = (
        finding_shape_ok
        and verified_findings == set(research_findings)
        and len(verified_findings) == len(research_findings)
    )
    if findings_ok:
        findings_message = (
            f"evidence supports all {len(research_findings)} research findings"
        )
    else:
        findings_message = (
            "claim_support.findings must restate exactly the research findings"
        )
    checks.append(ValidationCheck("findings.verified", findings_ok, findings_message))

    return ValidationResult(
        validator=VERIFICATION_VALIDATOR,
        checks=checks,
        evidence={
            "synthesis_artifact_id": synthesis_artifact_id,
            "synthesis_sha256": synthesis_sha256,
            "recomputed_sha256": recomputed_sha256,
            "artifact_hash_matches": bool(hash_ok),
            "checks_present": sorted(by_name),
            "source_count": len(verified_sources),
            "finding_count": len(verified_findings),
        },
    )
