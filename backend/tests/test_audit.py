"""Audit trail tests: hash chaining, filtering, append-only triggers and tamper detection."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from helpers import assert_error, create_owner, new_key_material, register_agent
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app.audit import GENESIS_HASH, append_audit, canonical_json
from app.config import Settings
from app.main import create_app


def test_append_audit_chains_entries_and_is_verified(client: TestClient, admin_headers: dict[str, str]) -> None:
    session_factory = client.app.state.session_factory
    with session_factory() as session:
        first = append_audit(
            session,
            actor_type="operator",
            actor_id="operator",
            action="test.first",
            entity_type="test",
            entity_id="one",
            data={"b": 2, "a": 1},
        )
        session.commit()
        first_id, first_hash = first.id, first.entry_hash
        assert first.prev_hash == GENESIS_HASH
        assert first.data_json == canonical_json({"a": 1, "b": 2})
        assert first.data_json == '{"a":1,"b":2}'

        second = append_audit(
            session,
            actor_type="agent",
            actor_id="agent-1",
            action="test.second",
            data={"note": "hello"},
        )
        session.commit()
        second_id = second.id
        assert second.prev_hash == first_hash
        assert second.entry_hash != first_hash

        third = append_audit(
            session,
            actor_type="system",
            actor_id="system",
            action="test.third",
        )
        session.commit()
        assert third.prev_hash == second.entry_hash

    verified = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert verified.status_code == 200
    assert verified.json() == {
        "valid": True,
        "checked": 3,
        "first_bad_id": None,
        "reason": None,
    }

    listed = client.get("/api/v1/audit", headers=admin_headers).json()
    assert [item["id"] for item in listed["items"]] == [first_id, second_id, third.id]
    assert listed["next_after_id"] == third.id
    assert listed["items"][0]["data"] == {"a": 1, "b": 2}


def test_concurrent_writes_keep_audit_chain_linear(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    def create_owner(index: int):
        return client.post(
            "/api/v1/owners",
            headers=admin_headers,
            json={"display_name": f"Concurrent Owner {index}"},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(create_owner, range(16)))

    assert all(response.status_code == 201 for response in responses), [
        response.text for response in responses if response.status_code != 201
    ]
    verified = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verified == {
        "valid": True,
        "checked": 16,
        "first_bad_id": None,
        "reason": None,
    }
    listed = client.get("/api/v1/audit", headers=admin_headers).json()
    assert len(listed["items"]) == 16
    assert len(client.get("/api/v1/owners", headers=admin_headers).json()) == 16


def test_empty_audit_chain_is_valid(client: TestClient, admin_headers: dict[str, str]) -> None:
    verified = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert verified.status_code == 200
    assert verified.json()["valid"] is True
    assert verified.json()["checked"] == 0
    assert verified.json()["first_bad_id"] is None


def test_audit_endpoints_require_admin(client: TestClient) -> None:
    assert_error(client.get("/api/v1/audit"), 401, "admin_auth_required")
    assert_error(client.get("/api/v1/audit/verify"), 401, "admin_auth_required")


def test_audit_filtering_and_cursor_pagination(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    owner = create_owner(client, admin_headers, "Audit Owner")
    register_agent(
        client,
        admin_headers,
        owner["id"],
        "Audited Agent",
        capabilities=("research",),
        key=new_key_material(),
    )

    full = client.get("/api/v1/audit", headers=admin_headers).json()
    assert [item["action"] for item in full["items"]] == ["owner.created", "agent.registered"]
    first_id = full["items"][0]["id"]

    page_one = client.get(
        "/api/v1/audit", headers=admin_headers, params={"limit": 1}
    ).json()
    assert len(page_one["items"]) == 1
    assert page_one["items"][0]["id"] == first_id
    assert page_one["next_after_id"] == first_id

    page_two = client.get(
        "/api/v1/audit",
        headers=admin_headers,
        params={"after_id": page_one["next_after_id"], "limit": 1},
    ).json()
    assert [item["action"] for item in page_two["items"]] == ["agent.registered"]
    assert page_two["next_after_id"] == page_two["items"][0]["id"]
    assert client.get(
        "/api/v1/audit", headers=admin_headers, params={"after_id": page_two["next_after_id"]}
    ).json()["items"] == []

    filtered = client.get(
        "/api/v1/audit", headers=admin_headers, params={"action": "owner.created"}
    ).json()
    assert [item["action"] for item in filtered["items"]] == ["owner.created"]

    other_task = client.get(
        "/api/v1/audit", headers=admin_headers, params={"task_id": "task-does-not-exist"}
    ).json()
    assert other_task["items"] == []


def test_audit_rows_are_append_only_and_tampering_is_detected(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    owner = create_owner(client, admin_headers, "Tamper Target")
    entry = client.get("/api/v1/audit", headers=admin_headers).json()["items"][0]
    entry_id = entry["id"]
    engine = client.app.state.engine

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE audit_logs SET data_json = :data WHERE id = :id"),
                {"data": '{"display_name":"tampered"}', "id": entry_id},
            )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": entry_id})

    # The normal append-only path is intact after the blocked attempts.
    assert client.get("/api/v1/audit/verify", headers=admin_headers).json()["valid"] is True

    # A direct database attacker can drop the trigger, but the hash chain still detects the edit.
    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_logs_no_update"))
        connection.execute(text("DROP TRIGGER trg_audit_logs_no_delete"))
        connection.execute(
            text("UPDATE audit_logs SET data_json = :data WHERE id = :id"),
            {"data": '{"display_name":"tampered"}', "id": entry_id},
        )

    verified = client.get("/api/v1/audit/verify", headers=admin_headers)
    assert verified.status_code == 200
    assert verified.json() == {
        "valid": False,
        "checked": 1,
        "first_bad_id": entry_id,
        "reason": "entry_hash_mismatch",
    }
    # Reading the log must not crash on a tampered row, and must not repair it.
    listed = client.get("/api/v1/audit", headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json()["items"][0]["data"] == {"display_name": "tampered"}
    assert listed.json()["items"][0]["entity_id"] == owner["id"]


def _three_owner_audit_ids(client: TestClient, admin_headers: dict[str, str]) -> list[int]:
    for index in range(3):
        create_owner(client, admin_headers, f"Audit Target {index}")
    items = client.get("/api/v1/audit", headers=admin_headers).json()["items"]
    assert len(items) == 3
    return [item["id"] for item in items]


def test_audit_chain_detects_deleted_middle_entry(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    ids = _three_owner_audit_ids(client, admin_headers)
    engine = client.app.state.engine

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_logs_no_delete"))
        connection.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": ids[1]})

    assert client.get("/api/v1/audit/verify", headers=admin_headers).json() == {
        "valid": False,
        "checked": 2,
        "first_bad_id": ids[2],
        "reason": "prev_hash_mismatch",
    }


def test_audit_chain_detects_deleted_tail_even_though_remaining_prefix_is_valid(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    ids = _three_owner_audit_ids(client, admin_headers)
    engine = client.app.state.engine

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_logs_no_delete"))
        connection.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": ids[2]})

    # The remaining two entries are internally linked, but the anchor still
    # remembers the third entry and count.
    assert client.get("/api/v1/audit/verify", headers=admin_headers).json() == {
        "valid": False,
        "checked": 2,
        "first_bad_id": ids[2],
        "reason": "audit_tail_mismatch",
    }

    with engine.begin() as connection:
        connection.execute(text("DELETE FROM audit_logs"))
    assert client.get("/api/v1/audit/verify", headers=admin_headers).json() == {
        "valid": False,
        "checked": 0,
        "first_bad_id": ids[2],
        "reason": "audit_tail_mismatch",
    }


def test_audit_chain_detects_reordered_entries(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    ids = _three_owner_audit_ids(client, admin_headers)
    engine = client.app.state.engine
    temp_id = -1

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_logs_no_update"))
        connection.execute(
            text("UPDATE audit_logs SET id = :temp WHERE id = :first"),
            {"temp": temp_id, "first": ids[0]},
        )
        connection.execute(
            text("UPDATE audit_logs SET id = :first WHERE id = :second"),
            {"first": ids[0], "second": ids[1]},
        )
        connection.execute(
            text("UPDATE audit_logs SET id = :second WHERE id = :temp"),
            {"second": ids[1], "temp": temp_id},
        )

    # Entry 2 now sorts first, so its prev_hash no longer chains from genesis.
    verified = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verified == {
        "valid": False,
        "checked": 1,
        "first_bad_id": ids[0],
        "reason": "prev_hash_mismatch",
    }


def test_audit_chain_detects_metadata_modification(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    ids = _three_owner_audit_ids(client, admin_headers)
    engine = client.app.state.engine

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_logs_no_update"))
        connection.execute(
            text("UPDATE audit_logs SET action = 'owner.forged' WHERE id = :id"),
            {"id": ids[1]},
        )

    assert client.get("/api/v1/audit/verify", headers=admin_headers).json() == {
        "valid": False,
        "checked": 2,
        "first_bad_id": ids[1],
        "reason": "entry_hash_mismatch",
    }


def test_audit_anchor_is_protected_and_tampering_is_detected(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    _three_owner_audit_ids(client, admin_headers)
    engine = client.app.state.engine

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("UPDATE audit_anchor SET entry_count = 99 WHERE id = 1"))
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM audit_anchor WHERE id = 1"))

    # Even with triggers removed, modifying the anchor is detected.
    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_anchor_append_only"))
        connection.execute(text("UPDATE audit_anchor SET last_hash = :hash WHERE id = 1"), {"hash": "f" * 64})

    assert client.get("/api/v1/audit/verify", headers=admin_headers).json() == {
        "valid": False,
        "checked": 3,
        "first_bad_id": 3,
        "reason": "audit_anchor_mismatch",
    }


def test_audit_chain_detects_missing_anchor(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    ids = _three_owner_audit_ids(client, admin_headers)
    engine = client.app.state.engine

    with engine.begin() as connection:
        connection.execute(text("DROP TRIGGER trg_audit_anchor_no_delete"))
        connection.execute(text("DELETE FROM audit_anchor WHERE id = 1"))

    assert client.get("/api/v1/audit/verify", headers=admin_headers).json() == {
        "valid": False,
        "checked": 3,
        "first_bad_id": ids[2],
        "reason": "audit_anchor_missing",
    }


def test_business_mutation_rolls_back_when_audit_append_fails(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    engine = client.app.state.engine
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TRIGGER trg_test_block_audit BEFORE INSERT ON audit_logs "
                "BEGIN SELECT RAISE(ABORT, 'audit blocked'); END"
            )
        )
    try:
        with pytest.raises(IntegrityError):
            client.post(
                "/api/v1/owners",
                headers=admin_headers,
                json={"display_name": "Must Roll Back"},
            )
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TRIGGER trg_test_block_audit"))

    # Neither the owner row nor a partial audit entry survives the failed transaction.
    assert client.get("/api/v1/owners", headers=admin_headers).json() == []
    assert client.get("/api/v1/audit", headers=admin_headers).json()["items"] == []

    ok = create_owner(client, admin_headers, "After Failure")
    assert ok["display_name"] == "After Failure"
    verified = client.get("/api/v1/audit/verify", headers=admin_headers).json()
    assert verified == {"valid": True, "checked": 1, "first_bad_id": None, "reason": None}


def test_init_db_upgrades_m1_database_without_losing_chain(tmp_path) -> None:
    token = "upgrade-admin-token-0123456789"
    headers = {"Authorization": f"Bearer {token}"}
    settings = Settings(
        admin_token=token,
        database_url=f"sqlite:///{(tmp_path / 'upgrade.db').as_posix()}",
    )

    app1 = create_app(settings)
    with TestClient(app1) as client1:
        owner = create_owner(client1, headers, "Existing Owner")
        registered = register_agent(
            client1,
            headers,
            owner["id"],
            "Existing Agent",
            capabilities=("research",),
            trust_score=0.7,
        )
    agent_id = registered.agent_id

    # Simulate an M0-M1 database: no audit_anchor table and no agents.trust_score.
    raw_engine = create_engine(settings.database_url)
    with raw_engine.begin() as connection:
        connection.execute(text("DROP TABLE audit_anchor"))
        connection.execute(text("ALTER TABLE agents DROP COLUMN trust_score"))
    raw_engine.dispose()

    app2 = create_app(settings)
    with TestClient(app2) as client2:
        assert client2.get("/api/v1/audit/verify", headers=headers).json() == {
            "valid": True,
            "checked": 2,
            "first_bad_id": None,
            "reason": None,
        }
        deprecated_field = client2.get(f"/api/v1/agents/{agent_id}", headers=headers).json()
        assert deprecated_field["trust_score"] == 0.5

        create_owner(client2, headers, "After Upgrade")
        verified = client2.get("/api/v1/audit/verify", headers=headers).json()
        assert verified == {"valid": True, "checked": 3, "first_bad_id": None, "reason": None}
        listed = client2.get("/api/v1/audit", headers=headers).json()["items"]
        assert [item["action"] for item in listed] == [
            "owner.created",
            "agent.registered",
            "owner.created",
        ]
