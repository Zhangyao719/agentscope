# -*- coding: utf-8 -*-
"""Start AgentScope with the Meerkat design-agent compatibility surface."""

import os

import uvicorn

from main import app as agent_app
from meerkat import create_meerkat_app, meerkat_config_from_env

app = create_meerkat_app(agent_app, meerkat_config_from_env())


if __name__ == "__main__":
    uvicorn.run(
        app,
        host=os.getenv("MEERKAT_HOST", "0.0.0.0"),
        port=int(os.getenv("MEERKAT_PORT", "8766")),
        reload=False,
    )
