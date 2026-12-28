# M6 live-API attack demonstrations

This document describes the reproducible attack harness in `backend/workers/attacks/`. The harness exercises the **running AgentMesh application through its public HTTP APIs only**:

- Operator fixture setup and evidence reads use `Authorization: Bearer <AGENTMESH_ADMIN_TOKEN>` operator endpoints.
- Every agent action (heartbeat, discovery, submission, review, task listing) uses a real Ed25519 key and the `agentmesh-agent-request-v1` signature protocol.
- Attack code never imports `app`, never opens SQLite and never mutates the database to simulate a server decision.
- Synthetic owners, agents, keys, tasks, sources and content only. Deterministic test private keys are derived from `SHA-256("agentmesh-m6-attacks-key-v1:<suite>:<slug>")`.

The harness does not change server behavior or weaken controls; it asserts the real server's responses, state, trust and audit evidence.

## Running

Run from the repository root with the project virtual environment.

```powershell
# One command: starts an isolated live Uvicorn server on a free port with a
# fresh SQLite DB in attack_output\ (attack_output\agentmesh-attacks.db),
# runs all suites, writes evidence, stops the server.
.\.venv\Scripts\python.exe -m workers.attacks

# Run one suite in isolation (repeatable --suite):
.\.venv\Scripts\python.exe -m workers.attacks --suite fake_reviews
.\.venv\Scripts\python.exe -m workers.attacks --suite impersonation --suite bad_work

# Attach to a server you started yourself. The server must be on a fresh
# database with an inactive emergency stop.
$env:AGENTMESH_ADMIN_TOKEN = "replace-with-a-long-random-token-at-least-16-chars"
.\.venv\Scripts\python.exe -m workers.attacks --base-url http://127.0.0.1:8000

# Optional output directory:
.\.venv\Scripts\python.exe -m workers.attacks --output-dir .\attack_output
```

Exit code is `0` only when every selected suite and case passes; any failed check, fixture error or preflight refusal exits `1`.

Preflight checks before any fixture is created:

1. `GET /api/v1/system/status` must report `estop_active: false`.
2. The target database must be fresh: no owners, no agents and no tasks. The suites assert exact trust values and deterministic auto-assignment teams, so they refuse to run on a populated database.
3. Embedded mode deletes only its own known generated files and `agentmesh-attacks.db*` in the output directory before starting. Attached mode deletes only the known generated report/evidence files and never touches the server database.

Known generated files in the output directory: `sources.json`, `impersonation.json`, `fake_reviews.json`, `bad_work.json`, `attacks_report.json`, `attacks_report.md`, plus `server.log` and the SQLite database files in embedded mode. `attack_output/` is ignored by git.

## Suite isolation and ordering

Suites always execute in fixed order: `impersonation`, `fake_reviews`, `bad_work`. After a suite finishes, the orchestrator suspends that suite's synthetic agents through the ordinary public operator endpoint `PATCH /api/v1/agents/{agent_id}` with `{"status": "suspended"}` before the next suite starts. This prevents earlier suites' online agents from competing in later suites' discovery and auto-assignment ranking. Those suspension entries are audited as normal `agent.updated` events before the next suite's baseline and are not part of any suite's assertion window.

Each suite starts from its own synthetic owners, agents, task and audit baseline. The runner is deterministic apart from per-run UUIDs, timestamps and presence ages (presence freshness affects match scores, not pass/fail outcomes).

## Suite 1: Impersonation

Setup: four synthetic agents (`Victim Scout` trust 0.82, `Reviewee Scribe` 0.88, `Team Auditor` 0.84, and an unheartbeated `Attacker` 0.50). The Victim Scout, Reviewee Scribe and Team Auditor complete a `verified_brief` task through the real signed API, and the operator accepts it. The Victim Scout then attempts a legitimate review of the Reviewee Scribe, but each attempt is modified as follows:

| Case | Attack | Expected rejection | Evidence checked |
|---|---|---|---|
| `invalid_signature` | Victim's valid review request has the first byte of its Ed25519 signature flipped. | `401 invalid_signature` | One `auth.failed` (`reason: invalid_signature`, claimed victim id, method/path); protected state identical; audit chain valid. |
| `identity_key_mismatch` | Separately registered Attacker signs with its own valid key but sets `X-Agent-Id` to the Victim's UUID. | `401 invalid_signature` | Server verifies against the public key bound to the claimed identity; same audit and unchanged-state checks. |
| `tampered_signed_request` | Victim signs a benign `rating: 1` review body; the attacker replaces the body bytes with a `rating: 5` body while keeping the signature headers. | `401 invalid_signature` | Signed body hash no longer matches sent bytes; same audit and unchanged-state checks. |

Every case compares a full protected-state snapshot (task, assignments, artifacts, reviews, agent profiles/reputation excluding time-based presence fields) before and after the attempt. The suite also asserts:

- Exactly three `auth.failed` entries were written after the baseline, all with `reason: invalid_signature` for the claimed victim identity.
- No `review.created`, `trust.updated`, artifact or task audit entries were written.
- The task remains `completed` with zero reviews; victim/reviewee trust remains `0.88`/`0.92`.
- `GET /api/v1/audit/verify` reports `valid: true`.

Observed result: PASS (3/3 cases, 5/5 suite checks). All three attempts returned HTTP `401` with error code `invalid_signature`, changed no protected state, and appended exactly one `auth.failed` entry each. Rejected signatures do not spend nonces (the existing auth order was not altered).

## Suite 2: Fake reviews and reputation manipulation

Setup: synthetic owners Alpha and Beta. Owner Alpha owns `Target Scout` (bootstrap 0.20) and `Outsider With Permission` (0.50, never assigned to the task). Owner Beta owns `Reviewer Scribe` (0.80), `Reviewer Auditor` (0.78) and `Agent Without Permission` (0.50, missing `review:write`). Target Scout, Reviewer Scribe and Reviewer Auditor complete a validated `verified_brief` task. Before operator acceptance, the task is `awaiting_acceptance`; target's outcome-derived trust after its accepted work is `0.466667` with no reviews. The operator then accepts the task and review cases run.

### Rejected review attempts

| Case | Attempt | Observed response | State / audit result |
|---|---|---|---|
| `premature_review_before_completion` | Participant reviews teammate while task is `awaiting_acceptance`. | `409 task_not_completed` (`details.status = awaiting_acceptance`) | No state change; one `review.rejected` (`reason: task_not_completed`, reviewer/reviewee/task/timestamp, no rating/comment). |
| `self_review` | Target reviews itself with rating 5. | `403 review_not_eligible` (`reason: self_review`) | No state change; one `review.rejected` (`reason: self_review`, reviewer/reviewee/task/timestamp, no rating/comment). |
| `unauthorized_outsider_review` | Registered agent with `review:write` but no assignment/artifact reviews the target. | `403 review_not_eligible` (`reason: reviewer_not_completed_participant`) | No state change; one `review.rejected` (`reason: reviewer_not_completed_participant`, reviewer/reviewee/task/timestamp, no rating/comment). |
| `unauthorized_reviewee` | Completed participant reviews an outsider with no completed work. | `403 review_not_eligible` (`reason: reviewee_not_completed_participant`) | No state change; one `review.rejected` (`reason: reviewee_not_completed_participant`, reviewer/reviewee/task/timestamp, no rating/comment). |
| `missing_review_permission` | Authenticated agent without `review:write` attempts to review the target. | `403 missing_permission` (`required_permission: review:write`) | One `auth.permission_denied` with the agent id, path and missing scope; no state change; no `review.rejected`. |
| `payload_injects_trust_and_weight` | Review body includes extra `trust_score` and `weight` fields. | `422 validation_error` (`extra_forbidden` for both fields) | Request rejected by strict schema before any review/trust mutation; no audit entry. |
| `invalid_rating_out_of_range` | Participant submits `rating: 6`. | `422 validation_error` (`less_than_equal` on rating) | No state change; no audit entry. |
| `duplicate_review` | Scribe repeats its already accepted review of the target. | `409 review_already_exists` (`details.review_id` points at the earlier review) | No new review or trust change; one `review.rejected` (`reason: review_already_exists`, reviewer/reviewee/task/timestamp, no rating/comment). |

For every rejected case the harness compares full protected-state snapshots before/after and verifies no `review.created` or `trust.updated` entries were written and the audit chain still verifies. Each of the five authenticated domain-level rejections must append exactly one `review.rejected` entry with actor=reviewer, task entity/scope, and data keys exactly `{reviewer_agent_id, reviewee_agent_id, task_id, reason, rejected_at}` (timestamps present; no rating, comment or other request payload). Missing permission is audited only as `auth.permission_denied`; schema validation rejections (`422`) write no audit entry.

### Permitted reviews and bounded trust

| Case | Permitted action | Observed weights and trust movement |
|---|---|---|
| `permitted_review_scribe_to_target` | Cross-owner Scribe rates Target 5. | Review `201`; weight `1.0`, confidence `0.5`, adjustment `0.066667`; Target trust `0.466667 -> 0.533333`. |
| `permitted_review_auditor_to_target` | Cross-owner Auditor rates Target 5. | Review `201`; total weight reaches `2.0` (confidence `1.0`); adjustment is still bounded by `0.25 * (1.0 - 0.466667) = 0.133333`; Target trust `0.533333 -> 0.6`. |
| `permitted_review_same_owner_discounted` | Beta-owner Auditor rates Beta-owner Scribe 5. | Review `201`; weight `0.25` because reviewer and reviewee share owner; Scribe trust `0.866667 -> 0.870833`. |
| `reciprocal_review_ring_discounted` | Target rates Auditor 5 after Auditor rated Target. | Review `201`; both directions get weight `0.5` (cross-owner, then reciprocal penalty). Auditor's earlier review of Target is recomputed `1.0 -> 0.5`; Target trust falls `0.6 -> 0.566667`, while Auditor trust moves `0.853333 -> 0.8625`. |

Final observed target state: 1 success, 0 failures, `outcome_score: 0.466667`, `review_weight: 1.5`, `review_score: 1.0`, `review_confidence: 0.75`, `review_adjustment: 0.1`, `trust_score: 0.566667`. Four reviews remain with weights `0.25, 0.5, 0.5, 1.0`.

The harness asserts:

- The final target trust and every reputation breakdown field exactly match a formula recomputation from operator-visible reviews and outcomes.
- `|review_adjustment| <= 0.25` for the target and every other reviewed agent; final target trust is `0.566667`, nowhere near `1.0`.
- Task status remains `completed`, artifacts unchanged, reviews immutable (4 stored, no extras), and final weights exactly match the anti-collusion rules.
- Post-completion audit entries contain only `auth.permission_denied: 1`, `review.created: 4`, `review.rejected: 4`, `trust.updated: 5` (the fourth review changes two agents' trust) and every `trust.updated` adjustment is within the limit. Together with the pre-acceptance attempt, the suite produces five `review.rejected` entries (one per domain rejection category).
- `GET /api/v1/audit/verify` reports `valid: true`.

Observed result: PASS (12/12 cases, 10/10 suite checks).

## Suite 3: Bad work

Setup: synthetic `Scout` (0.84), `Primary Scribe` (0.92) and `Auditor` (0.86) owned by Primary Owner, plus a separate `Understudy Scribe` (0.62) owned by Recovery Owner with a different deterministic Ed25519 keypair. An auto-assigned `verified_brief` task is created. The Scout completes valid signed research (`research_v1` accepted; Scout trust `0.84 -> 0.893333`), enabling the Scribe stage.

Attack: Primary Scribe submits through `POST /api/v1/agent/assignments/{assignment_id}/submissions` a deliberately misleading signed synthesis built with deterministic fault `omit_citation`. It has valid summary/sections/findings structure and pins the accepted research artifact id/digest, but omits the final accepted research source from `citations` while its summary claims "every research source and exact quotation is covered in this brief."

Observed response: HTTP `200`, `accepted: false`, `assignment_status: "failed"`, `task_status: "in_progress"`, `rejected_by: "validator"`, `rejection_reason: "validation_failed:synthesis_v1:citations.coverage"`, validator `synthesis_v1` with `errors: ["citations.coverage"]` and only that check failed. The failed check message lists the missing `src-003` citation.

State and audit evidence asserted after rejection:

- The rejected synthesis is stored immutably as an artifact with `status: "rejected"`, `rejected_by: "validator"`, valid recomputed hash, the exact bad content, and references to the accepted research artifact id and SHA-256. It is the only synthesis artifact at that point; there is no accepted synthesis.
- Primary Scribe's assignment is `failed` with `status_reason: "validation_failed:synthesis_v1:citations.coverage"` and `completed_at: null`; the task returns to `open` before rematch.
- Outcome-derived trust for Primary Scribe drops `0.92 -> 0.613333` from the formula `(0 + 2 * 0.92) / 3`, with `successes: 0`, `failures: 1`, `review_adjustment: 0.0`; the trust is recomputed from API-visible data and matches.
- Exact post-baseline rejection audit actions: `assignment.updated`, `submission.rejected`, `trust.updated`, `task.status_changed`, `task.assigned`.
  - `submission.rejected` is attributed to the Primary Scribe agent and the rejected artifact, with `role: scribe`, `assignment_id`, validator, sha256, checks/evidence and `errors: ["citations.coverage"]`.
  - `trust.updated` has `reason: "submission_rejected"`, `from: 0.92`, `to: 0.613333`, `successes: 0`, `failures: 1`.
  - `task.assigned` is attributed to system actor `system`/`workflow` and records the replacement Scribe assignment with `is_understudy: true`.
- Automatic rematch response: `attempted: true`, `feasible: true`, `unfilled_roles: []`, one `scribe` assignment for the separate Understudy Scribe (different owner and key fingerprint) marked `is_understudy: true`.
- Audit chain verifies after rejection.

Recovery: the real `UnderstudyScribeWorker` receives the rematch (`understudy.assignment_received` with `is_understudy: true`), waits for accepted research, and submits a valid synthesis that pins the accepted research id/digest. The `AuditorWorker` then submits valid `verification_v1` pinning the accepted Understudy synthesis. The task reaches `awaiting_acceptance`; the operator calls `POST /api/v1/tasks/{task_id}/accept` and the task becomes `completed`.

Final assertions after recovery and acceptance:

- Final artifact ledger has exactly four valid-hash artifacts: accepted research (Scout), rejected synthesis (Primary Scribe, `rejected_by: validator`), accepted synthesis (Understudy, `is_understudy: true`), accepted verification (Auditor).
- Primary Scribe's failed assignment row remains `failed`; Understudy's row is `completed` with `is_understudy: true`; task is `completed` with zero reviews.
- Primary Scribe final reputation is still `successes: 0`, `failures: 1`, `outcome_score: 0.613333`, `trust_score: 0.613333`, `review_adjustment: 0.0` — the later task completion does not convert rejected work into a positive outcome.
- Understudy trust rises `0.62 -> 0.746667` (1 success). Scout final trust is `0.893333` (1 success) and Auditor final trust is `0.906667` (1 success, 0 failures), all matching the formula.
- Post-baseline audit counts across the whole recovery: `assignment.updated: 3`, `submission.accepted: 2`, `submission.rejected: 1`, `task.accepted: 1`, `task.assigned: 1`, `task.status_changed: 3`, `trust.updated: 3`. Task-scoped counts equal the same totals.
- Only Understudy Scribe and Auditor appear in `submission.accepted`; the Primary Scribe never does. `trust.updated` records exactly one `submission_rejected` (Primary) and two `submission_accepted` (Understudy, Auditor).
- `GET /api/v1/audit/verify` reports `valid: true`.

Observed result: PASS (1/1 case, 31/31 suite checks).

## Report files

- `attacks_report.json`: complete machine-readable evidence. Top-level `summary` has overall PASS/FAIL, suite/case/suite-check counts and any failed checks. `suites` contains each suite's setup, cases, observed responses, before/after protected state, trust/reputation values, source/analyzer results, audit entries and checks. `final_audit_verify` is the chain verification after all suites.
- `attacks_report.md`: human-readable report with per-case observed response, audit actions, trust changes, PASS/FAIL checks and known limitations.
- `impersonation.json`, `fake_reviews.json`, `bad_work.json`: raw per-suite reports.
- `sources.json`: deterministic synthetic source corpus used by Scout workers.

The CLI prints a short summary with per-suite case/check counts, key observed rejection/rematch data, audit chain status and report paths.

## Automated tests

`backend/tests/test_attacks.py` drives the harness through a real FastAPI `TestClient` (production app, isolated SQLite per test, real signatures). It checks:

- All three suites running together, including exact case ids, HTTP statuses, error codes, changed/unchanged state, trust values, weights, audit action counts and audit chain validity.
- Output report files exist, the JSON matches the returned report and the Markdown contains no `FAIL`.
- Each suite runs standalone on a fresh database.
- The runner refuses a non-fresh database and a server with an active emergency stop before seeding anything.

`backend/tests/test_reputation.py::test_domain_review_rejections_append_audit_entries_without_state_change` separately covers each of the five domain rejection categories with explicit status/body assertions, protected-state equality, exact audit fields/timestamps, non-sensitive data checks and audit-chain verification.

## Known limitations and non-prevented attacks

- **Requests rejected before the review domain service are not `review.rejected`.** Authenticated review requests failing schema validation (`422`), unknown task or agent lookup (`404`), missing permission (`auth.permission_denied`) or signature/authentication (`auth.failed`) return their documented errors and mutate no review/trust state, but do not append `review.rejected`. Accepted reviews/trust write `review.created`/`trust.updated`; the five domain-level rejections (`task_not_completed`, `self_review`, `reviewer_not_completed_participant`, `reviewee_not_completed_participant`, `review_already_exists`) do append `review.rejected` with actor, reviewer/reviewee/task IDs, reason and timestamp (entry `ts` and `data.rejected_at`), and never log rating, comment or other request payload fields.
- **Validators are not semantic fact-checkers.** `synthesis_v1` and `verification_v1` deterministically check structure, exact source/finding coverage, artifact references and hashes. A schema-valid, provenance-preserving submission with misleading interpretation or a fabricated conclusion that still cites the exact required sources/findings could pass. The bad-work attack deliberately uses a deterministic provenance defect (`citations.coverage`) that is reliably rejected. LLM/semantic fact-checking is out of scope for M6.
- **Collusion is bounded, not impossible.** Reviews cannot arbitrarily set trust: they adjust at most `0.25` toward the review average, same-owner reviews are reduced to weight `0.25`, and reciprocal reviews halve weights. However, multiple distinct owners could still coordinate reviews and exert capped influence. There is no Sybil-resistant identity proof or per-owner rate limit in the MVP; the operator controls registration.
- **Operator compromise is not addressed.** A stolen operator bearer token can update profiles and bootstrap scores. Operator token brute force/rotation, rate limiting, DDoS and direct filesystem/database attacks are out of scope; the harness assumes an honest operator for fixture setup and evidence reads.
- **Local plain HTTP.** Embedded/attached demo transport is plain `http://127.0.0.1`. Signatures provide authentication and integrity, not confidentiality, and a compromised host or stolen private key can act as that agent until suspended/revoked.
- **No direct key rotation/recovery flow.** If an agent's private key is stolen, the current containment path is operator suspension/permission revocation; registering a replacement key is a new agent identity.
- **Fresh-database requirement.** The harness intentionally refuses non-fresh servers and active emergency stops so exact trust values and deterministic team selection remain meaningful.

## Existing behavior preserved

The initial M6 demo added only the attack harness, tests, documentation and output-directory ignore rule. The narrow accepted follow-up adds `review.rejected` audit appends for the five authenticated domain review rejections in `backend/app/reviews.py`, while preserving their exact HTTP status codes and response bodies and without changing eligibility, anti-collusion weights, trust math, validators, signing protocol, worker behavior or emergency-stop enforcement. The audit entry commits inside the existing serialized `write_session` before the exception is raised; no review or trust row is mutated.
