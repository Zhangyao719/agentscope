# -*- coding: utf-8 -*-
"""Design-agent compatible instance customizations."""

import re
import json
import asyncio
import logging
from io import BytesIO
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from zipfile import BadZipFile, ZipFile

from agentscope.app.storage import AgentRecord
from agentscope.credential import OpenAICredential
import frontmatter
from yaml import YAMLError
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    UploadFile,
)
from pydantic import BaseModel, Field, field_validator
from pydantic import SecretStr

from meerkat.config import AGENTSCOPE_USER_ID, MeerkatConfig
from meerkat.surfaces.design_agent_compat.auth import verify_management_token
from meerkat.surfaces.design_agent_compat.runtime_mounting import (
    parse_mcp_config,
)
from meerkat.surfaces.design_agent_compat.threads import (
    MEERKAT_MODEL_CREDENTIAL_ID,
    _agent_id,
)

_LOGGER = logging.getLogger(__name__)

SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_SKILL_NAME_CHARS = 64
MAX_SKILL_ZIP_BYTES = 64 * 1024 * 1024
MAX_SKILL_FILES = 512
MAX_SKILL_MD_BYTES = 1024 * 1024
MAX_PROMPT_CHARS = 1_048_576
MAX_SKILL_DESCRIPTION_CHARS = 1024


class CustomizationConfig(BaseModel):
    """A model update request; the API key is never returned."""

    model: str = Field(min_length=1)
    base_url: str | None = Field(default=None, min_length=1)
    api_key: str = Field(min_length=1)

    @field_validator("model", "api_key")
    @classmethod
    def validate_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value


class CustomizationModelStatus(BaseModel):
    model: str
    base_url: str | None


class CustomizationSkillStatus(BaseModel):
    name: str
    description: str
    editable: bool


class CustomizationStatus(BaseModel):
    restart_required: bool
    prompt: str
    mcp: str
    skills: list[CustomizationSkillStatus]
    model: CustomizationModelStatus


def _customization_dir(config: MeerkatConfig) -> Path:
    return config.price_table_path.parent / "customizations"


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.tmp")
    partial.write_bytes(content)
    partial.replace(path)


@asynccontextmanager
async def _customization_lock(app: FastAPI):
    async with app.state.meerkat_customization_lock:
        yield


class PromptConfig(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)


class McpConfig(BaseModel):
    text: str = Field(min_length=1)


class CustomizationUpdate(BaseModel):
    restart_required: bool = True


def _skill_description(name: str, content: bytes) -> str:
    if not SKILL_NAME.fullmatch(name) or len(name) > MAX_SKILL_NAME_CHARS:
        raise HTTPException(status_code=422, detail="invalid skill name")
    if len(content) > MAX_SKILL_ZIP_BYTES:
        raise HTTPException(status_code=413, detail="skill ZIP is over 64 MiB")
    try:
        archive = ZipFile(BytesIO(content))
    except BadZipFile as exc:
        raise HTTPException(status_code=422, detail="invalid ZIP") from exc

    with archive:
        if len(archive.infolist()) > MAX_SKILL_FILES:
            raise HTTPException(
                status_code=422,
                detail=f"a skill ZIP has at most {MAX_SKILL_FILES} files",
            )
        path = next(
            (
                candidate
                for candidate in (f"{name}/SKILL.md", "SKILL.md")
                if candidate in archive.namelist()
            ),
            None,
        )
        if path is None:
            raise HTTPException(
                status_code=422,
                detail="SKILL.md must be at the ZIP root or under the "
                "skill name",
            )
        try:
            with archive.open(path) as file:
                raw = file.read(MAX_SKILL_MD_BYTES + 1)
        except (BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise HTTPException(
                status_code=422,
                detail="SKILL.md cannot be read",
            ) from exc
        if len(raw) > MAX_SKILL_MD_BYTES:
            raise HTTPException(
                status_code=422,
                detail="SKILL.md is too large",
            )
        try:
            metadata = frontmatter.loads(raw.decode("utf-8")).metadata
        except (UnicodeDecodeError, ValueError, YAMLError) as exc:
            raise HTTPException(
                status_code=422,
                detail="invalid SKILL.md frontmatter",
            ) from exc

    skill_name = metadata.get("name")
    description = metadata.get("description")
    if skill_name != name or not isinstance(description, str):
        raise HTTPException(
            status_code=422,
            detail="SKILL.md name and description are invalid",
        )
    if not description or len(description) > MAX_SKILL_DESCRIPTION_CHARS:
        raise HTTPException(
            status_code=422,
            detail="description must be 1 to 1024 characters",
        )
    return description


def _load_status(config: MeerkatConfig) -> CustomizationStatus:
    folder = _customization_dir(config)
    model_path = folder / "model.json"
    model = (
        json.loads(model_path.read_text(encoding="utf-8"))
        if model_path.exists()
        else {}
    )
    mcp = ""
    if (folder / "mcp.toml").exists():
        try:
            mcp = (folder / "mcp.toml").read_text(encoding="utf-8")
            parse_mcp_config(mcp)
        except (OSError, UnicodeError, ValueError) as exc:
            _LOGGER.warning(
                "Skipping unreadable or invalid MCP config %s: %s",
                folder / "mcp.toml",
                exc,
            )
            mcp = ""
    return CustomizationStatus(
        restart_required=False,
        prompt="",
        mcp=mcp,
        skills=[],
        model=CustomizationModelStatus(
            model=model.get("model", ""),
            base_url=model.get("base_url"),
        ),
    )


async def _agent_workspace(request: Request) -> tuple[str, object]:
    agent_id = await _agent_id(request.app)
    workspace = await request.app.state.workspace_manager.get_workspace(
        AGENTSCOPE_USER_ID,
        agent_id,
        session_id="",
    )
    return agent_id, workspace


async def _current_agent(app: FastAPI) -> AgentRecord:
    agent_id = await _agent_id(app)
    agent = await app.state.storage.get_agent(AGENTSCOPE_USER_ID, agent_id)
    if agent is None:
        raise HTTPException(
            status_code=503,
            detail="Meerkat requires exactly one AgentScope agent",
        )
    return agent


def _skill_statuses(skills: object) -> list[CustomizationSkillStatus]:
    return [
        CustomizationSkillStatus(
            name=skill.name,
            description=skill.description or "",
            editable=True,
        )
        for skill in skills
    ]


def install_customizations(app: FastAPI, config: MeerkatConfig) -> None:
    """Mount the design-agent customization routes on both prefixes."""
    folder = _customization_dir(config)
    app.state.meerkat_customization_status = _load_status(config)
    app.state.meerkat_customization_lock = asyncio.Lock()
    router = APIRouter(tags=["customizations"])

    @router.get("", response_model=CustomizationStatus)
    async def get_customizations(request: Request) -> CustomizationStatus:
        agent_id, workspace = await _agent_workspace(request)
        skills = await workspace.list_skills(agent_id=agent_id)
        agent = await _current_agent(request.app)
        return request.app.state.meerkat_customization_status.model_copy(
            update={
                "prompt": agent.data.system_prompt,
                "skills": _skill_statuses(skills),
            },
        )

    @router.put("/model", response_model=CustomizationUpdate)
    async def put_model(
        body: CustomizationConfig,
        request: Request,
    ) -> CustomizationUpdate:
        async with _customization_lock(request.app):
            credential_id = await request.app.state.storage.upsert_credential(
                user_id=AGENTSCOPE_USER_ID,
                credential_data=OpenAICredential(
                    id=MEERKAT_MODEL_CREDENTIAL_ID,
                    name="Meerkat model",
                    api_key=SecretStr(body.api_key),
                    base_url=body.base_url,
                ),
            )
            status = request.app.state.meerkat_customization_status
            _write(
                folder / "model.json",
                json.dumps(
                    {
                        "type": "openai_credential",
                        "model": body.model,
                        "base_url": body.base_url,
                        "credential_id": credential_id,
                    },
                ).encode("utf-8"),
            )
            status.model.model = body.model
            status.model.base_url = body.base_url
        return CustomizationUpdate()

    @router.put("/prompt", response_model=CustomizationUpdate)
    async def put_prompt(
        body: PromptConfig,
        request: Request,
    ) -> CustomizationUpdate:
        async with _customization_lock(request.app):
            agent = await _current_agent(request.app)
            data = agent.data.model_copy(update={"system_prompt": body.text})
            await request.app.state.storage.upsert_agent(
                AGENTSCOPE_USER_ID,
                agent.model_copy(update={"data": data}),
            )
        return CustomizationUpdate()

    @router.delete("/prompt", response_model=CustomizationUpdate)
    async def delete_prompt(request: Request) -> CustomizationUpdate:
        async with _customization_lock(request.app):
            agent = await _current_agent(request.app)
            data = agent.data.model_copy(update={"system_prompt": ""})
            await request.app.state.storage.upsert_agent(
                AGENTSCOPE_USER_ID,
                agent.model_copy(update={"data": data}),
            )
        return CustomizationUpdate()

    @router.put("/skills/{name}", response_model=CustomizationUpdate)
    async def put_skill(
        name: str,
        request: Request,
        file: Annotated[UploadFile, File()],
    ) -> CustomizationUpdate:
        content = await file.read(MAX_SKILL_ZIP_BYTES + 1)
        if file.size is not None and file.size > MAX_SKILL_ZIP_BYTES:
            raise HTTPException(
                status_code=413,
                detail="skill ZIP is over 64 MiB",
            )
        _skill_description(name, content)
        async with _customization_lock(request.app):
            agent_id, workspace = await _agent_workspace(request)
            skills = await workspace.list_skills(agent_id=agent_id)
            if any(skill.name == name for skill in skills):
                raise HTTPException(
                    status_code=409,
                    detail="skill already exists",
                )

            async def skill_stream():
                yield content

            await request.app.state.workspace_service.install_skill(
                workspace,
                skill_stream(),
                "zip",
                name,
                agent_id=agent_id,
            )
        return CustomizationUpdate()

    @router.delete("/skills/{name}", response_model=CustomizationUpdate)
    async def delete_skill(
        name: str,
        request: Request,
    ) -> CustomizationUpdate:
        async with _customization_lock(request.app):
            agent_id, workspace = await _agent_workspace(request)
            skills = await workspace.list_skills(agent_id=agent_id)
            if not any(skill.name == name for skill in skills):
                raise HTTPException(
                    status_code=404,
                    detail="skill not found",
                )
            await workspace.remove_skill(name, agent_id=agent_id)
        return CustomizationUpdate()

    @router.put("/mcp", response_model=CustomizationUpdate)
    async def put_mcp(
        body: McpConfig,
        request: Request,
    ) -> CustomizationUpdate:
        try:
            parse_mcp_config(body.text)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="MCP TOML is invalid",
            ) from exc
        async with _customization_lock(request.app):
            request.app.state.meerkat_customization_status.mcp = body.text
            _write(folder / "mcp.toml", body.text.encode("utf-8"))
        return CustomizationUpdate()

    @router.delete("/mcp", response_model=CustomizationUpdate)
    async def delete_mcp(request: Request) -> CustomizationUpdate:
        async with _customization_lock(request.app):
            request.app.state.meerkat_customization_status.mcp = ""
            _write(folder / "mcp.toml", b"")
        return CustomizationUpdate()

    app.include_router(
        router,
        prefix="/api/customizations",
    )
    app.include_router(
        router,
        prefix="/admin/customizations",
        dependencies=(
            []
            if config.management_token is None
            else [Depends(verify_management_token)]
        ),
    )
