# -*- coding: utf-8 -*-
"""Design-agent compatible customizations HTTP contract."""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile
import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
import json
import pytest

from agentscope.app.storage import AgentData, AgentRecord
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
        self.agents = {
            (AGENTSCOPE_USER_ID, "agent-1"): AgentRecord(
                user_id=AGENTSCOPE_USER_ID,
                id="agent-1",
                data=AgentData(
                    id="agent-1",
                    name="Agent",
                    system_prompt="",
                ),
            ),
        }

    async def list_agents(self, owner: str) -> list[AgentRecord]:
        return [
            agent
            for (user_id, _), agent in self.agents.items()
            if user_id == owner
        ]

    async def get_agent(
        self,
        user_id: str,
        agent_id: str,
    ) -> AgentRecord | None:
        return self.agents.get((user_id, agent_id))

    async def upsert_agent(
        self,
        user_id: str,
        agent_record: AgentRecord,
    ) -> str:
        self.agents[(user_id, agent_record.id)] = agent_record
        return agent_record.id

    async def upsert_credential(self, user_id: str, credential_data):
        self.credentials[(user_id, credential_data.id)] = (
            credential_data.model_dump(mode="json")
        )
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


class _FakeWorkspace:
    def __init__(self, skills: list[SimpleNamespace] | None = None) -> None:
        self.skills = list(skills or [])
        self.events: list[tuple] = []

    async def list_skills(self, *, agent_id: str) -> list[SimpleNamespace]:
        self.events.append(("list_skills", agent_id))
        return list(self.skills)

    async def remove_skill(
        self,
        name: str,
        *,
        agent_id: str,
    ) -> None:
        self.events.append(("remove_skill", name, agent_id))
        self.skills = [skill for skill in self.skills if skill.name != name]


class _FakeWorkspaceManager:
    def __init__(self, workspace: _FakeWorkspace) -> None:
        self.workspace = workspace
        self.events: list[tuple] = []

    async def get_workspace(
        self,
        user_id: str,
        agent_id: str,
        session_id: str,
    ) -> _FakeWorkspace:
        self.events.append(
            ("get_workspace", user_id, agent_id, session_id),
        )
        return self.workspace


class _FakeWorkspaceService:
    def __init__(self) -> None:
        self.installed: list[tuple[str, str, str]] = []

    async def install_skill(
        self,
        workspace: _FakeWorkspace,
        stream: object,
        archive_format: str,
        name: str,
        *,
        agent_id: str,
    ) -> None:
        content = b""
        async for chunk in stream:
            content += chunk
        del content
        workspace.skills.append(
            SimpleNamespace(name=name, description="Does work"),
        )
        self.installed.append((archive_format, name, agent_id))
        workspace.events.append(
            ("install_skill", archive_format, name, agent_id),
        )


def _make_app(
    config: MeerkatConfig,
    storage: _CredentialStorage,
    *,
    workspace_manager: _FakeWorkspaceManager | None = None,
    workspace_service: _FakeWorkspaceService | None = None,
) -> FastAPI:
    app = FastAPI()
    app.state.storage = storage
    app.state.workspace_manager = workspace_manager or _FakeWorkspaceManager(
        _FakeWorkspace(),
    )
    app.state.workspace_service = workspace_service or _FakeWorkspaceService()
    create_meerkat_app(app, config)
    return app


def _client(
    config: MeerkatConfig,
    storage: _CredentialStorage | None = None,
    *,
    workspace_manager: _FakeWorkspaceManager | None = None,
    workspace_service: _FakeWorkspaceService | None = None,
) -> TestClient:
    storage = storage or _CredentialStorage()
    return TestClient(
        _make_app(
            config,
            storage,
            workspace_manager=workspace_manager,
            workspace_service=workspace_service,
        ),
    )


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
    storage.agents[(AGENTSCOPE_USER_ID, "agent-1")] = AgentRecord(
        user_id=AGENTSCOPE_USER_ID,
        id="agent-1",
        data=AgentData(id="agent-1", name="Agent"),
    )
    workspace = _FakeWorkspace()
    workspace_manager = _FakeWorkspaceManager(workspace)
    workspace_service = _FakeWorkspaceService()
    first = _client(
        config,
        storage,
        workspace_manager=workspace_manager,
        workspace_service=workspace_service,
    )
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

    second = _client(
        config,
        storage,
        workspace_manager=workspace_manager,
        workspace_service=workspace_service,
    )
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
    assert [skill.name for skill in workspace.skills] == ["my-skill"]
    assert not (tmp_path / "customizations" / "skills").exists()


def test_prompt_reads_and_writes_agent_system_prompt(tmp_path: Path):
    storage = _CredentialStorage()
    storage.agents[(AGENTSCOPE_USER_ID, "agent-1")] = AgentRecord(
        user_id=AGENTSCOPE_USER_ID,
        id="agent-1",
        data=AgentData(
            id="agent-1",
            name="Console agent",
            system_prompt="Console prompt",
        ),
    )

    client = _client(_config(tmp_path), storage)

    get = client.get("/api/customizations", headers=MANAGEMENT)
    put = client.put(
        "/api/customizations/prompt",
        json={"text": "Portal prompt"},
        headers=MANAGEMENT,
    )

    assert get.status_code == 200
    assert get.json()["prompt"] == "Console prompt"
    assert put.status_code == 200
    agent = storage.agents[(AGENTSCOPE_USER_ID, "agent-1")]
    assert agent.data.system_prompt == "Portal prompt"

    delete = client.delete("/api/customizations/prompt", headers=MANAGEMENT)
    assert delete.status_code == 200
    agent = storage.agents[(AGENTSCOPE_USER_ID, "agent-1")]
    assert agent.data.name == "Console agent"
    assert agent.data.system_prompt == ""
    assert not (tmp_path / "customizations" / "prompt.txt").exists()


def test_apply_customizations_ignores_prompt_file(tmp_path: Path):
    storage = _CredentialStorage()
    storage.agents[(AGENTSCOPE_USER_ID, "agent-1")] = AgentRecord(
        user_id=AGENTSCOPE_USER_ID,
        id="agent-1",
        data=AgentData(
            id="agent-1",
            name="Agent",
            system_prompt="Agent prompt",
        ),
    )
    prompt_path = tmp_path / "customizations" / "prompt.txt"
    prompt_path.parent.mkdir(parents=True)
    prompt_path.write_text("Legacy prompt", encoding="utf-8")

    client = _client(_config(tmp_path), storage)

    response = client.get("/api/customizations", headers=MANAGEMENT)

    assert response.status_code == 200
    assert response.json()["prompt"] == "Agent prompt"
    assert (
        storage.agents[(AGENTSCOPE_USER_ID, "agent-1")].data.system_prompt
        == "Agent prompt"
    )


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


def test_get_customizations_maps_workspace_skills(tmp_path: Path):
    workspace = _FakeWorkspace(
        [
            SimpleNamespace(
                name="mapped-skill",
                description="Mapped description",
            ),
        ],
    )
    client = _client(
        _config(tmp_path),
        workspace_manager=_FakeWorkspaceManager(workspace),
    )

    response = client.get("/api/customizations", headers=MANAGEMENT)

    assert response.status_code == 200
    assert response.json()["skills"] == [
        {
            "name": "mapped-skill",
            "description": "Mapped description",
            "editable": True,
        },
    ]


def test_put_skill_installs_once_then_conflicts(tmp_path: Path):
    workspace = _FakeWorkspace()
    workspace_manager = _FakeWorkspaceManager(workspace)
    workspace_service = _FakeWorkspaceService()
    client = _client(
        _config(tmp_path),
        workspace_manager=workspace_manager,
        workspace_service=workspace_service,
    )
    valid_skill = _skill_zip({"SKILL.md": _skill_md()})

    first = client.put(
        "/api/customizations/skills/my-skill",
        files={"file": valid_skill},
        headers=MANAGEMENT,
    )
    second = client.put(
        "/api/customizations/skills/my-skill",
        files={"file": _skill_zip({"SKILL.md": _skill_md()})},
        headers=MANAGEMENT,
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert workspace_service.installed == [
        ("zip", "my-skill", "agent-1"),
    ]
    assert [skill.name for skill in workspace.skills] == ["my-skill"]
    assert (
        workspace.events.count(
            ("install_skill", "zip", "my-skill", "agent-1"),
        )
        == 1
    )


def test_delete_skill_removes_existing_and_returns_404_when_missing(
    tmp_path: Path,
):
    workspace = _FakeWorkspace(
        [SimpleNamespace(name="my-skill", description="Does work")],
    )
    client = _client(
        _config(tmp_path),
        workspace_manager=_FakeWorkspaceManager(workspace),
    )

    existing = client.delete(
        "/api/customizations/skills/my-skill",
        headers=MANAGEMENT,
    )
    missing = client.delete(
        "/api/customizations/skills/my-skill",
        headers=MANAGEMENT,
    )

    assert existing.status_code == 200
    assert missing.status_code == 404
    assert workspace.skills == []
    assert (
        workspace.events.count(
            ("remove_skill", "my-skill", "agent-1"),
        )
        == 1
    )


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


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", "   "),
        ("base_url", "   "),
        ("api_key", "   "),
    ],
)
def test_put_model_rejects_whitespace_only_values(
    tmp_path: Path,
    field: str,
    value: str,
):
    storage = _CredentialStorage()
    client = _client(_config(tmp_path), storage)
    body = {
        "model": "qwen-plus",
        "base_url": "https://api.example.com",
        "api_key": "secret-api-key",
    }
    body[field] = value

    response = client.put(
        "/api/customizations/model",
        json=body,
        headers=MANAGEMENT,
    )

    assert response.status_code == 422
    status = client.get("/api/customizations", headers=MANAGEMENT)
    assert status.json()["model"] == {"model": "", "base_url": None}
    assert not storage.credentials
    assert not (tmp_path / "customizations" / "model.json").exists()


def test_put_model_does_not_update_status_when_file_write_fails(
    tmp_path: Path,
    monkeypatch,
):
    storage = _CredentialStorage()
    app = _make_app(_config(tmp_path), storage)
    client = TestClient(app, raise_server_exceptions=False)

    def fail_write(path, content: bytes) -> None:
        raise OSError("model file write failed")

    monkeypatch.setattr(customizations, "_write", fail_write)

    response = client.put(
        "/api/customizations/model",
        json={
            "model": "qwen-plus",
            "base_url": "https://api.example.com",
            "api_key": "secret-api-key",
        },
        headers=MANAGEMENT,
    )

    assert response.status_code == 500
    status = client.get("/api/customizations", headers=MANAGEMENT)
    assert status.json()["model"] == {"model": "", "base_url": None}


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
