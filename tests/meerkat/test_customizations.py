"""Design-agent compatible customizations HTTP contract."""

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meerkat import MeerkatConfig, create_meerkat_app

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


def _client(config: MeerkatConfig) -> TestClient:
    return TestClient(create_meerkat_app(FastAPI(), config))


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
    assert unauthenticated.status_code == 401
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
            )
        },
        headers=MANAGEMENT,
    )
    non_mapping = client.put(
        "/api/customizations/skills/my-skill",
        files={
            "file": _skill_zip(
                {"SKILL.md": b"---\n- broken\n---\n# Skill\n"},
            )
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
            )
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
    assert api.status_code == 401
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
        {"restart_required": True}
    ] * 6
