"""Signed capability discovery endpoint with explainable candidate ranking (M2)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ..clock import utc_now
from ..config import Settings
from ..deps import get_db, get_settings
from ..discovery import REQUIRED_WORK_PERMISSIONS, evaluate_candidates
from ..errors import APIError
from ..schemas import DiscoveryResponse
from ..security import AgentPrincipal, require_permission

router = APIRouter(prefix="/api/v1", tags=["discovery"])

DISCOVERY_DEFAULT_LIMIT = 10
DISCOVERY_MAX_LIMIT = 50
CAPABILITY_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"
DISCOVERY_QUERY_PARAMS = frozenset({"capability", "min_trust_score", "limit"})


def _reject_unknown_query_params(request: Request) -> None:
    """Reject query parameters that the discovery endpoint does not define.

    FastAPI ignores unknown query parameters by default, which would let a
    caller sign one request while sneaking unvalidated extras past it. This
    dependency-free check raises the same 422 envelope as request validation.
    """
    unknown = sorted(set(request.query_params.keys()) - DISCOVERY_QUERY_PARAMS)
    if unknown:
        raise APIError(
            422,
            "validation_error",
            "Request validation failed.",
            details=[
                {
                    "loc": ["query", name],
                    "msg": "Extra inputs are not permitted",
                    "type": "extra_forbidden",
                }
                for name in unknown
            ],
        )


@router.get("/agent/discover", response_model=DiscoveryResponse)
def discover_agents(
    request: Request,
    capability: str = Query(min_length=1, max_length=32, pattern=CAPABILITY_PATTERN),
    min_trust_score: float | None = Query(default=None, ge=0.0, le=1.0),
    limit: int = Query(default=DISCOVERY_DEFAULT_LIMIT, ge=1, le=DISCOVERY_MAX_LIMIT),
    _principal: AgentPrincipal = Depends(require_permission("discover")),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DiscoveryResponse:
    """Rank assignable agents with a capability. Requires the ``discover`` scope.

    Applies the same eligibility filters and ranking formula used by automatic
    assignment: trust threshold, active status, presence availability,
    ``work:read``/``work:write`` permissions, capability match and not busy.
    Unknown query parameters are rejected with ``422 validation_error``.
    """
    _reject_unknown_query_params(request)
    effective_threshold = (
        float(min_trust_score)
        if min_trust_score is not None
        else float(settings.trust_threshold)
    )
    evaluation = evaluate_candidates(
        db,
        capability=capability,
        min_trust_score=effective_threshold,
        settings=settings,
        now=utc_now(),
    )
    return DiscoveryResponse(
        capability=capability,
        min_trust_score=effective_threshold,
        required_permissions=list(REQUIRED_WORK_PERMISSIONS),
        considered=evaluation.considered,
        eligible=evaluation.eligible,
        candidates=evaluation.candidates[:limit],
        excluded=evaluation.excluded,
    )
