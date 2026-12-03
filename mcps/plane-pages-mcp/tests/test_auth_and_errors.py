"""会话重登与错误透传的离线测试（用 httpx.MockTransport 模拟 Plane，不依赖内网服务）。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

from plane_pages_mcp import server
from plane_pages_mcp.client import PlaneApiError, PlaneAuthError, PlaneInternalClient
from plane_pages_mcp.config import PlanePagesConfig

BASE = "http://plane.test"
PATH = "/api/workspaces/demo/projects/p1/"


class FakePlane:
    """按路径记录调用次数，并按测试场景返回响应。"""

    def __init__(self, target_responses: list[httpx.Response], me_status: int = 200) -> None:
        self.target_responses = list(target_responses)
        self.me_status = me_status
        self.calls: dict[str, int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls[path] = self.calls.get(path, 0) + 1
        if path == "/auth/get-csrf-token/":
            return httpx.Response(200, json={"csrf_token": "token"})
        if path == "/auth/sign-in/":
            # 重新登录成功后，会话恢复有效
            self.me_status = 200
            return httpx.Response(302, headers={"location": f"{BASE}/"})
        if path == "/api/users/me/":
            if self.me_status == 200:
                return httpx.Response(200, json={"id": "u1", "email": "a@b.c"})
            return httpx.Response(
                self.me_status, json={"detail": "Authentication credentials were not provided."}
            )
        if path == PATH:
            return self.target_responses.pop(0)
        return httpx.Response(404, json={"error": "not found"})


def _make_client(fake: FakePlane) -> PlaneInternalClient:
    cfg = PlanePagesConfig(base_url=BASE, workspace_slug="demo", email="a@b.c", password="x")
    client = PlaneInternalClient(cfg)
    client._client = httpx.Client(base_url=BASE, transport=httpx.MockTransport(fake))
    client._authenticated = True  # 模拟已登录会话
    return client


def test_permission_denied_403_does_not_relogin_and_keeps_reason() -> None:
    fake = FakePlane([httpx.Response(403, json={"error": "外协用户无权将该工作项流转到此状态"})])
    client = _make_client(fake)

    with pytest.raises(PlaneApiError) as exc_info:
        client._request("PATCH", PATH, json_body={"state_id": "s1"})

    assert exc_info.value.status_code == 403
    assert "外协用户无权将该工作项流转到此状态" in str(exc_info.value)
    assert "当前账号无权限" in str(exc_info.value)
    assert fake.calls.get("/auth/sign-in/", 0) == 0
    assert fake.calls[PATH] == 1


def test_403_with_expired_session_relogins_once_and_retries() -> None:
    fake = FakePlane(
        [
            httpx.Response(403, json={"detail": "Authentication credentials were not provided."}),
            httpx.Response(200, json={"ok": True}),
        ],
        me_status=403,
    )
    client = _make_client(fake)

    assert client._request("GET", PATH) == {"ok": True}
    assert fake.calls["/auth/sign-in/"] == 1
    assert fake.calls[PATH] == 2


def test_401_relogins_once_and_retries() -> None:
    fake = FakePlane([httpx.Response(401, json={"detail": "expired"}), httpx.Response(200, json={"ok": 1})])
    client = _make_client(fake)

    assert client._request("GET", PATH) == {"ok": 1}
    assert fake.calls["/auth/sign-in/"] == 1


def test_403_csrf_failure_page_relogins() -> None:
    csrf_page = httpx.Response(
        403, text="<html><h1>Forbidden</h1><p>CSRF verification failed.</p></html>",
        headers={"content-type": "text/html"},
    )
    fake = FakePlane([csrf_page, httpx.Response(200, json={"ok": 1})])
    client = _make_client(fake)

    assert client._request("PATCH", PATH, json_body={}) == {"ok": 1}
    assert fake.calls["/auth/sign-in/"] == 1


def test_repeated_403_after_relogin_is_not_retried_again() -> None:
    denied = {"detail": "Authentication credentials were not provided."}
    fake = FakePlane([httpx.Response(403, json=denied), httpx.Response(403, json=denied)], me_status=403)
    client = _make_client(fake)

    with pytest.raises(PlaneApiError):
        client._request("GET", PATH)
    assert fake.calls["/auth/sign-in/"] == 1
    assert fake.calls[PATH] == 2


def test_validation_error_reason_is_readable() -> None:
    body = {"guest_allowed_state_ids": ["外协可操作状态必须属于当前项目的有效状态。"]}
    fake = FakePlane([httpx.Response(400, json=body)])
    client = _make_client(fake)

    with pytest.raises(PlaneApiError) as exc_info:
        client._request("PATCH", PATH, json_body={})
    assert "HTTP 400" in str(exc_info.value)
    assert "外协可操作状态必须属于当前项目的有效状态。" in str(exc_info.value)


def test_csrf_rate_limit_has_clear_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error_code": 5900, "error_message": "RATE_LIMIT_EXCEEDED"})

    cfg = PlanePagesConfig(base_url=BASE, workspace_slug="demo", email="a@b.c", password="x")
    client = PlaneInternalClient(cfg)
    client._client = httpx.Client(base_url=BASE, transport=httpx.MockTransport(handler))

    with pytest.raises(PlaneAuthError) as exc_info:
        client.login()
    assert "限流" in str(exc_info.value)


class _DenyingClient:
    def get_guest_allowed_states(self, project: str) -> dict:
        raise PlaneApiError("Plane 拒绝了该操作（HTTP 403，当前账号无权限）：仅管理员可修改", status_code=403)


class _CrashingClient:
    def get_guest_allowed_states(self, project: str) -> dict:
        raise KeyError("boom")


def _call_tool(monkeypatch: pytest.MonkeyPatch, fake_client: object, name: str, args: dict) -> None:
    monkeypatch.setattr(server, "_client_instance", fake_client)
    asyncio.run(server.mcp.call_tool(name, args))


def test_tool_surfaces_plane_error_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ToolError) as exc_info:
        _call_tool(monkeypatch, _DenyingClient(), "get_guest_allowed_states", {"project": "RX003"})
    assert not isinstance(exc_info.value, UnexpectedToolError)
    assert "仅管理员可修改" in str(exc_info.value)


def test_tool_surfaces_value_error_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ToolError) as exc_info:
        _call_tool(monkeypatch, _DenyingClient(), "create_page", {"project": "RX003", "name": "  "})
    assert not isinstance(exc_info.value, UnexpectedToolError)
    assert "页面标题 name 不能为空" in str(exc_info.value)


def test_unexpected_crash_is_still_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(UnexpectedToolError):
        _call_tool(monkeypatch, _CrashingClient(), "get_guest_allowed_states", {"project": "RX003"})


def test_tool_schema_keeps_original_parameters() -> None:
    tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    assert len(tools) == 12
    schema = tools["set_guest_allowed_states"].input_schema
    schema = schema if isinstance(schema, dict) else json.loads(json.dumps(schema))
    assert set(schema["properties"]) == {"project", "states", "reset_to_default"}
    assert schema["required"] == ["project"]
