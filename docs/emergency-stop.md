# Emergency stop: server-side enforcement

**Status:** Implemented after M4. Server-side enforcement and operator controls are complete; the M5 operator console exposes them in the browser without changing the backend.

The emergency stop is a single global switch stored in the existing `system_state` row (`id=1`: `estop_active`, `estop_reason`, `estop_by`, `estop_at`, `updated_at`). No schema change was required. While the flag is active, every protected work mutation is refused with HTTP `423 emergency_stop_active` and audited; a small set of operator safety actions, reads, heartbeats and the stop controls themselves remain available.

## Enforcement model

### One guard, inside the write transaction

`backend/app/estop.py::ensure_not_estopped` is the centralized guard. Each protected handler calls it as the first statement inside its existing `with write_session(request) as db:` block, so the flag read, the rejection audit, and any mutation share one serialized write transaction and the per-app write lock.

- **Flag inactive:** the guard returns. The handler performs its mutation (including automatic assignment, rematching and dependency unblocking cascades) and commits the business changes together with their audit entries in the same transaction.
- **Flag active, not exempt:** the guard appends one `system.estop_blocked` audit entry, commits that rejection and the audit anchor, then raises:

  ```json
  {
    "error": {
      "code": "emergency_stop_active",
      "message": "Emergency stop is active; work mutations are disabled.",
      "details": {"reason": "operator reason", "estop_at": "2026-..."}
    }
  }
  ```

  The handler exits immediately, so no business state (task, assignment, artifact, review, trust, agent status, owner) is changed.
- **Flag active, exempt:** only the explicitly allowed operations below can bypass the guard.

Because operator activation/reset also use `write_session`, a mutation either commits completely before the stop or observes the stop and is refused. There is no window where a handler reads `estop_active == false` and commits after the stop has been committed. As elsewhere in the modular monolith, this serialization applies to one process; the multi-process caveat in `architecture.md` is unchanged.

Authentication, signature verification, permission checks and nonce reservation run before the handler as usual. A blocked signed-agent request therefore still spends its nonce, exactly like other post-auth failures.

### Auditing rejected mutations

Blocked attempts are recorded under action `system.estop_blocked` with:

- `actor_type`/`actor_id`: `operator`/`operator` for operator endpoints, or `agent`/`<agent_id>` for signed agent calls;
- `entity_type="system_state"`, `entity_id="1"`;
- `task_id` when the endpoint is task-scoped (review creation, and operator task/assignment requests);
- `data`: `operation` (for example `submission.create`), `method`, `path`, `estop_reason`, `estop_at`, `blocked_at`, plus operation-specific context such as `assignment_id` or `target_agent_id`.

Submission rejection happens before the assignment lookup, so its audit entry has `task_id: null` and records `assignment_id` in `data`. The anchored hash chain remains valid after any mix of allowed and refused requests.

## Protected mutations

Every row below is guarded by `ensure_not_estopped` inside `write_session`:

| Endpoint | Router | Operation key | Notes |
|---|---|---|---|
| `POST /api/v1/owners` | `agents.py` | `owner.create` | Blocked |
| `POST /api/v1/agents` | `agents.py` | `agent.register` | Blocked |
| `PATCH /api/v1/agents/{agent_id}` | `agents.py` | `agent.update` | Conditional safety exception; see below |
| `POST /api/v1/tasks` | `tasks.py` | `task.create` | Blocked, including auto-assignment |
| `POST /api/v1/tasks/{task_id}/assign` | `tasks.py` | `task.assign` | Blocked |
| `PATCH /api/v1/tasks/{task_id}/assignments/{assignment_id}` | `tasks.py` | `assignment.transition` | Blocked |
| `POST /api/v1/tasks/{task_id}/accept` | `tasks.py` | `task.accept` | Blocked, including dependent unblocking/auto-assignment |
| `POST /api/v1/tasks/{task_id}/reject` | `tasks.py` | `task.reject` | Blocked, including rematch |
| `POST /api/v1/agent/assignments/{assignment_id}/submissions` | `work.py` | `submission.create` | Blocked; validators/artifacts/rematch do not run |
| `POST /api/v1/agent/tasks/{task_id}/reviews` | `reviews.py` | `review.create` | Blocked; trust does not change |
| `POST /api/v1/tasks/{task_id}/cancel` | `tasks.py` | — | **Allowed safety exception**; not guarded |

Cascaded writes inside a guarded handler need no separate check: if the flag is active the handler refuses before they can run; if inactive they commit atomically with the guarded mutation.

### Agent suspension and permission revocation exception

`PATCH /api/v1/agents/{agent_id}` remains available during an emergency stop only when the effective change is pure containment:

- `status` is unchanged or becomes `suspended` (reactivating to `active` is blocked);
- `permissions` is unchanged or becomes a strict/equal subset of the agent's current permissions (revocation only; adding any permission is blocked);
- `name`, `description`, `capabilities` and `trust_score` are unchanged.

A payload mixing an allowed containment change with any other effective change (for example `{"status": "suspended", "trust_score": 0.95}`) is refused with `423` and audited. Allowed suspensions and revocations proceed normally and are audited as `agent.updated`. Signed requests from suspended agents fail with `403 agent_suspended`; revoked scopes fail with `403 missing_permission`.

### Task cancellation exception

`POST /api/v1/tasks/{task_id}/cancel` proceeds during the stop. It marks the task and its active assignments `cancelled`, stores the optional reason and appends the normal `task.cancelled` audit entry. Existing cancellation rules still apply (completed or already-cancelled tasks return `409`). Cancellation does not unblock dependent tasks.

## Allowed during the emergency stop

- All read endpoints: `GET /api/v1/health`, `GET /api/v1/system/status`, operator owner/agent/task/artifact/review/audit reads, `GET /api/v1/audit/verify`, and signed agent reads `GET /agent/me`, `/agent/tasks`, `/agent/tasks/{task_id}/artifacts`, `/agent/artifacts/{artifact_id}`, `/agent/tasks/{task_id}/reviews` and `/agent/discover`.
- Signed `POST /api/v1/agent/heartbeat`: updates presence and continues to return `estop_active` (no work permission is required; suspended agents are still rejected). Heartbeat is not audited.
- The e-stop control endpoints below.
- Operator task cancellation and operator agent suspension / permission revocation as described above.

## Operator control endpoints

Both endpoints live in `backend/app/routers/oversight.py`, require the operator bearer token (`require_admin`) and use `write_session`. They are exempt from `ensure_not_estopped`. Wrong or missing operator tokens return the usual `401` responses and are not audited.

| Method | Path | Body | Effect |
|---|---|---|---|
| `POST` | `/api/v1/system/estop` | `{"reason": "..."}` — required, stripped, 1–300 chars | Sets `estop_active = true`, `estop_reason`, `estop_by = "operator"`, `estop_at`, `updated_at`; appends `system.estop_activated` with actor `operator`/`operator`, entity `system_state`/`1` and data `{"reason", "at"}`; returns the current `SystemStatusResponse` |
| `POST` | `/api/v1/system/estop/resume` | `{"reason": "..."}` — optional, stripped, ≤300 chars; blank becomes `null`; body may be omitted | Sets `estop_active = false`, clears `estop_reason`, `estop_by` and `estop_at`, updates `updated_at`; appends `system.estop_cleared` with data `{"reason", "at"}`; returns the current `SystemStatusResponse` |

- `/api/v1/system/estop/reset` is an alias of `/system/estop/resume` with identical behavior and is hidden from OpenAPI.
- Activation while already active and reset while already running are idempotent no-ops: they return the current status without changing the reason/timestamp or appending another audit entry.
- Invalid payloads return `422 validation_error` before the handler runs and do not change the flag.
- No other endpoint modifies `system_state.estop_*`.

## Worker behavior and reset semantics

Workers (`backend/workers/base.py`) are unchanged from M4 and use only the real signed HTTP API:

1. Each `tick()` sends a signed heartbeat. If `estop_active` is true, or any call returns HTTP `423` / `emergency_stop_active`, the worker latches `stopped = true`, emits `worker.stopped` with `estop_active: true`, and performs no polling or submitting.
2. A stopped worker is inert: later `tick()` and `run()` calls make no API calls and never self-resume, even after the stop is reset.
3. Clearing the stop only flips the flag and writes the reset audit entry. It does **not** restart workers, alter assignments, complete work or advance tasks. Assignments interrupted by the stop remain `assigned`/`in_progress`.
4. Resuming work requires explicitly constructing/starting fresh workers (or restarting worker processes). A fresh worker's heartbeat observes `estop_active: false` and it continues the existing active assignments.

If an operator cancels a task during the stop, existing workers are already stopped; fresh or running workers ignore the cancelled task/assignment (`cancelled` tasks and assignments are terminal and skipped).

## Test coverage

`backend/tests/test_estop.py` covers:

- operator auth, payload validation, activation/reset state changes, idempotency, `/resume` and `/reset` paths, and `system.estop_activated` / `system.estop_cleared` audit entries;
- heartbeat reporting the active flag and signed read/discovery/participant-artifact/review/audit/verify availability during the stop;
- every protected mutation returning `423 emergency_stop_active` with without-side-effect snapshots of owners, agents (including trust), tasks, assignments, artifacts and reviews, plus one `system.estop_blocked` audit entry per attempt and nonce consumption on replay;
- the agent suspension / permission-revocation exception (allowed) versus reactivation, permission grants, trust/name/description/capability changes and mixed payloads (blocked and audited);
- an active task interrupted after Scout research: workers stop before polling/submitting, direct signed submission is refused with `423`, reset leaves stopped workers inert and the task unchanged, and fresh workers finish the task;
- operator task cancellation succeeding during a stop with normal `task.cancelled` audit;
- audit chain verification after all mixed allowed/refused operations.

`backend/tests/test_workers.py` exercises the worker e-stop latch and fresh-worker recovery using the real `POST /api/v1/system/estop` and `/system/estop/resume` endpoints (no direct database writes).

## Out of scope

- The M5 operator console UI (documented in the README) and the M6 attack harness internals (documented in `docs/attacks.md`).
- Automatic worker supervision/restart: restarting stopped workers after a reset is an explicit operator action by design.
