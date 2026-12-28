"""M3 unit tests: deterministic research, synthesis and verification validators."""

from __future__ import annotations

import copy
import hashlib

import pytest

from app import validators
from app.validators import (
    RESEARCH_VALIDATOR,
    SYNTHESIS_VALIDATOR,
    VERIFICATION_VALIDATOR,
    canonical_content_json,
    content_sha256,
    validate_research,
    validate_synthesis,
    validate_verification,
)

RESEARCH = {
    "summary": "Primary sources agree that distributed agents need signed identity.",
    "findings": [
        "Finding one: signed requests bind method, path, body and nonce.",
        "Finding two: independent verifiers reproduce every hash deterministically.",
    ],
    "sources": ["https://example.test/paper-a", "https://example.test/paper-b"],
}


def _synthesis(**overrides):
    content = {
        "summary": "The brief combines both findings and cites every research source explicitly.",
        "sections": [
            {"heading": "Identity", "body": "Signed requests bind method, path, body and nonce."},
            {"heading": "Verification", "body": "Independent verifiers reproduce every hash deterministically."},
        ],
        "citations": list(RESEARCH["sources"]),
        "findings_used": [0, 1],
    }
    content.update(overrides)
    return content


def _synthesis_json(**overrides) -> str:
    return canonical_content_json(_synthesis(**overrides))


def _verification(synthesis_json: str | None = None, **overrides):
    stored = synthesis_json if synthesis_json is not None else _synthesis_json()
    sha = content_sha256(stored)
    content = {
        "artifact_id": "synthesis-artifact-id",
        "artifact_sha256": sha,
        "checks": [
            {
                "name": "source_coverage",
                "detail": "Every research source appears unchanged in the synthesis citations.",
                "sources": list(RESEARCH["sources"]),
            },
            {
                "name": "claim_support",
                "detail": "Both research findings are accounted for by the synthesis sections.",
                "findings": list(RESEARCH["findings"]),
            },
            {
                "name": "hash_integrity",
                "detail": "The stored synthesis content hashes to the claimed SHA-256 digest.",
                "sha256": sha,
            },
        ],
    }
    content.update(overrides)
    return content


def _verify(synthesis_json: str | None = None, **overrides):
    stored = synthesis_json if synthesis_json is not None else _synthesis_json()
    import json

    return validate_verification(
        _verification(synthesis_json=stored, **overrides),
        synthesis_artifact_id="synthesis-artifact-id",
        synthesis_sha256=content_sha256(stored),
        synthesis_content_json=stored,
        synthesis_content=json.loads(stored),
        research_content=copy.deepcopy(RESEARCH),
    )


# ---------------------------------------------------------------------------
# Canonical JSON and hashing
# ---------------------------------------------------------------------------


def test_canonical_json_is_key_order_independent_and_hash_is_sha256_of_utf8() -> None:
    first = canonical_content_json({"b": 1, "a": {"z": True, "y": "é"}})
    second = canonical_content_json({"a": {"y": "é", "z": True}, "b": 1})
    assert first == second
    assert first == '{"a":{"y":"é","z":true},"b":1}'
    assert content_sha256(first) == hashlib.sha256(first.encode("utf-8")).hexdigest()
    # Any content change changes the hash.
    assert content_sha256(first) != content_sha256(canonical_content_json({"a": {"y": "è", "z": True}, "b": 1}))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_canonical_json_rejects_non_finite_numbers(bad: float) -> None:
    with pytest.raises(ValueError):
        canonical_content_json({"value": bad})


# ---------------------------------------------------------------------------
# Research validator (Scout)
# ---------------------------------------------------------------------------


def test_research_validator_accepts_well_formed_research() -> None:
    result = validate_research(copy.deepcopy(RESEARCH))
    assert result.validator == RESEARCH_VALIDATOR
    assert result.valid is True
    assert result.errors == []
    assert [check.name for check in result.checks] == [
        "summary",
        "findings.count",
        "findings.item",
        "findings.unique",
        "sources.count",
        "sources.item",
        "sources.unique",
    ]
    payload = result.as_dict()
    assert payload["valid"] is True
    assert payload["evidence"] == {
        "summary_length": len(RESEARCH["summary"]),
        "finding_count": 2,
        "source_count": 2,
        "min_findings": 2,
        "min_sources": 1,
    }
    assert all(set(check) == {"name", "passed", "message"} for check in payload["checks"])


def test_research_validator_rejects_non_object_content() -> None:
    for content in (None, [], "text", 42):
        result = validate_research(content)
        assert result.valid is False
        assert result.errors == ["content.type"]
        assert result.validator == RESEARCH_VALIDATOR


@pytest.mark.parametrize(
    ("mutate", "expected_error"),
    [
        (lambda c: c.update(summary="too short"), "summary"),
        (lambda c: c.update(summary="x" * 2001), "summary"),
        (lambda c: c.update(summary=None), "summary"),
        (lambda c: c.update(findings=["only one finding here"]), "findings.count"),
        (lambda c: c.update(findings=[f"finding number {i} is long enough" for i in range(11)]), "findings.count"),
        (lambda c: c.update(findings=c["findings"] + ["short"]), "findings.item"),
        (lambda c: c.update(findings=["Same finding text here", "  same   FINDING text here "]), "findings.unique"),
        (lambda c: c.update(findings=c["findings"] + [123]), "findings.item"),
        (lambda c: c.update(findings="not a list"), "findings.count"),
        (lambda c: c.update(sources=[]), "sources.count"),
        (lambda c: c.update(sources=[f"https://example.test/s{i}" for i in range(11)]), "sources.count"),
        (lambda c: c.update(sources=["ab"]), "sources.item"),
        (lambda c: c.update(sources=["https://example.test/a", "  HTTPS://EXAMPLE.TEST/A "]), "sources.unique"),
        (lambda c: c.update(sources=[None]), "sources.item"),
    ],
)
def test_research_validator_reports_each_rule(mutate, expected_error: str) -> None:
    content = copy.deepcopy(RESEARCH)
    mutate(content)
    result = validate_research(content)
    assert result.valid is False
    assert expected_error in result.errors
    failed = [check for check in result.checks if not check.passed]
    assert expected_error in [check.name for check in failed]


def test_research_validator_ignores_unknown_keys_and_checks_boundaries() -> None:
    content = copy.deepcopy(RESEARCH)
    content["extra"] = {"ignored": True}
    assert validate_research(content).valid is True

    boundary = {
        "summary": "s" * 20,
        "findings": ["f" * 8, "g" * 500],
        "sources": ["src"],
    }
    assert validate_research(boundary).valid is True
    boundary["summary"] = "s" * 19
    assert "summary" in validate_research(boundary).errors


# ---------------------------------------------------------------------------
# Synthesis validator (Scribe)
# ---------------------------------------------------------------------------


def test_synthesis_validator_accepts_research_grounded_synthesis() -> None:
    stored = _synthesis_json()
    result = validate_synthesis(
        _synthesis(),
        research_content=copy.deepcopy(RESEARCH),
        research_artifact_id="research-artifact-id",
        research_sha256="a" * 64,
    )
    assert result.validator == SYNTHESIS_VALIDATOR
    assert result.valid is True, result.errors
    assert [check.name for check in result.checks] == [
        "summary",
        "sections.count",
        "sections.item",
        "sections.unique_headings",
        "citations.coverage",
        "findings.coverage",
    ]
    assert result.evidence["research_artifact_id"] == "research-artifact-id"
    assert result.evidence["research_sha256"] == "a" * 64
    assert result.evidence["research_finding_count"] == 2
    assert result.evidence["research_source_count"] == 2
    assert result.evidence["findings_used"] == [0, 1]
    assert result.evidence["missing_sources"] == []
    assert result.evidence["unknown_sources"] == []
    assert content_sha256(stored) == content_sha256(canonical_content_json(_synthesis()))


def test_synthesis_validator_rejects_non_object_content() -> None:
    result = validate_synthesis(
        ["not", "an", "object"],
        research_content=RESEARCH,
        research_artifact_id="r",
        research_sha256="a" * 64,
    )
    assert result.valid is False
    assert result.errors == ["content.type"]


def _validate_synthesis_content(content) -> validators.ValidationResult:
    return validate_synthesis(
        content,
        research_content=copy.deepcopy(RESEARCH),
        research_artifact_id="r",
        research_sha256="a" * 64,
    )


@pytest.mark.parametrize(
    ("mutate", "expected_error"),
    [
        (lambda c: c.update(summary="too short to pass"), "summary"),
        (lambda c: c.update(sections=[c["sections"][0]]), "sections.count"),
        (lambda c: c.update(sections=[{"heading": "No body section", "body": "tiny"}]), "sections.item"),
        (lambda c: c.update(sections=[{"heading": "ab", "body": "x" * 30}, {"heading": "Other", "body": "y" * 30}]), "sections.item"),
        (lambda c: c.update(sections=[{"heading": "Same", "body": "x" * 30}, {"heading": "  same ", "body": "y" * 30}]), "sections.unique_headings"),
        (lambda c: c.update(sections=["not an object", "also not"]), "sections.item"),
        (lambda c: c.update(citations=[RESEARCH["sources"][0]]), "citations.coverage"),
        (lambda c: c.update(citations=[]), "citations.coverage"),
        (lambda c: c.update(citations=RESEARCH["sources"] + ["https://example.test/unknown"]), "citations.coverage"),
        (lambda c: c.update(citations=[RESEARCH["sources"][0], "  " + RESEARCH["sources"][0].upper()]), "citations.coverage"),
        (lambda c: c.update(findings_used=[0]), "findings.coverage"),
        (lambda c: c.update(findings_used=[0, 1, 2]), "findings.coverage"),
        (lambda c: c.update(findings_used=[0, 0]), "findings.coverage"),
        (lambda c: c.update(findings_used=[0, True]), "findings.coverage"),
        (lambda c: c.update(findings_used=[0, "1"]), "findings.coverage"),
        (lambda c: c.update(findings_used="both"), "findings.coverage"),
    ],
)
def test_synthesis_validator_reports_each_rule(mutate, expected_error: str) -> None:
    content = _synthesis()
    mutate(content)
    result = _validate_synthesis_content(content)
    assert result.valid is False
    assert expected_error in result.errors
    assert any(
        check.name == expected_error and not check.passed for check in result.checks
    )


def test_synthesis_validator_accepts_any_order_and_case_of_citations_and_indexes() -> None:
    content = _synthesis(
        citations=[RESEARCH["sources"][1].upper(), RESEARCH["sources"][0]],
        findings_used=[1, 0],
    )
    result = _validate_synthesis_content(content)
    assert result.valid is True, result.errors
    assert result.evidence["findings_used"] == [0, 1]


def test_synthesis_validator_is_deterministic() -> None:
    first = _validate_synthesis_content(_synthesis()).as_dict()
    second = _validate_synthesis_content(_synthesis()).as_dict()
    assert first == second


# ---------------------------------------------------------------------------
# Verification validator (Auditor)
# ---------------------------------------------------------------------------


def test_verification_validator_accepts_evidence_bound_to_current_synthesis() -> None:
    stored = _synthesis_json()
    result = _verify(stored)
    assert result.validator == VERIFICATION_VALIDATOR
    assert result.valid is True, result.errors
    assert [check.name for check in result.checks] == [
        "artifact.reference",
        "artifact.hash",
        "checks.coverage",
        "checks.detail",
        "sources.verified",
        "findings.verified",
    ]
    sha = content_sha256(stored)
    assert result.evidence == {
        "synthesis_artifact_id": "synthesis-artifact-id",
        "synthesis_sha256": sha,
        "recomputed_sha256": sha,
        "artifact_hash_matches": True,
        "checks_present": ["claim_support", "hash_integrity", "source_coverage"],
        "source_count": 2,
        "finding_count": 2,
    }


def test_verification_validator_rejects_non_object_content() -> None:
    import json

    stored = _synthesis_json()
    result = validate_verification(
        "not an object",
        synthesis_artifact_id="synthesis-artifact-id",
        synthesis_sha256=content_sha256(stored),
        synthesis_content_json=stored,
        synthesis_content=json.loads(stored),
        research_content=RESEARCH,
    )
    assert result.valid is False
    assert result.errors == ["content.type"]


def test_verification_rejects_reference_to_another_artifact_id() -> None:
    result = _verify(artifact_id="some-other-artifact")
    assert result.valid is False
    assert result.errors == ["artifact.reference"]
    assert result.evidence["artifact_hash_matches"] is True


def test_verification_rejects_wrong_hash_even_when_claimed_hash_is_well_formed() -> None:
    result = _verify(artifact_sha256="b" * 64)
    assert result.valid is False
    assert result.errors == ["artifact.hash"]
    assert result.evidence["artifact_hash_matches"] is False
    assert result.evidence["recomputed_sha256"] == result.evidence["synthesis_sha256"]


def test_verification_detects_tampered_stored_synthesis_bytes() -> None:
    """The stored bytes are re-hashed: a stale claim cannot vouch for edited content."""
    original_json = _synthesis_json()
    original_sha = content_sha256(original_json)
    tampered_json = _synthesis_json(summary="Tampered summary content that was edited after acceptance.")
    assert tampered_json != original_json
    import json

    result = validate_verification(
        _verification(synthesis_json=tampered_json, artifact_sha256=original_sha),
        synthesis_artifact_id="synthesis-artifact-id",
        synthesis_sha256=original_sha,
        synthesis_content_json=tampered_json,
        synthesis_content=json.loads(tampered_json),
        research_content=copy.deepcopy(RESEARCH),
    )
    assert result.valid is False
    assert result.errors == ["artifact.hash"]
    assert result.evidence["synthesis_sha256"] == original_sha
    assert result.evidence["recomputed_sha256"] == content_sha256(tampered_json)
    assert result.evidence["recomputed_sha256"] != original_sha


@pytest.mark.parametrize(
    ("mutate", "expected_error"),
    [
        (lambda c: c.update(artifact_sha256="XYZ"), "artifact.hash"),
        (lambda c: c.update(artifact_sha256=None), "artifact.hash"),
        (lambda c: c.update(checks=c["checks"][:2]), "checks.coverage"),
        (lambda c: c.update(checks=c["checks"] + [c["checks"][0]]), "checks.coverage"),
        (lambda c: c.update(checks=[{"name": "source_coverage", "detail": "x" * 20}, {"name": "claim_support", "detail": "y" * 20}, {"name": "unexpected_check", "detail": "z" * 20}]), "checks.coverage"),
        (lambda c: c.update(checks="not a list"), "checks.coverage"),
    ],
)
def test_verification_check_shape_rules(mutate, expected_error: str) -> None:
    content = _verification()
    mutate(content)
    import json

    stored = _synthesis_json()
    result = validate_verification(
        content,
        synthesis_artifact_id="synthesis-artifact-id",
        synthesis_sha256=content_sha256(stored),
        synthesis_content_json=stored,
        synthesis_content=json.loads(stored),
        research_content=copy.deepcopy(RESEARCH),
    )
    assert result.valid is False
    assert expected_error in result.errors


@pytest.mark.parametrize("index", [0, 1, 2])
def test_verification_requires_substantive_detail_for_every_check(index: int) -> None:
    content = _verification()
    content["checks"][index]["detail"] = "short"
    result = _verify_for_content(content)
    assert result.valid is False
    assert result.errors == ["checks.detail"]


def _verify_for_content(content):
    import json

    stored = _synthesis_json()
    return validate_verification(
        content,
        synthesis_artifact_id="synthesis-artifact-id",
        synthesis_sha256=content_sha256(stored),
        synthesis_content_json=stored,
        synthesis_content=json.loads(stored),
        research_content=copy.deepcopy(RESEARCH),
    )


def test_verification_must_restate_exact_sources_and_findings() -> None:
    content = _verification()
    content["checks"][0]["sources"] = [RESEARCH["sources"][0]]
    result = _verify_for_content(content)
    assert result.valid is False
    assert result.errors == ["sources.verified"]

    content = _verification()
    content["checks"][0]["sources"] = RESEARCH["sources"] + ["https://example.test/extra"]
    assert _verify_for_content(content).errors == ["sources.verified"]

    content = _verification()
    content["checks"][1]["findings"] = [RESEARCH["findings"][0], "An invented finding that does not exist"]
    assert _verify_for_content(content).errors == ["findings.verified"]

    content = _verification()
    content["checks"][1]["findings"] = "not a list"
    assert _verify_for_content(content).errors == ["findings.verified"]
