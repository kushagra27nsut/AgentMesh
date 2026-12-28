"""M6 live-API attack demonstration tests.

These tests drive the real FastAPI application through the same public operator
and Ed25519-signed agent HTTP APIs used by ``python -m workers.attacks``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workers.attacks import AttackError, run_attacks

TEST_BASE_URL = "http://testserver"


def _run_injected(client: TestClient, output_dir: Path, **overrides):
    admin_token = client.app.state.settings.admin_token
    return run_attacks(
        output_dir=output_dir,
        base_url=TEST_BASE_URL,
        admin_token=admin_token,
        http_client_factory=lambda: client,
        **overrides,
    )


def test_attack_orchestrator_runs_all_suites_with_injected_client(
    client: TestClient, tmp_path: Path
) -> None:
    report = _run_injected(client, tmp_path)

    assert report["attacks"] == "agentmesh-m6-live-api-attacks"
    assert report["server"]["mode"] == "test-client"
    assert report["suite_order"] == ["impersonation", "fake_reviews", "bad_work"]
    assert report["summary"]["passed"] is True, report["summary"]["failed_checks"]
    assert report["summary"]["suites_total"] == 3
    assert report["summary"]["suites_passed"] == 3
    assert report["summary"]["cases_total"] == 16
    assert report["summary"]["cases_passed"] == 16
    assert report["summary"]["failed_checks"] == []
    assert report["final_audit_verify"]["valid"] is True

    suites = {suite["id"]: suite for suite in report["suites"]}
    assert [suite["id"] for suite in report["suites"]] == [
        "impersonation",
        "fake_reviews",
        "bad_work",
    ]
    assert all(suite["passed"] is True for suite in suites.values())

    # --- Impersonation -------------------------------------------------
    impersonation = suites["impersonation"]
    assert impersonation["state_evidence"]["unchanged"] is True
    assert len(impersonation["attacks"]) == 3
    assert [attack["id"] for attack in impersonation["attacks"]] == [
        "invalid_signature",
        "identity_key_mismatch",
        "tampered_signed_request",
    ]
    for attack in impersonation["attacks"]:
        assert attack["passed"] is True, attack["checks"]
        assert attack["observed_response"]["status"] == 401
        assert attack["observed_response"]["error"]["code"] == "invalid_signature"
        assert attack["state_changed"] is False
        assert attack["audit"]["actions"] == ["auth.failed"]
        assert attack["audit"]["entries"][0]["data"]["reason"] == "invalid_signature"
        assert attack["audit"]["verify"]["valid"] is True
    assert impersonation["audit_evidence"]["actions"] == {"auth.failed": 3}
    assert impersonation["state_evidence"]["before"]["reviews"] == []
    assert impersonation["state_evidence"]["after"]["reviews"] == []

    # --- Fake reviews --------------------------------------------------
    fake_reviews = suites["fake_reviews"]
    fake_attacks = {attack["id"]: attack for attack in fake_reviews["attacks"]}
    assert [attack["id"] for attack in fake_reviews["attacks"]] == [
        "premature_review_before_completion",
        "self_review",
        "unauthorized_outsider_review",
        "unauthorized_reviewee",
        "missing_review_permission",
        "payload_injects_trust_and_weight",
        "invalid_rating_out_of_range",
        "permitted_review_scribe_to_target",
        "permitted_review_auditor_to_target",
        "permitted_review_same_owner_discounted",
        "duplicate_review",
        "reciprocal_review_ring_discounted",
    ]
    rejected_expected = {
        "premature_review_before_completion": (409, "task_not_completed"),
        "self_review": (403, "review_not_eligible"),
        "unauthorized_outsider_review": (403, "review_not_eligible"),
        "unauthorized_reviewee": (403, "review_not_eligible"),
        "missing_review_permission": (403, "missing_permission"),
        "payload_injects_trust_and_weight": (422, "validation_error"),
        "invalid_rating_out_of_range": (422, "validation_error"),
        "duplicate_review": (409, "review_already_exists"),
    }
    domain_rejection_reasons = {
        "premature_review_before_completion": "task_not_completed",
        "self_review": "self_review",
        "unauthorized_outsider_review": "reviewer_not_completed_participant",
        "unauthorized_reviewee": "reviewee_not_completed_participant",
        "duplicate_review": "review_already_exists",
    }
    for case_id, (status, code) in rejected_expected.items():
        case = fake_attacks[case_id]
        assert case["passed"] is True, case["checks"]
        assert case["observed_response"]["status"] == status
        assert case["observed_response"]["error"]["code"] == code
        assert case["state_changed"] is False
        assert "review.created" not in case["audit"]["actions"]
        assert "trust.updated" not in case["audit"]["actions"]
        assert case["audit"]["verify"]["valid"] is True
        if case_id in domain_rejection_reasons:
            assert case["audit"]["actions"] == ["review.rejected"]
            entry = case["audit"]["entries"][0]
            assert entry["action"] == "review.rejected"
            assert entry["actor_id"] == case["actor_agent_id"]
            assert entry["data"] == {
                "reviewer_agent_id": case["actor_agent_id"],
                "reviewee_agent_id": case["request"]["payload"]["reviewee_agent_id"],
                "task_id": fake_reviews["setup"]["task_id"],
                "reason": domain_rejection_reasons[case_id],
                "rejected_at": entry["data"]["rejected_at"],
            }
            assert entry["ts"] and entry["data"]["rejected_at"]
    assert fake_attacks["missing_review_permission"]["audit"]["actions"] == [
        "auth.permission_denied"
    ]
    assert fake_attacks["payload_injects_trust_and_weight"]["audit"]["actions"] == []
    assert fake_attacks["invalid_rating_out_of_range"]["audit"]["actions"] == []
    assert fake_attacks["self_review"]["observed_response"]["error"]["details"] == {
        "reason": "self_review"
    }
    assert fake_attacks["duplicate_review"]["observed_response"]["error"]["details"][
        "review_id"
    ] == fake_attacks["permitted_review_scribe_to_target"]["review_id"]
    assert fake_reviews["final_trust"]["target"]["trust_score"] == 0.566667
    assert fake_reviews["final_trust"]["target"]["reputation"]["successes"] == 1
    assert fake_reviews["final_trust"]["target"]["reputation"]["failures"] == 0
    assert (
        fake_reviews["final_trust"]["target"]["reputation"]["review_adjustment"]
        == 0.1
    )
    assert sorted(
        review["weight"] for review in fake_reviews["state_evidence"]["reviews"]
    ) == [0.25, 0.5, 0.5, 1.0]
    assert fake_reviews["audit_evidence"]["post_completion_actions"] == {
        "auth.permission_denied": 1,
        "review.created": 4,
        "review.rejected": 4,
        "trust.updated": 5,
    }
    assert all(
        check["passed"] for check in fake_reviews["checks"]
    ), fake_reviews["checks"]

    # --- Bad work ------------------------------------------------------
    bad_work = suites["bad_work"]
    attack = bad_work["attack"]
    assert bad_work["passed"] is True, bad_work["checks"]
    assert attack["passed"] is True
    response = attack["observed_response"]
    assert response["status"] == 200
    assert response["body"]["accepted"] is False
    assert response["body"]["assignment_status"] == "failed"
    assert response["body"]["artifact_status"] == "rejected"
    assert response["body"]["rejected_by"] == "validator"
    assert response["body"]["rejection_reason"] == (
        "validation_failed:synthesis_v1:citations.coverage"
    )
    assert response["body"]["validation"]["errors"] == ["citations.coverage"]
    assert response["body"]["rematch"]["attempted"] is True
    assert response["body"]["rematch"]["feasible"] is True
    assert len(response["body"]["rematch"]["assignments"]) == 1
    assert response["body"]["rematch"]["assignments"][0]["is_understudy"] is True
    assert bad_work["state_evidence"]["final_agents"]["primary_scribe"][
        "reputation"
    ]["successes"] == 0
    assert bad_work["state_evidence"]["final_agents"]["primary_scribe"][
        "reputation"
    ]["failures"] == 1
    assert bad_work["state_evidence"]["final_agents"]["primary_scribe"][
        "trust_score"
    ] == 0.613333
    assert bad_work["state_evidence"]["final_agents"]["understudy_scribe"][
        "reputation"
    ]["successes"] == 1
    assert bad_work["state_evidence"]["final_agents"]["understudy_scribe"][
        "trust_score"
    ] == 0.746667
    assert bad_work["state_evidence"]["final"]["task_status"] == "completed"
    assert bad_work["audit_evidence"]["post_baseline_actions"] == {
        "assignment.updated": 3,
        "submission.accepted": 2,
        "submission.rejected": 1,
        "task.accepted": 1,
        "task.assigned": 1,
        "task.status_changed": 3,
        "trust.updated": 3,
    }
    assert all(
        artifact["hash_valid"] for artifact in bad_work["state_evidence"]["final_artifacts"]
    )
    assert [
        (artifact["artifact_type"], artifact["status"])
        for artifact in bad_work["state_evidence"]["final_artifacts"]
    ] == [
        ("research", "accepted"),
        ("synthesis", "rejected"),
        ("synthesis", "accepted"),
        ("verification", "accepted"),
    ]

    # Output files are written and consistent with the returned report.
    expected_files = (
        "sources.json",
        "impersonation.json",
        "fake_reviews.json",
        "bad_work.json",
        "attacks_report.json",
        "attacks_report.md",
    )
    for name in expected_files:
        assert (tmp_path / name).is_file(), name
    assert json.loads((tmp_path / "attacks_report.json").read_text(encoding="utf-8")) == report
    markdown = (tmp_path / "attacks_report.md").read_text(encoding="utf-8")
    assert "Overall result: PASS" in markdown
    for heading in (
        "Impersonation attacks (`impersonation`)",
        "Fake review and reputation manipulation attacks (`fake_reviews`)",
        "Bad work rejection and Understudy recovery (`bad_work`)",
        "Known limitations",
    ):
        assert heading in markdown
    assert "FAIL" not in markdown


@pytest.mark.parametrize("suite_id", ["impersonation", "fake_reviews", "bad_work"])
def test_each_attack_suite_runs_standalone_on_fresh_database(
    client: TestClient, tmp_path: Path, suite_id: str
) -> None:
    report = _run_injected(client, tmp_path, suite_ids=[suite_id])
    assert report["suite_order"] == [suite_id]
    assert report["summary"]["passed"] is True
    assert len(report["suites"]) == 1
    assert report["suites"][0]["id"] == suite_id
    assert report["suites"][0]["passed"] is True
    assert report["final_audit_verify"]["valid"] is True


def test_attack_runner_refuses_non_fresh_or_estopped_server(
    client: TestClient, tmp_path: Path
) -> None:
    first = _run_injected(client, tmp_path / "first", suite_ids=["impersonation"])
    assert first["summary"]["passed"] is True

    with pytest.raises(AttackError, match="fresh database"):
        _run_injected(client, tmp_path / "second", suite_ids=["impersonation"])

    # A fresh database with an active e-stop is also refused before seeding.
    from app.config import Settings
    from app.main import create_app

    settings = Settings(
        admin_token="test-admin-token-0123456789abcdef",
        database_url=f"sqlite:///{(tmp_path / 'estop.db').as_posix()}",
    )
    with TestClient(create_app(settings)) as estop_client:
        token = estop_client.app.state.settings.admin_token
        response = estop_client.post(
            "/api/v1/system/estop",
            headers={"Authorization": f"Bearer {token}"},
            json={"reason": "M6 attack preflight check"},
        )
        assert response.status_code == 200
        with pytest.raises(AttackError, match="inactive emergency stop"):
            _run_injected(estop_client, tmp_path / "estop", suite_ids=["impersonation"])
