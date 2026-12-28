"""Small operator-side HTTP helper for the demo seed and orchestrator.

Everything here uses the public operator API (bearer token). The demo never
opens the SQLite database and never calls server internals.
"""

from __future__ import annotations

from typing import Any


class DemoError(RuntimeError):
    """Raised when the demo cannot prove an expected invariant."""


class OperatorClient:
    """Operator HTTP calls against an httpx-compatible client.

    ``http`` may be an ``httpx.Client`` configured with ``base_url`` or a
    FastAPI ``TestClient`` in tests; both accept relative API paths.
    """

    def __init__(self, http: Any, admin_token: str) -> None:
        if not admin_token:
            raise ValueError("admin_token is required for operator calls")
        self._http = http
        self._admin_token = admin_token

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        headers = {"Authorization": f"Bearer {self._admin_token}"}
        response = self._http.request(
            method.upper(),
            path,
            headers=headers,
            json=json_body,
            params=params,
        )
        status_code = int(response.status_code)
        if status_code >= 400:
            code = "http_error"
            message = f"{method.upper()} {path} failed with status {status_code}."
            details: Any = None
            try:
                error = response.json().get("error")
                if isinstance(error, dict):
                    code = str(error.get("code") or code)
                    message = str(error.get("message") or message)
                    details = error.get("details")
            except Exception:  # noqa: BLE001 - keep fallback for non-JSON bodies
                message = response.text or message
            raise DemoError(f"{status_code} {code}: {message} (details={details!r})")
        try:
            return response.json()
        except Exception as exc:  # noqa: BLE001
            raise DemoError(
                f"{method.upper()} {path} returned non-JSON body (status {status_code})."
            ) from exc

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return self.request("GET", path, params=params)

    def post(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return self.request("POST", path, json_body=payload)
