"""Signed HTTP client for AgentMesh agents (M4).

Implements the Ed25519 request-signing protocol documented in
``docs/authentication.md`` independently of the server code:

    agentmesh-agent-request-v1
    <UPPERCASE_METHOD>
    <path[?raw-query]>
    <sha256_hex_of_raw_body_bytes>
    <timestamp_header>
    <nonce_header>

Every request gets a fresh timestamp and nonce. JSON bodies are serialized once
to bytes, signed, and sent as those exact bytes so the client never signs a
different body from the one the server hashes. All calls go to the real public
HTTP API; there is no database or operator shortcut here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SIGNATURE_CONTEXT = "agentmesh-agent-request-v1"
DEFAULT_TIMEOUT_SECONDS = 15.0


class AgentAPIError(Exception):
    """A non-2xx response from the AgentMesh API (unified error envelope)."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Any = None,
    ) -> None:
        super().__init__(f"{status_code} {code}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details

    @property
    def is_estop(self) -> bool:
        """True when the server refused the call because the emergency stop is active."""
        return self.status_code == 423 or self.code == "emergency_stop_active"


def build_signing_bytes(
    *,
    method: str,
    path: str,
    query: str,
    body: bytes,
    timestamp: str,
    nonce: str,
) -> bytes:
    """Build the exact canonical bytes an agent signs (independent client side)."""
    target = f"{path}?{query}" if query else path
    return "\n".join(
        [
            SIGNATURE_CONTEXT,
            method.upper(),
            target,
            hashlib.sha256(body).hexdigest(),
            timestamp,
            nonce,
        ]
    ).encode("utf-8")


def serialize_json_body(payload: dict[str, Any]) -> bytes:
    """Deterministic JSON bytes; the signature covers exactly these bytes."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class SignedAgentClient:
    """Ed25519-signed HTTP client bound to one registered agent identity.

    ``http_client`` accepts any object with an httpx-compatible ``request``
    method (``httpx.Client`` normally, or FastAPI's ``TestClient`` in tests).
    The caller owns an injected client; one created internally is closed by
    :meth:`close`.
    """

    def __init__(
        self,
        *,
        base_url: str,
        agent_id: str,
        private_key: Ed25519PrivateKey,
        http_client: Any | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        clock: Callable[[], float] | None = None,
        nonce_factory: Callable[[], str] | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("base_url is required")
        if not agent_id:
            raise ValueError("agent_id is required")
        self.base_url = base_url.rstrip("/")
        self.agent_id = agent_id
        self._private_key = private_key
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout)
        self._clock = clock or time.time
        self._nonce_factory = nonce_factory or (lambda: secrets.token_urlsafe(18))

    # -- signing ---------------------------------------------------------

    def signed_headers(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        body: bytes = b"",
    ) -> dict[str, str]:
        timestamp = str(int(self._clock()))
        nonce = self._nonce_factory()
        message = build_signing_bytes(
            method=method,
            path=path,
            query=query,
            body=body,
            timestamp=timestamp,
            nonce=nonce,
        )
        signature = base64.b64encode(self._private_key.sign(message)).decode("ascii")
        return {
            "X-Agent-Id": self.agent_id,
            "X-Timestamp": timestamp,
            "X-Nonce": nonce,
            "X-Signature": signature,
        }

    # -- raw request -----------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        query: str = "",
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        """Send one signed request and return the parsed JSON response."""
        if not path.startswith("/"):
            raise ValueError("path must start with '/'")
        body = b"" if json_body is None else serialize_json_body(json_body)
        headers = self.signed_headers(method, path, query=query, body=body)
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{query}"
        response = self._http.request(
            method.upper(),
            url,
            headers=headers,
            content=body,
        )
        return self._decode_response(method, path, response)

    @staticmethod
    def _decode_response(method: str, path: str, response: Any) -> Any:
        status_code = int(response.status_code)
        if status_code >= 400:
            code = "http_error"
            message = f"Request failed with status {status_code}."
            details: Any = None
            try:
                payload = response.json()
                error = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(error, dict):
                    code = str(error.get("code") or code)
                    message = str(error.get("message") or message)
                    details = error.get("details")
            except Exception:  # noqa: BLE001 - non-JSON error body fallback
                message = response.text or message
            raise AgentAPIError(status_code, code, message, details)
        try:
            return response.json()
        except Exception as exc:  # noqa: BLE001 - malformed success body
            raise AgentAPIError(
                status_code,
                "invalid_response",
                f"{method.upper()} {path} returned a non-JSON response.",
            ) from exc

    # -- signed API surface ---------------------------------------------

    def heartbeat(self) -> dict[str, Any]:
        return self.request("POST", "/api/v1/agent/heartbeat")

    def get_me(self) -> dict[str, Any]:
        return self.request("GET", "/api/v1/agent/me")

    def list_my_tasks(self) -> list[dict[str, Any]]:
        return self.request("GET", "/api/v1/agent/tasks")

    def list_task_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/api/v1/agent/tasks/{task_id}/artifacts")

    def get_artifact(self, artifact_id: str) -> dict[str, Any]:
        return self.request("GET", f"/api/v1/agent/artifacts/{artifact_id}")

    def discover(
        self,
        capability: str,
        *,
        min_trust_score: float | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = [("capability", capability)]
        if min_trust_score is not None:
            params.append(("min_trust_score", str(float(min_trust_score))))
        if limit is not None:
            params.append(("limit", str(int(limit))))
        query = urlencode(params)
        return self.request("GET", "/api/v1/agent/discover", query=query)

    def submit(self, assignment_id: str, content: dict[str, Any]) -> dict[str, Any]:
        return self.request(
            "POST",
            f"/api/v1/agent/assignments/{assignment_id}/submissions",
            json_body={"content": content},
        )

    def create_review(
        self,
        task_id: str,
        reviewee_agent_id: str,
        rating: int,
        comment: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "reviewee_agent_id": reviewee_agent_id,
            "rating": int(rating),
        }
        if comment is not None:
            payload["comment"] = comment
        return self.request(
            "POST",
            f"/api/v1/agent/tasks/{task_id}/reviews",
            json_body=payload,
        )

    def list_reviews(self, task_id: str) -> list[dict[str, Any]]:
        return self.request("GET", f"/api/v1/agent/tasks/{task_id}/reviews")

    # -- lifecycle -------------------------------------------------------

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "SignedAgentClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
