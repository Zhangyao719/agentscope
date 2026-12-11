# -*- coding: utf-8 -*-
"""Design-agent compatible HTTP thread API."""

import hashlib
import json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import unquote

from agentscope.app.storage import ChatModelConfig, SessionConfig
from agentscope.message import UserMsg
from agentscope.types import ReplyFinishedReason
from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from meerkat.config import (
    AGENTSCOPE_USER_ID,
    ANONYMOUS_A2A_CALLER,
    MeerkatConfig,
)
from meerkat.surfaces.design_agent_compat.locks import thread_lock
from meerkat.surfaces.design_agent_compat.auth import verify_caller_token
from meerkat.surfaces.design_agent_compat.runtime_mounting import mount_runtime
from meerkat.surfaces.design_agent_compat.store import MeerkatStore

THREAD_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 200 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
MEERKAT_MODEL_CREDENTIAL_ID = "meerkat-model"


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


class MessageOut(BaseModel):
    reply: str
    files: list[str]
    working: bool


class Updates(BaseModel):
    updates: list[str]
    cursor: int


def _disk_name(name: str) -> str:
    return "".join(
        (
            char
            if char.isascii() and (char.isalnum() or char in "-_")
            else f"%{ord(char):02X}"
        )
        for char in name
    )


def _disk_segment(name: str) -> str:
    encoded = _disk_name(name)
    if len(encoded) <= 64:
        return encoded
    return "h" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:31]


def _workspace(
    config: MeerkatConfig,
    owner: str,
    thread_id: str,
) -> Path:
    return (
        config.price_table_path.parent
        / "meerkat-threads"
        / _disk_segment(owner)
        / _disk_segment(thread_id)
        / "workspace"
    )


def _files_dir(
    config: MeerkatConfig,
    owner: str,
    thread_id: str,
) -> Path:
    return _workspace(config, owner, thread_id) / "files"


def _attachments_dir(
    config: MeerkatConfig,
    owner: str,
    thread_id: str,
) -> Path:
    return _workspace(config, owner, thread_id) / "attachments"


async def _agent_id(app: FastAPI) -> str:
    agents = await app.state.storage.list_agents(AGENTSCOPE_USER_ID)
    if len(agents) != 1:
        raise HTTPException(
            status_code=503,
            detail="Meerkat requires exactly one AgentScope agent",
        )
    return agents[0].id


@asynccontextmanager
async def _store(request: Request) -> AsyncIterator[MeerkatStore]:
    store = MeerkatStore(request.app.state.meerkat_store_path)
    try:
        yield store
    finally:
        store._db.close()  # noqa: SLF001


@asynccontextmanager
async def _thread_lock(
    request: Request,
    thread_id: str,
    owner: str,
) -> AsyncIterator[None]:
    async with thread_lock(
        request.app.state.meerkat_config.price_table_path.parent,
        owner,
        thread_id,
    ):
        yield


async def _owned(
    request: Request,
    store: MeerkatStore,
    thread_id: str,
    owner: str,
    *,
    create: bool,
) -> object:
    if create and thread_id.startswith("a2a-"):
        raise HTTPException(status_code=404, detail="no such thread")
    return await ensure_thread(
        request.app,
        store,
        thread_id,
        owner,
        create=create,
    )


async def ensure_thread(
    app: FastAPI,
    store: MeerkatStore,
    thread_id: str,
    owner: str,
    *,
    create: bool,
) -> object:
    if not THREAD_ID.fullmatch(thread_id):
        raise HTTPException(status_code=404, detail="no such thread")
    record = await store.get_thread(thread_id, owner)
    if record is not None or not create:
        if record is None:
            raise HTTPException(status_code=404, detail="no such thread")
        return record

    model_config = await _chat_model_config(app)
    agent_id = await _agent_id(app)
    session_id = f"meerkat-{uuid.uuid4().hex}"
    session = await app.state.storage.upsert_session(
        user_id=AGENTSCOPE_USER_ID,
        agent_id=agent_id,
        config=SessionConfig(
            workspace_id=f"meerkat-{uuid.uuid4().hex}",
            name=thread_id,
            chat_model_config=model_config,
        ),
        session_id=session_id,
    )
    await store.create_thread(thread_id, session.id, owner)
    return await store.get_thread(thread_id, owner)


async def _chat_model_config(app: FastAPI) -> ChatModelConfig:
    """Resolve and validate the persisted global Meerkat chat model."""
    async with app.state.meerkat_customization_lock:
        config: MeerkatConfig = app.state.meerkat_config
        model_path = (
            config.price_table_path.parent / "customizations" / "model.json"
        )
        try:
            settings = json.loads(model_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=503,
                detail="Meerkat model configuration is unavailable",
            ) from exc
        if not isinstance(settings, dict):
            raise HTTPException(
                status_code=503,
                detail="Meerkat model configuration is unavailable",
            )
        model = settings.get("model")
        credential_id = settings.get("credential_id")
        model_type = settings.get("type", "openai_credential")
        if (
            not isinstance(model, str)
            or not model.strip()
            or credential_id != MEERKAT_MODEL_CREDENTIAL_ID
            or model_type != "openai_credential"
        ):
            raise HTTPException(
                status_code=503,
                detail="Meerkat model configuration is unavailable",
            )
        model = model.strip()
        credential = await app.state.storage.get_credential(
            AGENTSCOPE_USER_ID,
            credential_id,
        )
        if credential is None:
            raise HTTPException(
                status_code=503,
                detail="Meerkat model configuration is unavailable",
            )
        return ChatModelConfig(
            type=model_type,
            credential_id=credential_id,
            model=model,
            parameters={},
        )


async def apply_customizations(
    app: FastAPI,
    config: MeerkatConfig,
    agent_id: str,
    session_id: str,
) -> None:
    """Apply persisted instance prompt/model settings before a chat run."""
    model_config = await _chat_model_config(app)
    session = await app.state.storage.get_session(
        AGENTSCOPE_USER_ID,
        agent_id,
        session_id,
    )
    if session is None:
        return
    updated = session.config.model_copy(
        update={
            "chat_model_config": model_config,
        },
    )
    await app.state.storage.upsert_session(
        user_id=AGENTSCOPE_USER_ID,
        agent_id=agent_id,
        config=updated,
        state=session.state,
        session_id=session_id,
    )


def _latest_files(
    config: MeerkatConfig,
    owner: str,
    thread_id: str,
) -> list[str]:
    folder = _files_dir(config, owner, thread_id)
    if not folder.is_dir():
        return []
    return sorted(
        unquote(path.name) for path in folder.iterdir() if path.is_file()
    )


async def _save_upload(
    upload: UploadFile,
    folder: Path,
    name: str,
) -> None:
    if upload.size is not None and upload.size > MAX_ATTACHMENT_BYTES:
        raise HTTPException(
            status_code=413,
            detail="a file is over 200 MiB",
        )
    target = folder / _disk_name(name)
    partial = target.with_name(f"{target.name}.part")
    written = 0
    try:
        with partial.open("wb") as output:
            while chunk := await upload.read(CHUNK_BYTES):
                written += len(chunk)
                if written > MAX_ATTACHMENT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="a file is over 200 MiB",
                    )
                output.write(chunk)
        if upload.size is not None and written != upload.size:
            raise HTTPException(
                status_code=400,
                detail="uploaded file size changed",
            )
        partial.replace(target)
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def install_threads(app: FastAPI, config: MeerkatConfig) -> None:
    """Mount authenticated design-agent thread routes."""
    app.state.meerkat_store_path = (
        config.price_table_path.parent / "meerkat.sqlite"
    )
    app.state.meerkat_config = config

    @app.post(
        "/threads/{thread_id}/messages",
        response_model=MessageOut,
    )
    async def post_message(
        thread_id: str,
        body: MessageIn,
        request: Request,
        owner: str = Depends(verify_caller_token),
    ) -> MessageOut:
        async with _thread_lock(request, thread_id, owner):
            async with _store(request) as store:
                record = await _owned(
                    request,
                    store,
                    thread_id,
                    owner,
                    create=True,
                )
                agent_id = await _agent_id(request.app)
                await apply_customizations(
                    request.app,
                    config,
                    agent_id,
                    record.session_id,
                )
                await mount_runtime(
                    request.app,
                    config,
                    agent_id=agent_id,
                    session_id=record.session_id,
                )
                session = await request.app.state.storage.get_session(
                    AGENTSCOPE_USER_ID,
                    agent_id,
                    record.session_id,
                )
                if session is None:
                    raise HTTPException(
                        status_code=503,
                        detail="Thread has no AgentScope session",
                    )
                await request.app.state.chat_service.run(
                    user_id=AGENTSCOPE_USER_ID,
                    session_id=record.session_id,
                    agent_id=agent_id,
                    input_msg=UserMsg(
                        name=AGENTSCOPE_USER_ID,
                        content=body.text,
                    ),
                )
                session = await request.app.state.storage.get_session(
                    AGENTSCOPE_USER_ID,
                    agent_id,
                    record.session_id,
                )
                reply = await request.app.state.storage.get_message(
                    AGENTSCOPE_USER_ID,
                    record.session_id,
                    session.state.reply_id,
                )
                if reply is None or reply.finished_reason not in (
                    ReplyFinishedReason.COMPLETED,
                    ReplyFinishedReason.LENGTH,
                ):
                    raise HTTPException(
                        status_code=503,
                        detail="AgentScope did not complete the reply",
                    )
                status = (
                    await request.app.state.session_service.get_session_status(
                        AGENTSCOPE_USER_ID,
                        agent_id,
                        record.session_id,
                    )
                )
                return MessageOut(
                    reply=reply.get_text_content(),
                    files=_latest_files(config, owner, thread_id),
                    working=str(status) == "running",
                )

    @app.get(
        "/threads/{thread_id}/updates",
        response_model=Updates,
    )
    async def get_updates(
        thread_id: str,
        request: Request,
        after: int = 0,
        owner: str = Depends(verify_caller_token),
    ) -> Updates:
        async with _store(request) as store:
            record = await _owned(
                request,
                store,
                thread_id,
                owner,
                create=False,
            )
        agent_id = await _agent_id(request.app)
        session = await request.app.state.storage.get_session(
            AGENTSCOPE_USER_ID,
            agent_id,
            record.session_id,
        )
        if session is None:
            raise HTTPException(status_code=404, detail="no such thread")
        replies = [
            message.get_text_content()
            for message in session.state.context
            if message.role == "assistant"
        ]
        return Updates(
            updates=replies[after:],
            cursor=len(replies),
        )

    @app.post("/threads/{thread_id}/attachments")
    async def attach(
        thread_id: str,
        request: Request,
        files: Annotated[list[UploadFile], File()],
        owner: str = Depends(verify_caller_token),
    ) -> dict[str, list[str]]:
        async with _thread_lock(request, thread_id, owner):
            async with _store(request) as store:
                await _owned(
                    request,
                    store,
                    thread_id,
                    owner,
                    create=True,
                )
                if len(files) > MAX_ATTACHMENTS:
                    raise HTTPException(
                        status_code=413,
                        detail=f"at most {MAX_ATTACHMENTS} files",
                    )
                loaded: list[str] = []
                for upload in files:
                    name = Path(upload.filename or "attachment").name
                    if not THREAD_ID.fullmatch(name) or name in {".", ".."}:
                        raise HTTPException(
                            status_code=400,
                            detail="file names are letters, digits, dot, "
                            "dash, underscore",
                        )
                    loaded.append(name)
                if len(set(loaded)) != len(loaded):
                    raise HTTPException(
                        status_code=409,
                        detail="file names must be unique",
                    )
                folder = _attachments_dir(config, owner, thread_id)
                folder.mkdir(parents=True, exist_ok=True)
                for upload, name in zip(files, loaded, strict=True):
                    await _save_upload(upload, folder, name)
        return {"paths": [f"/workspace/attachments/{name}" for name in loaded]}

    def _download_owner(thread_id: str, request: Request) -> str:
        if config.a2a_allow_anonymous and thread_id.startswith("a2a-"):
            return ANONYMOUS_A2A_CALLER
        return verify_caller_token(request.headers.get("authorization"))

    @app.get("/threads/{thread_id}/files/{name}")
    async def download(
        thread_id: str,
        name: str,
        request: Request,
        owner: str = Depends(_download_owner),
    ) -> FileResponse:
        async with _store(request) as store:
            await _owned(
                request,
                store,
                thread_id,
                owner,
                create=False,
            )
        folder = _files_dir(config, owner, thread_id).resolve()
        path = (folder / _disk_name(name)).resolve()
        try:
            path.relative_to(folder)
        except ValueError as exc:
            raise HTTPException(
                status_code=404,
                detail="no such file",
            ) from exc
        if not path.is_file():
            raise HTTPException(status_code=404, detail="no such file")
        return FileResponse(path, filename=path.name)
