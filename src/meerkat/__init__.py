# -*- coding: utf-8 -*-
"""Meerkat compatibility layer for AgentScope services."""

from .app import create_meerkat_app
from .config import MeerkatConfig, meerkat_config_from_env

__all__ = ["MeerkatConfig", "create_meerkat_app", "meerkat_config_from_env"]
