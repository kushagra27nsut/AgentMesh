"""Shared helpers for the M6 live-API attack demonstrations.

All setup and evidence collection goes through the public operator HTTP API,
and all agent actions go through real Ed25519-signed HTTP requests. The helpers
here never import ``app`` or open SQLite.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..client import SignedAgentClient, build_signing_bytes, serialize_json_body
from ..demo.operator import OperatorClient
from ..keys import public_key_b64

ATTACK_KEY_CONTEXT = "agentmesh-m6-attacks-key-v1"
ALL_WORK_PERMISSIONS: tuple[str, ...] = (
    "discover",
    "review:write",
    "work:read",
    "work:write",
)
NO_REVIEW_PERMISSIONS: tuple[str, ...] = ("discover", "work:read", "work:write")
AUDIT_PAGE_SIZE = 500


class AttackError(RuntimeError):
    """Raised when an attack fixture cannot be established or cannot proceed."""


# ---------------------------------------------------------------------------
# Small assertion/check helpers
# ---------------------------------------------------------------------------


def add_check(
    checks: list[dict[str, Any]],
    name: str,
    passed: bool,
    detail: str,
) -> bool:
    """Append one explicit PASS/FAIL assertion to a case check list."""
    ok = bool(passed)
    checks.append({"name": name, "passed": ok, "detail": str(detail)})
    return ok


def checks_passed(checks: Sequence[dict[str, Any]]) -> bool:
    return bool(checks) and all(check["passed"] for check in checks)


def response_error(response: dict[str, Any]) -> dict[str, Any]:
    error = response.get("error")
    return error if isinstance(error, dict) else {}


def response_error_code(response: dict[str, Any]) -> str | None:
    code = response_error(response).get("code")
    return str(code) if code is not None else None


def response_error_details(response: dict[str, Any]) -> Any:
    return response_error(response).get("details")


def normalize_text(value: str) -> str:
    return " ".join(value.split()).casefold()


def close_enough(actual: Any, expected: float, tolerance: float = 2e-6) -> bool:
    try:
        return abs(float(actual) - float(expected)) <= tolerance
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Deterministic synthetic identities
# ---------------------------------------------------------------------------


def deterministic_attack_private_key(slug: str) -> Ed25519PrivateKey:
    """Derive a stable Ed25519 key for a synthetic attack identity."""
    digest = hashlib.sha256(f"{ATTACK_KEY_CONTEXT}:{slug}".encode("utf-8")).digest()
    return Ed25519PrivateKey.from_private_bytes(digest)


@dataclass
class AttackAgent:
    """One synthetic agent registered through POST /api/v1/agents."""

    slug: str
    name: str
    owner_key: str
    owner_id: str
    agent_id: str
    private_key: Ed25519PrivateKey
    public_key: str
    key_fingerprint: str
    capabilities: list[str]
    permissions: list[str]
    trust_score: float
    profile: dict[str, Any]
    online: bool
    heartbeat: dict[str, Any] | None = None

    def client(self, base_url: str, http_client: Any) -> SignedAgentClient:
        return SignedAgentClient(
            base_url=base_url,
            agent_id=self.agent_id,
            private_key=self.private_key,
            http_client=http_client,
        )

    def summary(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "name": self.name,
            "agent_id": self.agent_id,
            "owner_id": self.owner_id,
            "key_fingerprint": self.key_fingerprint,
            "capabilities": list(self.capabilities),
            "permissions": list(self.permissions),
            "bootstrap_trust_score": self.trust_score,
            "online": self.online,
        }


@dataclass
class AttackContext:
    """Per-suite operator/HTTP context and synthetic agent registry."""

    suite: str
    base_url: str
    admin_token: str
    http: Any
    output_dir: Path
    sources_path: Path
    operator: OperatorClient
    owners: dict[str, dict[str, Any]] = field(default_factory=dict)
    agents: dict[str, AttackAgent] = field(default_factory=dict)

    def owner(self, key: str, display_name: str) -> dict[str, Any]:
        created = self.operator.post(
            "/api/v1/owners",
            {
                "display_name": display_name,
                "contact": f"{self.suite}-{key}@attacks.example.test",
            },
        )
        self.owners[key] = created
        return created

    def agent(
        self,
        slug: str,
        *,
        owner_key: str,
        name: str,
        capabilities: Sequence[str],
        permissions: Sequence[str] = ALL_WORK_PERMISSIONS,
        trust_score: float = 0.5,
        online: bool = True,
    ) -> AttackAgent:
        if slug in self.agents:
            raise AttackError(f"duplicate synthetic attack agent slug: {slug!r}")
        if owner_key not in self.owners:
            raise AttackError(f"owner {owner_key!r} must be created before agent {slug!r}")
        owner = self.owners[owner_key]
        key_slug = f"{self.suite}:{slug}"
        private_key = deterministic_attack_private_key(key_slug)
        public_key = public_key_b64(private_key)
        profile = self.operator.post(
            "/api/v1/agents",
            {
                "owner_id": owner["id"],
                "name": name,
                "description": f"Synthetic M6 attack fixture for suite {self.suite}.",
                "public_key": public_key,
                "capabilities": list(capabilities),
                "permissions": list(permissions),
                "trust_score": trust_score,
            },
        )
        agent = AttackAgent(
            slug=slug,
            name=name,
            owner_key=owner_key,
            owner_id=owner["id"],
            agent_id=profile["id"],
            private_key=private_key,
            public_key=profile["public_key"],
            key_fingerprint=profile["key_fingerprint"],
            capabilities=list(profile["capabilities"]),
            permissions=list(profile["permissions"]),
            trust_score=float(profile["trust_score"]),
            profile=profile,
            online=online,
        )
        if online:
            agent.heartbeat = agent.client(self.base_url, self.http).heartbeat()
        self.agents[slug] = agent
        return agent

    def agent_by_id(self, agent_id: str) -> AttackAgent:
        for agent in self.agents.values():
            if agent.agent_id == agent_id:
                return agent
        raise AttackError(f"unknown synthetic attack agent id: {agent_id!r}")


# ---------------------------------------------------------------------------
# Task/worker helpers
# ---------------------------------------------------------------------------


def create_task(
    ctx: AttackContext,
    *,
    title: str,
    description: str,
    min_trust_score: float = 0.5,
    auto_assign: bool = True,
) -> dict[str, Any]:
    created = ctx.operator.post(
        "/api/v1/tasks",
        {
            "title": title,
            "description": description,
            "template": "verified_brief",
            "auto_assign": auto_assign,
            "min_trust_score": min_trust_score,
        },
    )
    return created


def assert_initial_team(
    task: dict[str, Any],
    expected_agent_ids: dict[str, str],
) -> None:
    """Verify the backend auto-assignment chose the synthetic team we expect."""
    if task.get("status") != "assigned":
        raise AttackError(
            f"attack task was not auto-assigned at creation (status={task.get('status')!r})"
        )
    rows_by_role: dict[str, list[dict[str, Any]]] = {}
    for row in task.get("assignments", []):
        rows_by_role.setdefault(row["role"], []).append(row)
    if set(rows_by_role) != set(expected_agent_ids) or any(
        len(rows) != 1 for rows in rows_by_role.values()
    ):
        raise AttackError(f"unexpected initial assignment rows: {task.get('assignments')!r}")
    for role, expected_id in expected_agent_ids.items():
        row = rows_by_role[role][0]
        if row["agent_id"] != expected_id:
            raise AttackError(
                f"auto-assignment selected {row['agent_id']} for {role}, expected {expected_id}"
            )
        if row.get("is_understudy"):
            raise AttackError(f"initial {role} assignment was unexpectedly marked understudy")


def tick_until(
    workers: Sequence[Any],
    condition: Callable[[], bool],
    *,
    max_rounds: int = 12,
    label: str = "condition",
) -> None:
    """Run real worker ticks until ``condition`` is true, failing loudly otherwise."""
    for _round in range(1, max_rounds + 1):
        for worker in workers:
            outcome = worker.tick()
            if outcome.stopped:
                raise AttackError(
                    f"worker {worker.name!r} stopped unexpectedly while waiting for {label}: "
                    f"{outcome.stop_reason}"
                )
        if condition():
            return
    raise AttackError(f"{label} was not reached within {max_rounds} worker rounds")


def task_state(operator: OperatorClient, task_id: str) -> dict[str, Any]:
    return operator.get(f"/api/v1/tasks/{task_id}")


def agent_profile(operator: OperatorClient, agent_id: str) -> dict[str, Any]:
    return operator.get(f"/api/v1/agents/{agent_id}")


def task_artifacts(operator: OperatorClient, task_id: str) -> list[dict[str, Any]]:
    return operator.get(f"/api/v1/tasks/{task_id}/artifacts")


def task_reviews(operator: OperatorClient, task_id: str) -> list[dict[str, Any]]:
    return operator.get(f"/api/v1/tasks/{task_id}/reviews")


# ---------------------------------------------------------------------------
# State snapshots and summaries
# ---------------------------------------------------------------------------


def _business_agent_view(profile: dict[str, Any]) -> dict[str, Any]:
    """Agent profile without time-dependent presence fields."""
    return {
        key: value
        for key, value in profile.items()
        if key not in {"online", "last_seen_at"}
    }


def snapshot_protected_state(
    operator: OperatorClient,
    task_id: str,
    agent_ids: Sequence[str],
) -> dict[str, Any]:
    """Full protected state used for exact before/after unchanged checks."""
    return {
        "task": task_state(operator, task_id),
        "artifacts": task_artifacts(operator, task_id),
        "reviews": task_reviews(operator, task_id),
        "agents": {
            agent_id: _business_agent_view(agent_profile(operator, agent_id))
            for agent_id in sorted(set(agent_ids))
        },
    }


def summarize_state(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Compact, report-friendly view of a protected-state snapshot."""
    task = snapshot["task"]
    return {
        "task_status": task["status"],
        "assignments": [
            {
                "assignment_id": row["id"],
                "role": row["role"],
                "agent_id": row["agent_id"],
                "status": row["status"],
                "is_understudy": row["is_understudy"],
            }
            for row in task["assignments"]
        ],
        "artifacts": [
            {
                "artifact_id": artifact["id"],
                "artifact_type": artifact["artifact_type"],
                "status": artifact["status"],
                "agent_id": artifact["agent_id"],
                "hash_valid": artifact["hash_valid"],
                "rejected_by": artifact["rejected_by"],
            }
            for artifact in snapshot["artifacts"]
        ],
        "reviews": [
            {
                "review_id": review["id"],
                "reviewer_agent_id": review["reviewer_agent_id"],
                "reviewee_agent_id": review["reviewee_agent_id"],
                "rating": review["rating"],
                "weight": review["weight"],
            }
            for review in snapshot["reviews"]
        ],
        "agents": {
            agent_id: {
                "trust_score": profile["trust_score"],
                "bootstrap_trust_score": profile["bootstrap_trust_score"],
                "reputation": profile["reputation"],
            }
            for agent_id, profile in snapshot["agents"].items()
        },
    }


def agent_trust_summary(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "agent_id": profile["id"],
        "trust_score": profile["trust_score"],
        "bootstrap_trust_score": profile["bootstrap_trust_score"],
        "reputation": profile["reputation"],
    }


# ---------------------------------------------------------------------------
# Audit helpers
# ---------------------------------------------------------------------------


def latest_audit_id(operator: OperatorClient) -> int:
    last = 0
    while True:
        body = operator.get(
            "/api/v1/audit", params={"after_id": last, "limit": AUDIT_PAGE_SIZE}
        )
        items = body["items"]
        if not items:
            return last
        next_id = int(body["next_after_id"])
        if next_id <= last:
            return last
        last = next_id
        if len(items) < AUDIT_PAGE_SIZE:
            return last


def audit_since(
    operator: OperatorClient,
    after_id: int,
    *,
    task_id: str | None = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    last = after_id
    while True:
        params: dict[str, Any] = {"after_id": last, "limit": AUDIT_PAGE_SIZE}
        if task_id is not None:
            params["task_id"] = task_id
        body = operator.get("/api/v1/audit", params=params)
        items = body["items"]
        entries.extend(items)
        next_id = int(body["next_after_id"])
        if not items or len(items) < AUDIT_PAGE_SIZE or next_id <= last:
            break
        last = next_id
    return entries


def task_audit_entries(operator: OperatorClient, task_id: str) -> list[dict[str, Any]]:
    return audit_since(operator, 0, task_id=task_id)


def action_counts(entries: Sequence[dict[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(entry["action"] for entry in entries).items()))


def audit_verify(operator: OperatorClient) -> dict[str, Any]:
    return operator.get("/api/v1/audit/verify")


# ---------------------------------------------------------------------------
# Raw signed HTTP helpers (attacks need the exact server response, not raises)
# ---------------------------------------------------------------------------


def build_signed_headers(
    *,
    agent_id: str,
    private_key: Ed25519PrivateKey,
    method: str,
    path: str,
    query: str = "",
    body: bytes = b"",
    timestamp: str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    timestamp_text = str(int(time.time())) if timestamp is None else str(timestamp)
    nonce_text = nonce if nonce is not None else secrets.token_urlsafe(18)
    message = build_signing_bytes(
        method=method,
        path=path,
        query=query,
        body=body,
        timestamp=timestamp_text,
        nonce=nonce_text,
    )
    signature = base64.b64encode(private_key.sign(message)).decode("ascii")
    return {
        "X-Agent-Id": agent_id,
        "X-Timestamp": timestamp_text,
        "X-Nonce": nonce_text,
        "X-Signature": signature,
    }


def parse_http_response(response: Any) -> dict[str, Any]:
    status_code = int(response.status_code)
    try:
        body: Any = response.json()
    except Exception:  # noqa: BLE001 - non-JSON error fallback
        body = response.text
    error = body.get("error") if isinstance(body, dict) else None
    return {"status": status_code, "body": body, "error": error}


def send_signed_json(
    http: Any,
    base_url: str,
    *,
    agent_id: str,
    private_key: Ed25519PrivateKey,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    query: str = "",
    signed_body: bytes | None = None,
    sent_body: bytes | None = None,
    headers_mutator: Callable[[dict[str, str]], None] | None = None,
) -> dict[str, Any]:
    """Sign and send one JSON request, returning the raw parsed response.

    ``signed_body`` and ``sent_body`` let tampering cases sign one body and send
    another while preserving the original signature headers.
    """
    payload_body = b"" if payload is None else serialize_json_body(payload)
    signature_body = payload_body if signed_body is None else signed_body
    request_body = payload_body if sent_body is None else sent_body
    headers = build_signed_headers(
        agent_id=agent_id,
        private_key=private_key,
        method=method,
        path=path,
        query=query,
        body=signature_body,
    )
    if payload is not None or sent_body is not None:
        headers["Content-Type"] = "application/json"
    if headers_mutator is not None:
        headers_mutator(headers)
    url = f"{base_url.rstrip('/')}{path}"
    if query:
        url = f"{url}?{query}"
    response = http.request(method.upper(), url, headers=headers, content=request_body)
    return parse_http_response(response)


def normalize_route_response(response: dict[str, Any]) -> dict[str, Any]:
    """Trim a raw HTTP response to the fields needed in reports."""
    return {
        "status": response["status"],
        "error": response.get("error"),
    }


# ---------------------------------------------------------------------------
# Trust formula verification (uses only operator-visible API data)
# ---------------------------------------------------------------------------


def expected_trust_from_profiles(
    profile: dict[str, Any],
    reviews: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Recompute outcome + bounded review adjustment from API-visible data."""
    reputation = profile["reputation"]
    successes = int(reputation["successes"])
    failures = int(reputation["failures"])
    bootstrap = float(reputation["bootstrap_trust_score"])
    outcome = (successes + 2.0 * bootstrap) / (successes + failures + 2.0)

    relevant = [
        review for review in reviews if review.get("reviewee_agent_id") == profile["id"]
    ]
    total_weight = sum(float(review["weight"]) for review in relevant)
    review_score: float | None = None
    confidence = 0.0
    adjustment = 0.0
    if total_weight > 0:
        weighted = sum(
            float(review["weight"]) * ((int(review["rating"]) - 1) / 4.0)
            for review in relevant
        )
        review_score = weighted / total_weight
        confidence = min(1.0, total_weight / 2.0)
        adjustment = 0.25 * confidence * (review_score - outcome)
    trust = round(max(0.0, min(1.0, outcome + adjustment)), 6)
    return {
        "outcome_score": round(outcome, 6),
        "review_count": len(relevant),
        "review_weight": round(total_weight, 6),
        "review_score": None if review_score is None else round(review_score, 6),
        "review_confidence": round(confidence, 6),
        "review_adjustment": round(adjustment, 6),
        "trust_score": trust,
    }


def check_profile_matches_formula(
    checks: list[dict[str, Any]],
    *,
    label: str,
    profile: dict[str, Any],
    reviews: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    expected = expected_trust_from_profiles(profile, reviews)
    reputation = profile["reputation"]
    fields = (
        "outcome_score",
        "review_count",
        "review_weight",
        "review_score",
        "review_confidence",
        "review_adjustment",
    )
    field_matches = {}
    for field_name in fields:
        actual = reputation.get(field_name)
        wanted = expected[field_name]
        if isinstance(wanted, float):
            field_matches[field_name] = close_enough(actual, wanted)
        else:
            field_matches[field_name] = actual == wanted
    trust_matches = close_enough(profile.get("trust_score"), expected["trust_score"])
    add_check(
        checks,
        f"{label}_trust_formula_matches_api_breakdown",
        all(field_matches.values()) and trust_matches,
        (
            f"actual trust={profile.get('trust_score')}, breakdown="
            f"{ {key: reputation.get(key) for key in fields} }; "
            f"recomputed={expected}; field_matches={field_matches}"
        ),
    )
    adjustment = abs(float(reputation.get("review_adjustment", 0.0)))
    add_check(
        checks,
        f"{label}_review_adjustment_bounded",
        adjustment <= 0.25 + 1e-9,
        f"|review_adjustment|={adjustment:.6f} must be <= 0.25",
    )
    return expected
