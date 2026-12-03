"""Plane 社区版（CE）内部会话客户端，封装登录、CSRF、项目解析与页面操作。"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from plane_pages_mcp.config import PlanePagesConfig

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) plane-pages-mcp/0.1"
)


class PlaneAuthError(RuntimeError):
    """Plane 会话认证失败。"""


class PlaneApiError(RuntimeError):
    """Plane 内部接口调用异常。"""

    def __init__(self, message: str, status_code: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def _is_csrf_failure(resp: httpx.Response) -> bool:
    """Django CSRF 校验失败时返回 HTML 错误页（非 JSON），正文包含 CSRF 字样。"""
    content_type = resp.headers.get("content-type", "")
    if "application/json" in content_type:
        return False
    return "csrf" in resp.text[:2000].lower()


def _extract_error_reason(resp: httpx.Response) -> str:
    """从 Plane 错误响应中提取可读原因（优先取 error / detail / error_message 字段）。"""
    try:
        data = resp.json()
    except ValueError:
        text = re.sub(r"\s+", " ", resp.text or "").strip()
        return text[:300] or "（无响应正文）"

    if isinstance(data, dict):
        for key in ("error", "detail", "error_message", "message"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        parts: list[str] = []
        for key, val in data.items():
            if isinstance(val, list):
                val = "；".join(str(v) for v in val)
            parts.append(f"{key}: {val}")
        if parts:
            return "；".join(parts)[:300]
    if isinstance(data, list) and data:
        return "；".join(str(v) for v in data)[:300]
    return str(data)[:300]


class PlaneInternalClient:
    """通过账号密码维护 Plane Web 会话并调用内部 Pages API。"""

    def __init__(self, config: PlanePagesConfig) -> None:
        self.config = config
        self._client = httpx.Client(
            base_url=config.base_url,
            timeout=config.timeout,
            headers={"User-Agent": _USER_AGENT},
            follow_redirects=False,
        )
        self._authenticated = False
        self._csrf_token: str = ""
        self._project_cache: list[dict[str, Any]] | None = None

    def close(self) -> None:
        self._client.close()

    def _origin_headers(self, *, csrf_token: str = "") -> dict[str, str]:
        headers = {
            "Origin": self.config.base_url,
            "Referer": f"{self.config.base_url}/",
            "User-Agent": _USER_AGENT,
        }
        if csrf_token:
            headers["X-CSRFToken"] = csrf_token
        return headers

    def _fetch_csrf_token(self) -> str:
        resp = self._client.get("/auth/get-csrf-token/", headers={"User-Agent": _USER_AGENT})
        if resp.status_code == 429:
            raise PlaneAuthError(
                "获取 Plane CSRF Token 被限流（HTTP 429 RATE_LIMIT_EXCEEDED）："
                "同一 IP 的匿名请求或登录次数过多，请约 1 分钟后再试。"
            )
        if resp.status_code != 200:
            raise PlaneAuthError(
                f"获取 Plane CSRF Token 失败: HTTP {resp.status_code} - {resp.text[:300]}"
            )
        payload = resp.json()
        token = str(payload.get("csrf_token") or "").strip()
        if not token:
            raise PlaneAuthError(f"Plane /auth/get-csrf-token/ 未返回 csrf_token: {payload}")
        self._csrf_token = token
        return token

    def login(self, *, force: bool = False) -> dict[str, Any]:
        """使用邮箱和密码登录 Plane，建立会话 Cookie。"""
        if self._authenticated and not force:
            return self.get_current_user()

        self._client.cookies.clear()
        csrf = self._fetch_csrf_token()

        resp = self._client.post(
            "/auth/sign-in/",
            data={
                "csrfmiddlewaretoken": csrf,
                "email": self.config.email,
                "password": self.config.password,
            },
            headers={
                **self._origin_headers(csrf_token=csrf),
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )

        location = resp.headers.get("location", "")
        if location:
            parsed = urlparse(location)
            qs = parse_qs(parsed.query)
            if "error_code" in qs or "error_message" in qs:
                err_code = qs.get("error_code", [""])[0]
                err_msg = qs.get("error_message", [""])[0]
                raise PlaneAuthError(
                    f"Plane 登录失败（error_code={err_code}, error_message={err_msg}），"
                    "请检查 PLANE_EMAIL 与 PLANE_PASSWORD 是否正确。"
                )

        if resp.status_code not in (200, 302, 303):
            raise PlaneAuthError(
                f"Plane 登录返回异常状态码 HTTP {resp.status_code}: {resp.text[:300]}"
            )

        # 登录后刷新 CSRF Token，确保后续写操作使用新会话对应的 Token
        self._fetch_csrf_token()
        self._authenticated = True
        self._project_cache = None

        me = self.get_current_user()
        return me

    def _ensure_authenticated(self) -> None:
        if not self._authenticated:
            self.login()

    def _session_is_valid(self) -> bool:
        """用已登录会话请求 /api/users/me/，判断当前会话是否仍然有效。"""
        try:
            resp = self._client.get("/api/users/me/", headers=self._origin_headers())
        except httpx.HTTPError:
            return False
        return resp.status_code == 200

    def _should_relogin(self, resp: httpx.Response) -> bool:
        """判断失败响应是否由会话失效引起、需要重新登录。

        - 401：会话失效，需要重新登录；
        - 403 且为 Django CSRF 校验失败页：需要刷新会话与 CSRF；
        - 403 且 /api/users/me/ 已不可访问：会话过期（DRF 会话认证未登录时返回 403）；
        - 其余 403：会话有效，属于业务权限拒绝，不重新登录。
        """
        if resp.status_code == 401:
            return True
        if resp.status_code != 403:
            return False
        if _is_csrf_failure(resp):
            return True
        if self._session_is_valid():
            return False
        self._authenticated = False
        return True

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        expect_bytes: bool = False,
        _retried: bool = False,
    ) -> Any:
        self._ensure_authenticated()

        headers = self._origin_headers()
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            csrf = self._fetch_csrf_token()
            headers["X-CSRFToken"] = csrf
            if json_body is not None:
                headers["Content-Type"] = "application/json"

        resp = self._client.request(
            method=method.upper(),
            url=path,
            params=params,
            json=json_body,
            headers=headers,
        )

        # 仅在会话失效（401，或 403 但会话已不可用 / CSRF 校验失败）时重新登录并重试一次。
        # 普通的权限拒绝（403）直接返回原因，避免反复登录触发 Plane 匿名接口限流（429）。
        if not _retried and self._should_relogin(resp):
            self.login(force=True)
            return self._request(
                method,
                path,
                params=params,
                json_body=json_body,
                expect_bytes=expect_bytes,
                _retried=True,
            )

        if resp.status_code >= 400:
            reason = _extract_error_reason(resp)
            if resp.status_code == 403:
                prefix = "Plane 拒绝了该操作（HTTP 403，当前账号无权限）"
            elif resp.status_code == 429:
                prefix = "Plane 请求过于频繁被限流（HTTP 429），请稍后再试"
            else:
                prefix = f"Plane 接口调用失败（HTTP {resp.status_code}）"
            raise PlaneApiError(
                f"{prefix}：{reason}（{method.upper()} {path}）",
                status_code=resp.status_code,
                body=resp.text,
            )

        if expect_bytes:
            return resp.content

        if resp.status_code == 204 or not resp.content:
            return None

        content_type = resp.headers.get("content-type", "")
        if "application/json" in content_type:
            return resp.json()
        return resp.text

    def get_current_user(self) -> dict[str, Any]:
        resp = self._client.get("/api/users/me/", headers=self._origin_headers())
        if resp.status_code == 401:
            self._authenticated = False
            raise PlaneAuthError("当前 Plane 会话无效或已过期（/api/users/me/ 返回 401）。")
        if resp.status_code >= 400:
            raise PlaneApiError(
                f"获取当前用户失败: HTTP {resp.status_code} - {resp.text[:300]}",
                status_code=resp.status_code,
                body=resp.text,
            )
        return resp.json()

    def list_projects(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        if self._project_cache is not None and not refresh:
            return self._project_cache
        data = self._request("GET", f"/api/workspaces/{self.config.workspace_slug}/projects/")
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            projects = data["results"]
        elif isinstance(data, list):
            projects = data
        else:
            projects = []
        self._project_cache = projects
        return projects

    def resolve_project(self, project: str) -> dict[str, Any]:
        """支持传入项目 UUID、项目标识（如 RX003）或项目名称。"""
        needle = project.strip()
        if not needle:
            raise ValueError("project 参数不能为空，请传入项目 UUID、项目标识（如 RX003）或项目名称。")

        projects = self.list_projects()
        for item in projects:
            if item.get("id") == needle:
                return item
        needle_lower = needle.lower()
        for item in projects:
            if str(item.get("identifier", "")).lower() == needle_lower:
                return item
        for item in projects:
            if str(item.get("name", "")).lower() == needle_lower:
                return item

        # 刷新缓存后再查一次，避免新建项目未命中缓存
        projects = self.list_projects(refresh=True)
        for item in projects:
            if (
                item.get("id") == needle
                or str(item.get("identifier", "")).lower() == needle_lower
                or str(item.get("name", "")).lower() == needle_lower
            ):
                return item

        if _UUID_RE.match(needle):
            return {"id": needle, "identifier": "", "name": ""}

        available = ", ".join(
            f"{p.get('identifier')} ({p.get('name')})" for p in projects if p.get("id")
        )
        raise ValueError(f"未找到匹配项目 '{project}'。可用项目: {available or '无'}")

    def page_url(self, project_id: str, page_id: str) -> str:
        return f"{self.config.base_url}/{self.config.workspace_slug}/projects/{project_id}/pages/{page_id}/"

    def _project_pages_base(self, project_id: str) -> str:
        return f"/api/workspaces/{self.config.workspace_slug}/projects/{project_id}/pages/"

    def list_pages(self, project: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        data = self._request("GET", self._project_pages_base(project_id))
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            pages = data["results"]
        elif isinstance(data, list):
            pages = data
        else:
            pages = []
        return proj, pages

    def get_page(self, project: str, page_id: str) -> tuple[dict[str, Any], dict[str, Any], int]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        page = self._request("GET", f"{self._project_pages_base(project_id)}{page_id}/")
        binary_size = self.get_page_binary_size(project_id, page_id)
        return proj, page, binary_size

    def get_page_binary_size(self, project_id: str, page_id: str) -> int:
        try:
            raw = self._request(
                "GET",
                f"{self._project_pages_base(project_id)}{page_id}/description/",
                expect_bytes=True,
            )
            return len(raw) if isinstance(raw, (bytes, bytearray)) else 0
        except PlaneApiError:
            return 0

    def create_page(
        self,
        project: str,
        *,
        name: str,
        description_html: str,
        access: int = 0,
        color: str = "",
        is_locked: bool | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        payload: dict[str, Any] = {
            "name": name,
            "description_html": description_html,
            "access": access,
        }
        if color:
            payload["color"] = color
        if is_locked is not None:
            payload["is_locked"] = is_locked

        created = self._request(
            "POST",
            self._project_pages_base(project_id),
            json_body=payload,
        )
        return proj, created

    def update_page(
        self,
        project: str,
        page_id: str,
        *,
        name: str = "",
        description_html: str = "",
        access: int | None = None,
        color: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        payload: dict[str, Any] = {}
        if name:
            payload["name"] = name
        if description_html:
            payload["description_html"] = description_html
        if access is not None:
            payload["access"] = access
        if color:
            payload["color"] = color
        if not payload:
            raise ValueError("至少需要传入 name、description_html、access 或 color 之一。")

        updated = self._request(
            "PATCH",
            f"{self._project_pages_base(project_id)}{page_id}/",
            json_body=payload,
        )
        return proj, updated

    def archive_page(self, project: str, page_id: str, *, archive: bool = True) -> dict[str, Any]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        method = "POST" if archive else "DELETE"
        self._request(method, f"{self._project_pages_base(project_id)}{page_id}/archive/")
        return {
            "project_id": project_id,
            "page_id": page_id,
            "archived": archive,
            "url": self.page_url(project_id, page_id),
        }

    def delete_page(self, project: str, page_id: str, *, auto_archive: bool = False) -> dict[str, Any]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        if auto_archive:
            self._request("POST", f"{self._project_pages_base(project_id)}{page_id}/archive/")
        self._request("DELETE", f"{self._project_pages_base(project_id)}{page_id}/")
        return {
            "project_id": project_id,
            "page_id": page_id,
            "deleted": True,
        }

    def set_page_lock(self, project: str, page_id: str, *, locked: bool = True) -> dict[str, Any]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        method = "POST" if locked else "DELETE"
        self._request(method, f"{self._project_pages_base(project_id)}{page_id}/lock/")
        return {
            "project_id": project_id,
            "page_id": page_id,
            "is_locked": locked,
            "url": self.page_url(project_id, page_id),
        }

    def _project_detail_path(self, project_id: str) -> str:
        return f"/api/workspaces/{self.config.workspace_slug}/projects/{project_id}/"

    def get_project_detail(self, project: str) -> dict[str, Any]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        data = self._request("GET", self._project_detail_path(project_id))
        return data if isinstance(data, dict) else proj

    def list_project_states(self, project: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        proj = self.resolve_project(project)
        project_id = str(proj["id"])
        data = self._request("GET", f"{self._project_detail_path(project_id)}states/")
        states: list[dict[str, Any]] = []
        if isinstance(data, list):
            states = [s for s in data if isinstance(s, dict)]
        elif isinstance(data, dict):
            if isinstance(data.get("results"), list):
                states = [s for s in data["results"] if isinstance(s, dict)]
            else:
                for val in data.values():
                    if isinstance(val, list):
                        states.extend(s for s in val if isinstance(s, dict))
        states.sort(key=lambda item: float(item.get("sequence", 0) or 0))
        return proj, states

    def _format_guest_allowed_states(
        self, proj: dict[str, Any], states: list[dict[str, Any]]
    ) -> dict[str, Any]:
        configured_ids = [str(sid) for sid in (proj.get("guest_allowed_state_ids") or [])]
        effective_ids = [str(sid) for sid in (proj.get("effective_guest_allowed_state_ids") or [])]
        effective_set = set(effective_ids)
        all_states = [
            {
                "id": str(s.get("id", "")),
                "name": str(s.get("name", "")),
                "group": str(s.get("group", "")),
                "color": str(s.get("color", "")),
                "allowed_for_guest": str(s.get("id", "")) in effective_set,
            }
            for s in states
        ]
        effective_states = [s for s in all_states if s["allowed_for_guest"]]
        return {
            "project": {
                "id": str(proj.get("id", "")),
                "identifier": str(proj.get("identifier", "")),
                "name": str(proj.get("name", "")),
            },
            "is_custom": bool(configured_ids),
            "guest_allowed_state_ids": configured_ids,
            "effective_guest_allowed_state_ids": effective_ids,
            "effective_states": effective_states,
            "all_states": all_states,
        }

    def get_guest_allowed_states(self, project: str) -> dict[str, Any]:
        detail = self.get_project_detail(project)
        _, states = self.list_project_states(str(detail.get("id") or project))
        return self._format_guest_allowed_states(detail, states)

    def set_guest_allowed_states(
        self,
        project: str,
        *,
        states: list[str] | None = None,
        reset_to_default: bool = False,
    ) -> dict[str, Any]:
        proj, project_states = self.list_project_states(project)
        project_id = str(proj["id"])

        if reset_to_default or states == []:
            target_ids: list[str] = []
        else:
            if not states:
                raise ValueError("请提供要允许的状态名称或 ID 列表（states），或传 reset_to_default=True 恢复默认。")
            by_id = {str(s.get("id", "")).lower(): str(s.get("id", "")) for s in project_states}
            by_name = {str(s.get("name", "")).strip().lower(): str(s.get("id", "")) for s in project_states}
            target_ids = []
            seen: set[str] = set()
            unknown: list[str] = []
            for raw in states:
                token = str(raw).strip()
                if not token:
                    continue
                resolved = by_id.get(token.lower()) or by_name.get(token.lower())
                if not resolved:
                    unknown.append(token)
                    continue
                if resolved not in seen:
                    seen.add(resolved)
                    target_ids.append(resolved)
            if unknown:
                available = ", ".join(f"{s.get('name')} ({s.get('id')})" for s in project_states)
                raise ValueError(f"未找到匹配的项目状态: {', '.join(unknown)}。当前项目可用状态: {available}")

        updated = self._request(
            "PATCH",
            self._project_detail_path(project_id),
            json_body={"guest_allowed_state_ids": target_ids},
        )
        self._project_cache = None
        detail = updated if isinstance(updated, dict) else self.get_project_detail(project_id)
        return self._format_guest_allowed_states(detail, project_states)
