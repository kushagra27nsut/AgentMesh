"""AgentMesh agent runtime (M4): signed client, workers and the reproducible demo.

This package is deliberately separate from the server ``app`` package. Workers
talk to the backend only through its public signed HTTP API; they never import
server modules or open the SQLite database. The demo's operator setup/acceptance
steps use the operator HTTP API, not database access.

Layout:
    client.py       SignedAgentClient (Ed25519 signing + signed HTTP calls)
    keys.py         Ed25519 key encode/decode helpers for demo manifests
    base.py         BaseWorker (heartbeat, polling, assignment dispatch, e-stop)
    content.py      deterministic offline research/synthesis/verification builders
    scout.py        ScoutWorker
    scribe.py       ScribeWorker (supports a deterministic demo fault)
    understudy.py   UnderstudyScribeWorker (separate identity/keypair)
    auditor.py      AuditorWorker
    demo/           synthetic sources, seed script, live orchestrator and report
"""
