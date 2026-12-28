"""ASGI entry point for ``uvicorn app.asgi:app``.

Settings are read from environment variables when this module is imported, so
importing ``app.main.create_app`` in tests does not require any environment.
"""

from .main import create_app

app = create_app()
