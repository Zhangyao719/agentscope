"""Meerkat compatibility layer for AgentScope services."""

from .app import create_meerkat_app
from .config import MeerkatConfig

__all__ = ["MeerkatConfig", "create_meerkat_app"]
