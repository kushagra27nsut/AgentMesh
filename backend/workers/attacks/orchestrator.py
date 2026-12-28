"""M6 reproducible live-API attack orchestrator and CLI.

Default one-command run (starts an isolated live Uvicorn server on a free local
port with a fresh SQLite database under ``attack_output/`` and stops it again)::

    .\\.venv\\Scripts\\python.exe -m workers.attacks

Attach mode against an already-running server with a fresh database::

    $env:AGENTMESH_ADMIN_TOKEN = "..."
    .\\.venv\\Scripts\\python.exe -m workers.attacks --base-url http://127.0.0.1:8000

The runner executes three suites over the public HTTP APIs only:

1. ``impersonation``   - invalid signature, registered attacker key claiming the
   victim id, and a valid request body tampered after signing.
2. ``fake_reviews``    - premature, self, outsider, missing-permission, payload
   injection, invalid-rating, duplicate, same-owner, and reciprocal review
   attempts plus bounded permitted trust movement.
3. ``bad_work``        - misleading signed synthesis, deterministic validator
   rejection, failed assignment, bounded outcome trust, and Understudy recovery.

No module in this package imports the server ``app`` package or opens SQLite.
Every owner/agent/task setup uses operator HTTP APIs; every agent action uses
real Ed25519-signed HTTP requests. ``AttackContext.operator`` is only used for
public operator evidence reads and fixture setup, matching the M4 demo pattern.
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from ..demo.operator import DemoError, OperatorClient
from ..demo.seed import ADMIN_TOKEN_ENV
from ..demo.sources import synthetic_documents, write_sources
from .bad_work import run_bad_work
from .common import AttackContext, AttackError
from .fake_reviews import run_fake_reviews
from .impersonation import run_impersonation

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUTPUT_DIR = REPO_ROOT / "attack_output"
EMBEDDED_DB_NAME = "agentmesh-attacks.db"
EMBEDDED_LOG_NAME = "server.log"
DEFAULT_STARTUP_TIMEOUT = 25.0

SUITE_ORDER: tuple[str, ...] = ("impersonation", "fake_reviews", "bad_work")
SUITE_RUNNERS: dict[str, Callable[[AttackContext], dict[str, Any]]] = {
    "impersonation": run_impersonation,
    "fake_reviews": run_fake_reviews,
    "bad_work": run_bad_work,
}
GENERATED_OUTPUT_FILES: tuple[str, ...] = (
    "sources.json",
    "impersonation.json",
    "fake_reviews.json",
    "bad_work.json",
    "attacks_report.json",
    "attacks_report.md",
)
KNOWN_LIMITATIONS: tuple[str, ...] = (
    "Authenticated domain-level review rejections (task_not_completed, "
    "self_review, reviewer_not_completed_participant, "
    "reviewee_not_completed_participant, review_already_exists) append a "
    "review.rejected audit entry with reviewer, reviewee, task, reason and "
    "timestamp and mutate no review/trust state. Requests rejected earlier by "
    "schema validation (422), unknown task/agent lookup (404), missing "
    "permission (auth.permission_denied) or failed signature (auth.failed) do "
    "not append review.rejected.",
    "The deterministic verified_brief validators check structure, exact source "
    "coverage, finding coverage, artifact references and hashes. They are not a "
    "semantic fact-checker: a well-formed, provenance-preserving narrative with "
    "misleading interpretation could pass. The bad-work attack uses a deterministic "
    "provenance defect (missing citation) that is reliably rejected.",
    "Reviews are bounded and anti-collusion discounted, but the operator controls "
    "registration and the MVP has no per-owner rate limit or Sybil-resistant "
    "identity proof. Multiple colluding owners could still exert a capped review "
    "influence (at most 0.25 away from the outcome score).",
    "Transport is local plain HTTP in embedded/attached demo modes; request "
    "signatures provide authentication and integrity, not confidentiality or "
    "protection against a compromised host or stolen private key.",
    "The attack harness requires a fresh database because it seeds deterministic "
    "synthetic keys/owners and asserts exact trust values; it refuses to run "
    "against a server that already contains owners, agents or tasks.",
    "Out of scope for M6: operator bearer-token brute force/rotation, DDoS/rate "
    "limiting, storage tampering with direct filesystem access, and frontend attacks.",
)


# ---------------------------------------------------------------------------
# Embedded live-server lifecycle
# ---------------------------------------------------------------------------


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


class AttackEmbeddedServer:
    def __init__(
        self,
        *,
        base_url: str,
        port: int,
        process: subprocess.Popen[bytes],
        log_handle: Any,
        log_path: Path,
        database_path: Path,
        admin_token: str,
    ) -> None:
        self.base_url = base_url
        self.port = port
        self.process = process
        self.log_handle = log_handle
        self.log_path = log_path
        self.database_path = database_path
        self.admin_token = admin_token


def _start_embedded_server(
    output_dir: Path,
    admin_token: str,
    *,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> AttackEmbeddedServer:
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
            raise AttackError(
                f"embedded attack server exited with code {process.returncode} before becoming "
                f"healthy; log tail:\n{_tail_text(log_path)}"
            )
        try:
            response = httpx.get(f"{base_url}/api/v1/health", timeout=0.5)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return AttackEmbeddedServer(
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
    raise AttackError(
        f"embedded attack server did not become healthy within {startup_timeout:.1f}s "
        f"({last_error}); log tail:\n{_tail_text(log_path)}"
    )


def _stop_embedded_server(server: AttackEmbeddedServer) -> None:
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
# Report helpers
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _suite_cases(suite: dict[str, Any]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    if isinstance(suite.get("attacks"), list):
        cases.extend(item for item in suite["attacks"] if isinstance(item, dict))
    if isinstance(suite.get("attack"), dict):
        cases.append(suite["attack"])
    return cases


def _summarize_report(suites: list[dict[str, Any]]) -> dict[str, Any]:
    case_total = 0
    case_passed = 0
    suite_check_total = 0
    suite_check_passed = 0
    failed_checks: list[dict[str, Any]] = []
    for suite in suites:
        for case in _suite_cases(suite):
            case_total += 1
            if case.get("passed"):
                case_passed += 1
            for check in case.get("checks", []):
                if not check.get("passed"):
                    failed_checks.append(
                        {
                            "suite": suite["id"],
                            "case": case.get("id"),
                            "name": check.get("name"),
                            "detail": check.get("detail"),
                        }
                    )
        for check in suite.get("checks", []):
            suite_check_total += 1
            if check.get("passed"):
                suite_check_passed += 1
            if not check.get("passed"):
                failed_checks.append(
                    {
                        "suite": suite["id"],
                        "case": None,
                        "name": check.get("name"),
                        "detail": check.get("detail"),
                    }
                )
    # bad_work reuses the same list for its single case and suite checks; make
    # the failure list unique while keeping counts transparent in the report.
    seen: set[tuple[Any, Any, Any]] = set()
    unique_failures: list[dict[str, Any]] = []
    for item in failed_checks:
        key = (item["suite"], item["name"], item["detail"])
        if key in seen:
            continue
        seen.add(key)
        unique_failures.append(item)
    suites_passed = sum(1 for suite in suites if suite.get("passed"))
    return {
        "passed": bool(suites) and suites_passed == len(suites) and not unique_failures,
        "suites_total": len(suites),
        "suites_passed": suites_passed,
        "cases_total": case_total,
        "cases_passed": case_passed,
        "suite_checks_total": suite_check_total,
        "suite_checks_passed": suite_check_passed,
        "failed_checks": unique_failures,
    }


def _render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines: list[str] = []
    lines.append("# AgentMesh M6 live-API attack demonstrations")
    lines.append("")
    lines.append(
        f"**Overall result: {'PASS' if summary['passed'] else 'FAIL'}** - "
        f"{summary['suites_passed']}/{summary['suites_total']} suites, "
        f"{summary['cases_passed']}/{summary['cases_total']} attack/permitted-review cases, "
        f"{summary['suite_checks_passed']}/{summary['suite_checks_total']} suite checks."
    )
    lines.append("")
    lines.append(f"- Generated: `{report['generated_at']}`")
    lines.append(
        f"- Server: `{report['server']['mode']}` at `{report['server']['base_url']}`"
    )
    if report["server"].get("database"):
        lines.append(f"- Database: `{report['server']['database']}`")
    lines.append(
        "- Execution rule: all mutations and attacks use public operator or "
        "Ed25519-signed agent HTTP APIs; no direct database mutation or server import."
    )
    lines.append("")

    if summary["failed_checks"]:
        lines.append("## Failed checks")
        lines.append("")
        for item in summary["failed_checks"]:
            where = f"{item['suite']}/{item['case']}" if item["case"] else item["suite"]
            lines.append(f"- **FAIL** `{where}` `{item['name']}`: {item['detail']}")
        lines.append("")

    for suite in report["suites"]:
        lines.append(f"## {suite['title']} (`{suite['id']}`)")
        lines.append("")
        lines.append(f"**Status: {'PASS' if suite['passed'] else 'FAIL'}**")
        lines.append("")
        lines.append(suite["description"])
        lines.append("")
        setup = suite.get("setup", {})
        if setup.get("task_id"):
            lines.append(
                f"- Synthetic task: `{setup['task_id']}` "
                f"status `{setup.get('task_status')}`"
            )
        if setup.get("agents"):
            lines.append(
                "- Synthetic agents: "
                + ", ".join(
                    f"{a['slug']} (`{a['agent_id'][:8]}...`, trust {a['bootstrap_trust_score']})"
                    for a in setup["agents"]
                )
            )
        lines.append("")

        for case in _suite_cases(suite):
            lines.append(
                f"### {'PASS' if case.get('passed') else 'FAIL'} - {case.get('title')} "
                f"(`{case.get('id')}`)"
            )
            lines.append("")
            if case.get("description"):
                lines.append(case["description"])
                lines.append("")
            observed = case.get("observed_response", {})
            if isinstance(observed, dict) and "status" in observed:
                error = observed.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                body = observed.get("body")
                if isinstance(body, dict) and "accepted" in body:
                    lines.append(
                        f"- Observed: HTTP `{observed['status']}`, accepted=`{body.get('accepted')}`, "
                        f"assignment_status=`{body.get('assignment_status')}`, "
                        f"error_code=`{code}`"
                    )
                elif body is not None and code is None:
                    lines.append(
                        f"- Observed: HTTP `{observed['status']}`, accepted response "
                        f"`{body.get('id', body.get('review_id', 'ok'))}`"
                    )
                else:
                    lines.append(
                        f"- Observed: HTTP `{observed['status']}`, error_code=`{code}`"
                    )
            audit = case.get("audit", {})
            if isinstance(audit, dict) and "actions" in audit:
                lines.append(f"- Audit actions during attempt: `{audit['actions']}`")
            if "state_changed" in case:
                lines.append(f"- Protected state changed: `{case['state_changed']}`")
            if "trust_changes" in case:
                for agent_id, change in case["trust_changes"].items():
                    lines.append(
                        f"- Trust `{agent_id[:8]}...`: `{change['before']}` -> `{change['after']}`"
                    )
            if case.get("checks"):
                lines.append("")
                for check in case["checks"]:
                    marker = "PASS" if check["passed"] else "FAIL"
                    lines.append(
                        f"  - **{marker}** `{check['name']}`: {check['detail']}"
                    )
            lines.append("")

        suite_level_checks = suite.get("checks", [])
        if suite_level_checks and suite["id"] == "bad_work":
            lines.append("### Suite checks")
            lines.append("")
            for check in suite_level_checks:
                marker = "PASS" if check["passed"] else "FAIL"
                lines.append(f"- **{marker}** `{check['name']}`: {check['detail']}")
            lines.append("")
        elif suite_level_checks:
            lines.append("### Suite checks")
            lines.append("")
            for check in suite_level_checks:
                marker = "PASS" if check["passed"] else "FAIL"
                lines.append(f"- **{marker}** `{check['name']}`: {check['detail']}")
            lines.append("")

        audit_evidence = suite.get("audit_evidence", {})
        verify = audit_evidence.get("verify", {}) if isinstance(audit_evidence, dict) else {}
        if verify:
            lines.append(
                f"- Audit chain: `valid={verify.get('valid')}`, "
                f"`checked={verify.get('checked')}`"
            )
            lines.append("")

    lines.append("## Known limitations")
    lines.append("")
    for limitation in report.get("known_limitations", []):
        lines.append(f"- {limitation}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Flow
# ---------------------------------------------------------------------------


def _ensure_fresh_server(operator: OperatorClient) -> None:
    status = operator.get("/api/v1/system/status")
    if status.get("estop_active"):
        raise AttackError(
            "attacks require an inactive emergency stop; resume e-stop before running"
        )
    owners = operator.get("/api/v1/owners")
    agents = operator.get("/api/v1/agents")
    tasks = operator.get("/api/v1/tasks")
    if owners or agents or tasks:
        raise AttackError(
            "attacks require a fresh database: found existing "
            f"{len(owners)} owner(s), {len(agents)} agent(s), {len(tasks)} task(s)"
        )


def _suspend_suite_agents(operator: OperatorClient, ctx: AttackContext) -> None:
    """Isolate later suites by suspending this suite's synthetic agents.

    This is an ordinary operator PATCH through the public API. It prevents
    earlier suites' online agents from competing in later suites' discovery and
    auto-assignment ranking on a shared embedded server.
    """
    for agent in ctx.agents.values():
        operator.request(
            "PATCH",
            f"/api/v1/agents/{agent.agent_id}",
            json_body={"status": "suspended"},
        )


def run_attacks_flow(
    *,
    base_url: str,
    admin_token: str,
    output_dir: str | Path,
    http_client: Any | None = None,
    suite_ids: Sequence[str] | None = None,
    server_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the selected suites against a live server or injected TestClient."""
    resolved_base_url = base_url.rstrip("/")
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)

    selected = list(SUITE_ORDER) if not suite_ids else list(suite_ids)
    unknown = sorted(set(selected) - set(SUITE_ORDER))
    if unknown:
        raise AttackError(f"unknown attack suite(s): {unknown}")
    run_order = [suite_id for suite_id in SUITE_ORDER if suite_id in selected]
    if not run_order:
        raise AttackError("at least one attack suite must be selected")

    owns_http = http_client is None
    http = http_client or httpx.Client(base_url=resolved_base_url, timeout=15.0)
    try:
        operator = OperatorClient(http, admin_token)
        _ensure_fresh_server(operator)
        sources_path = write_sources(directory, synthetic_documents())
        base_meta = dict(server_meta or {"mode": "attached", "base_url": resolved_base_url})
        base_meta.setdefault("base_url", resolved_base_url)

        suites: list[dict[str, Any]] = []
        for index, suite_id in enumerate(run_order):
            ctx = AttackContext(
                suite=suite_id,
                base_url=resolved_base_url,
                admin_token=admin_token,
                http=http,
                output_dir=directory,
                sources_path=sources_path,
                operator=operator,
            )
            suite_report = SUITE_RUNNERS[suite_id](ctx)
            suite_report["execution_order"] = index + 1
            suites.append(suite_report)
            _write_json(directory / f"{suite_id}.json", suite_report)
            if index < len(run_order) - 1:
                _suspend_suite_agents(operator, ctx)

        final_verify = operator.get("/api/v1/audit/verify")
        summary = _summarize_report(suites)
        report: dict[str, Any] = {
            "attacks": "agentmesh-m6-live-api-attacks",
            "generated_at": _utc_now_iso(),
            "server": base_meta,
            "sources_path": str(sources_path),
            "source_ids": [document.source_id for document in synthetic_documents()],
            "suite_order": run_order,
            "suites": suites,
            "summary": summary,
            "final_audit_verify": final_verify,
            "known_limitations": list(KNOWN_LIMITATIONS),
        }
        _write_json(directory / "attacks_report.json", report)
        (directory / "attacks_report.md").write_text(
            _render_markdown(report), encoding="utf-8"
        )
        return report
    finally:
        if owns_http:
            http.close()


def run_attacks(
    *,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    base_url: str | None = None,
    admin_token: str | None = None,
    http_client_factory: Callable[[], Any] | None = None,
    suite_ids: Sequence[str] | None = None,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> dict[str, Any]:
    """Entry point used by the CLI and tests.

    Without ``base_url``/``http_client_factory`` a fresh embedded live Uvicorn
    server is started on a free local port with ``attack_output/agentmesh-attacks.db``
    and stopped after the run. With ``base_url`` the orchestrator attaches to a
    server that must already be running on a fresh database and requires
    ``AGENTMESH_ADMIN_TOKEN``. ``http_client_factory`` is for tests.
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
            return run_attacks_flow(
                base_url=server.base_url,
                admin_token=token,
                output_dir=directory,
                suite_ids=suite_ids,
                server_meta={
                    "mode": "embedded",
                    "base_url": server.base_url,
                    "database": str(server.database_path),
                    "server_log": str(server.log_path),
                    "isolation": (
                        "Each suite suspends its synthetic agents via operator PATCH "
                        "before the next suite starts."
                    ),
                },
            )
        finally:
            _stop_embedded_server(server)

    if http_client_factory is None:
        if not base_url:
            raise AttackError("base_url is required when attaching to an existing server")
        token = admin_token or os.environ.get(ADMIN_TOKEN_ENV, "").strip()
        if not token:
            raise AttackError(
                f"attaching to {base_url} requires the operator token in {ADMIN_TOKEN_ENV}"
            )
        _clean_output_dir(directory, include_database=False)
        return run_attacks_flow(
            base_url=base_url,
            admin_token=token,
            output_dir=directory,
            suite_ids=suite_ids,
            server_meta={
                "mode": "attached",
                "base_url": base_url.rstrip("/"),
                "isolation": (
                    "Each suite suspends its synthetic agents via operator PATCH "
                    "before the next suite starts."
                ),
            },
        )

    resolved_base_url = (base_url or "http://testserver").rstrip("/")
    _clean_output_dir(directory, include_database=False)
    http = http_client_factory()
    return run_attacks_flow(
        base_url=resolved_base_url,
        admin_token=admin_token or "",
        output_dir=directory,
        http_client=http,
        suite_ids=suite_ids,
        server_meta={
            "mode": "test-client",
            "base_url": resolved_base_url,
            "isolation": (
                "Each suite suspends its synthetic agents via operator PATCH "
                "before the next suite starts."
            ),
        },
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m workers.attacks",
        description=(
            "Run reproducible M6 live-API attack demonstrations (impersonation, "
            "fake reviews, bad work) with explicit PASS/FAIL checks. Starts an "
            "isolated live server on a fresh SQLite DB by default."
        ),
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory for attack evidence and reports (default: %(default)s).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=(
            "Attach to an existing server with a fresh database instead of starting "
            f"one. Requires {ADMIN_TOKEN_ENV} in the environment."
        ),
    )
    parser.add_argument(
        "--suite",
        action="append",
        choices=list(SUITE_ORDER),
        help=(
            "Run only this suite (repeatable). Default: all suites in fixed order "
            f"{list(SUITE_ORDER)}."
        ),
    )
    return parser


def _print_summary(report: dict[str, Any], output_dir: str | Path) -> None:
    directory = Path(output_dir)
    summary = report["summary"]
    print("AgentMesh M6 live-API attack demonstrations complete")
    print(
        f"  overall: {'PASS' if summary['passed'] else 'FAIL'} - "
        f"{summary['suites_passed']}/{summary['suites_total']} suites, "
        f"{summary['cases_passed']}/{summary['cases_total']} cases, "
        f"{summary['suite_checks_passed']}/{summary['suite_checks_total']} suite checks"
    )
    server_line = f"  server: {report['server']['mode']} at {report['server']['base_url']}"
    if report["server"]["mode"] == "embedded":
        server_line += " (stopped)"
    print(server_line)
    for suite in report["suites"]:
        cases = _suite_cases(suite)
        passed_cases = sum(1 for case in cases if case.get("passed"))
        print(
            f"  suite {suite['id']:<13} {'PASS' if suite['passed'] else 'FAIL'} "
            f"cases={passed_cases}/{len(cases)} "
            f"checks={sum(1 for c in suite['checks'] if c['passed'])}/{len(suite['checks'])}"
        )
        setup = suite.get("setup", {})
        if setup.get("task_id"):
            print(
                f"    task={setup['task_id']} status={setup.get('task_status')} "
                f"agents={len(setup.get('agents', []))}"
            )
        if suite["id"] == "bad_work":
            attack = suite["attack"]
            observed = attack["observed_response"]
            body = observed.get("body", {})
            artifact = body.get("artifact", {})
            validation = body.get("validation", {})
            rematch = body.get("rematch", {})
            print(
                f"    rejected: HTTP {observed['status']} accepted={body.get('accepted')} "
                f"assignment_status={body.get('assignment_status')} "
                f"errors={validation.get('errors')} reason={body.get('rejection_reason')}"
            )
            print(
                f"    rematch: attempted={rematch.get('attempted')} feasible={rematch.get('feasible')} "
                f"roles={[(a.get('role'), a.get('is_understudy')) for a in rematch.get('assignments', [])]}"
            )
        elif suite["id"] == "fake_reviews":
            final_target = suite.get("final_trust", {}).get("target", {})
            print(
                f"    final target trust={final_target.get('trust_score')} "
                f"reviews={len(suite.get('state_evidence', {}).get('reviews', []))}"
            )
        elif suite["id"] == "impersonation":
            print(
                "    rejected attempts: "
                + ", ".join(
                    f"{attack['id']}=HTTP {attack['observed_response']['status']}"
                    for attack in suite.get("attacks", [])
                )
            )
    verify = report.get("final_audit_verify", {})
    print(
        f"  audit chain: valid={verify.get('valid')} checked={verify.get('checked')}"
    )
    for item in summary["failed_checks"]:
        where = f"{item['suite']}/{item['case']}" if item["case"] else item["suite"]
        print(f"  FAIL {where} {item['name']}: {item['detail']}")
    print(f"  report JSON: {directory / 'attacks_report.json'}")
    print(f"  report MD:   {directory / 'attacks_report.md'}")
    if report["server"].get("server_log"):
        print(f"  server log:  {report['server']['server_log']}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    output_dir = Path(args.output_dir).resolve()
    try:
        report = run_attacks(
            output_dir=output_dir,
            base_url=args.base_url,
            suite_ids=args.suite,
        )
    except (AttackError, DemoError, httpx.HTTPError) as exc:
        print(f"attacks failed: {exc}", file=sys.stderr)
        log_path = output_dir / EMBEDDED_LOG_NAME
        if log_path.exists() and "log tail" not in str(exc):
            tail = _tail_text(log_path)
            if tail.strip():
                print(f"server log tail ({log_path}):\n{tail}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"attacks failed: {exc}", file=sys.stderr)
        return 1
    _print_summary(report, output_dir)
    return 0 if report["summary"]["passed"] else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
