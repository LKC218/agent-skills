"""Plane Community Edition Pages MCP Server (stdio)."""

from __future__ import annotations

import atexit
import functools
from typing import Any, Callable, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from plane_pages_mcp import __version__
from plane_pages_mcp.client import PlaneApiError, PlaneAuthError, PlaneInternalClient
from plane_pages_mcp.config import load_config
from plane_pages_mcp.markdown_utils import html_to_plain_preview, resolve_page_html

mcp = MCPServer(
    "plane-pages-mcp",
    version=__version__,
    instructions=(
        "用于操作自托管 Plane 社区版（CE）的项目页面文档（Pages）。"
        "因为社区版未开放 /api/v1/.../pages/，本 MCP 通过会话登录调用内部页面接口。"
        "支持直接传入项目标识（如 RX003）或项目 UUID，以及直接传入 Markdown 文本或本地 UTF-8 Markdown 文件路径。"
        "注意：当页面在浏览器协同编辑器中被打开过并生成 description_binary 后，"
        "Plane 社区版不支持直接 PATCH 覆盖正文，更新正文请使用 replace_page_content。"
    ),
)


_F = TypeVar("_F", bound=Callable[..., Any])

# 可预期的业务失败：把原因作为 ToolError 返回给调用方，而不是被 MCP 框架隐藏成
# “Error executing tool xxx”。
_EXPECTED_ERRORS = (PlaneApiError, PlaneAuthError, ValueError, FileNotFoundError)


def _surface_errors(fn: _F) -> _F:
    """把 Plane 接口错误、登录错误与参数错误转换为 ToolError，保留中文原因。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except _EXPECTED_ERRORS as exc:
            raise ToolError(str(exc)) from exc

    return wrapper  # type: ignore[return-value]


def tool(fn: _F) -> _F:
    """注册 MCP 工具，并让可预期的失败原因对调用方可见。"""
    mcp.tool()(_surface_errors(fn))
    return fn


_client_instance: PlaneInternalClient | None = None


def _get_client() -> PlaneInternalClient:
    global _client_instance
    if _client_instance is None:
        cfg = load_config()
        _client_instance = PlaneInternalClient(cfg)
        atexit.register(_client_instance.close)
    return _client_instance


def _summarize_page(client: PlaneInternalClient, project_id: str, page: dict[str, Any]) -> dict[str, Any]:
    page_id = str(page.get("id", ""))
    return {
        "id": page_id,
        "name": page.get("name", ""),
        "access": page.get("access"),
        "access_label": "private" if page.get("access") == 1 else "public",
        "is_locked": bool(page.get("is_locked", False)),
        "archived_at": page.get("archived_at"),
        "created_at": page.get("created_at"),
        "updated_at": page.get("updated_at"),
        "url": client.page_url(project_id, page_id) if page_id else "",
    }


@tool
def check_connection() -> dict[str, Any]:
    """检查 Plane 登录状态、当前账号与工作区项目列表连通性。"""
    client = _get_client()
    me = client.login(force=False)
    projects = client.list_projects(refresh=True)
    return {
        "ok": True,
        "base_url": client.config.base_url,
        "workspace_slug": client.config.workspace_slug,
        "config_source": client.config.source,
        "user": {
            "id": me.get("id"),
            "email": me.get("email"),
            "display_name": me.get("display_name"),
            "first_name": me.get("first_name"),
            "last_name": me.get("last_name"),
        },
        "project_count": len(projects),
    }


@tool
def list_projects() -> list[dict[str, Any]]:
    """列出当前工作区的所有 Plane 项目（返回 id、identifier、name）。"""
    client = _get_client()
    projects = client.list_projects(refresh=True)
    return [
        {
            "id": p.get("id"),
            "identifier": p.get("identifier"),
            "name": p.get("name"),
            "description": p.get("description", ""),
        }
        for p in projects
    ]


@tool
def list_pages(
    project: str,
    include_archived: bool = False,
    search: str = "",
) -> dict[str, Any]:
    """列出指定项目下的所有页面文档。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        include_archived: 是否包含已归档页面，默认 False。
        search: 按页面标题关键词过滤（不区分大小写），留空不过滤。
    """
    client = _get_client()
    proj, pages = client.list_pages(project)
    project_id = str(proj["id"])
    keyword = search.strip().lower()

    results: list[dict[str, Any]] = []
    for page in pages:
        if not include_archived and page.get("archived_at"):
            continue
        title = str(page.get("name", ""))
        if keyword and keyword not in title.lower():
            continue
        results.append(_summarize_page(client, project_id, page))

    return {
        "project": {
            "id": project_id,
            "identifier": proj.get("identifier", ""),
            "name": proj.get("name", ""),
        },
        "count": len(results),
        "pages": results,
    }


@tool
def get_page(project: str, page_id: str) -> dict[str, Any]:
    """读取指定页面的完整信息与正文。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        page_id: 页面 UUID。
    """
    client = _get_client()
    proj, page, binary_size = client.get_page(project, page_id)
    project_id = str(proj["id"])
    description_html = str(page.get("description_html") or "")
    summary = _summarize_page(client, project_id, page)
    return {
        **summary,
        "project": {
            "id": project_id,
            "identifier": proj.get("identifier", ""),
            "name": proj.get("name", ""),
        },
        "description_html": description_html,
        "description_preview": html_to_plain_preview(description_html),
        "description_binary_bytes": binary_size,
        "has_collaborative_binary": binary_size > 0,
    }


@tool
def create_page(
    project: str,
    name: str,
    markdown: str = "",
    markdown_file: str = "",
    description_html: str = "",
    access: int = 0,
    color: str = "",
    strip_leading_h1: bool = True,
) -> dict[str, Any]:
    """在指定 Plane 项目中创建新页面文档。

    正文支持三种传入方式（三选一）：
    - markdown: 直接传 Markdown 文本（自动转为 Tiptap 兼容 HTML）
    - markdown_file: 传本地 UTF-8 Markdown 文件路径（推荐用于长文档或含复杂表格的中文文档）
    - description_html: 直接传 HTML 字符串

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        name: 页面标题。
        markdown: Markdown 格式正文。
        markdown_file: 本地 UTF-8 Markdown 文件路径。
        description_html: HTML 格式正文。
        access: 可见性，0=项目公开（默认），1=仅自己可见。
        color: 可选页面主题色。
        strip_leading_h1: 转换 Markdown 时是否自动去除开头一级标题（避免与页面标题重复），默认 True。
    """
    if not name.strip():
        raise ValueError("页面标题 name 不能为空。")
    if access not in (0, 1):
        raise ValueError("access 仅支持 0（项目公开）或 1（仅自己可见）。")

    html = resolve_page_html(
        markdown=markdown,
        markdown_file=markdown_file,
        description_html=description_html,
        strip_leading_h1=strip_leading_h1,
    )
    client = _get_client()
    proj, created = client.create_page(
        project,
        name=name.strip(),
        description_html=html,
        access=access,
        color=color.strip(),
    )
    project_id = str(proj["id"])
    summary = _summarize_page(client, project_id, created)
    return {
        **summary,
        "project": {
            "id": project_id,
            "identifier": proj.get("identifier", ""),
            "name": proj.get("name", ""),
        },
        "description_html_length": len(html),
    }


@tool
def update_page_meta(
    project: str,
    page_id: str,
    name: str = "",
    access: int | None = None,
    color: str = "",
) -> dict[str, Any]:
    """更新页面标题、可见性或颜色（不改动正文）。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        page_id: 页面 UUID。
        name: 新标题（留空不修改）。
        access: 新可见性（0=公开，1=私有，None 不修改）。
        color: 新主题色（留空不修改）。
    """
    if access is not None and access not in (0, 1):
        raise ValueError("access 仅支持 0（项目公开）或 1（仅自己可见）。")

    client = _get_client()
    proj, updated = client.update_page(
        project,
        page_id,
        name=name.strip(),
        access=access,
        color=color.strip(),
    )
    project_id = str(proj["id"])
    return _summarize_page(client, project_id, updated)


@tool
def replace_page_content(
    project: str,
    page_id: str,
    markdown: str = "",
    markdown_file: str = "",
    description_html: str = "",
    new_name: str = "",
    archive_old: bool = True,
    force_recreate: bool = False,
    strip_leading_h1: bool = True,
) -> dict[str, Any]:
    """替换指定页面的正文内容（自动兼容 Plane CE 协同二进制文档限制）。

    工作原理：
    1. 检查原页面是否已经生成 description_binary（在浏览器打开编辑过）；
    2. 若尚未生成 description_binary 且 force_recreate=False，则原地 PATCH 更新正文并保持原链接不变；
    3. 若已存在 description_binary（Plane CE 直接 PATCH description_html 不会覆盖编辑器内容），
       则自动以新内容创建同名（或 new_name）新页面，并按 archive_old 参数归档旧页面。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        page_id: 原页面 UUID。
        markdown: 新 Markdown 正文（与 markdown_file / description_html 三选一）。
        markdown_file: 本地 UTF-8 Markdown 文件路径。
        description_html: 新 HTML 正文。
        new_name: 可选新标题，留空沿用原页面标题。
        archive_old: 当触发重建替换时，是否自动归档旧页面，默认 True。
        force_recreate: 是否强制走“新建页面 + 归档旧页面”模式，默认 False。
        strip_leading_h1: 转换 Markdown 时是否去除开头一级标题，默认 True。
    """
    html = resolve_page_html(
        markdown=markdown,
        markdown_file=markdown_file,
        description_html=description_html,
        strip_leading_h1=strip_leading_h1,
    )
    client = _get_client()
    proj, old_page, binary_size = client.get_page(project, page_id)
    project_id = str(proj["id"])
    target_name = new_name.strip() or str(old_page.get("name") or "").strip()
    old_access = old_page.get("access")
    target_access = 1 if old_access == 1 else 0

    if binary_size == 0 and not force_recreate:
        _, updated = client.update_page(
            project_id,
            page_id,
            name=target_name,
            description_html=html,
        )
        return {
            "mode": "in_place_patch",
            "page": _summarize_page(client, project_id, updated),
            "description_html_length": len(html),
            "note": "原页面尚未生成协同二进制数据，已原地更新正文，原链接保持不变。",
        }

    _, created = client.create_page(
        project_id,
        name=target_name,
        description_html=html,
        access=target_access,
        color=str(old_page.get("color") or ""),
    )
    archived_old = False
    if archive_old and not old_page.get("archived_at"):
        client.archive_page(project_id, page_id, archive=True)
        archived_old = True

    return {
        "mode": "recreate_and_archive",
        "new_page": _summarize_page(client, project_id, created),
        "old_page_id": page_id,
        "old_page_archived": archived_old,
        "old_binary_bytes": binary_size,
        "description_html_length": len(html),
        "note": (
            "原页面已存在协同编辑二进制内容（Plane CE 不支持直接 HTTP PATCH 覆盖），"
            "已自动创建新页面" + ("并归档旧页面。" if archived_old else "（保留旧页面未归档）。")
        ),
    }


@tool
def archive_page(project: str, page_id: str, archive: bool = True) -> dict[str, Any]:
    """归档或恢复指定页面。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        page_id: 页面 UUID。
        archive: True=归档（默认），False=取消归档恢复。
    """
    client = _get_client()
    return client.archive_page(project, page_id, archive=archive)


@tool
def delete_page(project: str, page_id: str, auto_archive: bool = False) -> dict[str, Any]:
    """永久删除指定页面（Plane 要求页面必须先归档）。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        page_id: 页面 UUID。
        auto_archive: 若为 True，则先自动归档再删除；默认 False 防止误删。
    """
    client = _get_client()
    return client.delete_page(project, page_id, auto_archive=auto_archive)


@tool
def set_page_lock(project: str, page_id: str, locked: bool = True) -> dict[str, Any]:
    """锁定或解锁指定页面。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        page_id: 页面 UUID。
        locked: True=锁定，False=解锁。
    """
    client = _get_client()
    return client.set_page_lock(project, page_id, locked=locked)


@tool
def get_guest_allowed_states(project: str) -> dict[str, Any]:
    """查询指定项目的“外协可操作状态”配置与当前生效的状态白名单。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
    """
    client = _get_client()
    return client.get_guest_allowed_states(project)


@tool
def set_guest_allowed_states(
    project: str,
    states: list[str] | None = None,
    reset_to_default: bool = False,
) -> dict[str, Any]:
    """配置或重置指定项目的“外协可操作状态”白名单（仅项目管理员可用）。

    Args:
        project: 项目 UUID、项目标识（如 RX003）或项目名称。
        states: 允许外协在【外协】工作项上流转的状态名称列表（如 ["待测试", "测试中", "不通过", "已完成"]）或状态 UUID 列表。
        reset_to_default: 为 True 时清空自定义配置并恢复默认白名单（待测试/测试中/不通过/已完成）。
    """
    client = _get_client()
    return client.set_guest_allowed_states(project, states=states, reset_to_default=reset_to_default)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
