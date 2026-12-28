"""Reproducible M4 demo: synthetic sources, seed script and live orchestrator.

Modules:
    sources.py       deterministic synthetic source corpus (no network inputs)
    operator.py      tiny operator HTTP client + shared demo errors
    seed.py          registers owners/agents and heartbeats them via real APIs
    orchestrator.py  starts a live server (or attaches), runs workers, accepts,
                     reviews, verifies and writes the final verified brief
    report.py        renders the audit-friendly Markdown brief

Entry points:
    python -m workers.demo.seed   # seed a fresh server, write sources + manifest
    python -m workers.demo        # one-command live end-to-end demo
"""
