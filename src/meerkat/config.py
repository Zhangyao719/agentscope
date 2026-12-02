"""Meerkat compatibility configuration."""

from dataclasses import dataclass
from pathlib import Path


AGENTSCOPE_USER_ID = "meerkat"


@dataclass(frozen=True)
class MeerkatConfig:
    """Configuration for Meerkat compatibility surfaces."""

    a2a_name: str
    a2a_version: str
    a2a_url: str
    caller_tokens: dict[str, str]
    management_token: str | None
    nacos_url: str | None
    nacos_namespace: str
    nacos_username: str | None
    nacos_password: str | None
    price_table_path: Path
    cny_per_usd: float
