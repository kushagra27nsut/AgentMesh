"""M2 tests: signed capability discovery, explainable ranking and presence filters."""

from __future__ import annotations

import time
from datetime import timedelta

from fastapi.testclient import TestClient
from helpers import (
    RegisteredAgent,
    assert_error,
    heartbeat_agent,
    register_agent,
    register_worker,
    signed_headers,
)
from sqlalchemy.orm import Session

from app.clock import to_iso, utc_now
from app.models import Agent

DISCOVER_PATH = "/api/v1/agent/discover"
TASKS_PATH = "/api/v1/tasks"


def _discover(
    client: TestClient,
    caller: RegisteredAgent,
    query: str,
):
    return client.get(
        f"{DISCOVER_PATH}?{query}",
        headers=signed_headers(caller, "GET", DISCOVER_PATH, query=query),
    )


def _caller(
    client: TestClient,
    admin_headers: dict[str, str],
    owner_id: str,
    name: str = "Caller",
    *,
    permissions: tuple[str, ...] = ("discover", "work:read"),
) -> RegisteredAgent:
    return register_worker(
        client,
        admin_headers,
        owner_id,
        name,
        capabilities=("coordination",),
        trust_score=0.8,
        permissions=permissions,
    )


def _excluded(response_body: dict, agent_id: str) -> list[str]:
    for item in response_body["excluded"]:
        if item["agent_id"] == agent_id:
            return item["exclusion_reasons"]
    raise AssertionError(f"{agent_id} not in excluded list")


def test_discover_ranks_eligible_agents_and_explains_every_exclusion(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    caller = _caller(client, admin_headers, owner["id"])
    strong = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Strong Researcher",
        capabilities=("research",),
        trust_score=0.9,
    )
    solid = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Solid Researcher",
        capabilities=("research",),
        trust_score=0.75,
    )
    low_trust = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Low Trust",
        capabilities=("research",),
        trust_score=0.4,
    )
    offline = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Offline",
        capabilities=("research",),
        trust_score=0.99,
        online=False,
    )
    no_write = register_worker(
        client,
        admin_headers,
        owner["id"],
        "No Write",
        capabilities=("research",),
        trust_score=0.99,
        permissions=("discover", "work:read"),
    )
    no_read = register_worker(
        client,
        admin_headers,
        owner["id"],
        "No Read",
        capabilities=("research",),
        trust_score=0.99,
        permissions=("discover", "work:write"),
    )
    suspended = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Suspended",
        capabilities=("research",),
        trust_score=0.99,
    )
    assert (
        client.patch(
            f"/api/v1/agents/{suspended.agent_id}",
            headers=admin_headers,
            json={"status": "suspended"},
        ).status_code
        == 200
    )
    wrong_capability = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Coordinator Only",
        capabilities=("coordination",),
        trust_score=0.99,
    )

    # A complete busy team fills a task, making all three agents unavailable.
    busy_scout = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Busy Researcher",
        capabilities=("research",),
        trust_score=0.99,
    )
    busy_scribe = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Busy Scribe",
        capabilities=("synthesis",),
        trust_score=0.8,
    )
    busy_auditor = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Busy Auditor",
        capabilities=("verification",),
        trust_score=0.8,
    )
    created = client.post(
        TASKS_PATH,
        headers=admin_headers,
        json={"title": "Occupy the team", "auto_assign": False},
    )
    assert created.status_code == 201, created.text
    task_id = created.json()["id"]
    assigned = client.post(f"{TASKS_PATH}/{task_id}/assign", headers=admin_headers)
    assert assigned.status_code == 200, assigned.text
    assert {item["agent_id"] for item in assigned.json()["assignments"]} == {
        busy_scout.agent_id,
        busy_scribe.agent_id,
        busy_auditor.agent_id,
    }

    response = _discover(client, caller, "capability=research")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["capability"] == "research"
    assert body["min_trust_score"] == 0.5
    assert body["required_permissions"] == ["work:read", "work:write"]
    # Caller + strong/solid/low/offline/no_write/no_read/suspended/wrong capability
    # + the three busy teammates.
    assert body["considered"] == 12
    assert body["eligible"] == 2

    candidates = body["candidates"]
    assert [item["agent_id"] for item in candidates] == [
        strong.agent_id,
        solid.agent_id,
    ]
    assert [item["rank"] for item in candidates] == [1, 2]
    assert candidates[0]["score"] > candidates[1]["score"]
    for item, worker, trust in zip(candidates, (strong, solid), (0.9, 0.75)):
        assert item["name"] == worker.name
        assert item["online"] is True
        assert item["available"] is True
        assert item["trust_score"] == trust
        assert item["heartbeat_age_seconds"] >= 0
        assert [factor["name"] for factor in item["factors"]] == [
            "trust",
            "presence_freshness",
        ]
        trust_factor, presence_factor = item["factors"]
        assert trust_factor["value"] == trust
        assert trust_factor["weight"] == 0.8
        assert trust_factor["contribution"] == round(trust * 0.8, 6)
        assert presence_factor["weight"] == 0.2
        assert 0.0 <= presence_factor["value"] <= 1.0
        # Heartbeats were taken in this test, so the agent is well inside the window.
        assert presence_factor["value"] > 0.5
        assert presence_factor["contribution"] == round(presence_factor["value"] * 0.2, 6)
        assert item["score"] == round(
            trust_factor["contribution"] + presence_factor["contribution"], 6
        )
        assert "capability:research" in item["reasons"]
        assert "status:active" in item["reasons"]
        assert "presence:online" in item["reasons"]
        assert "availability:free" in item["reasons"]
        assert "permission:work:read" in item["reasons"]
        assert "permission:work:write" in item["reasons"]
        assert "trust_score:" in " ".join(item["reasons"])

    assert "missing_capability:research" in _excluded(body, caller.agent_id)
    assert "trust_below_threshold:0.4<0.5" in _excluded(body, low_trust.agent_id)
    assert _excluded(body, offline.agent_id) == ["agent_offline"]
    assert "missing_permission:work:write" in _excluded(body, no_write.agent_id)
    assert "missing_permission:work:read" in _excluded(body, no_read.agent_id)
    assert "agent_suspended" in _excluded(body, suspended.agent_id)
    assert "missing_capability:research" in _excluded(body, wrong_capability.agent_id)
    assert _excluded(body, busy_scout.agent_id) == ["agent_busy"]
    assert "missing_capability:research" in _excluded(body, busy_scribe.agent_id)
    assert "missing_capability:research" in _excluded(body, busy_auditor.agent_id)

    # Discovery responses expose no key material.
    assert "public_key" not in body
    assert all("public_key" not in item for item in candidates)
    assert all("public_key" not in item for item in body["excluded"])

    # Cancelling the occupying task frees its agents for discovery again.
    cancelled = client.post(
        f"{TASKS_PATH}/{task_id}/cancel",
        headers=admin_headers,
        json={"reason": "free the team"},
    )
    assert cancelled.status_code == 200, cancelled.text
    again = _discover(client, caller, "capability=research&limit=3")
    assert again.status_code == 200, again.text
    again_body = again.json()
    assert again_body["eligible"] == 3
    assert {c["agent_id"] for c in again_body["candidates"]} == {
        busy_scout.agent_id,
        strong.agent_id,
        solid.agent_id,
    }
    assert [c["rank"] for c in again_body["candidates"]] == [1, 2, 3]
    for freed_teammate in (busy_scribe, busy_auditor):
        reasons = _excluded(again_body, freed_teammate.agent_id)
        assert "agent_busy" not in reasons
        assert "missing_capability:research" in reasons
    # Freed scout is a candidate again, not on the excluded list.
    freed_candidate = next(
        c for c in again_body["candidates"] if c["agent_id"] == busy_scout.agent_id
    )
    assert "availability:free" in freed_candidate["reasons"]


def test_discover_threshold_override_limit_and_query_validation(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    caller = _caller(client, admin_headers, owner["id"])
    first = register_worker(
        client,
        admin_headers,
        owner["id"],
        "First",
        capabilities=("research",),
        trust_score=0.9,
    )
    second = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Second",
        capabilities=("research",),
        trust_score=0.7,
    )
    low = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Low",
        capabilities=("research",),
        trust_score=0.4,
    )

    default = _discover(client, caller, "capability=research")
    assert default.status_code == 200
    assert [c["agent_id"] for c in default.json()["candidates"]] == [
        first.agent_id,
        second.agent_id,
    ]

    # Threshold override is inclusive: 0.7 keeps Second, 0.9 keeps First only.
    inclusive = _discover(client, caller, "capability=research&min_trust_score=0.7")
    assert inclusive.status_code == 200, inclusive.text
    assert inclusive.json()["min_trust_score"] == 0.7
    assert [c["agent_id"] for c in inclusive.json()["candidates"]] == [
        first.agent_id,
        second.agent_id,
    ]

    strict = _discover(client, caller, "capability=research&min_trust_score=0.9")
    assert strict.status_code == 200, strict.text
    strict_body = strict.json()
    assert strict_body["min_trust_score"] == 0.9
    assert strict_body["eligible"] == 1
    assert [c["agent_id"] for c in strict_body["candidates"]] == [first.agent_id]
    assert "trust_below_threshold:0.7<0.9" in _excluded(strict_body, second.agent_id)
    assert "trust_below_threshold:0.4<0.9" in _excluded(strict_body, low.agent_id)

    none = _discover(client, caller, "capability=research&min_trust_score=0.95")
    assert none.status_code == 200, none.text
    assert none.json()["eligible"] == 0
    assert none.json()["candidates"] == []
    assert "trust_below_threshold:0.9<0.95" in _excluded(none.json(), first.agent_id)

    limited = _discover(client, caller, "capability=research&limit=1")
    assert limited.status_code == 200, limited.text
    limited_body = limited.json()
    # eligible counts all eligible agents; limit only truncates the ranked list.
    assert limited_body["eligible"] == 2
    assert [c["agent_id"] for c in limited_body["candidates"]] == [first.agent_id]
    assert [c["rank"] for c in limited_body["candidates"]] == [1]

    boundary_low = _discover(client, caller, "capability=research&min_trust_score=0")
    assert boundary_low.status_code == 200, boundary_low.text
    assert boundary_low.json()["eligible"] == 3
    boundary_high = _discover(client, caller, "capability=research&min_trust_score=1")
    assert boundary_high.status_code == 200, boundary_high.text
    assert boundary_high.json()["eligible"] == 0

    invalid_queries = [
        "",
        "capability=Research",
        "capability=",
        "capability=research&limit=0",
        "capability=research&limit=51",
        "capability=research&limit=abc",
        "capability=research&min_trust_score=1.5",
        "capability=research&min_trust_score=-0.1",
        "capability=research&min_trust_score=nan",
        "capability=research&min_trust_score=inf",
        "capability=research&min_trust_score=abc",
    ]
    for query in invalid_queries:
        invalid = _discover(client, caller, query)
        assert_error(invalid, 422, "validation_error")

    # Validation failures still spend the authenticated nonce.
    query = "capability=research&limit=0"
    headers = signed_headers(caller, "GET", DISCOVER_PATH, query=query)
    assert_error(
        client.get(f"{DISCOVER_PATH}?{query}", headers=headers), 422, "validation_error"
    )
    replay = client.get(f"{DISCOVER_PATH}?{query}", headers=headers)
    assert_error(replay, 401, "nonce_replayed")


def test_discover_requires_discover_permission_and_signature_covers_query(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    no_discover = register_worker(
        client,
        admin_headers,
        owner["id"],
        "No Discover",
        capabilities=("research",),
        trust_score=0.8,
        permissions=("work:read", "work:write"),
    )
    query = "capability=research"
    denied_headers = signed_headers(no_discover, "GET", DISCOVER_PATH, query=query)
    denied = client.get(f"{DISCOVER_PATH}?{query}", headers=denied_headers)
    error = assert_error(denied, 403, "missing_permission")
    assert error["details"] == {"required_permission": "discover"}
    assert_error(
        client.get(f"{DISCOVER_PATH}?{query}", headers=denied_headers),
        401,
        "nonce_replayed",
    )

    caller = _caller(client, admin_headers, owner["id"])
    assert_error(client.get(f"{DISCOVER_PATH}?{query}"), 401, "missing_agent_credentials")

    # A signature over one query string cannot be replayed against another query.
    timestamp = int(time.time())
    nonce = "discovery-query-binding-nonce"
    signed = signed_headers(
        caller,
        "GET",
        DISCOVER_PATH,
        query="capability=research",
        timestamp=timestamp,
        nonce=nonce,
    )
    tampered = client.get(f"{DISCOVER_PATH}?capability=synthesis", headers=signed)
    assert_error(tampered, 401, "invalid_signature")
    dropped = client.get(DISCOVER_PATH, headers=signed)
    assert_error(dropped, 401, "invalid_signature")

    # Rejected signatures never spent the nonce: the original signed request works.
    original = client.get(f"{DISCOVER_PATH}?capability=research", headers=signed)
    assert original.status_code == 200, original.text
    assert original.json()["candidates"][0]["agent_id"] == no_discover.agent_id
    assert_error(
        client.get(f"{DISCOVER_PATH}?capability=research", headers=signed),
        401,
        "nonce_replayed",
    )

    # A suspended agent with a valid signature is rejected before nonce spend.
    suspended = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Suspended Caller",
        capabilities=("coordination",),
        trust_score=0.8,
    )
    assert (
        client.patch(
            f"/api/v1/agents/{suspended.agent_id}",
            headers=admin_headers,
            json={"status": "suspended"},
        ).status_code
        == 200
    )
    suspended_headers = signed_headers(suspended, "GET", DISCOVER_PATH, query=query)
    assert_error(
        client.get(f"{DISCOVER_PATH}?{query}", headers=suspended_headers),
        403,
        "agent_suspended",
    )

    audit = client.get("/api/v1/audit", headers=admin_headers).json()["items"]
    denied_events = [item for item in audit if item["action"] == "auth.permission_denied"]
    assert len(denied_events) == 1
    assert denied_events[0]["actor_id"] == no_discover.agent_id
    assert denied_events[0]["data"]["permission"] == "discover"
    assert denied_events[0]["data"]["path"] == DISCOVER_PATH
    failed_reasons = [
        item["data"]["reason"] for item in audit if item["action"] == "auth.failed"
    ]
    assert "nonce_replayed" in failed_reasons
    assert failed_reasons.count("invalid_signature") == 2
    assert "missing_agent_credentials" in failed_reasons
    assert "agent_suspended" in failed_reasons
    verified = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verified["valid"] is True, verified


def test_discover_presence_freshness_ordering_and_offline_expiry(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    caller = _caller(client, admin_headers, owner["id"])
    fresh = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Fresh",
        capabilities=("research",),
        trust_score=0.8,
    )
    stale = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Stale",
        capabilities=("research",),
        trust_score=0.8,
    )

    session_factory = client.app.state.session_factory
    with session_factory() as session:
        assert isinstance(session, Session)
        stale_row = session.get(Agent, stale.agent_id)
        assert stale_row is not None
        # Age stale's heartbeat by 10 seconds inside the 15 second online window.
        stale_row.last_seen_at = to_iso(utc_now() - timedelta(seconds=10))
        fresh_row = session.get(Agent, fresh.agent_id)
        assert fresh_row is not None
        fresh_row.last_seen_at = to_iso(utc_now())
        session.commit()

    response = _discover(client, caller, "capability=research")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [c["agent_id"] for c in body["candidates"]] == [fresh.agent_id, stale.agent_id]
    fresh_candidate, stale_candidate = body["candidates"]
    assert fresh_candidate["score"] > stale_candidate["score"]
    # Equal trust: the 10s-old heartbeat has ~1/3 of the freshness of a fresh one.
    assert 9.0 <= stale_candidate["heartbeat_age_seconds"] <= 14.0
    assert 0.1 <= stale_candidate["factors"][1]["value"] <= 0.4
    assert stale_candidate["factors"][1]["value"] < fresh_candidate["factors"][1]["value"]

    # Once the heartbeat is older than the online window the agent drops out.
    with session_factory() as session:
        stale_row = session.get(Agent, stale.agent_id)
        assert stale_row is not None
        stale_row.last_seen_at = to_iso(utc_now() - timedelta(seconds=30))
        session.commit()

    expired = _discover(client, caller, "capability=research")
    assert expired.status_code == 200, expired.text
    expired_body = expired.json()
    assert [c["agent_id"] for c in expired_body["candidates"]] == [fresh.agent_id]
    assert _excluded(expired_body, stale.agent_id) == ["agent_offline"]
    profile = client.get(f"/api/v1/agents/{stale.agent_id}", headers=admin_headers).json()
    assert profile["online"] is False

    # A fresh heartbeat brings the agent back online and into discovery.
    assert heartbeat_agent(client, stale).status_code == 200
    back = _discover(client, caller, "capability=research")
    assert back.status_code == 200, back.text
    assert {c["agent_id"] for c in back.json()["candidates"]} == {
        fresh.agent_id,
        stale.agent_id,
    }


def test_discover_rejects_unknown_query_parameters_and_spends_nonce(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    caller = _caller(client, admin_headers, owner["id"])
    worker = register_worker(
        client,
        admin_headers,
        owner["id"],
        "Researcher",
        capabilities=("research",),
        trust_score=0.8,
    )

    query = "capability=research&debug=1"
    headers = signed_headers(caller, "GET", DISCOVER_PATH, query=query)
    rejected = client.get(f"{DISCOVER_PATH}?{query}", headers=headers)
    error = assert_error(rejected, 422, "validation_error")
    assert error["details"] == [
        {
            "loc": ["query", "debug"],
            "msg": "Extra inputs are not permitted",
            "type": "extra_forbidden",
        }
    ]
    # The authenticated request was spent before validation failed.
    assert_error(client.get(f"{DISCOVER_PATH}?{query}", headers=headers), 401, "nonce_replayed")

    # Every unknown parameter is reported, sorted by name.
    multi_query = "capability=research&zeta=1&alpha=2"
    multi = _discover(client, caller, multi_query)
    multi_error = assert_error(multi, 422, "validation_error")
    assert [item["loc"] for item in multi_error["details"]] == [
        ["query", "alpha"],
        ["query", "zeta"],
    ]

    # An unknown parameter in place of the required one is still a 422.
    typo = _discover(client, caller, "capacity=research")
    assert_error(typo, 422, "validation_error")

    # The documented parameters keep working.
    valid = _discover(client, caller, "capability=research&min_trust_score=0.5&limit=5")
    assert valid.status_code == 200, valid.text
    assert [c["agent_id"] for c in valid.json()["candidates"]] == [worker.agent_id]

    verified = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verified["valid"] is True, verified


def test_discover_ranking_tie_breaks_deterministically_by_agent_id(
    client: TestClient, admin_headers: dict[str, str], owner: dict
) -> None:
    caller = _caller(client, admin_headers, owner["id"])
    twins = [
        register_worker(
            client,
            admin_headers,
            owner["id"],
            f"Twin {index}",
            capabilities=("research",),
            trust_score=0.8,
        )
        for index in range(3)
    ]
    identical_seen_at = to_iso(utc_now())
    session_factory = client.app.state.session_factory
    with session_factory() as session:
        for twin in twins:
            row = session.get(Agent, twin.agent_id)
            assert row is not None
            row.last_seen_at = identical_seen_at
        session.commit()

    response = _discover(client, caller, "capability=research")
    assert response.status_code == 200, response.text
    candidates = response.json()["candidates"]
    assert [c["agent_id"] for c in candidates] == sorted(twin.agent_id for twin in twins)
    assert [c["rank"] for c in candidates] == [1, 2, 3]
    assert len({c["score"] for c in candidates}) == 1
    assert all(c["heartbeat_age_seconds"] >= 0 for c in candidates)
