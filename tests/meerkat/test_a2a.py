"""Design-agent compatible A2A server contract."""

import json
import importlib
import sys
import builtins
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentscope.event import ModelCallEndEvent, ModelCallStartEvent
from meerkat import MeerkatConfig, create_meerkat_app
from meerkat.surfaces.design_agent_compat.metadata import (
    PROGRESS_KEY,
    USAGE_KEY,
)
from meerkat.surfaces.design_agent_compat.a2a import MeerkatA2AExecutor


def _config(tmp_path: Path) -> MeerkatConfig:
    return MeerkatConfig(
        a2a_name="meerkat",
        a2a_version="0.0.1",
        a2a_url="http://127.0.0.1:8000",
        caller_tokens={"alice": "caller-token"},
        management_token=None,
        nacos_url=None,
        nacos_namespace="",
        nacos_username=None,
        nacos_password=None,
        price_table_path=tmp_path / "prices.toml",
        cny_per_usd=6.0,
    )


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_meerkat_app(FastAPI(), _config(tmp_path)))


def _headers() -> dict[str, str]:
    return {
        "A2A-Version": "1.0",
        "Authorization": "Bearer caller-token",
    }


def _message(text: str = "hello", **part: object) -> dict[str, object]:
    part = part or {"text": text}
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "message-1",
                "contextId": "context-1",
                "role": "ROLE_USER",
                "parts": [part],
            }
        },
    }


def _send(client: TestClient, body: dict[str, object]) -> dict[str, object]:
    response = client.post("/a2a", json=body, headers=_headers())
    assert response.status_code == 200
    return response.json()


def _list_tasks(
    client: TestClient,
    params: dict[str, object],
) -> dict[str, object]:
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "ListTasks",
            "params": params,
        },
        headers=_headers(),
    )
    assert response.status_code == 200
    return response.json()["result"]


def test_agent_card_is_public_and_has_design_agent_shape(tmp_path: Path):
    response = _client(tmp_path).get("/.well-known/agent-card.json")

    assert response.status_code == 200
    card = response.json()
    assert card["name"] == "meerkat"
    assert card["version"] == "0.0.1"
    assert card["capabilities"] == {
        "streaming": True,
        "pushNotifications": False,
    }
    assert card["supportedInterfaces"] == [
        {
            "url": "http://127.0.0.1:8000",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }
    ]
    assert card["defaultInputModes"] == ["text/plain"]
    assert card["defaultOutputModes"] == ["text/plain"]


def test_send_message_requires_bearer_token(tmp_path: Path):
    client = _client(tmp_path)
    missing = client.post("/a2a", json=_message())
    invalid = client.post(
        "/a2a",
        json=_message(),
        headers={"A2A-Version": "1.0", "Authorization": "Bearer wrong"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert "wrong" not in invalid.text


def test_send_message_accepts_only_text_parts(tmp_path: Path):
    client = _client(tmp_path)
    valid = _send(client, _message())
    data_part = _send(client, _message(data={"value": 1}))
    wrong_role = _send(
        client,
        {
            **_message(),
            "params": {
                "message": {
                    **_message()["params"]["message"],
                    "role": "ROLE_AGENT",
                }
            },
        },
    )

    assert valid["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert data_part["error"]["code"] == -32602
    assert wrong_role["error"]["code"] == -32602


def test_stream_message_returns_sse(tmp_path: Path):
    response = _client(tmp_path).post(
        "/a2a",
        json={**_message(), "method": "SendStreamingMessage"},
        headers={**_headers(), "Accept": "text/event-stream"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events
    assert any(
        "task" in event["result"] and event["result"]["task"]["id"]
        for event in events
    )


def test_cancel_task_is_not_cancelable(tmp_path: Path):
    client = _client(tmp_path)
    task_id = _send(client, _message())["result"]["task"]["id"]
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "CancelTask",
            "params": {"id": task_id},
        },
        headers=_headers(),
    )

    assert response.json()["error"]["code"] == -32002
    assert response.json()["error"]["message"] == "Task cannot be canceled"


def test_task_persists_and_is_owner_scoped(tmp_path: Path):
    task_id = _send(_client(tmp_path), _message())["result"]["task"]["id"]
    reloaded = _client(tmp_path)
    response = reloaded.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "GetTask",
            "params": {"id": task_id},
        },
        headers=_headers(),
    )

    assert response.json()["result"]["id"] == task_id


def test_list_tasks_returns_only_current_caller_tasks(tmp_path: Path):
    client = _client(tmp_path)
    _send(client, _message())
    response = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "ListTasks",
            "params": {},
        },
        headers=_headers(),
    )

    result = response.json()["result"]
    assert result["tasks"]
    assert all(task["contextId"] == "context-1" for task in result["tasks"])


def test_list_tasks_returns_usable_next_page_token(tmp_path: Path):
    client = _client(tmp_path)
    _send(client, _message("first"))
    _send(client, _message("second"))

    first = _list_tasks(client, {"pageSize": 1})
    second = _list_tasks(
        client,
        {"pageSize": 1, "pageToken": first["nextPageToken"]},
    )

    assert len(first["tasks"]) == 1
    assert first["nextPageToken"] == "1"
    assert len(second["tasks"]) == 1
    assert second["tasks"][0]["id"] != first["tasks"][0]["id"]
    assert second["nextPageToken"] == ""


def test_meerkat_app_import_does_not_require_a2a(monkeypatch):
    monkeypatch.delitem(sys.modules, "meerkat.app")
    monkeypatch.delitem(
        sys.modules,
        "meerkat.surfaces.design_agent_compat.a2a",
    )
    real_import = builtins.__import__

    def import_without_a2a(
        name: str,
        globals_: object,
        locals_: object,
        fromlist: object,
        level: int,
    ) -> object:
        if name == "a2a" or name.startswith("a2a."):
            raise ImportError("a2a is not installed")
        return real_import(name, globals_, locals_, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", import_without_a2a)

    importlib.import_module("meerkat.app")


def test_push_notifications_are_unsupported(tmp_path: Path):
    response = _client(tmp_path).post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "CreateTaskPushNotificationConfig",
            "params": {
                "taskId": "task-1",
                "id": "config-1",
                "url": "https://example.com/callback",
            },
        },
        headers=_headers(),
    )

    assert response.json()["error"]["code"] == -32003


def test_status_events_use_metadata_helpers(tmp_path: Path):
    response = _client(tmp_path).post(
        "/a2a",
        json={**_message(), "method": "SendStreamingMessage"},
        headers={**_headers(), "Accept": "text/event-stream"},
    )
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    status_events = [
        event for event in events if "statusUpdate" in event.get("result", {})
    ]
    metadata = status_events[0]["result"]["statusUpdate"]["metadata"]

    assert USAGE_KEY in metadata
    assert PROGRESS_KEY in metadata


def test_model_usage_correlates_start_and_end_by_reply_id(tmp_path: Path):
    executor = MeerkatA2AExecutor(_config(tmp_path))
    usage = executor.usage_metadata_from_events(
        [
            ModelCallStartEvent(
                reply_id="reply-1",
                model_name="qwen-plus",
            ),
            ModelCallEndEvent(
                reply_id="reply-1",
                input_tokens=1,
                output_tokens=2,
                cache_input_tokens=3,
                cache_creation_input_tokens=4,
            ),
        ]
    )

    assert usage[USAGE_KEY]["modelCalls"] == 1
    assert usage[USAGE_KEY]["inputTokens"] == 1
    assert usage[USAGE_KEY]["outputTokens"] == 2
    assert usage[USAGE_KEY]["cacheReadTokens"] == 3
    assert usage[USAGE_KEY]["cacheWriteTokens"] == 4
