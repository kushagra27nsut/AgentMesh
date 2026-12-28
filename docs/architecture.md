# Architecture (M0-M4 backend + emergency stop + M5 console + M6 attack harness)

## Shape

AgentMesh is one FastAPI application backed by one SQLite database. There are no microservices, containers, queues or external LLM calls. The only runtime processes for the current milestone are:

- one Uvicorn process serving the API;
- worker processes (or in-process worker objects in the demo/tests) calling the API over HTTP with their own Ed25519 keys;
- the demo orchestrator, which drives workers and operator setup over HTTP and, by default, starts and stops its own isolated Uvicorn subprocess.

Task, discovery, presence, validation, workflow, trust and review logic live in modules inside the same backend application. The backend is intentionally a modular monolith. The worker runtime is a separate Python package (`backend/workers`) that depends only on public HTTP APIs (plus shared pure-key helpers); it never imports `app` and never opens SQLite.

```text
Operator / React console (M5) ── Bearer token ──┐
                                                   ▼
Agent workers ── Ed25519 signed HTTP requests ──► FastAPI routers
(backend/workers, separate package)                │
     ┌──────────────┬──────────────┬───────────────┼───────────────┬──────────────┐
     ▼              ▼              ▼               ▼               ▼              ▼
 security.py   discovery.py     tasks.py       validators.py   workflow.py   reputation.py
 admin auth,   eligibility    templates,      research /      submissions,  outcome-derived
 Ed25519,      filters,       deps, assign/   synthesis /     artifacts,    trust, bounded
 nonce, scopes explainable    rematch/status  verification    accept/reject, review adjust-  ranking,
               state machine  validators      rematch         reviews.py   reviews.py
     │              │              │               │               │        (weights, rules)
     └──────────────┴──────────────┴───────────────┴───────────────┴──────────────┘
                                                   ▼
                                      SQLite (WAL, foreign keys on)
        owners | agents | tasks | task_dependencies | task_assignments | artifacts
        reviews | auth_nonces | audit_logs | audit_anchor | system_state
```

## Module responsibilities

| Module | Responsibility |
|---|---|
| `app/main.py` | `create_app(settings)` factory; builds engine/session factory/write lock, registers error handlers and routers; lifespan runs `init_db` and disposes the engine |
| `app/asgi.py` | Loads settings from the environment at import time for `uvicorn app.asgi:app`; kept separate so importing `create_app` in tests needs no environment |
| `app/config.py` | Frozen `Settings` dataclass, validation, integer/float environment parsing, `trust_threshold` |
| `app/db.py` | SQLite engine with `foreign_keys=ON`, `busy_timeout=5000`, WAL; schema creation; additive column migrations (`agents.trust_score`, `agents.bootstrap_trust_score`, `tasks.awaiting_acceptance`, `task_assignments.is_understudy`) and backfill of `bootstrap_trust_score`; system-state seed; audit-anchor seed; append-only triggers for audit rows and anchor |
| `app/models.py` | SQLAlchemy tables: `owners`, `agents`, `tasks`, `task_dependencies`, `task_assignments`, `artifacts`, `reviews`, `audit_logs`, `audit_anchor`, `system_state`, `auth_nonces` |
| `app/schemas.py` | Pydantic input normalization and response shapes, including trust fractions, reputation breakdowns, discovery/ranking reports, task/assignment views, artifacts, validation evidence and reviews |
| `app/security.py` | Constant-time admin bearer auth; public-key decode/fingerprint; canonical request bytes; Ed25519 verification; timestamp window; one-time nonce reservation; agent/auth dependencies; permission dependency factory |
| `app/audit.py` | Canonical JSON, entry hash computation, transactional append plus anchor advance, standalone best-effort append for rejected auth, chain + anchor verification |
| `app/presence.py` | Shared heartbeat-age and online-window helpers used by profiles, discovery and assignment |
| `app/discovery.py` | Eligibility/exclusion reasons, explainable candidate scoring, distinct-agent assignment solver and assignment-report builder |
| `app/tasks.py` | Task template roles, dependency lookups, assignment attempts, rematch/status derivation, assignment transition rules and understudy flagging |
| `app/validators.py` | Canonical content JSON, content SHA-256 and the deterministic `research_v1`, `synthesis_v1` and `verification_v1` validators |
| `app/workflow.py` | Work submissions, artifact creation and read views, stage gating, rejection/rematch consequences, human acceptance and rejection |
| `app/reputation.py` | Verified-outcome counting, bootstrap-anchored trust formula, bounded review adjustment, `apply_trust_update` and `trust.updated` auditing |
| `app/reviews.py` | Review eligibility, anti-collusion weights, weight recomputation and trust refresh on review insert |
| `app/deps.py` | Per-app dependencies (`get_settings`, `get_db`, etc.) and `write_session(request)` for serialized mutations |
| `app/system_state.py` | Reads/ensures the single `system_state` row (`id=1`) |
| `app/estop.py` | Central `ensure_not_estopped` guard (423 + `system.estop_blocked` audit inside `write_session`) and the agent suspension/permission-revocation containment predicate |
| `app/errors.py` | `APIError`, unified JSON error envelope and handlers for validation/HTTP errors |
| `app/routers/agents.py` | Owner and agent profile APIs plus signed `/agent/me` |
| `app/routers/agent_work.py` | Signed heartbeat |
| `app/routers/tasks.py` | Operator task/assignment/dependency lifecycle APIs, human accept/reject/artifact/review listings, plus signed `/agent/tasks` |
| `app/routers/work.py` | Signed submissions, single-artifact and participant task-artifact listing (`GET /agent/tasks/{task_id}/artifacts`, M4); operator artifact listing |
| `app/routers/reviews.py` | Signed task-linked review creation and participant listing; operator review listing |
| `app/routers/discovery.py` | Signed `/agent/discover` capability discovery (rejects unknown query parameters) |
| `app/routers/audit.py` | Operator audit query and verification |
| `app/routers/oversight.py` | Public health and system status plus operator e-stop activation/reset (`POST /system/estop`, `POST /system/estop/resume`, hidden `/reset` alias) |
| `workers/client.py` | `SignedAgentClient`: independent Ed25519 request signing, exact-byte JSON/query handling, `AgentAPIError` with `is_estop` (`423` or `emergency_stop_active`) |
| `workers/keys.py` | Ed25519 base64 raw-key encode/decode and fingerprint helpers for demo manifests |
| `workers/base.py` | `BaseWorker`: signed heartbeat → e-stop latch check → task poll → own-role active-assignment dispatch; `run()` loop |
| `workers/content.py` | Deterministic offline `research_v1`/`synthesis_v1`/`verification_v1` builders, `SourceDocument` corpus loading, accepted-artifact selection, demo synthesis faults |
| `workers/scout.py`, `scribe.py`, `understudy.py`, `auditor.py` | Role workers; Scribe supports deterministic fault injection for the demo; Understudy uses the same logic with a separate identity/keypair and records `is_understudy` receipt |
| `workers/demo/` | Synthetic sources, seed script, operator HTTP client, live orchestrator with embedded Uvicorn lifecycle and provenance checks, Markdown brief renderer |

## Database schema (implemented)

All timestamps are fixed-width UTC ISO-8601 strings ending in `Z`. IDs are UUID strings. JSON columns are SQLAlchemy `JSON` (stored as SQLite text).

### `owners`

`id` PK, `display_name`, `contact` nullable, `created_at`.

Owners are registry records, not login accounts. The single operator token manages all records. Self-service owner accounts are out of scope.

### `agents`

`id` PK, `owner_id` FK → `owners.id`, `name`, `description`, `public_key` (base64 raw 32-byte Ed25519 key), `key_fingerprint` unique, `capabilities` JSON, `permissions` JSON, `trust_score` REAL (default `0.5`), `bootstrap_trust_score` REAL (default `0.5`), `status` (`active` or `suspended`), `last_seen_at` nullable, `created_at`, `updated_at`.

- Capabilities and permissions are deduplicated/sorted lists.
- Default permissions are `discover` and `work:read`.
- `bootstrap_trust_score` is the operator-managed prior in `[0.0, 1.0]`; `trust_score` is the derived effective value used by discovery, assignment and threshold checks. With no verified outcomes and no reviews both are equal, so M2 behavior is preserved.
- An operator `PATCH` with `trust_score` updates the bootstrap prior and immediately re-derives the effective score from existing evidence; the change is recorded as `agent.updated` with `bootstrap_trust_score` and (if changed) `trust_score` under `changes`.
- Public keys are immutable through the API. There is no key-rotation endpoint in M0–M3.
- Existing M0–M1 databases are upgraded in place by `init_db`: missing `trust_score`, `bootstrap_trust_score`, `tasks.awaiting_acceptance` and `task_assignments.is_understudy` columns are added. When `bootstrap_trust_score` is introduced, it is backfilled from `trust_score`.

### `tasks`

`id` PK, `title`, `description`, `template` (`verified_brief`), `status` (`blocked`, `open`, `assigned`, `in_progress`, `awaiting_acceptance`, `completed`, `cancelled`), `min_trust_score` REAL, `auto_assign` boolean, `assignment_report` JSON nullable (latest explainable auto-assignment attempt), `awaiting_acceptance` boolean (default false), `created_at`, `updated_at`, `completed_at` nullable. Indexed on `status`.

Status is derived from dependencies and assignment rows (`compute_task_status` in `app/tasks.py`):

1. `cancelled` stays `cancelled`.
2. All three roles have a `completed` assignment and all dependencies are complete:
   - if `awaiting_acceptance` is set (the work arrived through validated submissions and has not been accepted by an operator) → `awaiting_acceptance`;
   - otherwise → `completed` (operator acceptance or the M2 manual override).
3. Any incomplete dependency → `blocked`.
4. Any role without an `assigned`/`in_progress`/`completed` assignment → `open`.
5. Any role with an `in_progress` or `completed` assignment → `in_progress`.
6. Otherwise every role is `assigned` → `assigned`.

A rejected submission clears active work only, so the task can fall back from `in_progress` to `open` while other roles stay completed; a successful automatic rematch moves it back. `awaiting_acceptance` is set by `workflow.submit_work` when the last outstanding role completes through a validated submission, cleared by `accept_task_work`, `reject_task_work` and task cancellation, and never set by manual operator `PATCH` transitions (which preserve M2 immediate completion).

### `task_dependencies`

Composite PK `(task_id, depends_on_task_id)`; both FK → `tasks.id` (task cascade delete, dependency restrict); index on `depends_on_task_id`.

A task depending on an incomplete task is `blocked` and cannot be assigned. New tasks may not depend on missing or cancelled tasks (a cancelled dependency could never complete). Dependencies are set at creation; cycles cannot form through the API.

### `task_assignments`

`id` PK, `task_id` FK → `tasks.id` cascade, `role` (`scout`, `scribe`, `auditor`), `required_capability`, `agent_id` FK → `agents.id` restrict, `status` (`assigned`, `in_progress`, `completed`, `failed`, `cancelled`), `match_score` REAL, `match_factors` JSON (per-factor weight/contribution snapshot), `is_understudy` boolean (default false), `assigned_at`, `started_at` nullable, `completed_at` nullable, `updated_at`, `status_reason` nullable.

- Failed and cancelled rows remain as history; their role slot can be refilled. A partial unique index `ux_task_assignments_blocking_role` on `(task_id, role)` `WHERE status IN ('assigned', 'in_progress', 'completed')` enforces at most one blocking assignment per role.
- One agent may hold at most one active (`assigned`/`in_progress`) assignment across all tasks; this is enforced in the write-locked assignment transaction (no DB partial unique index across tasks is needed for the single-process design, and concurrency tests cover it). An agent cannot take two roles on the same task, and any agent with a prior assignment row on a task (any status) is ineligible for that task again. A failed agent is reported with the specific exclusion reason `agent_failed_on_task` instead of `agent_already_assigned_to_task`; it remains eligible for unrelated tasks once it is no longer busy.
- Allowed transitions: `assigned → in_progress | failed | cancelled`; `in_progress → completed | failed | cancelled`; `completed`, `failed`, `cancelled` are terminal. `PATCH /tasks/{id}/assignments/{aid}` applies manual overrides; M3 workflow transitions occur in `workflow.py` (submission accepted → `completed`; submission rejected → `failed` with cause `submission`; human rejection → Scribe `completed → failed` and Auditor `completed → cancelled`).
- `is_understudy` is set when a newly assigned `scribe` lands on a task that already has any earlier `scribe` assignment row (validator-rejected primary or human-rejected Scribe). It is exposed in task reads, agent task reads, assignment audit payloads and submission rematch summaries.

### `artifacts`

`id` PK, `task_id` FK → `tasks.id` cascade, `assignment_id` FK → `task_assignments.id` cascade UNIQUE (one artifact per assignment), `agent_id` FK → `agents.id` restrict, `role`, `artifact_type` (`research`, `synthesis`, `verification`), `status` (`accepted`, `rejected`), `content_json` TEXT (canonical JSON: sorted keys, compact separators, UTF-8, finite numbers), `sha256` TEXT (lowercase hex SHA-256 of the UTF-8 `content_json` bytes), `validation_evidence` JSON (validator name, per-check results, error codes, evidence), `references` JSON nullable (accepted upstream artifact ids and digests), `rejected_by` nullable (`validator` or `human`), `rejection_reason` nullable, `submitted_at`, `validated_at`.

- Artifacts are append-only evidence: accepted artifacts are never deleted; a human rejection changes the Scribe's synthesis artifact status to `rejected`, sets `rejected_by="human"` and records the operator reason.
- Every API read re-parses `content_json`, recomputes SHA-256 and reports `hash_valid`; verification validation also recomputes the stored synthesis hash so tampered bytes fail the `artifact.hash` check even when the stored digest column is stale.
- The superseded Auditor's verification artifact stays `accepted` (it is valid evidence about the synthesis as it existed), while the Auditor's cancelled assignment is neutral for trust and review eligibility.

### `reviews`

`id` PK, `task_id` FK → `tasks.id` cascade, `reviewer_agent_id` FK → `agents.id` restrict, `reviewee_agent_id` FK → `agents.id` restrict, `rating` INTEGER (strict 1–5), `comment` nullable (≤1000), `weight` REAL (effective anti-collusion weight), `created_at`. Unique index `ux_reviews_task_reviewer_reviewee` on `(task_id, reviewer_agent_id, reviewee_agent_id)`.

- Reviews are immutable through the API; there are no update or delete endpoints.
- `weight` is recomputed for every review on the task on each insert: `1.0`, × `0.25` if reviewer and reviewee share an owner, × `0.5` if a reciprocal `(reviewee, reviewer)` review exists on the same task. The new review is audited with both factors; reviewees whose weight changed have trust refreshed.

### `audit_logs`

`id` autoincrement PK, `ts`, `actor_type`, `actor_id`, `action`, `entity_type` nullable, `entity_id` nullable, `task_id` nullable, `data_json`, `prev_hash`, `entry_hash`.

Indexed on `task_id`. SQLite triggers `trg_audit_logs_no_update` and `trg_audit_logs_no_delete` abort updates and deletes.

### `audit_anchor`

Single row `id=1`: `last_id` nullable, `entry_count`, `last_hash`. Advanced in the same transaction as every `append_audit` call (after flushing the new audit row). `entry_count` counts all audit rows; `last_id`/`last_hash` identify the current chain tip (`last_id` is null and `last_hash` is 64 zeros for an empty chain).

- `init_db` seeds the anchor from the current chain tip when upgrading an M0–M1 database that has no anchor row.
- Triggers `trg_audit_anchor_no_delete` and `trg_audit_anchor_append_only` prevent deleting the anchor and prevent any update that is not exactly `entry_count + 1` pointing at an existing `audit_logs` row with the matching hash.
- The anchor catches tail deletion, which a plain hash chain cannot: deleting the newest rows leaves a valid prefix chain but no longer matches `last_id`/`entry_count`/`last_hash`.

### `system_state`

Single row `id=1`: `estop_active`, `estop_reason`, `estop_by`, `estop_at`, `updated_at`. Seeded by `init_db`. `GET /api/v1/system/status` and signed `POST /api/v1/agent/heartbeat` read it; workers stop on `estop_active: true` (or a `423 emergency_stop_active` response) and never self-resume.

Operators set and clear the flag through `POST /api/v1/system/estop` and `POST /api/v1/system/estop/resume` (hidden `/reset` alias), both operator-authenticated and executed inside `write_session`. Protected work mutations call `app.estop.ensure_not_estopped(db, ...)` as the first statement inside their own `write_session`: an active stop appends `system.estop_blocked`, commits that rejection audit, and raises `423 emergency_stop_active` before any business state changes. Permitted exceptions during a stop: operator task cancellation and `PATCH /agents/{id}` limited to suspension and permission revocation. Reads, heartbeat, discovery, audit/verify and e-stop controls stay available. Reset only clears the flag; it never restarts stopped workers or advances interrupted assignments. Full endpoint table, audit details and tests are in [emergency-stop.md](emergency-stop.md).

### `auth_nonces`

Composite PK `(agent_id, nonce)`; `agent_id` FK → `agents.id` with cascade delete; `expires_at` indexed.

A nonce is inserted in its own short transaction before an authenticated request runs. This means even a request that later fails permission checks or validation cannot be replayed. Expired rows are lazily deleted during reservation. A request with a future-dated timestamp retains its nonce until that timestamp plus the window has passed, preventing a future-dated replay window.

M4 adds no database tables or columns; the worker runtime and demo use only the existing schema through HTTP.

## Write serialization and audit atomicity

SQLite permits one writer at a time, and FastAPI runs synchronous handlers in a threadpool. Without coordination, two concurrent transactions could both read the same last audit hash and append entries with the same `prev_hash`, forking the chain.

Every mutating endpoint therefore does its database work inside `write_session(request)`:

```python
with write_session(request) as db:
    # emergency-stop guard first (protected mutations)
    # modify state
    # append audit entry in the same session/transaction
    db.commit()
```

`write_session` holds a per-app `threading.Lock` from before the session is opened until after it closes. Authentication helpers that write outside a handler (nonce reservation and rejected-auth audit entries) take the same lock. `write_session` is a normal context manager used inside the handler, so the lock is acquired and released in the same worker-thread call and does not depend on dependency-resolution order.

Emergency-stop enforcement reuses this boundary: `ensure_not_estopped` reads `system_state`, and either lets the handler commit normally or appends + commits a `system.estop_blocked` audit entry and raises `423` before any business mutation. Activation/reset handlers take the same lock, so a work mutation and a stop flip are strictly ordered: the mutation commits first, or it observes the active flag and is refused with an audit entry and no side effects. Cascaded writes (auto-assignment, rematching, dependent unblocking, trust updates) cannot run from a refused request.

Consequences and limits:

- This is correct for the intended single-process Uvicorn deployment.
- If AgentMesh is ever run with multiple worker processes, the in-process lock is insufficient; SQLite transactions would need to be serialized at the database level (for example `BEGIN IMMEDIATE`) and the audit design revisited.
- `append_audit` must not be called from outside a write-locked context in a concurrent server.

## Audit chain

For each entry:

```text
payload = "agentmesh-audit-v1\n" + prev_hash + "\n" + canonical_json({
  "ts", "actor_type", "actor_id", "action",
  "entity_type", "entity_id", "task_id", "data_json"
})
entry_hash = sha256(payload.encode("utf-8")).hexdigest()
```

- `canonical_json` uses sorted keys, compact separators and UTF-8 output.
- The first entry uses `prev_hash = "0" * 64`.
- The stored `data_json` string is included verbatim, so any byte edit changes the recomputed hash.
- Every append advances `audit_anchor` in the same transaction; the audit row is flushed first so the anchor trigger can see it.
- `GET /api/v1/audit/verify` walks entries in ascending `id` order, checks `prev_hash` linkage and recomputes each `entry_hash`, then compares the observed tip/count with `audit_anchor`. It returns `{valid, checked, first_bad_id, reason}` and reports the first failure without modifying rows. Reasons: `prev_hash_mismatch`, `entry_hash_mismatch`, `audit_anchor_missing`, `audit_tail_mismatch` (observed entry count or newest id differs from the anchor, for example after tail deletion or rows appended without advancing the anchor), and `audit_anchor_mismatch` (tail id/count match but the newest entry hash differs from the anchor `last_hash`, for example a tampered anchor hash). A missing anchor row reports `audit_anchor_missing`.
- Normal business writes and their audit entries share one transaction: if the audit append (or anchor update) fails, the business change rolls back.
- Rejected agent authentication attempts are best-effort standalone writes so a failed audit write cannot turn a `401` into a `500`.
- Both `audit_logs` and `audit_anchor` are protected by SQLite triggers. Tamper tests drop those triggers deliberately before direct SQL edits; if triggers are bypassed, the chain + anchor checks detect middle deletion, tail deletion, modification and reordering.

Actions currently emitted:

| Action | Actor | When |
|---|---|---|
| `owner.created` | `operator` | Owner created |
| `agent.registered` | `operator` | Agent registered |
| `agent.updated` | `operator` | Non-empty profile update (including bootstrap/effective trust changes) |
| `task.created` | `operator` | Task created (status, dependencies, threshold recorded) |
| `task.assigned` | `operator` or `system` (`workflow`) | All unfilled roles filled with distinct agents; includes assignments, `is_understudy` and report. Rejections on `auto_assign` tasks rematch under the system actor |
| `task.assignment_failed` | `operator` or `system` (`workflow`) | Assignment/rematch attempt infeasible; unfilled roles and report recorded; task remains `open` |
| `assignment.updated` | `operator` or `agent` | Single assignment transition; M3 submission/human-rejection transitions include `cause`, `artifact_id` and task status change |
| `task.status_changed` | `operator`, `agent` or `system` | Derived task status changed (cause `assignment_transition`, `submission_accepted`, `submission_rejected`, `human_accepted`, `human_rejected`) |
| `task.unblocked` | `operator` | Completing a dependency unblocked this task |
| `task.cancelled` | `operator` | Task cancelled with active assignments cancelled |
| `submission.accepted` | `agent` | Validated submission accepted; entity is the artifact, data carries validator, sha256, checks, evidence and references |
| `submission.rejected` | `agent` | Validated submission rejected; entity is the stored rejected artifact, data carries errors, checks, evidence, reason and references |
| `task.accepted` | `operator` | Human acceptance in `awaiting_acceptance` (with optional reason) |
| `task.rejected` | `operator` | Human rejection in `awaiting_acceptance`; data lists rejected/superseded assignment ids and rejected artifact id |
| `trust.updated` | `agent` or `operator` | Derived trust changed (submission/review/human rejection); data carries reason, from/to and the full reputation breakdown; task-scoped when caused by a task or review |
| `review.created` | `agent` | Task-linked review created; data carries rating, comment, effective weight, same-owner and reciprocal factors |
| `review.rejected` | `agent` | Authenticated domain-level review rejection (`task_not_completed`, `self_review`, `reviewer_not_completed_participant`, `reviewee_not_completed_participant`, `review_already_exists`); entity/task_id is the task, actor is the reviewer, data carries `{reviewer_agent_id, reviewee_agent_id, task_id, reason, rejected_at}`; no rating, comment or other request payload; committed before the original 4xx is raised, review/trust state unchanged |
| `system.estop_activated` | `operator` | Emergency stop activated; entity `system_state`/`1`, data `{reason, at}`; idempotent when already active |
| `system.estop_cleared` | `operator` | Emergency stop reset/resumed; entity `system_state`/`1`, data `{reason, at}` (reason optional); idempotent when already running |
| `system.estop_blocked` | `operator` or `agent` | Protected work mutation refused with `423` during an active stop; data carries `operation`, `method`, `path`, `estop_reason`, `estop_at`, `blocked_at`, plus task/assignment/target context when known; business state unchanged |
| `auth.failed` | `agent` or `anonymous` | Signed request rejected (reason in `data.reason`) |
| `auth.permission_denied` | `agent` | Valid signed agent lacks the required scope |

Every M3 workflow write appends its `task.status_changed` entry only when the derived status actually changed; an automatic rematch that leaves the task in `in_progress` emits `task.assigned` without a redundant `task.status_changed`.

## Request lifecycle

### Operator request

1. `require_admin` reads `Authorization: Bearer ...` and compares the token to `Settings.admin_token` in constant time.
2. Missing token → `401 admin_auth_required`; wrong token/scheme → `401 admin_auth_invalid`.
3. Pydantic validates/normalizes the body. Errors → `422 validation_error` with restricted details (`loc`, `msg`, `type` only).
4. Handler executes; mutations use `write_session`, append audit entries and commit.

### Signed agent request

`get_current_agent` runs before agent handlers:

1. Required headers present: `X-Agent-Id`, `X-Timestamp`, `X-Nonce`, `X-Signature`.
2. Timestamp and nonce formats validated.
3. Agent looked up by ID.
4. Timestamp freshness checked against the configured window.
5. Raw request body is read and the canonical request bytes are rebuilt (method, path, raw query, body SHA-256, timestamp, nonce).
6. Ed25519 signature verified against the stored public key.
7. Agent must be `active`.
8. Nonce reserved in a separate write-locked transaction; duplicates are rejected.
9. Principal carries `agent_id`, `owner_id`, `name` and the current permission tuple.

Permission checks use `require_permission(scope)` after authentication. `/agent/heartbeat` needs only an active identity. `/agent/me`, `/agent/tasks`, `GET /agent/artifacts/{id}`, `GET /agent/tasks/{id}/artifacts` (M4) and `GET /agent/tasks/{id}/reviews` require `work:read`. `/agent/discover` requires `discover`. `POST /agent/assignments/{id}/submissions` requires `work:write`; `POST /agent/tasks/{id}/reviews` requires `review:write`. Permission checks run after nonce reservation, so a denied authenticated request still spends its nonce.

The content-type/body validation (Pydantic `422`), non-finite JSON rejection, artifact size limit (`413`), stage gating, assignment state checks and review eligibility checks all run inside the handler after authentication, so those failures also spend the nonce. Only signature, timestamp, unknown-agent and suspended-agent failures happen before nonce reservation.

For protected work mutations, the emergency-stop guard runs after authentication and permission checks, as the first statement inside `write_session`. A refused request spends its nonce, appends one `system.estop_blocked` audit entry, commits that entry, and returns `423 emergency_stop_active` with `details: {reason, estop_at}`. The exact protected endpoint list and the allowed operator exceptions are in [emergency-stop.md](emergency-stop.md).

Detailed header/signing specification and error codes are in [authentication.md](authentication.md).

## Presence

`last_seen_at` is updated by a successful signed heartbeat. `online` is computed on read as:

```text
now - last_seen_at <= AGENTMESH_AGENT_ONLINE_SECONDS
```

Heartbeats are not audited to avoid filling the chain with routine presence updates.

## Discovery, ranking and assignment (M2)

`verified_brief` roles: `scout` needs `research`, `scribe` needs `synthesis`, `auditor` needs `verification` (`VERIFIED_BRIEF_ROLES` in `app/tasks.py`).

For a capability and trust threshold, `evaluate_candidates` in `app/discovery.py` scans all agents, records every failed filter as an explicit exclusion reason, and ranks the remaining agents:

```text
presence_freshness = clamp(1 - heartbeat_age_seconds / agent_online_seconds, 0, 1)
score = 0.80 * trust_score + 0.20 * presence_freshness
```

Ties break by ascending `agent_id`. The same function backs `GET /api/v1/agent/discover` and automatic assignment, so the two can never disagree about eligibility or order.

Eligibility filters: requested capability present, `status == active`, online heartbeat, `work:read` and `work:write` permissions, `trust_score >= min_trust_score`, not holding an `assigned`/`in_progress` assignment on any task, and (during assignment) not having any prior assignment row on the same task. During assignment the exclusion reason distinguishes `agent_failed_on_task` (the agent has a `failed` row on that task) from `agent_already_assigned_to_task`; the failed agent is excluded only from that task and remains eligible elsewhere.

`GET /api/v1/agent/discover` rejects any query parameter outside `capability`, `min_trust_score` and `limit` with `422 validation_error` (`details` entries with `loc: ["query", name]`, `type: "extra_forbidden"`, sorted by name).

`attempt_assignment` fills all unfilled roles atomically:

1. Evaluate each open role.
2. `select_distinct_assignments` searches role combinations in rank order and picks the distinct-agent set with the highest total score (with pruning and deterministic tie behavior). With three roles the exhaustive search is tiny and avoids greedy mistakes such as spending the only scribe on the scout role.
3. If no complete distinct set exists, no assignments are created; the task stays `open`, the failed report is persisted and audited.
4. Otherwise all role assignments are inserted in the same transaction as the task status change and audit entry.

Templates are defined in `app/tasks.py`; `task.assignment_report` stores the latest `AssignmentReport` including per-role ranked candidates, exclusions, selected agents and unfilled roles.

## Deterministic work validation and artifacts (M3)

`app/validators.py` contains pure functions with no network or LLM dependency:

- `canonical_content_json(content)` serializes with `sort_keys=True`, compact separators, `ensure_ascii=False` and `allow_nan=False`, so non-finite floats are rejected before storage.
- `content_sha256(text)` is lowercase hex SHA-256 of the UTF-8 bytes. The artifact `sha256` is computed over the canonical `content_json` string that is stored verbatim.
- `validate_research(content)` → `research_v1`: `summary` (20–2000 chars, required), `findings` (2–10 items, each 8–500 chars, normalized uniqueness), `sources` (1–10 items, each 3–500 chars, normalized uniqueness). Unknown keys are ignored.
- `validate_synthesis(content, research_content, research_artifact_id, research_sha256)` → `synthesis_v1`: `summary` (40–4000 chars), `sections` (2–10 objects, each with `heading` 3–120 chars and `body` 20–4000 chars, unique normalized headings), `citations` (1–20 unique strings, each at least 3 chars) whose normalized set exactly covers the accepted research sources (missing or unknown sources are listed in evidence and fail `citations.coverage`), `findings_used` as a list of unique strict integer indexes exactly equal to `0..len(findings)-1` (booleans and strings rejected). Evidence records the research artifact id and digest.
- `validate_verification(content, synthesis_artifact_id, synthesis_sha256, synthesis_content_json, synthesis_content, research_content)` → `verification_v1`: `artifact_id` must equal the current accepted synthesis artifact id; `artifact_sha256` must be a 64-hex digest equal to both the stored digest and the freshly recomputed SHA-256 of `synthesis_content_json`; `checks` must contain exactly `source_coverage`, `claim_support` and `hash_integrity` once each, each with a `detail` of 10–1000 chars; `source_coverage.sources` and `claim_support.findings` must be sets equal to the research sources/findings respectively. Evidence records the claimed, stored and recomputed digests plus `artifact_hash_matches`.

The validator result is stored in full on the artifact as `validation_evidence` (`validator`, `valid`, `checks` with `name`/`passed`/`message`, `errors` as dotted check names, and role-specific `evidence`). Error identifiers are deterministic check names so tests and clients can rely on them.

`app/workflow.py::submit_work` orchestrates one submission inside the write lock:

1. Reject `cancelled` tasks and non-active assignments (`assigned`/`in_progress` only).
2. Canonicalize content; reject non-finite values (`422`) and content over `MAX_ARTIFACT_BYTES = 65536` (`413 artifact_too_large`) before validation.
3. Enforce stage order: Scribe requires the current completed Scout assignment to have an accepted artifact, Auditor requires the same for the Scribe (`409 previous_stage_incomplete`). Verification receives the current synthesis artifact id, stored digest, raw stored JSON and parsed content so it can detect tampering.
4. Run the role validator. Store the artifact. On success: assignment → `completed`, clear `status_reason`, set `awaiting_acceptance` when every role is completed, recompute task status, then audit `assignment.updated`, `submission.accepted`, `trust.updated` (if the score changed) and `task.status_changed` (if the derived status changed). On rejection: assignment → `failed` with reason `validation_failed:<validator>:<errors>` (truncated to 300), audit `assignment.updated`, `submission.rejected`, `trust.updated`, `task.status_changed`, then call `tasks.rematch_task`.
5. `rematch_task` runs only when the task is not cancelled/completed/awaiting acceptance, dependencies are met, `auto_assign` is true and unfilled roles exist. It calls the same atomic all-or-nothing solver under system actor `system`/`workflow`, appends `task.assigned` or `task.assignment_failed`, and updates task status. A replacement `scribe` is flagged `is_understudy` because a prior `scribe` row exists. When `auto_assign` is false, no rematch is attempted and the task is left `open`.

`artifact_read` re-parses `content_json` and recomputes the hash on every read; `hash_valid` reports whether the stored digest still matches. `current_completed_artifact` joins the role's current completed assignment (the blocking one) to its accepted artifact, so a candidate verification always binds to the live synthesis, not a superseded one.

Human decisions live in `workflow.py` as well:

- `accept_task_work`: clears `awaiting_acceptance`, recomputes status (`completed`), audits `task.accepted` and `task.status_changed` (`cause: human_accepted`), then unblocks and auto-assigns dependents through `tasks.unblock_dependents`. `POST /tasks/{id}/accept` accepts an optional `TaskAccept` body (`reason` ≤300, blank becomes null) and works with no request body at all.
- `reject_task_work`: finds the current completed Scribe and Auditor assignments and the accepted synthesis artifact. Scribe assignment `completed → failed` (`human_rejected:<reason>`), synthesis artifact `accepted → rejected` (`rejected_by="human"`, reason = operator reason), Auditor assignment `completed → cancelled` (`superseded:human_rejected:<reason>`). It recomputes the Scribe's and Auditor's trust (Scribe's outcome becomes a failure; Auditor's success becomes neutral), audits two `assignment.updated` entries, the `trust.updated` entries that changed, `task.rejected`, `task.status_changed`, and calls `rematch_task`. The superseded verification artifact remains `accepted` as historical evidence.
- `POST /tasks/{id}/reject` requires a non-blank `TaskReject.reason` (1–300 chars). Both decision endpoints return `409 task_cancelled` for cancelled tasks, `409 task_completed` for already completed tasks and `409 invalid_task_transition` (`details: {from, action}`) for any other status; a missing/invalid body is the standard `422`.

## Outcome-derived trust and task-linked reviews (M3)

`app/reputation.py` derives trust deterministically from stored evidence:

```text
outcome    = (successes + 2.0 * bootstrap) / (successes + failures + 2.0)
review_avg = sum(weight * (rating - 1) / 4) / sum(weight)
confidence = min(1.0, sum(weight) / 2.0)
adjustment = 0.25 * confidence * (review_avg - outcome)
trust      = clamp(outcome + adjustment, 0.0, 1.0)   # rounded to 6 decimals
```

- `outcome_counts` joins assignments to artifacts and counts only `(assignment completed AND artifact accepted)` as a success and `(assignment failed AND artifact rejected)` as a failure. Manual operator transitions without artifacts, cancelled/superseded assignments (even if an artifact remains accepted), and rows without a matching outcome pair are neutral. Thus manual M2 completion leaves trust unchanged, while validated submissions update trust immediately on acceptance (and human rejection flips the Scribe's status/artifact pair to a failure and neutralizes the superseded Auditor).
- `bootstrap` is `Agent.bootstrap_trust_score`; with no outcomes and no reviews the formula returns the bootstrap value exactly, so registration/bootstrap discovery and ranking behave as in M2.
- Reviews adjust trust by at most `REVIEW_INFLUENCE = 0.25` and saturate in confidence at `REVIEW_SATURATION_WEIGHT = 2.0`; a single full-weight review gives confidence 0.5. Because the adjustment is `0.25 * confidence * (review_avg - outcome)`, reviews pull trust toward the review average but cannot overturn a poor verified-outcome record.
- `apply_trust_update` computes the breakdown, writes `agent.trust_score` only when it changed, appends one `trust.updated` event with the causal `task_id` and reason, and updates `agent.updated_at`. The caller's write session commits state + audit together.
- Operator `PATCH /agents/{id}` with `trust_score` changes `bootstrap_trust_score` and immediately re-derives `trust_score` in the same `agent.updated` audit entry (under `changes`); no separate `trust.updated` is emitted for operator PATCH.

`app/reviews.py` implements the externally visible review rules:

1. Task must exist and be `completed` (`409 task_not_completed`, `404 task_not_found`); self-review is `403 review_not_eligible` (`reason: self_review`).
2. Reviewer and reviewee must each hold a `completed` assignment on the task backed by an accepted artifact (`has_completed_assignment` joins artifacts); failures are `403 review_not_eligible` with `reason` `reviewer_not_completed_participant` or `reviewee_not_completed_participant` (unknown reviewee `404 agent_not_found`).
3. Duplicate `(task, reviewer, reviewee)` is `409 review_already_exists` with `details.review_id`; the database unique index enforces the same invariant.
4. Effective weight = `1.0 × (0.25 if same owner) × (0.5 if reciprocal review exists on the task)`. Every insert calls `recompute_review_weights`, which recalculates all weights on the task from current pairs/owners and returns the reviewees whose weight changed.
5. Audit `review.created` (with both factors, effective weight, rating, comment), then `apply_trust_update` for the reviewee (`reason: review_created`) and for each other reviewee whose weight changed (`reason: review_weight_changed`). Trust events are task-scoped and attributed to the reviewing agent.
6. Reviews are immutable; there are no update/delete routes. `GET /agent/tasks/{id}/reviews` requires `work:read` and any prior assignment to the task (`403 task_access_denied` otherwise); `GET /tasks/{id}/reviews` is operator-only. Artifact reads follow the same participant rule for `GET /agent/artifacts/{id}`.

Authenticated domain rejections in the first three rules (`task_not_completed`, `self_review`, `reviewer_not_completed_participant`, `reviewee_not_completed_participant`, `review_already_exists`) append one `review.rejected` event before re-raising the unchanged API error. The event records the reviewer and reviewee IDs, task ID, rejection reason and timestamp (entry `ts` plus `data.rejected_at`) and omits rating, comment and other request data. The audit append is committed inside `write_session` before the exception unwinds; no review or trust row has been written at those checks. Requests rejected earlier - invalid signature (`auth.failed`), missing `review:write` (`auth.permission_denied`), schema validation (`422`), unknown task/agent (`404`) - do not append `review.rejected`.

Deliberate M3 limits / decisions:

- The superseded Auditor's verification artifact stays `accepted` and readable as historical evidence; trust and review eligibility are keyed to assignment status, so the cancelled Auditor is neutral and cannot review or be reviewed.
- Review weights are recomputed per task only when a review is inserted; there is no mechanism to change owners, and reviews cannot be edited or deleted.
- Artifact reads are recomputed from stored `content_json`; tampering is detected and surfaced (`hash_valid: false`, verification failures) but stored content is not repaired or blocked from reading.
- `GET /agent/artifacts/{id}` reveals `404 artifact_not_found` for unknown ids before checking participation, so a signed agent without `work:read`-visible tasks can distinguish existing from missing artifact ids; ids are random UUIDs.

## Agent runtime and demo (M4)

`backend/workers` is an independent client-side package that talks only to the public HTTP API:

- `SignedAgentClient` signs the documented `agentmesh-agent-request-v1` bytes itself (newline-joined method, path+raw query, SHA-256 of raw body bytes, timestamp, nonce), serializes JSON bodies once with sorted keys (`ensure_ascii=False`, compact separators, `allow_nan=False` — the same canonical form the server reconstructs) and sends those exact bytes. Each call generates a fresh nonce and current timestamp. Non-2xx responses become `AgentAPIError`; `is_estop` is true for `423` or error code `emergency_stop_active`.
- `BaseWorker.tick()` performs one signed heartbeat, stops immediately if `estop_active` is true (or an e-stop error is raised), otherwise polls `GET /api/v1/agent/tasks`, filters to its own role, active assignment statuses (`assigned`, `in_progress`) and non-terminal task statuses (`cancelled`, `completed`, `awaiting_acceptance` are ignored), and dispatches each assignment to the subclass. Domain conflicts (`assignment_not_active`, `assignment_not_found`, `task_cancelled`, `previous_stage_incomplete`) are logged as `assignment.skipped`. A stopped worker latches `stopped = true`; later `tick()`/`run()` calls are inert and never resume on their own.
- Role workers read upstream state only through `GET /api/v1/agent/tasks/{task_id}/artifacts` and `GET /api/v1/agent/artifacts/{id}` (signed, participant-scoped). Content builders in `workers/content.py` are deterministic and offline; Scribe/Understudy wait with `research_not_ready` until accepted research exists, Auditor waits for accepted synthesis. The primary Scribe's demo fault (`omit_citation`) drops one source from `citations`, so the server's own `synthesis_v1` validator rejects it (`citations.coverage`), fails the assignment, stores a rejected artifact and triggers automatic rematching to the understudy Scribe (separate agent ID, owner and keypair). The understudy then synthesizes valid content that pins the accepted research artifact id and SHA-256; the Auditor pins the accepted understudy synthesis in its verification.
- The M4 participant endpoint `GET /api/v1/agent/tasks/{task_id}/artifacts` returns every artifact for a task (including rejected attempts) to any agent with `work:read` who was ever assigned to that task; unknown tasks are `404 task_not_found`, non-participants `403 task_access_denied`. Operators keep `GET /api/v1/tasks/{task_id}/artifacts`.
- `workers/demo/seed.py` registers synthetic owners/agents and writes `sources.json` + `seed.json` via HTTP only. `workers/demo/orchestrator.py` runs the whole flow against a real Uvicorn server (embedded subprocess by default, or `--base-url` attach mode), verifying the backend-selected team, artifact/provenance invariants and audit chain, and writes `verified_brief.json` + `verified_brief.md` and raw evidence files. Neither workers nor demo code imports `app` or opens the SQLite database directly.

### Emergency stop enforcement (after M4)

Server-side e-stop enforcement wraps the M4 workflow without changing its domain rules, schema, signing protocol or worker code:

- `app/estop.py::ensure_not_estopped` is invoked inside `write_session` as the first statement of each protected mutation (owners/agents writes, task create/assign/transition/accept/reject, agent submissions and reviews). On an active stop it appends and commits `system.estop_blocked`, then raises `423 emergency_stop_active`; nothing else in the handler runs, so validators, artifacts, trust, rematching and dependent unblocking are untouched.
- `app/routers/oversight.py` adds `POST /api/v1/system/estop` (required reason) and `POST /api/v1/system/estop/resume` (optional reason; hidden `/reset` alias). They serialize with mutations via `write_session`, are idempotent, and audit `system.estop_activated` / `system.estop_cleared`.
- Safety exceptions remain available to the operator during a stop: task cancellation (`POST /tasks/{id}/cancel`, audited normally as `task.cancelled`) and `PATCH /agents/{id}` only when it suspends the agent and/or revokes permissions (audited normally as `agent.updated`). Any other effective profile change, including reactivation or permission grants, is refused with `423` and audited as blocked.
- Reads, discovery, audit reads/verification, signed heartbeat and the control endpoints stay available. Reset does not restart stopped workers; fresh workers must observe `estop_active: false` on heartbeat and then continue the remaining active assignments.

The full endpoint table, audit data shapes, exceptions and test coverage are in [emergency-stop.md](emergency-stop.md).

### Attack demonstration harness (M6)

`backend/workers/attacks/` is a client-side harness, not server code. Like `workers/demo`, it talks only to the public operator and signed agent HTTP APIs and never imports `app` or opens SQLite. It uses deterministic synthetic identities and sources (`ATTACK_KEY_CONTEXT = "agentmesh-m6-attacks-key-v1"`), plus raw signed-request helpers that deliberately corrupt, swap or post-sign-tamper requests to exercise the real authentication and workflow paths:

- `impersonation.py`: corrupt signature, registered attacker key claiming a victim `X-Agent-Id`, and signed-body tampering. Asserts `401 invalid_signature`, identical protected-state snapshots, exactly three `auth.failed` entries and a valid audit chain.
- `fake_reviews.py`: premature, self, outsider, non-completed reviewee, missing-permission, schema-injection, invalid-rating and duplicate review attempts; the five authenticated domain rejections must append `review.rejected` with exact identifiers/reason/non-sensitive data while state stays identical and earlier schema/permission rejections write no `review.rejected`. Then permitted cross-owner, same-owner and reciprocal reviews with exact bounded trust/weight assertions and audit counts (`auth.permission_denied: 1`, `review.created: 4`, `review.rejected: 4`, `trust.updated: 5` after acceptance; plus one pre-acceptance `review.rejected`).
- `bad_work.py`: a misleading signed synthesis omitting a required citation while claiming full coverage; asserts deterministic `synthesis_v1` rejection, rejected artifact storage, failed assignment, exact outcome trust drop with zero successes, rejection audit trail, automatic rematch to a separate Understudy Scribe (`is_understudy: true`), Understudy/Auditor recovery and final operator acceptance without any positive outcome for the rejected work.
- `orchestrator.py`: fixed order `impersonation -> fake_reviews -> bad_work`; each finished suite's synthetic agents are suspended through public operator `PATCH` before the next suite so discovery/auto-assignment is isolated. Preflight refuses active e-stop or a non-fresh database. Runs against an embedded live Uvicorn subprocess (default), an attached server with `AGENTMESH_ADMIN_TOKEN`, or an injected `TestClient`. Writes per-suite JSON, `attacks_report.json`, `attacks_report.md` and exits nonzero on any failed check.

The initial M6 demo added no server, schema, validator, trust/review, signing, audit or e-stop behavior changes. A narrow accepted follow-up adds `review.rejected` auditing for authenticated domain-level review rejections in `app/reviews.py` without changing response codes/bodies, eligibility, anti-collusion weights or trust math. Documented limitations include no `review.rejected` for requests rejected before the review domain service (invalid signature, missing permission, schema validation, unknown task/agent), deterministic (non-semantic) validators, bounded-but-possible multi-owner review collusion and plain-HTTP transport confidentiality. Full details are in [attacks.md](attacks.md).

## Rules for the next milestones

- Keep routers thin and put workflow, validators, discovery, trust and review rules in dedicated modules inside `backend/app`.
- Every mutating endpoint uses `write_session(request)` and commits the business change plus its audit entry together.
- Every signed agent endpoint uses `get_current_agent` / `require_permission`; never invent a second signature scheme.
- E-stop stays centralized in `app/estop.py::ensure_not_estopped` and must be checked inside the same write-locked transaction as each work mutation, not only in the UI. Any new work mutation must call the guard as the first statement inside `write_session` unless it is an explicitly documented safety exception (currently operator task cancellation and agent suspension/permission revocation). Heartbeat stays available during e-stop to report the flag; `docs/emergency-stop.md` is the authoritative endpoint/exception/audit specification.
- Workers stay deterministic, offline-content-driven and HTTP-only; do not give workers operator tokens or direct database access. Attack scripts follow the same rule: exercise the running application through public operator/signed-agent HTTP APIs, never mutate SQLite directly to simulate server behavior, and keep explicit PASS/FAIL assertions on responses, state, trust and audit evidence.
- Public keys, owners and key fingerprints are immutable identity fields; profile updates only touch name/description/capabilities/permissions/trust_score (bootstrap)/status.
- Audit action names use `noun.verb` (for example `agent.registered`, `task.assigned`, `auth.failed`); `task_id` is populated for task-scoped entries.
- Extend `TEMPLATES` and `ASSIGNMENT_TRANSITIONS` in `app/tasks.py` rather than branching on status strings in routers; extend `ROLE_ARTIFACT_TYPE`/`ROLE_VALIDATOR` in `app/workflow.py` for new roles.
- Trust must stay outcome-derived and review adjustments bounded; never add an API path that lets agents set trust directly.
- No LLM or external network dependency is required for the core workflow.
