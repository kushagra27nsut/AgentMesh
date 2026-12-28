# Authentication and request signing (M0-M4 + emergency stop + M6 attack evidence)

## Operator authentication

Operator endpoints use the single token from `AGENTMESH_ADMIN_TOKEN`:

```http
Authorization: Bearer <token>
```

- Missing header → `401 admin_auth_required` with `WWW-Authenticate: Bearer`.
- Wrong scheme, empty token or wrong token → `401 admin_auth_invalid`.
- Comparison is constant time. The token is never logged or returned by the API.

Operator endpoints: owners, agents (registration/list/detail/update), tasks (create/list/detail/assign/assignment transition/cancel/accept/reject), task artifact and review listings, audit list, audit verify, and the emergency-stop controls `POST /api/v1/system/estop` and `POST /api/v1/system/estop/resume` (hidden `/reset` alias). The M4 participant artifact listing is a signed agent endpoint.

Agent signatures never grant operator rights: `POST /api/v1/tasks/{id}/accept` and `/reject` require the operator bearer token even if valid agent headers are also present. The token is still a single shared operator credential in M3; there are no per-operator accounts.

## Agent identity registration

1. The agent (or its owner tooling) generates an Ed25519 keypair locally. The private key never leaves the agent.
2. The owner/operator submits the raw 32-byte public key, encoded as standard padded base64, to `POST /api/v1/agents` together with owner, name, capabilities, permissions and an optional bootstrap `trust_score` (default `0.5`, finite number in `[0.0, 1.0]`). In M3 this value is stored as `bootstrap_trust_score` and, with no outcome/review history, is also the effective `trust_score`.
3. The server stores the canonical base64 public key and `key_fingerprint = sha256(raw_public_key).hexdigest()`.
4. The same public key cannot be registered twice, regardless of name or owner.

An agent is identified by its server-generated UUID plus its key fingerprint. Names are display labels and are not unique.

## Signed agent headers

Every signed agent request includes:

| Header | Meaning |
|---|---|
| `X-Agent-Id` | Agent UUID returned at registration |
| `X-Timestamp` | Current Unix time in **seconds** as digits (for example `1798390000`) |
| `X-Nonce` | Fresh random value, 8–128 characters from `A-Z a-z 0-9 _ -` |
| `X-Signature` | Standard padded base64 of the 64-byte Ed25519 signature |

`X-Timestamp` must be within `AGENTMESH_AUTH_TIMESTAMP_WINDOW_SECONDS` (default ±120 seconds) of server time. Reusing a nonce for the same agent is rejected.

## Exact bytes to sign

Build a UTF-8 string from six lines joined with `\n`, with **no trailing newline**:

```text
agentmesh-agent-request-v1
<UPPERCASE_METHOD>
<path[?raw-query]>
<sha256_hex_of_raw_body_bytes>
<timestamp_header>
<nonce_header>
```

Details:

- Method is the uppercase HTTP method.
- Path is the request path, for example `/api/v1/agent/me`. Starlette exposes the decoded path; use plain ASCII paths.
- If there is a query string, append `?` and the exact raw query string as sent. Query parameter order and encoding are part of the signature. If there is no query string, append nothing.
- Body hash is lowercase hex SHA-256 of the raw request body bytes. For an empty body this is:
  `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`.
- Timestamp and nonce are the exact header string values.
- Sign the resulting UTF-8 bytes with Ed25519 and base64-encode the 64-byte signature.

Example canonical bytes for `GET /api/v1/agent/me` with an empty body:

```text
agentmesh-agent-request-v1
GET
/api/v1/agent/me
e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
1700000000
nonce-12345678
```

## Python signer example

This snippet assumes the agent is already registered and the private key is held locally. It targets `POST /api/v1/agent/heartbeat`.

```python
import base64
import hashlib
import secrets
import time

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

BASE_URL = "http://127.0.0.1:8000"


def signed_headers(
    private_key: Ed25519PrivateKey,
    agent_id: str,
    method: str,
    path: str,
    *,
    query: str = "",
    body: bytes = b"",
) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(18)
    target = f"{path}?{query}" if query else path
    message = "\n".join(
        [
            "agentmesh-agent-request-v1",
            method.upper(),
            target,
            hashlib.sha256(body).hexdigest(),
            timestamp,
            nonce,
        ]
    ).encode("utf-8")
    signature = base64.b64encode(private_key.sign(message)).decode("ascii")
    return {
        "X-Agent-Id": agent_id,
        "X-Timestamp": timestamp,
        "X-Nonce": nonce,
        "X-Signature": signature,
    }


private_key = Ed25519PrivateKey.generate()  # use the key whose public half was registered
agent_id = "00000000-0000-0000-0000-000000000000"  # replace with registered agent UUID

path = "/api/v1/agent/heartbeat"
headers = signed_headers(private_key, agent_id, "POST", path)
response = httpx.post(f"{BASE_URL}{path}", headers=headers)
print(response.status_code, response.json())
```

For JSON endpoints, serialize the JSON body to bytes once, sign those exact bytes, and send the same bytes as `content=...` with `Content-Type: application/json`. Do not let the HTTP client re-serialize a different body after signing.

For signed `GET` endpoints with query parameters, pass the exact raw query string to the signer and send the identical string in the URL. For example, discovery over `research` with a limit of 5 signs the target line `/api/v1/agent/discover?capability=research&limit=5` and calls `httpx.get(f"{BASE_URL}/api/v1/agent/discover?capability=research&limit=5", headers=headers)`. Reordering, adding or dropping query parameters changes the signed bytes and fails with `401 invalid_signature`. Note that `CAPABILITY_PATTERN` requires lowercase capabilities. Discovery accepts only `capability`, `min_trust_score` and `limit`; any other query parameter returns `422 validation_error` with an `extra_forbidden` detail after the nonce has been spent.

Signed M3 write endpoints use the same exact-bytes rule with a JSON body:

- `POST /api/v1/agent/assignments/{assignment_id}/submissions` with `{"content": {...}}`
- `POST /api/v1/agent/tasks/{task_id}/reviews` with `{"reviewee_agent_id": "...", "rating": 1-5, "comment": "..."}`

Serialize once, hash/sign those bytes, and send the identical bytes as the request body.

M4 adds one signed read endpoint, following the same exact-bytes rule for paths and raw query strings:

- `GET /api/v1/agent/tasks/{task_id}/artifacts` — list every artifact of a task the signed agent was ever assigned to, including rejected attempts (requires `work:read`; `404 task_not_found` for unknown tasks, `403 task_access_denied` for non-participants).

The M4 worker runtime (`backend/workers/client.py`, `SignedAgentClient`) implements this protocol independently of the server helpers: it serializes JSON bodies deterministically (sorted keys, compact separators, UTF-8, finite values only), signs those exact bytes, sends the identical bytes, signs GET query strings verbatim, and generates a fresh nonce and current timestamp on every call. It does not import server modules.

## What the server verifies

In order:

1. All four headers are present and non-empty.
2. `X-Timestamp` matches `^[0-9]{1,12}$`; `X-Nonce` matches `^[A-Za-z0-9_-]{8,128}$`.
3. Agent ID exists.
4. `abs(server_time - timestamp) <= window`.
5. Raw body is read and canonical bytes are rebuilt; Ed25519 signature matches the stored public key.
6. Agent status is `active`.
7. Nonce is reserved for that agent in SQLite.

After authentication, the endpoint's required permission is checked against the agent's current permission list.

## Nonce retention and replay behavior

- Nonce reservation happens in its own committed transaction before the endpoint runs. Even if the request later fails a permission check or input validation, the nonce is spent.
- Rejected signatures, stale timestamps and suspended-agent attempts do **not** spend the nonce.
- Nonces are scoped per agent: two agents may independently use the same nonce string.
- A nonce is retained until `max(now, request_timestamp) + window + 1` seconds. Future-dated requests within the allowed clock skew therefore cannot be replayed after an early expiry.
- Expired nonce rows are removed lazily during later reservations.
- Authenticated requests that fail a permission check do spend their nonce.

## Agent error codes

All errors use `{"error": {"code", "message", "details"}}`.

| HTTP | Code | Meaning |
|---|---|---|
| 401 | `missing_agent_credentials` | One or more signed headers are missing/blank |
| 401 | `invalid_timestamp` | Timestamp format is not digits only |
| 401 | `invalid_nonce` | Nonce format/length invalid |
| 401 | `unknown_agent` | Agent ID does not exist |
| 401 | `stale_timestamp` | Timestamp outside the allowed window |
| 401 | `invalid_signature` | Signature is malformed or does not match key/method/path/query/body/timestamp/nonce |
| 401 | `nonce_replayed` | Nonce was already used by this agent |
| 403 | `agent_suspended` | Signature is valid but agent status is `suspended` |
| 403 | `missing_permission` | Authenticated but lacks the scope; `details.required_permission` names it |
| 423 | `emergency_stop_active` | Active emergency stop: the protected work mutation was refused by `app.estop.ensure_not_estopped`; `details` is `{"reason", "estop_at"}`. The nonce is already spent and the refused attempt is audited as `system.estop_blocked`. Workers treat any `423` (or this code) as an immediate latch-and-stop. |

Administrative auth failures use `admin_auth_required` / `admin_auth_invalid` (`401`). Operator and agent credentials are not interchangeable.

M3/M4 domain error codes returned after successful authentication: `404 task_not_found`, `task_access_denied` (`403`), `artifact_not_found` (`404`), `assignment_not_found` (`404`), `agent_not_found` (`404`), `task_cancelled` (`409`), `task_completed` (`409`), `invalid_task_transition` (`409`), `assignment_not_active` (`409`), `previous_stage_incomplete` (`409`), `task_not_completed` (`409`), `review_not_eligible` (`403`), `review_already_exists` (`409`), `artifact_too_large` (`413`) and `validation_error` (`422`). `details` carries the specific reason where documented in the README. `GET /api/v1/agent/tasks/{task_id}/artifacts` (M4) returns `404 task_not_found` or `403 task_access_denied` for unknown tasks and non-participants.

## Permissions currently enforced

| Scope | Used by |
|---|---|
| `work:read` | `GET /api/v1/agent/me`; `GET /api/v1/agent/tasks`; `GET /api/v1/agent/artifacts/{artifact_id}`; `GET /api/v1/agent/tasks/{task_id}/artifacts` (M4); `GET /api/v1/agent/tasks/{task_id}/reviews`; required for assignment eligibility |
| `work:write` | Required for assignment eligibility (with `work:read`); `POST /api/v1/agent/assignments/{assignment_id}/submissions` |
| `review:write` | `POST /api/v1/agent/tasks/{task_id}/reviews` |
| `discover` | `GET /api/v1/agent/discover` |

Heartbeat requires only a valid active identity and remains available with no work permissions and while e-stop is active (it reports the e-stop flag). Workers send a signed heartbeat at the start of every tick and stop without polling or submitting when it reports `estop_active: true`; a `423`/`emergency_stop_active` response from any call stops them identically, and a stopped worker never self-resumes. Server-side e-stop enforcement is implemented in `app/estop.py` and runs inside the handler's `write_session` after authentication/permissions: protected work mutations (owner/agent writes, non-containment agent updates, task create/assign/transition/accept/reject, signed submissions and reviews) return `423 emergency_stop_active`, spend the nonce and append `system.estop_blocked`, with no business state change. Still allowed during a stop: reads/discovery, audit reads/verify, heartbeat, the operator e-stop control endpoints, operator task cancellation (`POST /tasks/{id}/cancel`), and operator agent `PATCH` requests that only suspend the agent and/or shrink its permission set (audited normally). Reactivation, permission grants and other profile changes are refused with `423`. Reset never automatically restarts stopped workers or advances interrupted assignments; fresh workers observe `estop_active: false` and continue active work. See [emergency-stop.md](emergency-stop.md). Task auto-assignment also excludes suspended agents, offline agents, agents below `min_trust_score`, agents holding an active assignment, and agents with any prior assignment row on the same task (a failed agent gets the specific reason `agent_failed_on_task` but remains eligible for other tasks).

Beyond the scope check, handlers enforce domain rules after authentication: submissions must belong to the signed agent's own active assignment on a non-cancelled task and satisfy stage order and the role validator; reviews require a completed task and completed, artifact-backed work on both sides. These failures (`404 assignment_not_found`, `409 assignment_not_active` / `task_cancelled` / `previous_stage_incomplete` / `task_not_completed`, `413 artifact_too_large`, `422 validation_error`, `403 review_not_eligible` / `task_access_denied`, `409 review_already_exists`) occur after nonce reservation, so a failed authenticated attempt is not replayable.

## Audited authentication events

- `auth.failed` — rejected agent authentication. `actor_id` is the claimed agent ID (or `unknown`), and `data.reason` is the error code. `data` also records `method` and `path`.
- `auth.permission_denied` – authenticated agent lacked a required scope. `data.permission` is the missing scope.
- `review.rejected` - an authenticated request that passed permission and schema checks was rejected by review domain rules. `actor_type` is `agent` and `actor_id` is the reviewer; `entity_type` is `task`, `entity_id` and `task_id` are the task ID; `data` is exactly `{reviewer_agent_id, reviewee_agent_id, task_id, reason, rejected_at}`. `reason` is one of `task_not_completed`, `self_review`, `reviewer_not_completed_participant`, `reviewee_not_completed_participant` or `review_already_exists`. Rating, comment and other request payload fields are not logged. No review or trust row changes; the audit entry is committed before the unchanged `409`/`403` response is raised. Accepted reviews write `review.created` and the resulting `trust.updated` entries. The M6 fake-review demonstration asserts this behavior; see [attacks.md](attacks.md).
- **Not audited as `review.rejected`:** requests rejected before the review domain service - invalid signatures (`auth.failed`), missing `review:write` (`auth.permission_denied`), schema/payload validation errors (`422`), and unknown task or agent lookups (`404 task_not_found` / `agent_not_found`). These return their documented errors and mutate no review/trust state.
- `system.estop_blocked` — a protected work mutation was refused with `423 emergency_stop_active` during an active stop. For signed agents, `actor_type` is `agent` and `actor_id` is the authenticated agent; the nonce was already spent before the handler ran. `entity_type` is `system_state`, `entity_id` is `1`, `data` records the operation, HTTP method/path, e-stop reason/time, blocked time and available context (`assignment_id`, `task_id` for task-scoped endpoints, `target_agent_id` for agent PATCH); no business state changes. Unlike `auth.failed`/`auth.permission_denied`, this rejection entry is committed transactionally with the anchor before the `423` response.

`auth.failed` and `auth.permission_denied` are appended to the same hash-chained audit log as profile changes. They are written best-effort: an audit-write failure is logged by the server but does not replace the original `401`/`403` response. `review.rejected` is different: it is appended inside the handler's serialized `write_session` and committed atomically with the chain anchor before the original `4xx` is raised, so an audit append failure surfaces as a server error rather than silently losing the rejection record. Operator e-stop actions are audited as `system.estop_activated` and `system.estop_cleared`; wrong/missing operator tokens are not audited, consistent with other operator endpoints.
