"""Design-agent compatible instance customizations."""

import re
import tomllib
from io import BytesIO
from typing import Annotated
from zipfile import BadZipFile, ZipFile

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
from pydantic import BaseModel, Field

from meerkat.config import MeerkatConfig
from meerkat.surfaces.design_agent_compat.auth import verify_management_token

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


class PromptConfig(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)


class McpConfig(BaseModel):
    text: str = Field(min_length=1)


class CustomizationUpdate(BaseModel):
    restart_required: bool = True


async def _skill_description(name: str, upload: UploadFile) -> str:
    if not SKILL_NAME.fullmatch(name) or len(name) > MAX_SKILL_NAME_CHARS:
        raise HTTPException(status_code=422, detail="invalid skill name")
    if upload.size is not None and upload.size > MAX_SKILL_ZIP_BYTES:
        raise HTTPException(status_code=413, detail="skill ZIP is over 64 MiB")

    content = await upload.read(MAX_SKILL_ZIP_BYTES + 1)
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
                status_code=422, detail="SKILL.md is too large"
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


def install_customizations(app: FastAPI, config: MeerkatConfig) -> None:
    """Mount the design-agent customization routes on both prefixes."""
    app.state.meerkat_customization_status = CustomizationStatus(
        restart_required=False,
        prompt="",
        mcp="",
        skills=[],
        model=CustomizationModelStatus(model="", base_url=None),
    )
    router = APIRouter(tags=["customizations"])

    @router.get("", response_model=CustomizationStatus)
    def get_customizations(request: Request) -> CustomizationStatus:
        return request.app.state.meerkat_customization_status

    @router.put("/model", response_model=CustomizationUpdate)
    def put_model(
        body: CustomizationConfig,
        request: Request,
    ) -> CustomizationUpdate:
        status = request.app.state.meerkat_customization_status
        status.model.model = body.model
        status.model.base_url = body.base_url
        return CustomizationUpdate()

    @router.put("/prompt", response_model=CustomizationUpdate)
    def put_prompt(
        body: PromptConfig,
        request: Request,
    ) -> CustomizationUpdate:
        request.app.state.meerkat_customization_status.prompt = body.text
        return CustomizationUpdate()

    @router.delete("/prompt", response_model=CustomizationUpdate)
    def delete_prompt(request: Request) -> CustomizationUpdate:
        request.app.state.meerkat_customization_status.prompt = ""
        return CustomizationUpdate()

    @router.put("/skills/{name}", response_model=CustomizationUpdate)
    async def put_skill(
        name: str,
        request: Request,
        file: Annotated[UploadFile, File()],
    ) -> CustomizationUpdate:
        description = await _skill_description(name, file)
        status = request.app.state.meerkat_customization_status
        status.skills = [
            skill for skill in status.skills if skill.name != name
        ] + [
            CustomizationSkillStatus(
                name=name,
                description=description,
                editable=True,
            )
        ]
        return CustomizationUpdate()

    @router.delete("/skills/{name}", response_model=CustomizationUpdate)
    def delete_skill(name: str, request: Request) -> CustomizationUpdate:
        status = request.app.state.meerkat_customization_status
        status.skills = [
            skill for skill in status.skills if skill.name != name
        ]
        return CustomizationUpdate()

    @router.put("/mcp", response_model=CustomizationUpdate)
    def put_mcp(
        body: McpConfig,
        request: Request,
    ) -> CustomizationUpdate:
        try:
            tomllib.loads(body.text)
        except tomllib.TOMLDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail="MCP TOML is invalid",
            ) from exc
        request.app.state.meerkat_customization_status.mcp = body.text
        return CustomizationUpdate()

    @router.delete("/mcp", response_model=CustomizationUpdate)
    def delete_mcp(request: Request) -> CustomizationUpdate:
        request.app.state.meerkat_customization_status.mcp = ""
        return CustomizationUpdate()

    app.include_router(
        router,
        prefix="/api/customizations",
        dependencies=[Depends(verify_management_token)],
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
