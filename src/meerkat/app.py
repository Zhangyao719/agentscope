"""Application compatibility wrapper."""

from fastapi import FastAPI

from meerkat.config import MeerkatConfig
from meerkat.surfaces.design_agent_compat.health import install_health


def create_meerkat_app(agent_app: FastAPI, config: MeerkatConfig) -> FastAPI:
    """Install compatibility surfaces on an existing AgentScope app."""
    install_health(agent_app, config)
    return agent_app
