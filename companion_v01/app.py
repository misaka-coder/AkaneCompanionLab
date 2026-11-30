"""FastAPI launch entry; the Host owns application assembly and lifecycle."""

from .host.application import app

__all__ = ["app"]
