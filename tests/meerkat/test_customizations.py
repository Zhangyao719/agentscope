# -*- coding: utf-8 -*-
"""Design-agent compatible customizations HTTP contract."""

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
import json

from meerkat import MeerkatConfig, create_meerkat_app
from meerkat.config import AGENTSCOPE_USER_ID
from meerkat.surfaces.design_agent_compat import customizations

MANAGEMENT = {"Authorization": "Bearer management-token"}
MAX_SKILL_ZIP_BYTES = 64 * 1024 * 1024
ENCRYPTED_SKILL_ZIP = Path(__file__).with_name("encrypted_skill.zip")


def _config(
    tmp_path: Path,
    *,
    management_token: str | None = "management-token",
) -> MeerkatConfig:
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={},
        management_token=management_token,
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=tmp_path / "prices.toml",
        cny_per_usd=6.0,
    )


class _CredentialStorage:
    def __init__(self) -> None:
        self.credentials = {}

    async def upsert_credential(self, user_id: str, credential_data):
        self.credentials[
            (user_id, credential_data.id)
        ] = credential_data.model_dump(mode="json")
        return credential_data.id


class _SlowCredentialStorage(_CredentialStorage):
    def __init__(self) -> None:
        super().__init__()
        self.events = []

    async def upsert_credential(self, user_id: str, credential_data):
        await asyncio.sleep(0)
        self.events.append(
            ("credential", credential_data.api_key.get_secret_value()),
        )
        return await super().upsert_credential(user_id, credential_data)


def _make_app(
    config: MeerkatConfig,
    storage: _CredentialStorage,
) -> FastAPI:
    app = FastAPI()
    app.state.storage = storage
    create_meerkat_app(app, config)
    return app


def _client(
    config: MeerkatConfig,
    storage: _CredentialStorage | None = None,
) -> TestClient:
    storage = storage or _CredentialStorage()
    return TestClient(_make_app(config, storage))


def _skill_zip(files: dict[str, bytes]) -> tuple[str, BytesIO, str]:
    archive = BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        for filename, content in files.items():
            zip_file.writestr(filename, content)
    archive.seek(0)
    return "skill.zip", archive, "application/zip"


def _skill_md(name: str = "my-skill", description: str = "Does work") -> bytes:
    return (
        f"---\nname: {name}\ndescription: {description}\n---\n" "# Skill\n"
    ).encode("utf-8")


def test_customizations_survive_new_app_instance(tmp_path: Path):
    config = _config(tmp_path)
    storage = _CredentialStorage()
    first = _client(config, storage)
    first.put(
        "/api/customizations/model",
        json={
            "model": "qwen-plus",
            "base_url": "https://api.example.com",
            "api_key": "secret-api-key",
        },
        headers=MANAGEMENT,
    )
    first.put(
        "/api/customizations/prompt",
        json={"text": "Answer carefully."},
        headers=MANAGEMENT,
    )
    first.put(
        "/api/customizations/skills/my-skill",
        files={"file": _skill_zip({"SKILL.md": _skill_md()})},
        headers=MANAGEMENT,
    )
    first.put(
        "/api/customizations/mcp",
        json={"text": "[mcp]\nenabled = true\n"},
        headers=MANAGEMENT,
    )

    second = _client(config, storage)
    response = second.get("/api/customizations", headers=MANAGEMENT)

    assert response.status_code == 200
    assert response.json() == {
        "restart_required": False,
        "prompt": "Answer carefully.",
        "mcp": "[mcp]\nenabled = true\n",
        "skills": [
            {"name": "my-skill", "description": "Does work", "editable": True},
        ],
        "model": {"model": "qwen-plus", "base_url": "https://api.example.com"},
    }
    model_file = tmp_path / "customizations" / "model.json"
    assert "secret-api-key" not in model_file.read_text(encoding="utf-8")
    assert "secret-api-key" not in json.dumps(
        list(storage.credentials.values()),
    )
    assert list(storage.credentials) == [
        (AGENTSCOPE_USER_ID, "meerkat-model"),
    ]
    assert (tmp_path / "customizations" / "skills" / "my-skill.zip").is_file()


def test_get_customizations_returns_exact_shape(tmp_path: Path):
    client = _client(_config(tmp_path))

    response = client.get("/api/customizations", headers=MANAGEMENT)
    unauthenticated = client.get("/api/customizations")
    admin = client.get("/admin/customizations", headers=MANAGEMENT)
    admin_without_token = client.get("/admin/customizations")

    assert response.status_code == 200
    assert response.json() == {
        "restart_required": False,
        "prompt": "",
        "mcp": "",
        "skills": [],
        "model": {"model": "", "base_url": None},
    }
    assert unauthenticated.status_code == 200
    assert unauthenticated.json() == response.json()
    assert admin.status_code == 200
    assert admin_without_token.status_code == 401


def test_put_model_does_not_echo_api_key(tmp_path: Path):
    client = _client(_config(tmp_path))

    response = client.put(
        "/api/customizations/model",
        json={
            "model": "qwen-plus",
            "base_url": "https://api.example.com",
            "api_key": "secret-api-key",
        },
        headers=MANAGEMENT,
    )

    assert response.status_code == 200
    assert response.json() == {"restart_required": True}
    assert "secret-api-key" not in response.text
    status = client.get("/api/customizations", headers=MANAGEMENT)
    assert status.status_code == 200
    assert status.json()["model"] == {
        "model": "qwen-plus",
        "base_url": "https://api.example.com",
    }
    assert "secret-api-key" not in status.text


def test_put_model_serializes_credential_and_file_writes(
    tmp_path: Path,
    monkeypatch,
):
    storage = _SlowCredentialStorage()
    app = _make_app(_config(tmp_path), storage)

    def record_write(path, content: bytes) -> None:
        storage.events.append(("write", json.loads(content)["model"]))

    monkeypatch.setattr(customizations, "_write", record_write)

    async def run() -> None:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            responses = await asyncio.gather(
                *[
                    client.put(
                        "/api/customizations/model",
                        json={
                            "model": model,
                            "api_key": f"key-{model}",
                        },
                        headers=MANAGEMENT,
                    )
                    for model in ("first", "second")
                ],
            )
        assert [response.status_code for response in responses] == [200, 200]

    asyncio.run(run())
    events = storage.events
    assert events in (
        [
            ("credential", "key-first"),
            ("write", "first"),
            ("credential", "key-second"),
            ("write", "second"),
        ],
        [
            ("credential", "key-second"),
            ("write", "second"),
            ("credential", "key-first"),
            ("write", "first"),
        ],
    )


def test_put_prompt_returns_restart_required(tmp_path: Path):
    client = _client(_config(tmp_path))

    response = client.put(
        "/api/customizations/prompt",
        json={"text": "Answer carefully."},
        headers=MANAGEMENT,
    )
    too_long = client.put(
        "/api/customizations/prompt",
        json={"text": "x" * 1_048_577},
        headers=MANAGEMENT,
    )

    assert response.status_code == 200
    assert response.json() == {"restart_required": True}
    assert too_long.status_code == 422


@pytest.mark.parametrize(
    ("name", "files"),
    [
        ("my-skill", {"other.md": _skill_md()}),
        ("my-skill", {"SKILL.md": _skill_md(name="wrong-skill")}),
        ("my-skill", {"SKILL.md": _skill_md(description="")}),
        ("My Skill", {"SKILL.md": _skill_md()}),
        ("a" * 65, {"SKILL.md": _skill_md(name="a" * 65)}),
        (
            "my-skill",
            {"SKILL.md": _skill_md(description="x" * 1025)},
        ),
    ],
)
def test_put_skill_rejects_invalid_zip(
    tmp_path: Path,
    name: str,
    files: dict[str, bytes],
):
    client = _client(_config(tmp_path))

    response = client.put(
        f"/api/customizations/skills/{name}",
        files={"file": _skill_zip(files)},
        headers=MANAGEMENT,
    )

    assert response.status_code == 422


def test_put_skill_enforces_size_and_file_count_limits(tmp_path: Path):
    client = _client(_config(tmp_path))
    too_large = (
        "skill.zip",
        BytesIO(b"x" * (MAX_SKILL_ZIP_BYTES + 1)),
        "application/zip",
    )
    too_many_files = {f"file-{number}.txt": b"x" for number in range(513)}

    oversized = client.put(
        "/api/customizations/skills/my-skill",
        files={"file": too_large},
        headers=MANAGEMENT,
    )
    too_many = client.put(
        "/api/customizations/skills/my-skill",
        files={"file": _skill_zip(too_many_files)},
        headers=MANAGEMENT,
    )

    assert oversized.status_code == 413
    assert too_many.status_code == 422


def test_put_skill_accepts_nested_md_and_rejects_broken_frontmatter(
    tmp_path: Path,
):
    client = _client(_config(tmp_path))
    valid = client.put(
        "/api/customizations/skills/my-skill",
        files={"file": _skill_zip({"my-skill/SKILL.md": _skill_md()})},
        headers=MANAGEMENT,
    )
    broken = client.put(
        "/api/customizations/skills/my-skill",
        files={
            "file": _skill_zip(
                {"SKILL.md": b"---\nname: [broken\n---\n# Skill\n"},
            ),
        },
        headers=MANAGEMENT,
    )
    non_mapping = client.put(
        "/api/customizations/skills/my-skill",
        files={
            "file": _skill_zip(
                {"SKILL.md": b"---\n- broken\n---\n# Skill\n"},
            ),
        },
        headers=MANAGEMENT,
    )

    assert valid.status_code == 200
    assert valid.json() == {"restart_required": True}
    assert broken.status_code == 422
    assert non_mapping.status_code == 422


def test_put_skill_rejects_encrypted_skill_md_without_state_change(
    tmp_path: Path,
):
    client = _client(_config(tmp_path))
    with ZipFile(ENCRYPTED_SKILL_ZIP) as archive:
        assert archive.getinfo("SKILL.md").flag_bits & 1

    before = client.get("/api/customizations", headers=MANAGEMENT)
    response = client.put(
        "/api/customizations/skills/my-skill",
        files={
            "file": (
                "skill.zip",
                ENCRYPTED_SKILL_ZIP.read_bytes(),
                "application/zip",
            ),
        },
        headers=MANAGEMENT,
    )
    after = client.get("/api/customizations", headers=MANAGEMENT)

    assert response.status_code == 422
    assert before.status_code == 200
    assert after.status_code == 200
    assert after.json()["skills"] == before.json()["skills"] == []


def test_put_mcp_rejects_invalid_toml(tmp_path: Path):
    client = _client(_config(tmp_path))

    response = client.put(
        "/api/customizations/mcp",
        json={"text": "[invalid"},
        headers=MANAGEMENT,
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "text",
    [
        '[servers.remote]\ntransport = "ftp"\nurl = "https://example.com"\n',
        '[servers.remote]\ntransport = "http"\n',
        '[servers.remote]\ntransport = "stdio"\ncommand = "python"\n',
        (
            '[servers.remote]\ntransport = "http"\n'
            'url = "https://example.com"\ntimeout = 0\n'
        ),
    ],
)
def test_put_mcp_rejects_invalid_semantics(
    tmp_path: Path,
    text: str,
):
    client = _client(_config(tmp_path))

    response = client.put(
        "/api/customizations/mcp",
        json={"text": text},
        headers=MANAGEMENT,
    )

    assert response.status_code == 422
    assert not (tmp_path / "customizations" / "mcp.toml").exists()


def test_admin_customizations_is_open_when_token_unset(tmp_path: Path):
    client = _client(_config(tmp_path, management_token=None))

    admin = client.get("/admin/customizations")
    api = client.get("/api/customizations")
    paths = client.get("/openapi.json").json()["paths"]
    customization_paths = {
        "",
        "/model",
        "/prompt",
        "/skills/{name}",
        "/mcp",
    }
    admin_paths = {
        path.removeprefix("/admin/customizations")
        for path in paths
        if path.startswith("/admin/customizations")
    }
    api_paths = {
        path.removeprefix("/api/customizations")
        for path in paths
        if path.startswith("/api/customizations")
    }

    assert admin.status_code == 200
    assert api.status_code == 200
    assert admin_paths == customization_paths
    assert api_paths == customization_paths


def test_all_write_operations_return_restart_required(tmp_path: Path):
    client = _client(_config(tmp_path))
    valid_skill = _skill_zip({"SKILL.md": _skill_md()})

    responses = [
        client.put(
            "/api/customizations/model",
            json={"model": "qwen-plus", "api_key": "secret-api-key"},
            headers=MANAGEMENT,
        ),
        client.delete("/api/customizations/prompt", headers=MANAGEMENT),
        client.put(
            "/api/customizations/skills/my-skill",
            files={"file": valid_skill},
            headers=MANAGEMENT,
        ),
        client.delete(
            "/api/customizations/skills/my-skill",
            headers=MANAGEMENT,
        ),
        client.put(
            "/api/customizations/mcp",
            json={"text": "[mcp]\nenabled = true\n"},
            headers=MANAGEMENT,
        ),
        client.delete("/api/customizations/mcp", headers=MANAGEMENT),
    ]

    assert [response.status_code for response in responses] == [200] * 6
    assert [response.json() for response in responses] == [
        {"restart_required": True},
    ] * 6
