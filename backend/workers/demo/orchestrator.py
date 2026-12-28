"""Live end-to-end M4 demo orchestrator.

Default one-command run (starts its own live server on a free local port with a
fresh SQLite database in ``demo_output/``)::

    .\\.venv\\Scripts\\python.exe -m workers.demo

Or attach to a server that is already running (seed it first on a fresh DB)::

    $env:AGENTMESH_ADMIN_TOKEN = "..."
    .\\.venv\\Scripts\\python.exe -m workers.demo --base-url http://127.0.0.1:8000

Sequence:
  1. seed owners, six demo agents (four workers + two discovery decoys), synthetic
     sources and deterministic Ed25519 keys via HTTP;
  2. heartbeat workers and create a ``verified_brief`` task with
     ``auto_assign=true`` so the backend discovery solver selects the team;
  3. run Scout, primary Scribe (faulty), Understudy Scribe and Auditor ticks
     through their real signed HTTP clients until the task awaits acceptance;
  4. verify artifacts, accept the task as operator, optionally create two
     post-completion reviews via signed HTTP;
  5. verify the audit chain, prove the provenance invariants and write
     ``verified_brief.md`` + ``verified_brief.json`` (plus raw evidence files).

No step reads or writes the SQLite database directly.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from ..auditor import AuditorWorker
from ..base import BaseWorker, TickOutcome
from ..client import SignedAgentClient
from ..content import SourceDocument, find_accepted_artifact
from ..scout import ScoutWorker
from ..scribe import ScribeWorker
from ..understudy import UnderstudyScribeWorker
from .operator import DemoError, OperatorClient
from .report import render_markdown
from .seed import (
    ADMIN_TOKEN_ENV,
    DEFAULT_OUTPUT_DIR_NAME,
    DemoSeed,
    SeededAgent,
    seed_demo,
    seed_summary,
)
from .sources import (
    DEMO_ACCEPT_REASON,
    DEMO_TASK_DESCRIPTION,
    DEMO_TASK_TITLE,
    synthetic_documents,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUTPUT_DIR = REPO_ROOT / DEFAULT_OUTPUT_DIR_NAME
EMBEDDED_DB_NAME = "agentmesh-demo.db"
EMBEDDED_LOG_NAME = "server.log"
DEFAULT_MAX_ROUNDS = 12
DEFAULT_STARTUP_TIMEOUT = 25.0

GENERATED_OUTPUT_FILES: tuple[str, ...] = (
    "sources.json",
    "seed.json",
    "task_created.json",
    "task_final.json",
    "artifacts.json",
    "reviews.json",
    "agents.json",
    "audit.json",
    "workers.json",
    "verified_brief.json",
    "verified_brief.md",
)

# Post-completion reviews: (reviewer slug, reviewee slug, rating, comment).
DEMO_REVIEWS: tuple[tuple[str, str, int, str], ...] = (
    (
        "auditor",
        "understudy",
        5,
        "Recovered the synthesis with complete citations and full finding coverage.",
    ),
    (
        "scout",
        "auditor",
        4,
        "Verification evidence restated every source and finding and matched the synthesis hash.",
    ),
)


# ---------------------------------------------------------------------------
# Embedded live-server lifecycle
# ---------------------------------------------------------------------------


@dataclass
class EmbeddedServer:
    base_url: str
    port: int
    process: subprocess.Popen[bytes]
    log_handle: Any
    log_path: Path
    database_path: Path
    admin_token: str


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tail_text(path: Path, max_chars: int = 2000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-max_chars:]


def _start_embedded_server(
    output_dir: Path,
    admin_token: str,
    *,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> EmbeddedServer:
    database_path = (output_dir / EMBEDDED_DB_NAME).resolve()
    log_path = output_dir / EMBEDDED_LOG_NAME
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    database_url = f"sqlite:///{database_path.as_posix()}"
    env = dict(os.environ)
    env.update(
        {
            "AGENTMESH_ADMIN_TOKEN": admin_token,
            "AGENTMESH_DATABASE_URL": database_url,
            # Pin the timing/threshold defaults so the demo is reproducible even
            # when the caller's shell exports experiment values.
            "AGENTMESH_AGENT_ONLINE_SECONDS": "15",
            "AGENTMESH_AGENT_HEARTBEAT_INTERVAL_SECONDS": "5",
            "AGENTMESH_TRUST_THRESHOLD": "0.5",
            "PYTHONUNBUFFERED": "1",
        }
    )
    log_handle = open(log_path, "wb")
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.asgi:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(BACKEND_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
    except Exception:
        log_handle.close()
        raise

    deadline = time.monotonic() + startup_timeout
    last_error = ""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log_handle.close()
            raise DemoError(
                f"embedded server exited with code {process.returncode} before becoming healthy; "
                f"log tail:\n{_tail_text(log_path)}"
            )
        try:
            response = httpx.get(f"{base_url}/api/v1/health", timeout=0.5)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return EmbeddedServer(
                    base_url=base_url,
                    port=port,
                    process=process,
                    log_handle=log_handle,
                    log_path=log_path,
                    database_path=database_path,
                    admin_token=admin_token,
                )
            last_error = f"status={response.status_code}"
        except (httpx.HTTPError, ValueError) as exc:
            last_error = str(exc)
        time.sleep(0.1)

    try:
        process.terminate()
        process.wait(timeout=5)
    except Exception:  # noqa: BLE001 - best effort cleanup
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass
    finally:
        log_handle.close()
    raise DemoError(
        f"embedded server did not become healthy within {startup_timeout:.1f}s "
        f"({last_error}); log tail:\n{_tail_text(log_path)}"
    )


def _stop_embedded_server(server: EmbeddedServer) -> None:
    process = server.process
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    finally:
        try:
            server.log_handle.close()
        except Exception:  # noqa: BLE001 - already closed
            pass


def _clean_output_dir(output_dir: Path, *, include_database: bool) -> None:
    names = list(GENERATED_OUTPUT_FILES)
    if include_database:
        names.extend(
            [
                EMBEDDED_DB_NAME,
                f"{EMBEDDED_DB_NAME}-wal",
                f"{EMBEDDED_DB_NAME}-shm",
                f"{EMBEDDED_DB_NAME}-journal",
                EMBEDDED_LOG_NAME,
            ]
        )
    for name in names:
        path = output_dir / name
        if path.is_file():
            path.unlink()


# ---------------------------------------------------------------------------
# Demo flow (works against a live server or an injected TestClient)
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _build_workers(
    seed: DemoSeed, base_url: str, http: Any
) -> list[BaseWorker]:
    """Instantiate the four role workers, each with its own signed client/key."""
    scout_agent = seed.agent("scout")
    primary_agent = seed.agent("scribe")
    understudy_agent = seed.agent("understudy")
    auditor_agent = seed.agent("auditor")
    return [
        ScoutWorker(
            client=scout_agent.client(base_url, http_client=http),
            name=scout_agent.name,
            sources_path=seed.sources_path,
            next_capability="synthesis",
        ),
        ScribeWorker(
            client=primary_agent.client(base_url, http_client=http),
            name=primary_agent.name,
            fault="omit_citation",
            next_capability="verification",
        ),
        UnderstudyScribeWorker(
            client=understudy_agent.client(base_url, http_client=http),
            name=understudy_agent.name,
            next_capability="verification",
        ),
        AuditorWorker(
            client=auditor_agent.client(base_url, http_client=http),
            name=auditor_agent.name,
            next_capability="research",
        ),
    ]


def _tick_summary(worker: BaseWorker, outcome: TickOutcome) -> dict[str, Any]:
    return {
        "worker": worker.name,
        "agent_id": worker.client.agent_id,
        "role": worker.role,
        "heartbeat_estop_active": bool(outcome.heartbeat.get("estop_active", False)),
        "polled": outcome.polled,
        "active_assignments": outcome.active_assignments,
        "stopped": outcome.stopped,
        "stop_reason": outcome.stop_reason,
        "handled": outcome.handled,
    }


def _all_task_audit_entries(
    operator: OperatorClient, task_id: str, page_size: int = 500
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    after_id = 0
    while True:
        body = operator.get(
            "/api/v1/audit",
            params={"task_id": task_id, "limit": page_size, "after_id": after_id},
        )
        page = body["items"]
        entries.extend(page)
        next_after_id = int(body["next_after_id"])
        if len(page) < page_size or next_after_id == after_id:
            break
        after_id = next_after_id
    return entries


def _check_initial_team(
    created_task: dict[str, Any], seed: DemoSeed
) -> list[dict[str, Any]]:
    """Verify the backend auto-assignment selected the expected demo personas."""
    if created_task["status"] != "assigned":
        raise DemoError(
            f"task was not auto-assigned at creation (status={created_task['status']!r}); "
            "ensure the seeded workers heartbeated and are online"
        )
    by_role: dict[str, list[dict[str, Any]]] = {}
    for row in created_task["assignments"]:
        by_role.setdefault(row["role"], []).append(row)
    expected = {"scout": "scout", "scribe": "scribe", "auditor": "auditor"}
    if set(by_role) != set(expected) or any(len(rows) != 1 for rows in by_role.values()):
        raise DemoError(
            f"unexpected initial auto-assignment rows: {created_task['assignments']!r}"
        )
    for role, slug in expected.items():
        selected_id = by_role[role][0]["agent_id"]
        expected_id = seed.agent(slug).agent_id
        if selected_id != expected_id:
            raise DemoError(
                f"auto-assignment selected agent {selected_id} for {role}, "
                f"expected demo persona {slug} ({expected_id})"
            )
        if by_role[role][0]["is_understudy"]:
            raise DemoError(f"initial {role} assignment was unexpectedly marked understudy")
    return created_task["assignments"]


def _provenance_checks(
    *,
    task: dict[str, Any],
    created_task: dict[str, Any],
    artifacts: list[dict[str, Any]],
    audit_entries: list[dict[str, Any]],
    audit_verify: dict[str, Any],
    reviews: list[dict[str, Any]],
    sources: Sequence[SourceDocument],
    seed: DemoSeed,
) -> list[dict[str, Any]]:
    """Prove the end-to-end invariants from server-returned data only."""
    checks: list[dict[str, Any]] = []
    agents_by_id = {agent["id"]: agent for agent in [seed.agents[slug].profile for slug in seed.agents]}

    def add(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    scout_id = seed.agent("scout").agent_id
    primary_id = seed.agent("scribe").agent_id
    understudy_id = seed.agent("understudy").agent_id
    auditor_id = seed.agent("auditor").agent_id

    # 1. Backend-selected initial team -------------------------------------
    initial = created_task["assignments"]
    initial_roles = sorted(row["role"] for row in initial)
    team_ok = (
        created_task["status"] == "assigned"
        and initial_roles == ["auditor", "scout", "scribe"]
        and all(not row["is_understudy"] for row in initial)
    )
    by_initial_role = {row["role"]: row for row in initial}
    add(
        "team_auto_assigned",
        team_ok
        and by_initial_role.get("scout", {}).get("agent_id") == scout_id
        and by_initial_role.get("scribe", {}).get("agent_id") == primary_id
        and by_initial_role.get("auditor", {}).get("agent_id") == auditor_id,
        "backend auto_assign=true created three distinct assignments at task creation: "
        + ", ".join(f"{row['role']}={row['agent_name']}" for row in initial),
    )

    # 2. Primary Scribe rejected ------------------------------------------
    accepted_research = find_accepted_artifact(artifacts, "research")
    accepted_synthesis = find_accepted_artifact(artifacts, "synthesis")
    accepted_verification = find_accepted_artifact(artifacts, "verification")
    if accepted_research is None or accepted_synthesis is None or accepted_verification is None:
        add(
            "artifact_chain_complete",
            False,
            "missing one of the accepted research/synthesis/verification artifacts",
        )
        return checks
    add(
        "artifact_chain_complete",
        True,
        "accepted artifacts: research={research}, synthesis={synthesis}, verification={verification}"
        .format(
            research=accepted_research["id"],
            synthesis=accepted_synthesis["id"],
            verification=accepted_verification["id"],
        ),
    )

    rejected_by_primary = [
        artifact
        for artifact in artifacts
        if artifact["artifact_type"] == "synthesis"
        and artifact["status"] == "rejected"
        and artifact["agent_id"] == primary_id
        and artifact["rejected_by"] == "validator"
    ]
    failed_primary_rows = [
        row
        for row in task["assignments"]
        if row["role"] == "scribe" and row["agent_id"] == primary_id
    ]
    primary_failed = bool(
        rejected_by_primary
        and failed_primary_rows
        and all(row["status"] == "failed" for row in failed_primary_rows)
        and "citations.coverage" in rejected_by_primary[-1]["validation"]["errors"]
    )
    add(
        "primary_scribe_rejected",
        primary_failed,
        (
            f"primary Scribe {seed.agent('scribe').name} rejected by deterministic validator: "
            f"errors={rejected_by_primary[-1]['validation']['errors']}, "
            f"reason={rejected_by_primary[-1]['rejection_reason']}, assignment status=failed"
            if rejected_by_primary
            else "no rejected synthesis artifact from the primary Scribe"
        ),
    )

    # 3. Understudy recovery via automatic rematch ------------------------
    understudy_rows = [
        row
        for row in task["assignments"]
        if row["role"] == "scribe" and row["is_understudy"]
    ]
    understudy_agents = [row["agent_id"] for row in understudy_rows]
    understudy_ok = (
        len(understudy_rows) == 1
        and understudy_rows[0]["agent_id"] == understudy_id
        and understudy_rows[0]["status"] == "completed"
        and seed.agent("understudy").owner_id != seed.agent("scribe").owner_id
        and seed.agent("understudy").key_fingerprint
        != seed.agent("scribe").key_fingerprint
        and accepted_synthesis["agent_id"] == understudy_id
    )
    add(
        "understudy_recovered",
        understudy_ok,
        f"understudy {seed.agent('understudy').name} ({understudy_id}) accepted synthesis "
        f"{accepted_synthesis['id']}; is_understudy=true; separate owner and key fingerprint "
        f"from primary Scribe {primary_id}",
    )

    # 4. Source IDs and exact quotations preserved verbatim ----------------
    research_content = accepted_research["content"]
    synthesis_content = accepted_synthesis["content"]
    verification_content = accepted_verification["content"]
    section_text = " ".join(section.get("body", "") for section in synthesis_content.get("sections", []))
    citations = list(synthesis_content.get("citations", []))
    source_checks = [
        check
        for check in verification_content.get("checks", [])
        if check.get("name") == "source_coverage"
    ]
    verification_sources = list(source_checks[0].get("sources", [])) if source_checks else []
    synthesis_source_ids = list(synthesis_content.get("source_ids", []))
    verification_source_ids = list(verification_content.get("source_ids", []))
    quotes_ok = True
    missing: list[str] = []
    for document in sources:
        citation = document.citation()
        present = (
            citation in research_content.get("sources", [])
            and citation in citations
            and citation in verification_sources
            and document.exact_quotation in section_text
            and document.source_id in synthesis_source_ids
            and document.source_id in verification_source_ids
        )
        if not present:
            quotes_ok = False
            missing.append(document.source_id)
    add(
        "exact_quotes_preserved",
        quotes_ok,
        (
            f"all {len(sources)} source IDs and exact quotations from sources.json appear "
            "verbatim in research sources, synthesis citations/sections and verification "
            "source_coverage evidence"
            if quotes_ok
            else f"provenance missing for sources: {missing}"
        ),
    )

    # 5. Artifact references pinned by IDs and SHA-256 ---------------------
    references_ok = bool(
        synthesis_content.get("research_artifact_id") == accepted_research["id"]
        and synthesis_content.get("research_sha256") == accepted_research["sha256"]
        and verification_content.get("artifact_id") == accepted_synthesis["id"]
        and verification_content.get("artifact_sha256") == accepted_synthesis["sha256"]
        and verification_content.get("research_artifact_id") == accepted_research["id"]
        and verification_content.get("research_sha256") == accepted_research["sha256"]
        and accepted_synthesis.get("references")
        == {
            "research_artifact_id": accepted_research["id"],
            "research_sha256": accepted_research["sha256"],
        }
        and accepted_verification.get("references")
        == {
            "research_artifact_id": accepted_research["id"],
            "research_sha256": accepted_research["sha256"],
            "synthesis_artifact_id": accepted_synthesis["id"],
            "synthesis_sha256": accepted_synthesis["sha256"],
        }
    )
    add(
        "artifact_references_pinned",
        references_ok,
        f"synthesis pins research {accepted_research['id']} / {accepted_research['sha256']}; "
        f"verification pins synthesis {accepted_synthesis['id']} / {accepted_synthesis['sha256']}",
    )

    # 6. Every artifact hash recomputes cleanly ---------------------------
    invalid_hashes = [
        artifact["id"] for artifact in artifacts if not artifact.get("hash_valid", False)
    ]
    add(
        "artifact_hashes_valid",
        not invalid_hashes and len(artifacts) >= 4,
        f"{len(artifacts)} artifacts read back; hash_valid=true for all"
        if not invalid_hashes
        else f"hash_valid=false for artifacts: {invalid_hashes}",
    )

    # 7. Human acceptance and completed roles -----------------------------
    completed_pairs = {
        (row["role"], row["agent_id"])
        for row in task["assignments"]
        if row["status"] == "completed"
    }
    accepted_ok = (
        task["status"] == "completed"
        and bool(task.get("completed_at"))
        and ("scout", scout_id) in completed_pairs
        and ("scribe", understudy_id) in completed_pairs
        and ("auditor", auditor_id) in completed_pairs
        and ("scribe", primary_id) not in completed_pairs
    )
    add(
        "human_accepted",
        accepted_ok,
        f"operator accepted task {task['id']}; status=completed; completed roles: "
        + ", ".join(f"{role}={agents_by_id.get(agent_id, {}).get('name', agent_id)}" for role, agent_id in sorted(completed_pairs)),
    )

    # 8. Reviews: post-completion, bounded, anti-collusion weight applied --
    review_weights = sorted(float(review["weight"]) for review in reviews)
    reviews_ok = (
        len(reviews) == len(DEMO_REVIEWS)
        and review_weights == [0.25, 1.0]
        and all(review["task_id"] == task["id"] for review in reviews)
    )
    add(
        "bounded_reviews_applied",
        reviews_ok,
        f"{len(reviews)} task-linked reviews created after completion; effective weights "
        f"{review_weights} (same-owner review weighted 0.25, cross-owner review weighted 1.0)",
    )

    # 9. Audit chain and task-scoped trail --------------------------------
    actions = [entry["action"] for entry in audit_entries]
    required_actions = {
        "task.created",
        "task.assigned",
        "submission.accepted",
        "submission.rejected",
        "task.accepted",
        "review.created",
        "trust.updated",
    }
    audit_ok = (
        bool(audit_verify.get("valid"))
        and int(audit_verify.get("checked", 0)) >= len(audit_entries)
        and required_actions.issubset(set(actions))
        and actions.count("submission.accepted") >= 3
        and actions.count("submission.rejected") >= 1
    )
    add(
        "audit_chain_valid",
        audit_ok,
        f"audit/verify valid={audit_verify.get('valid')} over {audit_verify.get('checked')} "
        f"entries; {len(audit_entries)} task-scoped entries cover "
        f"{', '.join(sorted(set(actions)))}",
    )
    return checks


def run_demo_flow(
    *,
    base_url: str,
    admin_token: str,
    output_dir: str | Path,
    http_client: Any | None = None,
    documents: Sequence[SourceDocument] | None = None,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    server_meta: dict[str, Any] | None = None,
    seed: DemoSeed | None = None,
) -> dict[str, Any]:
    """Run the whole demo against an existing server or injected TestClient.

    ``http_client`` must be an httpx-compatible client bound to ``base_url``
    (``httpx.Client(base_url=...)`` or ``TestClient(app, base_url=...)``). If
    omitted, a short-lived ``httpx.Client`` is created and closed here.
    """
    resolved_base_url = base_url.rstrip("/")
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    owns_http = http_client is None
    http = http_client or httpx.Client(base_url=resolved_base_url, timeout=15.0)
    try:
        if seed is None:
            seed = seed_demo(
                base_url=resolved_base_url,
                admin_token=admin_token,
                output_dir=directory,
                http_client=http,
                documents=documents,
            )
        operator = OperatorClient(http, admin_token)
        base_meta = dict(server_meta or {"mode": "attached", "base_url": resolved_base_url})
        base_meta.setdefault("base_url", resolved_base_url)

        workers = _build_workers(seed, resolved_base_url, http)
        worker_by_slug = {
            "scout": workers[0],
            "scribe": workers[1],
            "understudy": workers[2],
            "auditor": workers[3],
        }

        # Fresh presence right before task creation so auto-assignment sees
        # every online worker within the presence window.
        for worker in workers:
            worker.heartbeat()

        # Operator creates the task; the backend auto-assignment solver selects
        # the team. Nothing here names a role->agent assignment.
        created_task = operator.post(
            "/api/v1/tasks",
            {
                "title": DEMO_TASK_TITLE,
                "description": DEMO_TASK_DESCRIPTION,
                "template": "verified_brief",
                "auto_assign": True,
                "min_trust_score": 0.5,
            },
        )
        _check_initial_team(created_task, seed)
        task_id = created_task["id"]
        _write_json(directory / "task_created.json", created_task)

        # Work rounds: every worker heartbeats, polls its own signed task list,
        # optionally runs signed discovery and submits through the signed API.
        rounds: list[dict[str, Any]] = []
        final_task: dict[str, Any] | None = None
        for round_number in range(1, max_rounds + 1):
            outcomes: list[dict[str, Any]] = []
            for worker in workers:
                outcome = worker.tick()
                if outcome.stopped:
                    raise DemoError(
                        f"worker {worker.name!r} stopped unexpectedly during round "
                        f"{round_number}: {outcome.stop_reason}"
                    )
                outcomes.append(_tick_summary(worker, outcome))
            observed = operator.get(f"/api/v1/tasks/{task_id}")
            rounds.append(
                {
                    "round": round_number,
                    "task_status": observed["status"],
                    "outcomes": outcomes,
                }
            )
            final_task = observed
            if observed["status"] == "awaiting_acceptance":
                break
        if final_task is None or final_task["status"] != "awaiting_acceptance":
            raise DemoError(
                "workers did not bring the task to awaiting_acceptance within "
                f"{max_rounds} rounds (status={final_task['status'] if final_task else None!r})"
            )

        artifacts_before_acceptance = operator.get(f"/api/v1/tasks/{task_id}/artifacts")
        before_statuses = sorted(
            (artifact["artifact_type"], artifact["status"], artifact["agent_id"])
            for artifact in artifacts_before_acceptance
        )
        expected_before_acceptance = sorted(
            [
                ("research", "accepted", seed.agent("scout").agent_id),
                ("synthesis", "rejected", seed.agent("scribe").agent_id),
                ("synthesis", "accepted", seed.agent("understudy").agent_id),
                ("verification", "accepted", seed.agent("auditor").agent_id),
            ]
        )
        if before_statuses != expected_before_acceptance:
            raise DemoError(
                "unexpected artifact set before acceptance: "
                f"{before_statuses!r} != {expected_before_acceptance!r}"
            )

        # Human decision: accept the validated work.
        accepted_task = operator.post(
            f"/api/v1/tasks/{task_id}/accept", {"reason": DEMO_ACCEPT_REASON}
        )
        if accepted_task["status"] != "completed":
            raise DemoError(
                f"operator accept did not complete the task (status={accepted_task['status']!r})"
            )

        # Post-completion reviews through each reviewer's own signed client.
        agents_before_reviews = operator.get("/api/v1/agents")
        reviews: list[dict[str, Any]] = []
        for reviewer_slug, reviewee_slug, rating, comment in DEMO_REVIEWS:
            reviewer_agent: SeededAgent = seed.agent(reviewer_slug)
            reviewee_agent: SeededAgent = seed.agent(reviewee_slug)
            reviewer_client: SignedAgentClient = reviewer_agent.client(
                resolved_base_url, http_client=http
            )
            reviews.append(
                reviewer_client.create_review(
                    task_id,
                    reviewee_agent.agent_id,
                    rating,
                    comment,
                )
            )

        # Final operator-side evidence collected over HTTP.
        final_task = operator.get(f"/api/v1/tasks/{task_id}")
        artifacts = operator.get(f"/api/v1/tasks/{task_id}/artifacts")
        reviews_list = operator.get(f"/api/v1/tasks/{task_id}/reviews")
        agents = operator.get("/api/v1/agents")
        audit_verify = operator.get("/api/v1/audit/verify")
        audit_entries = _all_task_audit_entries(operator, task_id)

        all_events = [event for worker in workers for event in worker.events]
        discovery_log = {
            worker.client.agent_id: {
                "worker": worker.name,
                "role": worker.role,
                "results": worker.discovery,
            }
            for worker in workers
        }

        checks = _provenance_checks(
            task=final_task,
            created_task=created_task,
            artifacts=artifacts,
            audit_entries=audit_entries,
            audit_verify=audit_verify,
            reviews=reviews_list,
            sources=seed.documents,
            seed=seed,
        )
        failed = [check for check in checks if not check["passed"]]
        if failed:
            raise DemoError(
                "provenance checks failed: "
                + "; ".join(f"{check['name']}: {check['detail']}" for check in failed)
            )

        seed_summary_data = seed_summary(seed)
        report: dict[str, Any] = {
            "demo": "agentmesh-m4-verified-brief",
            "generated_at": _utc_now_iso(),
            "server": base_meta,
            "accept_reason": DEMO_ACCEPT_REASON,
            "task_created": created_task,
            "task": final_task,
            "rounds": rounds,
            "sources": [document.as_dict() for document in seed.documents],
            "seed_agents": seed_summary_data["agents"],
            "agents_before_reviews": agents_before_reviews,
            "agents": agents,
            "artifacts": artifacts,
            "reviews": reviews_list,
            "audit": {
                "verify": audit_verify,
                "task_entries": audit_entries,
            },
            "workers": {
                "events": all_events,
                "discovery": discovery_log,
                "rounds": rounds,
            },
            "provenance_checks": checks,
        }

        # Raw evidence files plus the final brief.
        _write_json(directory / "task_final.json", final_task)
        _write_json(directory / "artifacts.json", artifacts)
        _write_json(directory / "reviews.json", reviews_list)
        _write_json(directory / "agents.json", agents)
        _write_json(
            directory / "audit.json",
            {"verify": audit_verify, "task_entries": audit_entries},
        )
        _write_json(directory / "workers.json", report["workers"])
        _write_json(directory / "verified_brief.json", report)
        (directory / "verified_brief.md").write_text(
            render_markdown(report), encoding="utf-8"
        )
        return report
    finally:
        if owns_http:
            http.close()


def run_demo(
    *,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    base_url: str | None = None,
    admin_token: str | None = None,
    http_client_factory: Callable[[], Any] | None = None,
    documents: Sequence[SourceDocument] | None = None,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> dict[str, Any]:
    """Entry point used by the CLI and tests.

    Without ``base_url`` an embedded live uvicorn server is started on a free
    local port with a fresh SQLite database in ``output_dir`` and stopped when
    the demo finishes. With ``base_url`` the orchestrator attaches to that
    server using ``admin_token`` (or ``AGENTMESH_ADMIN_TOKEN``).

    ``http_client_factory`` is for tests only: when injected, the embedded
    server is not started (pass ``base_url='http://testserver'`` and a factory
    returning the FastAPI ``TestClient``).
    """
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)

    if base_url is None and http_client_factory is None:
        _clean_output_dir(directory, include_database=True)
        token = admin_token or secrets.token_urlsafe(24)
        server = _start_embedded_server(
            directory, token, startup_timeout=startup_timeout
        )
        try:
            return run_demo_flow(
                base_url=server.base_url,
                admin_token=token,
                output_dir=directory,
                documents=documents,
                max_rounds=max_rounds,
                server_meta={
                    "mode": "embedded",
                    "base_url": server.base_url,
                    "database": str(server.database_path),
                    "server_log": str(server.log_path),
                },
            )
        finally:
            _stop_embedded_server(server)

    # Attach mode (or injected test client).
    if http_client_factory is None:
        if not base_url:
            raise DemoError("base_url is required when attaching to an existing server")
        token = admin_token or os.environ.get(ADMIN_TOKEN_ENV, "").strip()
        if not token:
            raise DemoError(
                f"attaching to {base_url} requires the operator token in {ADMIN_TOKEN_ENV}"
            )
        _clean_output_dir(directory, include_database=False)
        return run_demo_flow(
            base_url=base_url,
            admin_token=token,
            output_dir=directory,
            documents=documents,
            max_rounds=max_rounds,
            server_meta={"mode": "attached", "base_url": base_url.rstrip("/")},
        )

    # Injected client: tests manage the app/DB lifecycle.
    resolved_base_url = (base_url or "http://testserver").rstrip("/")
    _clean_output_dir(directory, include_database=False)
    http = http_client_factory()
    return run_demo_flow(
        base_url=resolved_base_url,
        admin_token=admin_token or "",
        output_dir=directory,
        http_client=http,
        documents=documents,
        max_rounds=max_rounds,
        server_meta={"mode": "test-client", "base_url": resolved_base_url},
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m workers.demo",
        description=(
            "Run the M4 verified-brief demo end to end. By default starts an "
            "isolated live server on a free local port with a fresh SQLite DB."
        ),
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory for demo evidence and the final brief (default: %(default)s).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=(
            "Attach to an already running server instead of starting one. "
            f"Requires {ADMIN_TOKEN_ENV} in the environment and a fresh database."
        ),
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=DEFAULT_MAX_ROUNDS,
        help="Maximum worker poll rounds before failing (default: %(default)s).",
    )
    return parser


def _print_summary(report: dict[str, Any], output_dir: str | Path) -> None:
    task = report["task"]
    artifacts = report["artifacts"]
    research = find_accepted_artifact(artifacts, "research")
    synthesis = find_accepted_artifact(artifacts, "synthesis")
    verification = find_accepted_artifact(artifacts, "verification")
    names = {agent["id"]: agent["name"] for agent in report["agents"]}
    rejected = [
        artifact
        for artifact in artifacts
        if artifact["artifact_type"] == "synthesis" and artifact["status"] == "rejected"
    ]
    directory = Path(output_dir)

    print("AgentMesh M4 live demo complete")
    server_line = f"  server: {report['server']['mode']} at {report['server']['base_url']}"
    if report["server"]["mode"] == "embedded":
        server_line += " (stopped)"
    print(server_line)
    print(f"  task: {task['id']} status={task['status']} title={task['title']!r}")
    for assignment in task["assignments"]:
        marker = "understudy" if assignment["is_understudy"] else "initial"
        print(
            f"  assignment {assignment['role']:<7} {assignment['agent_name']:<20} "
            f"status={assignment['status']:<9} ({marker}) id={assignment['id']}"
        )
    if rejected:
        rejected_artifact = rejected[-1]
        print(
            f"  primary scribe rejection: artifact={rejected_artifact['id']} "
            f"errors={rejected_artifact['validation']['errors']} "
            f"reason={rejected_artifact['rejection_reason']}"
        )
    if research and synthesis and verification:
        print(
            f"  accepted artifacts: research={research['id']} ({research['sha256'][:12]}...), "
            f"synthesis={synthesis['id']} ({synthesis['sha256'][:12]}..., "
            f"by {names.get(synthesis['agent_id'], synthesis['agent_id'])}), "
            f"verification={verification['id']} ({verification['sha256'][:12]}...)"
        )
    checks = report["provenance_checks"]
    print(f"  provenance checks: {sum(1 for c in checks if c['passed'])}/{len(checks)} passed")
    verify = report["audit"]["verify"]
    print(
        f"  audit chain: valid={verify['valid']} checked={verify['checked']} "
        f"task_entries={len(report['audit']['task_entries'])}"
    )
    print(f"  verified brief: {directory / 'verified_brief.md'}")
    print(f"  report:         {directory / 'verified_brief.json'}")
    if report["server"].get("server_log"):
        print(f"  server log:     {report['server']['server_log']}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    if args.max_rounds < 1:
        print("error: --max-rounds must be at least 1", file=sys.stderr)
        return 2
    output_dir = Path(args.output_dir).resolve()
    try:
        report = run_demo(
            output_dir=output_dir,
            base_url=args.base_url,
            max_rounds=args.max_rounds,
        )
    except (DemoError, httpx.HTTPError) as exc:
        print(f"demo failed: {exc}", file=sys.stderr)
        log_path = output_dir / EMBEDDED_LOG_NAME
        if log_path.exists() and "log tail" not in str(exc):
            tail = _tail_text(log_path)
            if tail.strip():
                print(f"server log tail ({log_path}):\n{tail}", file=sys.stderr)
        return 1
    _print_summary(report, output_dir)
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
