"""Entry point for ``python -m workers.attacks`` (live-API attack demos)."""

from __future__ import annotations

from .orchestrator import main

if __name__ == "__main__":
    raise SystemExit(main())
