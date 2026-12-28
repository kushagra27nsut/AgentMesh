"""M6 reproducible live-API attack demonstrations.

This package is deliberately separate from the server ``app`` package. Every
attack is executed against a running AgentMesh HTTP server through its public
operator and signed agent APIs. Nothing here imports server modules or opens
SQLite, and no attack simulates server behavior by mutating the database.

Modules:
    common.py        synthetic identities, HTTP/audit helpers and assertions
    impersonation.py invalid signature, identity/key mismatch, tampered request
    fake_reviews.py  ineligible/unauthorized/duplicate reviews and bounded trust
    bad_work.py      misleading submission, rejection, Understudy recovery
    orchestrator.py  embedded/attached live runner, report files and CLI

Entry point:
    python -m workers.attacks
"""

from __future__ import annotations

from .orchestrator import AttackError, main, run_attacks

__all__ = ["AttackError", "main", "run_attacks"]
