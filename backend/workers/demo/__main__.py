"""Entry point for ``python -m workers.demo`` (live end-to-end demo)."""

from __future__ import annotations

from .orchestrator import main

if __name__ == "__main__":
    raise SystemExit(main())
