"""Base worker loop: heartbeat, emergency-stop awareness, polling and dispatch.

A worker is bound to one registered agent identity (its own Ed25519 key). Every
network call goes through :class:`workers.client.SignedAgentClient`; the worker
never touches the database or operator token.

One ``tick`` is:

1. Send a signed heartbeat and read ``estop_active``.
   - If the emergency-stop flag is active, mark the worker stopped and return
     WITHOUT polling for assignments or submitting any work.
   - If any call fails with HTTP 423 / ``emergency_stop_active`` (the
     server-side e-stop guard), treat it the same way and stop.
2. Poll ``GET /api/v1/agent/tasks`` and keep this dashboard's active
   (``assigned``/``in_progress``) assignments for its own role on live tasks.
3. Handle each assignment through the role subclass (fetch accepted upstream
   artifacts, build deterministic content, sign and submit).

``run`` repeats ticks until the worker stops (emergency stop), reaches
``max_iterations``, or -- when requested by the caller -- a tick does no work.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .client import AgentAPIError, SignedAgentClient

ACTIVE_ASSIGNMENT_STATUSES: tuple[str, ...] = ("assigned", "in_progress")
INACTIVE_TASK_STATUSES: tuple[str, ...] = ("cancelled", "completed", "awaiting_acceptance")
SKIPPABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "assignment_not_active",
        "assignment_not_found",
        "task_cancelled",
        "previous_stage_incomplete",
    }
)


@dataclass
class TickOutcome:
    """Observable result of one worker loop iteration."""

    heartbeat: dict[str, Any] = field(default_factory=dict)
    polled: int = 0
    active_assignments: int = 0
    handled: list[dict[str, Any]] = field(default_factory=list)
    stopped: bool = False
    stop_reason: str | None = None

    @property
    def did_work(self) -> bool:
        return any(item.get("status") in ("accepted", "rejected") for item in self.handled)


class BaseWorker:
    """Common signed heartbeat/polling loop shared by all role workers."""

    role: str = ""

    def __init__(
        self,
        *,
        client: SignedAgentClient,
        name: str | None = None,
        next_capability: str | None = None,
    ) -> None:
        if not self.role:
            raise ValueError("BaseWorker subclasses must define a role")
        self.client = client
        self.name = name or client.agent_id
        self.next_capability = next_capability
        self.events: list[dict[str, Any]] = []
        self.discovery: dict[str, dict[str, Any]] = {}
        self._discovered_tasks: set[str] = set()
        self._waiting_seen: set[tuple[str, str, str]] = set()
        self.stopped = False
        self.stop_reason: str | None = None
        self.last_heartbeat: dict[str, Any] | None = None

    # -- event log -------------------------------------------------------

    def _record(self, event: str, **data: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "agent": self.name,
            "agent_id": self.client.agent_id,
            "role": self.role,
            "event": event,
            **data,
        }
        self.events.append(entry)
        return entry

    # -- heartbeat and discovery ----------------------------------------

    def heartbeat(self) -> dict[str, Any]:
        """Send one signed heartbeat and store the response."""
        response = self.client.heartbeat()
        self.last_heartbeat = response
        return response

    def discover_once(self, assignment: dict[str, Any]) -> dict[str, Any] | None:
        """Signed capability discovery for the next stage, once per task."""
        capability = self.next_capability
        if not capability:
            return None
        task_id = str(assignment["task_id"])
        if task_id in self._discovered_tasks:
            return self.discovery.get(task_id)
        result = self.client.discover(capability, limit=5)
        self._discovered_tasks.add(task_id)
        self.discovery[task_id] = result
        self._record(
            "discovery.completed",
            task_id=task_id,
            capability=capability,
            eligible=int(result.get("eligible", 0)),
            considered=int(result.get("considered", 0)),
            candidates=[
                {
                    "rank": candidate.get("rank"),
                    "agent_id": candidate.get("agent_id"),
                    "name": candidate.get("name"),
                    "score": candidate.get("score"),
                    "trust_score": candidate.get("trust_score"),
                }
                for candidate in result.get("candidates", [])
            ],
            excluded=[
                {
                    "agent_id": excluded.get("agent_id"),
                    "name": excluded.get("name"),
                    "reasons": list(excluded.get("exclusion_reasons", [])),
                }
                for excluded in result.get("excluded", [])
            ],
        )
        return result

    # -- assignment handling helpers ------------------------------------

    def handle_assignment(self, assignment: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def _waiting(
        self, assignment: dict[str, Any], reason: str, **detail: Any
    ) -> dict[str, Any]:
        task_id = str(assignment["task_id"])
        assignment_id = str(assignment["assignment_id"])
        key = (task_id, assignment_id, reason)
        if key not in self._waiting_seen:
            self._waiting_seen.add(key)
            self._record(
                "assignment.waiting",
                task_id=task_id,
                assignment_id=assignment_id,
                reason=reason,
                **detail,
            )
        return {
            "assignment_id": assignment_id,
            "task_id": task_id,
            "role": assignment.get("role", self.role),
            "status": "waiting",
            "reason": reason,
        }

    def _submit(self, assignment: dict[str, Any], content: dict[str, Any]) -> dict[str, Any]:
        """Submit content for an assignment and log the accept/reject outcome."""
        response = self.client.submit(str(assignment["assignment_id"]), content)
        artifact = response["artifact"]
        accepted = bool(response.get("accepted"))
        rematch = response.get("rematch") or {}
        details: dict[str, Any] = {
            "assignment_id": assignment["assignment_id"],
            "task_id": assignment["task_id"],
            "artifact_id": artifact.get("id"),
            "artifact_type": artifact.get("artifact_type"),
            "sha256": artifact.get("sha256"),
            "validator": artifact.get("validation", {}).get("validator"),
            "errors": list(artifact.get("validation", {}).get("errors", [])),
            "reason": artifact.get("rejection_reason"),
            "is_understudy": bool(assignment.get("is_understudy", False)),
            "task_status": response.get("task_status"),
            "rematch": rematch,
        }
        self._record("work.submitted" if accepted else "work.rejected", **details)
        return {
            **details,
            "role": assignment.get("role", self.role),
            "accepted": accepted,
            "status": "accepted" if accepted else "rejected",
        }

    # -- tick / loop -----------------------------------------------------

    def _mark_stopped(
        self, reason: str, *, heartbeat: dict[str, Any] | None = None
    ) -> TickOutcome:
        self.stopped = True
        self.stop_reason = reason
        hb = heartbeat if heartbeat is not None else (self.last_heartbeat or {})
        self._record(
            "worker.stopped",
            reason=reason,
            estop_active=bool(hb.get("estop_active", False)),
        )
        return TickOutcome(
            heartbeat=hb,
            stopped=True,
            stop_reason=reason,
        )

    def tick(self) -> TickOutcome:
        """Run one heartbeat -> e-stop check -> poll -> handle cycle."""
        if self.stopped:
            return TickOutcome(
                heartbeat=self.last_heartbeat or {},
                stopped=True,
                stop_reason=self.stop_reason,
            )

        try:
            heartbeat = self.heartbeat()
        except AgentAPIError as exc:
            if exc.is_estop:
                return self._mark_stopped("emergency_stop")
            raise

        if heartbeat.get("estop_active"):
            return self._mark_stopped("emergency_stop", heartbeat=heartbeat)

        try:
            assignments = self.client.list_my_tasks()
        except AgentAPIError as exc:
            if exc.is_estop:
                return self._mark_stopped("emergency_stop", heartbeat=heartbeat)
            raise

        active = [
            assignment
            for assignment in assignments
            if assignment.get("role") == self.role
            and assignment.get("assignment_status") in ACTIVE_ASSIGNMENT_STATUSES
            and assignment.get("task_status") not in INACTIVE_TASK_STATUSES
        ]

        handled: list[dict[str, Any]] = []
        for assignment in active:
            try:
                result = self.handle_assignment(assignment)
            except AgentAPIError as exc:
                if exc.is_estop:
                    outcome = self._mark_stopped("emergency_stop", heartbeat=heartbeat)
                    outcome.polled = len(assignments)
                    outcome.active_assignments = len(active)
                    outcome.handled = handled
                    return outcome
                if exc.code in SKIPPABLE_ERROR_CODES:
                    details = {
                        "assignment_id": assignment.get("assignment_id"),
                        "task_id": assignment.get("task_id"),
                        "role": assignment.get("role", self.role),
                        "status": "skipped",
                        "reason": exc.code,
                        "message": exc.message,
                    }
                    self._record(
                        "assignment.skipped",
                        task_id=assignment.get("task_id"),
                        assignment_id=assignment.get("assignment_id"),
                        reason=exc.code,
                        status_code=exc.status_code,
                    )
                    result = details
                else:
                    raise
            handled.append(result)

        return TickOutcome(
            heartbeat=heartbeat,
            polled=len(assignments),
            active_assignments=len(active),
            handled=handled,
        )

    def run(
        self,
        *,
        max_iterations: int | None = None,
        idle_sleep: float = 0.0,
        stop_when_idle: bool = False,
        sleep: Callable[[float], None] = time.sleep,
    ) -> list[TickOutcome]:
        """Run ticks until stopped, iteration limit reached or optionally idle.

        An active emergency-stop flag stops the loop on the first tick (the
        heartbeat is still sent so the server records fresh presence and the
        worker observes the flag); after stopping, the worker never resumes on
        its own -- a restarted process must observe ``estop_active == false``.
        """
        outcomes: list[TickOutcome] = []
        iterations = 0
        while not self.stopped:
            if max_iterations is not None and iterations >= max_iterations:
                break
            outcome = self.tick()
            outcomes.append(outcome)
            iterations += 1
            if outcome.stopped:
                break
            if stop_when_idle and not outcome.did_work:
                break
            if not outcome.did_work and idle_sleep > 0:
                sleep(idle_sleep)
        return outcomes
