#!/usr/bin/env python3
"""Plane REST API v1 通用工作项拉取、传图附件、状态流转与闭环交付 CLI。"""

from __future__ import annotations

import argparse
import difflib
import html
import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

# 确保 Windows 终端输出不因 GBK 编码崩溃
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_CONFIG_PATH = Path.home() / ".gemini" / "config" / "plane-api.json"
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
KEY_RE = re.compile(r"^([A-Za-z0-9]+-\d+)$")
BROWSE_URL_RE = re.compile(
    r"^https?://[^/]+/([^/]+)/browse/([A-Za-z0-9]+-\d+)/?", re.IGNORECASE
)


class _ReadableHTMLParser(HTMLParser):
    """将 Plane 富文本 HTML 转为结构清晰的纯文本。"""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ol_stack: list[int] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag in ("h1", "h2", "h3", "h4"):
            level = int(tag[1])
            self.parts.append(f"\n{'#' * level} ")
        elif tag == "ol":
            self._ol_stack.append(0)
        elif tag == "ul":
            self._ol_stack.append(-1)
        elif tag == "li":
            indent = "  " * max(0, len(self._ol_stack) - 1)
            if self._ol_stack and self._ol_stack[-1] >= 0:
                self._ol_stack[-1] += 1
                self.parts.append(f"\n{indent}{self._ol_stack[-1]}. ")
            else:
                self.parts.append(f"\n{indent}- ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "code":
            self.parts.append("`")
        elif tag == "img":
            alt = attr_map.get("alt") or "图片"
            src = attr_map.get("src") or ""
            self.parts.append(f"\n[内嵌图片: {alt} | {src}]\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("h1", "h2", "h3", "h4", "p"):
            self.parts.append("\n")
        elif tag in ("ol", "ul") and self._ol_stack:
            self._ol_stack.pop()
            if not self._ol_stack:
                self.parts.append("\n")
        elif tag == "code":
            self.parts.append("`")

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)


def html_to_text(raw_html: str | None) -> str:
    """将富文本 HTML 转为可读文本。"""
    if not raw_html:
        return ""
    parser = _ReadableHTMLParser()
    parser.feed(raw_html)
    parser.close()
    text = "".join(parser.parts)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def format_inline_markup(text: str) -> str:
    """转义 HTML 并保留基础行内代码与加粗格式。"""
    escaped = html.escape(text)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    return escaped


def text_to_html(text: str) -> str:
    """将纯文本或基础 Markdown（标题/有序无序列表/段落）转换为简单安全的 Plane HTML。"""
    stripped = text.strip()
    if stripped.startswith("<") and stripped.endswith(">"):
        return stripped
    blocks: list[str] = []
    list_tag: str | None = None
    list_items: list[str] = []

    def flush_list() -> None:
        nonlocal list_tag
        if list_items and list_tag:
            blocks.append(f"<{list_tag}>" + "".join(list_items) + f"</{list_tag}>")
            list_items.clear()
        list_tag = None

    for line in stripped.splitlines():
        s = line.strip()
        if not s:
            flush_list()
            continue
        m_heading = re.match(r"^(#{1,4})\s+(.+)$", s)
        m_ol = re.match(r"^\d+\.\s+(.+)$", s)
        if m_heading:
            flush_list()
            level = len(m_heading.group(1))
            blocks.append(f"<h{level}>{format_inline_markup(m_heading.group(2).strip())}</h{level}>")
        elif s.startswith(("- ", "* ")):
            if list_tag != "ul":
                flush_list()
                list_tag = "ul"
            list_items.append(f"<li>{format_inline_markup(s[2:].strip())}</li>")
        elif m_ol:
            if list_tag != "ol":
                flush_list()
                list_tag = "ol"
            list_items.append(f"<li>{format_inline_markup(m_ol.group(1).strip())}</li>")
        else:
            flush_list()
            blocks.append(f"<p>{format_inline_markup(s)}</p>")
    flush_list()
    return "".join(blocks) or "<p></p>"


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, str]:
    """读取 Plane API 配置，环境变量优先于本地全局配置文件。"""
    file_cfg: dict[str, str] = {}
    if config_path.exists():
        file_cfg = json.loads(config_path.read_text(encoding="utf-8"))

    base_url = os.environ.get("PLANE_BASE_URL") or file_cfg.get("base_url", "")
    workspace = os.environ.get("PLANE_WORKSPACE") or file_cfg.get("default_workspace", "")
    api_key = os.environ.get("PLANE_API_KEY") or file_cfg.get("api_key", "")

    if not base_url or not api_key:
        raise RuntimeError(
            f"缺少 Plane 配置，请设置 PLANE_BASE_URL/PLANE_API_KEY 或检查 {config_path}"
        )
    return {
        "base_url": base_url.rstrip("/"),
        "workspace": workspace,
        "api_key": api_key,
    }


def parse_target(raw: str, default_workspace: str) -> tuple[str, str, str]:
    """解析输入目标，返回 (workspace, kind['key'|'uuid'], value)。"""
    val = raw.strip()
    m_url = BROWSE_URL_RE.match(val)
    if m_url:
        return m_url.group(1), "key", m_url.group(2).upper()
    m_key = KEY_RE.match(val)
    if m_key:
        if not default_workspace:
            raise ValueError("未配置 default_workspace，请通过 --workspace 指定")
        return default_workspace, "key", m_key.group(1).upper()
    if UUID_RE.match(val):
        if not default_workspace:
            raise ValueError("未配置 default_workspace，请通过 --workspace 指定")
        return default_workspace, "uuid", val.lower()
    raise ValueError(
        f"无法识别的工作项标识: {raw}（支持 RX003-1、浏览链接或 UUID）"
    )


class PlaneClient:
    """Plane REST API v1 轻量客户端。"""

    def __init__(self, base_url: str, api_key: str, workspace: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.workspace = workspace

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        raw_bytes: bool = False,
    ) -> Any:
        url = f"{self.base_url}/api/v1/workspaces/{self.workspace}{path}"
        headers = {"X-API-Key": self.api_key}
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read()
                if raw_bytes:
                    return body
                return json.loads(body.decode("utf-8")) if body else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Plane API {method} {path} 失败 ({exc.code}): {err_body}") from exc

    def resolve_issue(self, kind: str, value: str, project_id: str | None = None) -> dict[str, Any]:
        if kind == "key":
            return self.request("GET", f"/work-items/{urllib.parse.quote(value)}/")
        if not project_id:
            raise ValueError("使用工作项 UUID 时必须同时传入 --project <project_id>")
        return self.request("GET", f"/projects/{project_id}/issues/{value}/")

    def request_api(
        self,
        method: str,
        api_path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        """请求 /api/v1 根路径接口（如 /users/me/）。"""
        url = f"{self.base_url}/api/v1{api_path}"
        headers = {"X-API-Key": self.api_key}
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read()
                return json.loads(body.decode("utf-8")) if body else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Plane API {method} {api_path} 失败 ({exc.code}): {err_body}") from exc


def fetch_all_pages(
    client: PlaneClient,
    path: str,
    per_page: int = 100,
    max_pages: int = 50,
) -> list[dict[str, Any]]:
    """自动处理 Plane REST API v1 游标分页，拉取完整列表。"""
    results: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None
    sep = "&" if "?" in path else "?"
    for _ in range(max_pages):
        query = f"{path}{sep}per_page={per_page}"
        if cursor:
            query += f"&cursor={urllib.parse.quote(cursor)}"
        res = client.request("GET", query)
        if isinstance(res, list):
            results.extend(item for item in res if isinstance(item, dict))
            break
        if not isinstance(res, dict):
            break
        items = res.get("results")
        if isinstance(items, list):
            results.extend(item for item in items if isinstance(item, dict))
        next_cursor = res.get("next_cursor")
        if not res.get("next_page_results") or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(str(next_cursor))
        cursor = str(next_cursor)
    return results


def get_current_user_id(client: PlaneClient) -> str | None:
    """获取当前 API Key 对应的用户 UUID（用于创建周期默认 owned_by）。"""
    try:
        me = client.request_api("GET", "/users/me/")
        if isinstance(me, dict) and me.get("id"):
            return str(me["id"])
    except Exception:
        return None
    return None


def sanitize_filename(name: str) -> str:
    """清理附件文件名中的非法路径字符。"""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip()
    return cleaned or "attachment.bin"


GROUP_ORDER = {"backlog": 0, "unstarted": 1, "started": 2, "completed": 3}
STAGE_TARGET_GROUPS: dict[str, tuple[str, ...]] = {
    "plan": ("unstarted", "started"),
    "start": ("started",),
    "test": ("started",),
    "done": ("completed",),
}
QA_STATE_KEYWORDS = ("待测试", "待验收", "ready for qa", "ready for test", "qa", "review")
IN_QA_STATE_KEYWORDS = ("测试中", "testing", "in qa")


def find_qa_state(states: list[dict[str, Any]]) -> dict[str, Any] | None:
    """按常见名称优先匹配项目中的「待测试 / 待验收」状态。"""
    for kw in QA_STATE_KEYWORDS:
        for s in states:
            name = (s.get("name") or "").strip().lower()
            if name == kw or kw in name:
                return s
    return None


def get_project_states(client: PlaneClient, project_id: str) -> list[dict[str, Any]]:
    """获取项目下的工作流状态列表。"""
    states_res = client.request("GET", f"/projects/{project_id}/states/")
    states = states_res.get("results", states_res) if isinstance(states_res, dict) else states_res
    return sorted(states, key=lambda s: float(s.get("sequence") or 0))


def get_project_labels(client: PlaneClient, project_id: str) -> list[dict[str, Any]]:
    """实时获取项目下最新的全部标签列表。"""
    res = client.request("GET", f"/projects/{project_id}/labels/")
    labels = res.get("results", res) if isinstance(res, dict) else res
    return labels if isinstance(labels, list) else []


def get_project_cycles(client: PlaneClient, project_id: str) -> list[dict[str, Any]]:
    """实时获取项目下的全部周期列表。"""
    res = client.request("GET", f"/projects/{project_id}/cycles/")
    cycles = res.get("results", res) if isinstance(res, dict) else res
    return cycles if isinstance(cycles, list) else []


def get_project_members(client: PlaneClient, project_id: str) -> list[dict[str, Any]]:
    """实时获取项目成员列表。"""
    res = client.request("GET", f"/projects/{project_id}/members/")
    members = res if isinstance(res, list) else res.get("results", [])
    return members if isinstance(members, list) else []


def resolve_module(modules: list[dict[str, Any]], query: str) -> dict[str, Any]:
    """按 UUID、精确名称或唯一模糊名称匹配项目内模块。"""
    q = query.strip().lower()
    matched = [
        m
        for m in modules
        if (m.get("id") or "").lower() == q or (m.get("name") or "").strip().lower() == q
    ]
    if not matched:
        matched = [m for m in modules if q in (m.get("name") or "").strip().lower()]
    if len(matched) != 1:
        names = ", ".join(m.get("name") or "" for m in modules)
        raise RuntimeError(f"未能唯一匹配模块 '{query}'，当前项目可用模块: {names or '(无)'}")
    return matched[0]


def resolve_cycle(cycles: list[dict[str, Any]], query: str) -> dict[str, Any]:
    """按 UUID、精确名称、精确版本号或唯一模糊名称匹配项目内周期。"""
    q = query.strip().lower()
    matched = [
        c
        for c in cycles
        if (c.get("id") or "").lower() == q or (c.get("name") or "").strip().lower() == q
    ]
    if not matched:
        q_ver = q if q.startswith("v") else f"v{q}"
        matched = [
            c
            for c in cycles
            if (parse_cycle_name(c.get("name") or "") or {}).get("version", "").lower() == q_ver
        ]
    if not matched:
        matched = [c for c in cycles if q in (c.get("name") or "").strip().lower()]
    if len(matched) != 1:
        names = ", ".join(c.get("name") or "" for c in cycles)
        raise RuntimeError(f"未能唯一匹配周期 '{query}'，当前项目可用周期: {names or '(无)'}")
    return matched[0]


def resolve_member(members: list[dict[str, Any]], query: str) -> dict[str, Any]:
    """按 UUID、显示名、姓名或邮箱唯一匹配项目成员（兼容嵌套 member 字段）。"""
    q = query.strip().lower()
    normalized = [
        m.get("member") if isinstance(m.get("member"), dict) else m
        for m in members
        if isinstance(m, dict)
    ]
    matched = [
        m
        for m in normalized
        if q
        in {
            (m.get("id") or "").lower(),
            (m.get("display_name") or "").strip().lower(),
            (m.get("first_name") or "").strip().lower(),
            (m.get("last_name") or "").strip().lower(),
            (m.get("username") or "").strip().lower(),
            (m.get("email") or "").strip().lower(),
        }
    ]
    if len(matched) != 1:
        names = ", ".join(
            m.get("display_name") or m.get("first_name") or m.get("email") or m.get("id", "")
            for m in normalized
        )
        raise RuntimeError(f"未能唯一匹配成员 '{query}'，当前项目成员: {names or '(无)'}")
    return matched[0]


def parse_label_args(raw_values: list[str] | None) -> list[str]:
    """解析逗号/分号分隔或多次传入的标签参数。"""
    out: list[str] = []
    for raw in raw_values or []:
        for item in re.split(r"[,;，；\n]+", raw):
            s = item.strip()
            if s and s not in out:
                out.append(s)
    return out


def resolve_label(labels: list[dict[str, Any]], query: str) -> dict[str, Any]:
    """按 UUID 或名称唯一匹配项目内标签。"""
    q = query.strip().lower()
    matched = [
        lb
        for lb in labels
        if (lb.get("id") or "").lower() == q or (lb.get("name") or "").strip().lower() == q
    ]
    if len(matched) != 1:
        names = ", ".join(lb.get("name") or "" for lb in labels)
        raise RuntimeError(f"未能唯一匹配标签 '{query}'，当前项目可用标签: {names or '(无)'}")
    return matched[0]


def compute_updated_labels(
    current_ids: list[str],
    all_labels: list[dict[str, Any]],
    add_queries: list[str],
    remove_queries: list[str],
) -> tuple[list[str], list[str], list[str]]:
    """计算增删后的标签 ID 列表，返回 (new_ids, added_names, removed_names)。"""
    label_map = {lb["id"]: lb for lb in all_labels if lb.get("id")}
    new_ids = list(dict.fromkeys(current_ids or []))
    added_names: list[str] = []
    removed_names: list[str] = []

    for q in add_queries:
        lb = resolve_label(all_labels, q)
        lid = lb["id"]
        if lid not in new_ids:
            new_ids.append(lid)
            added_names.append(lb.get("name") or lid)

    for q in remove_queries:
        lb = resolve_label(all_labels, q)
        lid = lb["id"]
        if lid in new_ids:
            new_ids = [x for x in new_ids if x != lid]
            removed_names.append(lb.get("name") or label_map.get(lid, {}).get("name") or lid)

    return new_ids, added_names, removed_names


def resolve_project(client: PlaneClient, project_ref: str) -> dict[str, Any]:
    """按 UUID、项目标识（如 RX003）或项目名称解析项目。"""
    ref = project_ref.strip()
    if UUID_RE.match(ref):
        return client.request("GET", f"/projects/{ref.lower()}/")

    res = client.request("GET", "/projects/")
    projects = res.get("results", res) if isinstance(res, dict) else res
    q = ref.lower()
    matched = [
        p
        for p in projects
        if (p.get("identifier") or "").strip().lower() == q
        or (p.get("name") or "").strip().lower() == q
    ]
    if not matched:
        matched = [p for p in projects if q in (p.get("name") or "").strip().lower()]
    if len(matched) != 1:
        names = ", ".join(f"{p.get('identifier')}({p.get('name')})" for p in projects)
        raise RuntimeError(f"未能唯一匹配项目 '{project_ref}'，可用项目: {names}")
    return matched[0]


def get_project_modules(client: PlaneClient, project_id: str) -> list[dict[str, Any]]:
    """实时获取项目下最新的全部模块列表。"""
    res = client.request("GET", f"/projects/{project_id}/modules/")
    modules = res.get("results", res) if isinstance(res, dict) else res
    return modules if isinstance(modules, list) else []


def extract_module_brief(description: str | None, max_len: int = 110) -> tuple[str, str]:
    """从模块描述中提取【分组】与简短【范围】摘要。"""
    text = (description or "").strip()
    if not text:
        return "", ""
    group = ""
    m_group = re.search(r"【分组】\s*([^\n\r]+)", text)
    if m_group:
        group = m_group.group(1).strip()

    scope = ""
    m_scope = re.search(r"【范围】\s*([^\n\r]+)", text)
    if m_scope:
        scope = m_scope.group(1).strip()
    else:
        for line in text.splitlines():
            s = line.strip()
            if s and not s.startswith("【分组】"):
                scope = s
                break

    if len(scope) > max_len:
        scope = scope[: max_len - 1].rstrip() + "…"
    return group, scope


def serialize_module(mod: dict[str, Any], include_description: bool = True) -> dict[str, Any]:
    """标准化模块输出结构。"""
    group, brief = extract_module_brief(mod.get("description"))
    item: dict[str, Any] = {
        "id": mod.get("id"),
        "name": mod.get("name"),
        "status": mod.get("status"),
        "group": group,
        "brief": brief,
        "total_issues": mod.get("total_issues"),
        "completed_issues": mod.get("completed_issues"),
    }
    if include_description:
        item["description"] = (mod.get("description") or "").strip()
    return item


def find_issue_modules(
    client: PlaneClient,
    project_id: str,
    issue_id: str,
    modules: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """动态查询工作项所属模块（按 total_issues 剪枝并并发反查），返回 (命中模块, 全部模块)。"""
    all_modules = modules if modules is not None else get_project_modules(client, project_id)
    candidates = [
        m for m in all_modules if m.get("total_issues") is None or int(m.get("total_issues") or 0) > 0
    ]
    if not candidates:
        return [], all_modules

    def _check(mod: dict[str, Any]) -> dict[str, Any] | None:
        mid = mod.get("id")
        if not mid:
            return None
        try:
            items = fetch_all_pages(client, f"/projects/{project_id}/modules/{mid}/module-issues/")
            if any(
                (it.get("id") == issue_id or it.get("issue") == issue_id)
                for it in items
                if isinstance(it, dict)
            ):
                return mod
        except Exception:
            return None
        return None

    matched: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
        for res_mod in pool.map(_check, candidates):
            if res_mod is not None:
                matched.append(res_mod)
    return matched, all_modules


def find_issue_cycles(
    client: PlaneClient,
    project_id: str,
    issue_id: str,
    cycles: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """动态查询工作项所属周期（按 total_issues 剪枝并并发反查）。"""
    all_cycles = cycles if cycles is not None else get_project_cycles(client, project_id)
    candidates = [
        c for c in all_cycles if c.get("total_issues") is None or int(c.get("total_issues") or 0) > 0
    ]
    if not candidates:
        return []

    def _check(cyc: dict[str, Any]) -> dict[str, Any] | None:
        cid = cyc.get("id")
        if not cid:
            return None
        try:
            items = fetch_all_pages(client, f"/projects/{project_id}/cycles/{cid}/cycle-issues/")
            if any(
                (it.get("id") == issue_id or it.get("issue") == issue_id)
                for it in items
                if isinstance(it, dict)
            ):
                return cyc
        except Exception:
            return None
        return None

    matched: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
        for res_cyc in pool.map(_check, candidates):
            if res_cyc is not None:
                matched.append(res_cyc)
    return matched


def resolve_state(client: PlaneClient, project_id: str, target_state: str) -> dict[str, Any]:
    """按 UUID、名称或状态 group 唯一匹配项目内状态。"""
    states = get_project_states(client, project_id)

    query = target_state.strip().lower()
    matched = [
        s for s in states
        if s["id"].lower() == query or s["name"].strip().lower() == query
    ]
    if not matched:
        matched = [s for s in states if (s.get("group") or "").lower() == query]

    if len(matched) != 1:
        names = ", ".join(f"{s['name']}({s.get('group')})" for s in states)
        raise RuntimeError(f"未能唯一匹配状态 '{target_state}'，当前项目可用状态: {names}")
    return matched[0]


def pick_advance_state(
    states: list[dict[str, Any]], current_state_id: str | None, stage: str
) -> tuple[dict[str, Any] | None, str]:
    """按阶段安全向前挑选目标状态（单向只进不退，兼容中英文自定义状态名）。"""
    if stage not in STAGE_TARGET_GROUPS:
        raise ValueError(f"不支持的阶段 '{stage}'，可选: {', '.join(STAGE_TARGET_GROUPS)}")

    state_map = {s["id"]: s for s in states}
    cur = state_map.get(current_state_id or "", {})
    cur_group = (cur.get("group") or "").lower()
    cur_name = cur.get("name") or current_state_id or "未知"

    if cur_group not in GROUP_ORDER:
        return None, f"当前状态为 {cur_name} [{cur_group or 'unknown'}]，跳过自动推进"

    if stage == "test":
        candidate = find_qa_state(states)
        if not candidate:
            return None, f"项目未配置「待测试/待验收」状态，保持 {cur_name}"
        cur_name_lower = cur_name.strip().lower()
        if (
            cur_group == "completed"
            or cur.get("id") == candidate.get("id")
            or any(kw in cur_name_lower for kw in QA_STATE_KEYWORDS + IN_QA_STATE_KEYWORDS)
        ):
            return None, f"当前状态已处于 {cur_name} [{cur_group}]，无需重复或回退推进"
        return candidate, f"{cur_name} -> {candidate['name']}"

    candidate = None
    for grp in STAGE_TARGET_GROUPS[stage]:
        in_grp = [s for s in states if (s.get("group") or "").lower() == grp]
        if in_grp:
            candidate = in_grp[0]
            break

    if not candidate:
        return None, f"项目未配置阶段 '{stage}' 对应的目标状态，保持 {cur_name}"

    target_group = (candidate.get("group") or "").lower()
    if GROUP_ORDER[cur_group] >= GROUP_ORDER[target_group]:
        return None, f"当前状态已处于 {cur_name} [{cur_group}]，无需重复或回退推进"

    return candidate, f"{cur_name} -> {candidate['name']}"


def today_beijing() -> str:
    """返回北京时间当前日期（YYYY-MM-DD）。"""
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def compute_date_updates(
    issue: dict[str, Any],
    target_group: str | None,
    today_str: str | None = None,
    keep_target_date: bool = False,
) -> dict[str, str]:
    """根据目标状态组自动计算 start_date / target_date 更新字段。"""
    today = today_str or today_beijing()
    grp = (target_group or "").lower()
    updates: dict[str, str] = {}

    # 进入 Todo(unstarted) 及之后各阶段时，若尚未记录开始日期，则自动写入当天
    if grp in ("unstarted", "started", "completed") and not issue.get("start_date"):
        updates["start_date"] = today

    # 进入完成(completed)阶段时，记录实际完成日期（除非显式保留原截止日期）
    if grp == "completed" and not keep_target_date:
        updates["target_date"] = today

    return updates


def advance_issue_stage(
    client: PlaneClient,
    issue: dict[str, Any],
    stage: str,
    states: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """安全将工作项状态单向推进到指定阶段对应状态，并同步补齐起止日期。"""
    pid = issue["project"]
    all_states = states if states is not None else get_project_states(client, pid)
    target, reason = pick_advance_state(all_states, issue.get("state"), stage)

    state_map = {s["id"]: s for s in all_states}
    effective_state = target or state_map.get(issue.get("state") or "", {})
    effective_group = (effective_state.get("group") or "").lower()
    date_updates = compute_date_updates(issue, effective_group)

    patch_payload: dict[str, Any] = dict(date_updates)
    if target:
        patch_payload["state"] = target["id"]

    if patch_payload:
        updated = client.request(
            "PATCH",
            f"/projects/{pid}/issues/{issue['id']}/",
            payload=patch_payload,
        )
        for k in ("start_date", "target_date", "state"):
            if k in updated:
                issue[k] = updated[k]
            elif k in patch_payload:
                issue[k] = patch_payload[k]

    if date_updates:
        date_note = ", ".join(f"{k}={v}" for k, v in date_updates.items())
        reason = f"{reason} | 日期记录: {date_note}"

    return target, reason


def build_multipart_form_data(
    fields: dict[str, Any],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> tuple[bytes, str]:
    """按 S3 预签名 POST 要求构造 multipart/form-data 请求体（表单字段置于文件之前）。"""
    boundary = f"----PlaneBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )
    safe_name = filename.replace('"', "_")
    chunks.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def upload_attachment(
    client: PlaneClient, project_id: str, issue_id: str, file_path: Path
) -> dict[str, Any]:
    """执行两步预签名上传并确认工作项附件，失败时自动清理残留记录。"""
    if not file_path.is_file():
        raise FileNotFoundError(f"附件文件不存在: {file_path}")
    file_bytes = file_path.read_bytes()
    size = len(file_bytes)
    if size == 0:
        raise ValueError(f"附件文件为空: {file_path}")
    if size > MAX_ATTACHMENT_BYTES:
        raise ValueError(f"附件大小 {size} 字节超过限制 ({MAX_ATTACHMENT_BYTES} 字节): {file_path}")

    mime, _ = mimetypes.guess_type(file_path.name)
    content_type = mime or "application/octet-stream"

    presign = client.request(
        "POST",
        f"/projects/{project_id}/work-items/{issue_id}/attachments/",
        payload={"name": file_path.name, "size": size, "type": content_type},
    )
    att_id = presign["attachment"]["id"]
    upload_data = presign["upload_data"]

    try:
        body, mp_ct = build_multipart_form_data(
            upload_data["fields"], "file", file_path.name, file_bytes, content_type
        )
        req = urllib.request.Request(
            upload_data["url"],
            data=body,
            headers={"Content-Type": mp_ct, "Content-Length": str(len(body))},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status not in (200, 201, 204):
                raise RuntimeError(f"存储端上传返回异常状态: {resp.status}")

        client.request(
            "PATCH",
            f"/projects/{project_id}/work-items/{issue_id}/attachments/{att_id}/",
            payload={"is_uploaded": True},
        )
    except Exception:
        # 补偿清理未上传成功的空附件记录，避免网页端计入无效附件
        try:
            client.request(
                "DELETE",
                f"/projects/{project_id}/work-items/{issue_id}/attachments/{att_id}/",
            )
        except Exception:
            pass
        raise

    asset_url = (
        f"{client.base_url}/api/assets/v2/workspaces/{client.workspace}"
        f"/projects/{project_id}/issues/{issue_id}/attachments/{att_id}/"
    )
    return {
        "id": att_id,
        "name": file_path.name,
        "size": size,
        "type": content_type,
        "asset_url": asset_url,
    }


def read_git_context() -> str | None:
    """尝试读取当前工作目录最近一次 Git 提交信息（非 Git 仓库返回 None）。"""
    try:
        proc = subprocess.run(
            ["git", "log", "-1", "--pretty=format:%h %s (%an)"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
            prefix = f"[{branch}] " if branch else ""
            return f"{prefix}{proc.stdout.strip()}"
    except Exception:
        return None
    return None


def check_acceptance_boxes(description_html: str) -> tuple[str, int]:
    """将工作项正文中的未勾选验收项更新为已勾选（同时兼容纯文本 [ ] 与 Plane 原生 TipTap taskItem 复选框）。"""
    if not description_html:
        return description_html, 0
    # 1. 兼容纯文本 "[ ] " 与 HTML 标签内部前缀 "[ ] "
    updated, plain_count = re.subn(r"\[\s\]\s", "[x] ", description_html)
    # 2. 兼容 Plane 网页端 TipTap 原生 taskList 复选框：data-checked="false"
    updated, tiptap_count = re.subn(
        r"""data-checked=(["'])false\1""",
        r'data-checked=\1true\1',
        updated,
        flags=re.IGNORECASE,
    )
    if tiptap_count > 0:
        updated = re.sub(
            r"""(<li[^>]*data-checked=["']true["'][^>]*>.*?<input\b(?![^>]*\bchecked\b)[^>]*type=["']checkbox["'][^>]*)(>)""",
            r'\1 checked="checked"\2',
            updated,
            flags=re.IGNORECASE | re.DOTALL,
        )
    return updated, plain_count + tiptap_count


def build_image_blocks(uploaded_items: list[dict[str, Any]]) -> str:
    """将已上传的附件（尤其是图片）渲染为带内嵌图的评论 HTML 片段。"""
    if not uploaded_items:
        return ""
    blocks: list[str] = []
    for item in uploaded_items:
        name = html.escape(item["name"])
        url = html.escape(item["asset_url"])
        if str(item.get("type", "")).startswith("image/"):
            blocks.append(f"<p><strong>{name}</strong></p><p><img src=\"{url}\" alt=\"{name}\" /></p>")
        else:
            blocks.append(f"<p>已上传附件：<code>{name}</code></p>")
    return "".join(blocks)


def build_delivery_html(
    summary: str,
    files: list[str],
    test_result: str | None,
    commit_info: str | None,
    notes: str | None,
    uploaded_images: list[dict[str, Any]],
    start_date: str | None = None,
    target_date: str | None = None,
) -> str:
    """生成标准化交付闭环评论 HTML。"""
    parts: list[str] = [f"<p><strong>交付摘要</strong>：{format_inline_markup(summary)}</p>"]

    if start_date or target_date:
        span = f"{start_date or '-'} ~ {target_date or '-'}"
        parts.append(f"<p><strong>计划周期</strong>：<code>{html.escape(span)}</code></p>")

    if files:
        items = "".join(f"<li><code>{html.escape(f)}</code></li>" for f in files)
        parts.append(f"<p><strong>涉及文件</strong>：</p><ul>{items}</ul>")

    if test_result:
        parts.append(f"<p><strong>验证与测试</strong>：{format_inline_markup(test_result)}</p>")

    if commit_info:
        parts.append(f"<p><strong>代码提交</strong>：<code>{html.escape(commit_info)}</code></p>")

    if uploaded_images:
        parts.append("<p><strong>修复后验证截图</strong>：</p>")
        parts.append(build_image_blocks(uploaded_images))

    if notes:
        parts.append(f"<p><strong>备注说明</strong>：{format_inline_markup(notes)}</p>")

    return "".join(parts)


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    issue_id = issue["id"]
    pid = issue["project"]
    seq = issue.get("sequence_id")

    project = client.request("GET", f"/projects/{pid}/")
    identifier = project.get("identifier") or ""
    issue_key = f"{identifier}-{seq}" if identifier and seq else val

    states = get_project_states(client, pid)
    state_map = {s["id"]: s for s in states}

    state_transition_msg: str | None = None
    if args.stage:
        advanced, state_transition_msg = advance_issue_stage(client, issue, args.stage, states)
        if advanced:
            issue["state"] = advanced["id"]

    members_res = client.request("GET", f"/projects/{pid}/members/")
    members = members_res if isinstance(members_res, list) else members_res.get("results", [])
    member_map = {m["id"]: m for m in members}

    all_labels: list[dict[str, Any]] = []
    try:
        all_labels = get_project_labels(client, pid)
    except Exception:
        all_labels = []
    label_map = {lb["id"]: lb for lb in all_labels if lb.get("id")}
    issue_labels = [
        {
            "id": lid,
            "name": label_map.get(lid, {}).get("name") or lid,
            "color": label_map.get(lid, {}).get("color"),
            "description": label_map.get(lid, {}).get("description") or "",
        }
        for lid in (issue.get("labels") or [])
    ]

    comments_res = client.request("GET", f"/projects/{pid}/issues/{issue_id}/comments/")
    comments = comments_res.get("results", []) if isinstance(comments_res, dict) else comments_res

    attachments = client.request("GET", f"/projects/{pid}/work-items/{issue_id}/attachments/")
    if isinstance(attachments, dict):
        attachments = attachments.get("results", [])

    matched_modules: list[dict[str, Any]] = []
    all_modules: list[dict[str, Any]] = []
    if not args.no_modules:
        try:
            matched_modules, all_modules = find_issue_modules(client, pid, issue_id)
        except Exception:
            matched_modules, all_modules = [], []

    matched_cycles: list[dict[str, Any]] = []
    try:
        matched_cycles = find_issue_cycles(client, pid, issue_id)
    except Exception:
        matched_cycles = []

    parent_issue: dict[str, Any] | None = None
    parent_id = issue.get("parent")
    if parent_id:
        try:
            p_raw = client.request("GET", f"/projects/{pid}/issues/{parent_id}/")
            p_seq = p_raw.get("sequence_id")
            p_key = f"{identifier}-{p_seq}" if identifier and p_seq else parent_id
            parent_issue = {
                "id": parent_id,
                "key": p_key,
                "title": p_raw.get("name"),
            }
        except Exception:
            parent_issue = {"id": parent_id, "key": parent_id, "title": None}

    # 将附件下载到独立临时目录（或显式传入目录），避免污染业务代码仓库
    out_dir = (
        Path(args.out_dir)
        if args.out_dir
        else Path(tempfile.gettempdir()) / "plane_exec" / issue_key
    )
    downloaded: list[dict[str, Any]] = []
    if attachments and not args.no_download:
        out_dir.mkdir(parents=True, exist_ok=True)
        for idx, att in enumerate(attachments, 1):
            attrs = att.get("attributes") or {}
            orig_name = attrs.get("name") or f"attachment_{idx}"
            mime = attrs.get("type") or ""
            att_id = att["id"]
            if args.images_only and not mime.startswith("image/"):
                continue
            raw = client.request(
                "GET",
                f"/projects/{pid}/work-items/{issue_id}/attachments/{att_id}/",
                raw_bytes=True,
            )
            local_path = out_dir / f"{idx:02d}_{sanitize_filename(orig_name)}"
            local_path.write_bytes(raw)
            downloaded.append(
                {
                    "id": att_id,
                    "name": orig_name,
                    "type": mime,
                    "size": len(raw),
                    "local_path": str(local_path),
                }
            )

    cur_state = state_map.get(issue.get("state"), {})
    assignees = [
        member_map.get(uid, {}).get("display_name")
        or member_map.get(uid, {}).get("first_name")
        or uid
        for uid in (issue.get("assignees") or [])
    ]

    result = {
        "workspace": ws,
        "issue_key": issue_key,
        "issue_id": issue_id,
        "project_id": pid,
        "project_name": project.get("name"),
        "browse_url": f"{cfg['base_url']}/{ws}/browse/{issue_key}/",
        "title": issue.get("name"),
        "priority": issue.get("priority"),
        "state": {
            "id": issue.get("state"),
            "name": cur_state.get("name"),
            "group": cur_state.get("group"),
        },
        "state_transition": state_transition_msg,
        "start_date": issue.get("start_date"),
        "target_date": issue.get("target_date"),
        "available_states": [
            {"id": s["id"], "name": s["name"], "group": s.get("group")} for s in states
        ],
        "labels": issue_labels,
        "available_labels": [
            {
                "id": lb.get("id"),
                "name": lb.get("name"),
                "color": lb.get("color"),
                "description": lb.get("description") or "",
            }
            for lb in all_labels
        ],
        "assignees": assignees,
        "description_text": html_to_text(issue.get("description_html")),
        "description_html": issue.get("description_html"),
        "comments": [
            {
                "id": c.get("id"),
                "created_at": c.get("created_at"),
                "actor": member_map.get(c.get("actor"), {}).get("display_name") or c.get("actor"),
                "text": html_to_text(c.get("comment_html")),
            }
            for c in comments
        ],
        "attachments": downloaded
        or [
            {
                "id": a.get("id"),
                "name": (a.get("attributes") or {}).get("name"),
                "type": (a.get("attributes") or {}).get("type"),
                "size": a.get("size"),
            }
            for a in attachments
        ],
        "modules": [serialize_module(m, include_description=True) for m in matched_modules],
        "cycles": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "start_date": c.get("start_date"),
                "end_date": c.get("end_date"),
            }
            for c in matched_cycles
        ],
        "parent": parent_issue,
        "project_modules_index": [
            serialize_module(m, include_description=False) for m in all_modules
        ],
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 工作项：{result['issue_key']} ===")
    print(f"标题: {result['title']}")
    print(f"项目: {result['project_name']} ({result['project_id']})")
    print(f"链接: {result['browse_url']}")
    print(f"状态: {result['state']['name']} [{result['state']['group']}] | 优先级: {result['priority']}")
    print(f"日期: 开始={issue.get('start_date') or '未设置'} | 截止={issue.get('target_date') or '未设置'}")
    if state_transition_msg:
        print(f"自动流转: {state_transition_msg}")
    print(f"经办人: {', '.join(assignees) if assignees else '未分配'}")
    if result["cycles"]:
        cyc_str = ", ".join(
            f"{c['name']} ({(c.get('start_date') or '')[:10] or '-'} ~ {(c.get('end_date') or '')[:10] or '-'})"
            for c in result["cycles"]
        )
        print(f"所属周期: {cyc_str}")
    if result["parent"]:
        p = result["parent"]
        print(f"父工作项: {p['key']}" + (f" {p['title']}" if p.get("title") else ""))
    label_names = ", ".join(lb["name"] for lb in result["labels"] if lb.get("name"))
    print(f"标签: {label_names or '未打标签'}")
    if result["available_labels"]:
        avail_label_names = ", ".join(
            lb["name"] for lb in result["available_labels"] if lb.get("name")
        )
        print(f"可用标签: {avail_label_names}")
    if not args.no_modules:
        mod_names = ", ".join(m["name"] for m in result["modules"] if m.get("name"))
        print(f"所属模块: {mod_names or '未归属模块'}")
    print(f"可用状态: {', '.join(s['name'] for s in result['available_states'])}")
    print("\n--- 需求描述 ---")
    print(result["description_text"] or "(无描述)")

    if not args.no_modules:
        proj_ref = identifier or pid
        if result["modules"]:
            print(f"\n--- 所属模块上下文 ({len(result['modules'])}) ---")
            for m in result["modules"]:
                grp_tag = f" | 分组: {m['group']}" if m.get("group") else ""
                print(f"\n## {m['name']} [{m.get('status') or 'unknown'}]{grp_tag}")
                print(m.get("description") or "(该模块暂无详细说明)")
            print(
                f"\n（提示：如需查阅【边界】中提到的关联模块，可运行: "
                f'plane_cli.py modules {proj_ref} --name "<模块名>"）'
            )
        elif result["project_modules_index"]:
            print(
                f"\n--- 项目最新模块目录（当前工作项未归属模块，共 {len(result['project_modules_index'])} 个） ---"
            )
            for m in result["project_modules_index"]:
                grp = f"[{m['group']}] " if m.get("group") else ""
                brief = f" — {m['brief']}" if m.get("brief") else ""
                print(f"- {grp}{m['name']} ({m.get('status') or 'unknown'}){brief}")
            print(
                f"（提示：可运行 plane_cli.py modules {proj_ref} --name \"<模块名>\" 查看完整模块约束与代码入口）"
            )

    if result["attachments"]:
        print("\n--- 附件 / 截图 ---")
        for a in result["attachments"]:
            loc = a.get("local_path") or "(未下载)"
            print(f"- {a.get('name')} ({a.get('type')}, {a.get('size')} bytes) -> {loc}")

    if result["comments"]:
        print(f"\n--- 历史评论 ({len(result['comments'])}) ---")
        for c in result["comments"]:
            print(f"[{c['created_at']}] {c['actor']}: {c['text']}")
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    pid = issue["project"]
    issue_id = issue["id"]
    chosen = resolve_state(client, pid, args.state)

    patch_payload: dict[str, Any] = {"state": chosen["id"]}
    date_updates = compute_date_updates(issue, chosen.get("group"))
    patch_payload.update(date_updates)

    updated = client.request(
        "PATCH",
        f"/projects/{pid}/issues/{issue_id}/",
        payload=patch_payload,
    )
    date_info = f" | 日期: {date_updates}" if date_updates else ""
    print(
        f"状态已更新: {val} -> {chosen['name']} ({chosen['id']}){date_info} | updated_at={updated.get('updated_at')}"
    )
    return 0


def cmd_advance(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    pid = issue["project"]
    issue_id = issue["id"]
    advanced, msg = advance_issue_stage(client, issue, args.stage)
    if advanced:
        print(f"状态已推进 [{args.stage}]: {val} ({msg}) | state_id={advanced['id']}")
    else:
        print(f"状态未变更 [{args.stage}]: {val} ({msg})")

    add_q = parse_label_args(args.add_label)
    remove_q = parse_label_args(args.remove_label)
    if add_q or remove_q:
        all_labels = get_project_labels(client, pid)
        new_ids, added, removed = compute_updated_labels(
            issue.get("labels") or [], all_labels, add_q, remove_q
        )
        if added or removed:
            client.request(
                "PATCH",
                f"/projects/{pid}/issues/{issue_id}/",
                payload={"labels": new_ids},
            )
            parts: list[str] = []
            if added:
                parts.append("+" + ", +".join(added))
            if removed:
                parts.append("-" + ", -".join(removed))
            print(f"标签已更新: {val} ({' | '.join(parts)})")
        else:
            print(f"标签无变更: {val}")
    return 0


def cmd_comment(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    if args.file:
        raw_text = Path(args.file).read_text(encoding="utf-8")
    elif args.text:
        raw_text = args.text
    else:
        raise ValueError("必须提供 --text 或 --file")

    issue = client.resolve_issue(kind, val, args.project)
    pid = issue["project"]
    issue_id = issue["id"]

    created = client.request(
        "POST",
        f"/projects/{pid}/issues/{issue_id}/comments/",
        payload={"comment_html": text_to_html(raw_text)},
    )
    print(f"评论发表成功: comment_id={created.get('id')} | created_at={created.get('created_at')}")
    return 0


def cmd_attach(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    pid = issue["project"]
    issue_id = issue["id"]

    uploaded = [upload_attachment(client, pid, issue_id, Path(p)) for p in args.files]
    for item in uploaded:
        print(
            f"附件上传成功: {item['name']} ({item['size']} bytes) | id={item['id']} | url={item['asset_url']}"
        )

    if args.comment:
        comment_html = f"<p>{format_inline_markup(args.comment)}</p>" + build_image_blocks(uploaded)
        created = client.request(
            "POST",
            f"/projects/{pid}/issues/{issue_id}/comments/",
            payload={"comment_html": comment_html},
        )
        print(f"配图评论发表成功: comment_id={created.get('id')}")
    return 0


def cmd_close(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    pid = issue["project"]
    issue_id = issue["id"]

    uploaded_images: list[dict[str, Any]] = []
    for img in args.image or []:
        uploaded_images.append(upload_attachment(client, pid, issue_id, Path(img)))

    file_list: list[str] = []
    for raw in args.files or []:
        file_list.extend(x.strip() for x in re.split(r"[,;，；\n]+", raw) if x.strip())

    checked_count = 0
    patch_payload: dict[str, Any] = {}
    if args.check_criteria:
        new_html, checked_count = check_acceptance_boxes(issue.get("description_html") or "")
        if checked_count > 0:
            patch_payload["description_html"] = new_html

    chosen_state = None
    target_group = "completed"
    keep_target = args.keep_target_date
    if args.mode == "qa":
        keep_target = True
        if args.state and args.state.strip().lower() != "none":
            chosen_state = resolve_state(client, pid, args.state)
        elif args.state is None:
            all_states = get_project_states(client, pid)
            chosen_state = find_qa_state(all_states)
            if not chosen_state:
                names = ", ".join(s.get("name") or "" for s in all_states)
                raise RuntimeError(
                    f"项目未配置「待测试/待验收」状态，请显式传入 --state。当前可用状态: {names}"
                )
        if chosen_state:
            patch_payload["state"] = chosen_state["id"]
            target_group = chosen_state.get("group") or "started"
    else:
        if args.state is None:
            all_states = get_project_states(client, pid)
            completed_states = [
                s for s in all_states if (s.get("group") or "").lower() == "completed"
            ]
            if len(completed_states) == 1:
                chosen_state = completed_states[0]
            else:
                preferred = ("done", "已完成", "完成", "completed")
                matched_done = [
                    s
                    for s in completed_states
                    if (s.get("name") or "").strip().lower() in preferred
                ]
                if len(matched_done) == 1:
                    chosen_state = matched_done[0]
                else:
                    chosen_state = resolve_state(client, pid, "Done")
            patch_payload["state"] = chosen_state["id"]
            target_group = chosen_state.get("group") or "completed"
        elif args.state.strip().lower() != "none":
            chosen_state = resolve_state(client, pid, args.state)
            patch_payload["state"] = chosen_state["id"]
            target_group = chosen_state.get("group") or "completed"

    date_updates = compute_date_updates(
        issue,
        target_group,
        keep_target_date=keep_target,
    )
    patch_payload.update(date_updates)

    added_labels: list[str] = []
    removed_labels: list[str] = []
    add_q = parse_label_args(args.add_label)
    remove_q = parse_label_args(args.remove_label)
    if add_q or remove_q:
        all_labels = get_project_labels(client, pid)
        new_label_ids, added_labels, removed_labels = compute_updated_labels(
            issue.get("labels") or [], all_labels, add_q, remove_q
        )
        if added_labels or removed_labels:
            patch_payload["labels"] = new_label_ids

    final_start = date_updates.get("start_date") or issue.get("start_date")
    final_target = date_updates.get("target_date") or issue.get("target_date")

    commit_info = args.commit or (read_git_context() if args.auto_git else None)
    comment_html = build_delivery_html(
        summary=args.summary,
        files=file_list,
        test_result=args.test,
        commit_info=commit_info,
        notes=args.notes,
        uploaded_images=uploaded_images,
        start_date=final_start,
        target_date=final_target,
    )
    comment = client.request(
        "POST",
        f"/projects/{pid}/issues/{issue_id}/comments/",
        payload={"comment_html": comment_html},
    )

    attached_cycle_name: str | None = None
    completed_cycle_ver: str | None = None
    missing_cycle_hint: str | None = None
    if getattr(args, "cycle", None):
        all_cycles = get_project_cycles(client, pid)
        chosen_cycle = resolve_cycle(all_cycles, args.cycle)
        client.request(
            "POST",
            f"/projects/{pid}/cycles/{chosen_cycle['id']}/cycle-issues/",
            payload={"issues": [issue_id]},
        )
        attached_cycle_name = chosen_cycle.get("name") or chosen_cycle["id"]
        completed_cycle_ver = extract_cycle_version_label(chosen_cycle)
    elif args.mode == "done":
        try:
            all_cycles = get_project_cycles(client, pid)
            existing_cycles = find_issue_cycles(client, pid, issue_id, cycles=all_cycles)
            if existing_cycles:
                completed_cycle_ver = extract_cycle_version_label(existing_cycles[0])
            else:
                active_cycles = [c for c in all_cycles if classify_cycle_status(c) == "active"]
                if active_cycles:
                    active_names = ", ".join(c.get("name") or c.get("id", "") for c in active_cycles)
                    missing_cycle_hint = (
                        f"该工作项尚未归属任何版本周期（当前活跃周期: {active_names}），"
                        f"可运行 update {val} --cycle \"<周期名>\" 补挂防漏统计"
                    )
                else:
                    missing_cycle_hint = "该工作项尚未归属任何版本周期，建议核对是否需补挂至对应发版周期"
        except Exception:
            pass

    rollover_filled_ver: str | None = None
    rollover_filled_date: str | None = None
    if args.mode == "done" and completed_cycle_ver:
        base_desc = patch_payload.get("description_html", issue.get("description_html") or "")
        done_date = final_target or extract_completed_date_beijing(issue)
        updated_desc, did_fill = fill_rollover_completed_version(
            base_desc,
            completed_cycle_ver,
            completed_date=done_date,
        )
        if did_fill:
            patch_payload["description_html"] = updated_desc
            rollover_filled_ver = completed_cycle_ver
            rollover_filled_date = done_date

    if patch_payload:
        client.request("PATCH", f"/projects/{pid}/issues/{issue_id}/", payload=patch_payload)

    print(f"闭环完成: {val}")
    print(f"- 交付评论: comment_id={comment.get('id')}")
    if uploaded_images:
        print(f"- 验证截图: 已上传 {len(uploaded_images)} 个附件")
    if args.check_criteria:
        print(f"- 验收勾选: 已将 {checked_count} 项 [ ] 更新为 [x]")
    if chosen_state:
        print(f"- 状态流转: 已更新为 {chosen_state['name']} ({chosen_state['id']})")
    if added_labels or removed_labels:
        parts: list[str] = []
        if added_labels:
            parts.append("+" + ", +".join(added_labels))
        if removed_labels:
            parts.append("-" + ", -".join(removed_labels))
        print(f"- 标签变更: {' | '.join(parts)}")
    if attached_cycle_name:
        print(f"- 关联周期: {attached_cycle_name}")
    if rollover_filled_ver:
        date_suffix = f"（{rollover_filled_date}）" if rollover_filled_date else ""
        print(f"- 完成版本回填: 正文顶部周期流转块已自动回填完成版本 {rollover_filled_ver}{date_suffix}")
    if final_start or final_target:
        print(f"- 计划日期: {final_start or '-'} ~ {final_target or '-'}")
    if missing_cycle_hint:
        print(f"- 周期防漏提醒: {missing_cycle_hint}")
    return 0


def cmd_label(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    pid = issue["project"]
    issue_id = issue["id"]
    all_labels = get_project_labels(client, pid)
    label_map = {lb["id"]: lb for lb in all_labels if lb.get("id")}

    add_q = parse_label_args(args.add)
    remove_q = parse_label_args(args.remove)

    if not add_q and not remove_q:
        cur_ids = issue.get("labels") or []
        cur_names = [label_map.get(lid, {}).get("name") or lid for lid in cur_ids]
        print(f"=== 工作项标签：{val} ===")
        print(f"当前标签: {', '.join(cur_names) if cur_names else '未打标签'}")
        print(f"\n--- 项目可用标签 ({len(all_labels)}) ---")
        for lb in all_labels:
            desc = f" — {lb['description']}" if lb.get("description") else ""
            print(f"- {lb.get('name')} ({lb.get('color') or '-'}){desc}")
        return 0

    new_ids, added, removed = compute_updated_labels(
        issue.get("labels") or [], all_labels, add_q, remove_q
    )
    if added or removed:
        client.request(
            "PATCH",
            f"/projects/{pid}/issues/{issue_id}/",
            payload={"labels": new_ids},
        )
        final_names = [label_map.get(lid, {}).get("name") or lid for lid in new_ids]
        parts: list[str] = []
        if added:
            parts.append("+" + ", +".join(added))
        if removed:
            parts.append("-" + ", -".join(removed))
        print(
            f"标签已更新: {val} ({' | '.join(parts)}) | 当前标签: {', '.join(final_names) or '无'}"
        )
    else:
        cur_names = [label_map.get(lid, {}).get("name") or lid for lid in new_ids]
        print(f"标签无变更: {val} | 当前标签: {', '.join(cur_names) or '无'}")
    return 0


def cmd_modules(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    if not ws:
        raise ValueError("未配置 default_workspace，请通过 --workspace 指定")
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    project = resolve_project(client, args.project)
    pid = project["id"]
    identifier = project.get("identifier") or pid
    raw_modules = get_project_modules(client, pid)

    names_filter = [n.strip().lower() for n in (args.name or []) if n and n.strip()]
    if names_filter:
        selected = [
            m
            for m in raw_modules
            if any(
                q == (m.get("name") or "").strip().lower()
                or q in (m.get("name") or "").strip().lower()
                or q == (m.get("id") or "").lower()
                for q in names_filter
            )
        ]
    else:
        selected = raw_modules

    show_details = bool(names_filter or args.all_details)
    items = [serialize_module(m, include_description=show_details) for m in selected]

    if args.json:
        print(
            json.dumps(
                {
                    "workspace": ws,
                    "project_id": pid,
                    "project_identifier": identifier,
                    "project_name": project.get("name"),
                    "total_modules": len(raw_modules),
                    "matched_modules": len(items),
                    "modules": items,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(
        f"=== 项目最新模块：{project.get('name')} ({identifier}) | 共 {len(raw_modules)} 个"
        + (f"，匹配 {len(items)} 个" if names_filter else "")
        + " ==="
    )
    if not items:
        if names_filter:
            avail = ", ".join(m.get("name") or "" for m in raw_modules)
            print(f"未找到匹配的模块（筛选: {', '.join(args.name)}）。当前可用模块: {avail}")
        else:
            print("（该项目暂未创建任何模块）")
        return 0

    if show_details:
        for m in items:
            grp_tag = f" | 分组: {m['group']}" if m.get("group") else ""
            issues_tag = (
                f" | 工作项: {m.get('completed_issues') or 0}/{m.get('total_issues') or 0}"
                if m.get("total_issues") is not None
                else ""
            )
            print(f"\n## {m['name']} [{m.get('status') or 'unknown'}]{grp_tag}{issues_tag}")
            print(m.get("description") or "(该模块暂无详细说明)")
    else:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for m in items:
            grp = m.get("group") or "未分组"
            grouped.setdefault(grp, []).append(m)
        for grp, mods in grouped.items():
            print(f"\n### {grp} ({len(mods)})")
            for m in mods:
                issues_tag = (
                    f" [{m.get('completed_issues') or 0}/{m.get('total_issues') or 0}]"
                    if m.get("total_issues") is not None
                    else ""
                )
                brief = f" — {m['brief']}" if m.get("brief") else ""
                print(f"- {m['name']} ({m.get('status') or 'unknown'}){issues_tag}{brief}")
        print(
            f'\n（提示：运行 plane_cli.py modules {identifier} --name "<模块名>" 查看指定模块完整资料）'
        )
    return 0


def cmd_meta(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    if not ws:
        raise ValueError("未配置 default_workspace，请通过 --workspace 指定")
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    project = resolve_project(client, args.project)
    pid = project["id"]
    identifier = project.get("identifier") or pid

    states = get_project_states(client, pid)
    labels = get_project_labels(client, pid)
    modules = [serialize_module(m, include_description=False) for m in get_project_modules(client, pid)]
    cycles = get_project_cycles(client, pid)
    members = get_project_members(client, pid)

    payload = {
        "workspace": ws,
        "project_id": pid,
        "project_identifier": identifier,
        "project_name": project.get("name"),
        "states": [
            {"id": s.get("id"), "name": s.get("name"), "group": s.get("group")} for s in states
        ],
        "labels": [
            {
                "id": lb.get("id"),
                "name": lb.get("name"),
                "color": lb.get("color"),
                "description": lb.get("description") or "",
            }
            for lb in labels
        ],
        "modules": modules,
        "cycles": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "start_date": c.get("start_date"),
                "end_date": c.get("end_date"),
                "completed_issues": c.get("completed_issues"),
                "total_issues": c.get("total_issues"),
            }
            for c in cycles
        ],
        "members": [
            {
                "id": m.get("id"),
                "display_name": m.get("display_name") or m.get("first_name") or m.get("email"),
                "email": m.get("email"),
            }
            for m in members
        ],
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 项目远程元数据：{project.get('name')} ({identifier}) ===")
    print(
        "可用状态: "
        + (", ".join(f"{s['name']}[{s['group']}]" for s in payload["states"]) or "(无)")
    )
    print(
        "可用标签（严格以此为准，禁自造）: "
        + (", ".join(lb["name"] for lb in payload["labels"]) or "(无)")
    )
    print(
        "项目成员: "
        + (", ".join(m["display_name"] for m in payload["members"]) or "(无)")
    )
    print(f"\n--- 周期 ({len(payload['cycles'])}) ---")
    if payload["cycles"]:
        for c in payload["cycles"]:
            s_dt = (c.get("start_date") or "")[:10] or "-"
            e_dt = (c.get("end_date") or "")[:10] or "-"
            print(
                f"- {c['name']} ({s_dt} ~ {e_dt}) [{c.get('completed_issues') or 0}/{c.get('total_issues') or 0}]"
            )
    else:
        print("(无)")

    print(f"\n--- 模块目录 ({len(payload['modules'])}) ---")
    if payload["modules"]:
        for m in payload["modules"]:
            grp = f"[{m['group']}] " if m.get("group") else ""
            brief = f" — {m['brief']}" if m.get("brief") else ""
            print(f"- {grp}{m['name']} ({m.get('status') or 'unknown'}){brief}")
    else:
        print("(无)")
    return 0


INTAKE_STATUS_LABELS: dict[int, tuple[str, bool]] = {
    -2: ("收集箱(待处理)", False),
    -1: ("收集箱(已拒绝)", True),
    0: ("收集箱(已延后)", False),
    1: ("收集箱(已接受)", False),
    2: ("收集箱(已标重复)", True),
}


STOP_SEARCH_BIGRAMS = {
    "支持",
    "功能",
    "页面",
    "界面",
    "问题",
    "优化",
    "修复",
    "新增",
    "实现",
    "处理",
    "系统",
    "用户",
    "没有",
    "无法",
    "不能",
    "点击",
    "按钮",
    "显示",
    "进行",
    "需要",
    "可以",
    "一个",
    "相关",
    "调整",
    "改进",
}


def _text_bigrams(text: str) -> set[str]:
    """提取中英文混排文本的 2-gram 与英文单词集合，用于语义近似匹配。"""
    cleaned = _strip_title_tag(text).lower()
    grams: set[str] = set()
    for seg in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9_.-]+", cleaned):
        if re.match(r"^[a-z0-9_.-]+$", seg):
            if len(seg) >= 2:
                grams.add(seg)
        elif len(seg) >= 2:
            for idx in range(len(seg) - 1):
                grams.add(seg[idx : idx + 2])
    return grams


def _extract_search_tokens(raw_queries: list[str] | None) -> tuple[list[str], list[str], set[str]]:
    """将多组查询词拆分为 (完整短语列表, 子词列表, 2-gram 集合)。"""
    phrases: list[str] = []
    terms: list[str] = []
    bigrams: set[str] = set()
    for raw in raw_queries or []:
        for segment in re.split(r"[,;，；|\n]+", raw):
            cleaned = _strip_title_tag(segment).strip().lower()
            if not cleaned:
                continue
            if cleaned not in phrases:
                phrases.append(cleaned)
            bigrams.update(_text_bigrams(cleaned))
            split_tokens = [
                tok.strip()
                for tok in re.split(r"[\s/、]+", cleaned)
                if tok.strip()
            ]
            long_tokens = [tok for tok in split_tokens if len(tok) >= 2]
            chosen = long_tokens or split_tokens
            for tok in chosen:
                if tok not in terms:
                    terms.append(tok)
    return phrases, terms, bigrams


def _summarize_description(raw_html: str | None, max_len: int = 120) -> str:
    """提取正文可读摘要（跳过顶部周期流转块与标题符号，压缩空白）。"""
    plain = html_to_text(raw_html)
    if not plain:
        return ""
    lines: list[str] = []
    for raw_line in plain.splitlines():
        line = re.sub(r"^#{1,4}\s*", "", raw_line).strip()
        if not line or line.startswith(("周期流转：", "完成版本：", "[内嵌图片:")):
            continue
        lines.append(line)
    summary = re.sub(r"\s+", " ", " · ".join(lines)).strip()
    if len(summary) > max_len:
        summary = summary[: max_len - 1].rstrip() + "…"
    return summary


def _score_search_candidate(
    *,
    clean_title: str,
    plain_desc: str,
    labels: list[str],
    phrases: list[str],
    terms: list[str],
    query_bigrams: set[str],
    same_module: bool,
) -> tuple[float, list[str]]:
    """计算工作项与查询词的综合匹配分数与命中原因。"""
    title_lower = clean_title.lower()
    desc_lower = plain_desc.lower()
    labels_lower = [lb.lower() for lb in labels]
    score = 0.0
    reasons: list[str] = []
    matched_tokens: set[str] = set()

    for phrase in phrases:
        if phrase in title_lower:
            score += 12.0
            matched_tokens.add(phrase)
            reasons.append(f"标题命中「{phrase}」")
        elif phrase in desc_lower:
            score += 5.0
            matched_tokens.add(phrase)
            reasons.append(f"正文命中「{phrase}」")

    for term in terms:
        if term in matched_tokens:
            continue
        if term in title_lower:
            score += 5.0
            matched_tokens.add(term)
            reasons.append(f"标题含「{term}」")
        elif term in desc_lower:
            score += 2.0
            matched_tokens.add(term)
            reasons.append(f"正文含「{term}」")
        elif any(term in lb for lb in labels_lower):
            score += 2.5
            matched_tokens.add(term)
            reasons.append(f"标签含「{term}」")

    if query_bigrams:
        title_bigrams = _text_bigrams(clean_title)
        desc_bigrams = _text_bigrams(plain_desc)
        unit_candidates = list(dict.fromkeys([*(phrases or []), *[t for t in terms if len(t) >= 3]]))
        if not unit_candidates:
            unit_candidates = [""]

        best_title_score = 0.0
        best_title_meaningful: list[str] = []
        best_title_cov = 0.0
        best_desc_score = 0.0
        best_desc_meaningful: list[str] = []

        for unit in unit_candidates:
            p_grams = _text_bigrams(unit) if unit else query_bigrams
            if not p_grams:
                continue

            t_overlap = p_grams & title_bigrams
            t_meaningful = sorted(g for g in t_overlap if g not in STOP_SEARCH_BIGRAMS)
            min_hits = 1 if len(p_grams) <= 3 else 2
            if len(t_meaningful) >= min_hits:
                cov = len(t_overlap) / len(p_grams)
                jac = len(t_overlap) / len(p_grams | title_bigrams)
                bg_score = cov * 8.0 + jac * 6.0
                if bg_score > best_title_score:
                    best_title_score = bg_score
                    best_title_meaningful = t_meaningful
                    best_title_cov = cov

            d_overlap = p_grams & desc_bigrams
            d_meaningful = sorted(g for g in d_overlap if g not in STOP_SEARCH_BIGRAMS)
            if (len(p_grams) <= 3 and len(d_meaningful) >= 1 and (len(d_overlap) / len(p_grams)) >= 0.33) or len(d_meaningful) >= 2:
                d_cov = len(d_overlap) / len(p_grams)
                d_jac = len(d_overlap) / len(p_grams | desc_bigrams)
                d_score = d_cov * 4.5 + d_jac * 3.0
                if d_score > best_desc_score:
                    best_desc_score = d_score
                    best_desc_meaningful = d_meaningful

        if best_title_score > 0:
            score += best_title_score
            if not reasons and (best_title_cov >= 0.25 or best_title_meaningful):
                hint = f"({'/'.join(best_title_meaningful[:2])})" if best_title_meaningful else ""
                reasons.append(f"标题语义相近{hint}")
        elif best_desc_score > 0:
            score += best_desc_score
            if not reasons and best_desc_meaningful:
                hint = f"({'/'.join(best_desc_meaningful[:2])})"
                reasons.append(f"正文语义相近{hint}")

    if phrases:
        best_ratio = max(
            difflib.SequenceMatcher(None, phrase, title_lower).ratio()
            for phrase in phrases
        )
        if best_ratio >= 0.45:
            score += best_ratio * 6.0
            if not reasons:
                reasons.append("标题高度相似")
        elif score >= 2.0:
            score += best_ratio * 3.0

    if score < 2.0:
        return 0.0, []

    if same_module:
        score += 2.5
        reasons.append("同模块")

    dedup_reasons = list(dict.fromkeys(reasons))[:4]
    return round(score, 2), dedup_reasons


def _collect_issue_relations(
    client: PlaneClient,
    project_id: str,
    modules: list[dict[str, Any]],
    cycles: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """并发反查工作项的模块归属与周期归属。"""
    issue_to_modules: dict[str, list[dict[str, Any]]] = {}
    issue_to_cycles: dict[str, list[dict[str, Any]]] = {}

    tasks: list[tuple[str, dict[str, Any]]] = []
    for mod in modules:
        if mod.get("id") and (mod.get("total_issues") is None or int(mod.get("total_issues") or 0) > 0):
            tasks.append(("module", mod))
    for cyc in cycles:
        if cyc.get("id") and (cyc.get("total_issues") is None or int(cyc.get("total_issues") or 0) > 0):
            tasks.append(("cycle", cyc))

    def _fetch_rel(kind: str, obj: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        oid = obj["id"]
        path = (
            f"/projects/{project_id}/modules/{oid}/module-issues/"
            if kind == "module"
            else f"/projects/{project_id}/cycles/{oid}/cycle-issues/"
        )
        try:
            items = fetch_all_pages(client, path)
        except Exception:
            items = []
        return kind, obj, items

    if tasks:
        with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
            for kind, obj, items in pool.map(lambda t: _fetch_rel(t[0], t[1]), tasks):
                target_map = issue_to_modules if kind == "module" else issue_to_cycles
                for it in items:
                    iid = it.get("id") or it.get("issue")
                    if iid:
                        target_map.setdefault(iid, []).append(obj)
    return issue_to_modules, issue_to_cycles


def search_project_work_items(
    client: PlaneClient,
    project: dict[str, Any],
    *,
    queries: list[str] | None = None,
    module_queries: list[str] | None = None,
    include_intake: bool = True,
    include_closed: bool = True,
    include_modules: bool = True,
    include_cycles: bool = True,
    limit: int = 15,
    same_module_limit: int = 25,
    base_url: str = "",
    workspace: str = "",
    preloaded_states: list[dict[str, Any]] | None = None,
    preloaded_labels: list[dict[str, Any]] | None = None,
    preloaded_modules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """检索项目内重复或功能相近的工作项（覆盖正式看板与收集箱，支持同模块存量兜底）。"""
    limit = max(1, int(limit))
    same_module_limit = max(0, int(same_module_limit))
    pid = project["id"]
    identifier = (project.get("identifier") or pid).upper()
    states = preloaded_states if preloaded_states is not None else get_project_states(client, pid)
    labels = preloaded_labels if preloaded_labels is not None else get_project_labels(client, pid)
    all_modules = (
        preloaded_modules
        if preloaded_modules is not None
        else (get_project_modules(client, pid) if (include_modules or module_queries) else [])
    )
    all_cycles = get_project_cycles(client, pid) if include_cycles else []

    target_modules: list[dict[str, Any]] = []
    for mq in module_queries or []:
        mod = resolve_module(all_modules, mq)
        if all(x["id"] != mod["id"] for x in target_modules):
            target_modules.append(mod)
    target_module_ids = {m["id"] for m in target_modules}

    modules_to_scan = all_modules if include_modules else target_modules
    issue_to_modules, issue_to_cycles = _collect_issue_relations(
        client, pid, modules_to_scan, all_cycles
    )

    state_map = {s["id"]: s for s in states if s.get("id")}
    label_map = {lb["id"]: lb.get("name") or lb["id"] for lb in labels if lb.get("id")}

    formal_issues = fetch_all_pages(client, f"/projects/{pid}/issues/")
    formal_ids = {iss["id"] for iss in formal_issues if iss.get("id")}

    intake_records: list[dict[str, Any]] = []
    intake_warning: str | None = None
    if include_intake:
        try:
            raw_intake = fetch_all_pages(client, f"/projects/{pid}/intake-issues/")
            for entry in raw_intake:
                det = entry.get("issue_detail") or entry.get("issue") or {}
                if not isinstance(det, dict):
                    continue
                iid = det.get("id")
                if not iid or iid in formal_ids:
                    continue
                raw_status = entry.get("status")
                intake_code = int(raw_status) if raw_status is not None else -2
                status_label, is_intake_closed = INTAKE_STATUS_LABELS.get(
                    intake_code, (f"收集箱({intake_code})", False)
                )
                intake_records.append(
                    {
                        "issue": det,
                        "source": "intake",
                        "state_name": status_label,
                        "state_group": "intake",
                        "is_closed": is_intake_closed,
                    }
                )
        except Exception as exc:
            intake_warning = str(exc)

    combined_raw: list[dict[str, Any]] = []
    for iss in formal_issues:
        st = state_map.get(iss.get("state") or "", {})
        st_grp = (st.get("group") or "").lower()
        combined_raw.append(
            {
                "issue": iss,
                "source": "issue",
                "state_name": st.get("name") or "未知",
                "state_group": st_grp,
                "is_closed": st_grp in ("completed", "cancelled"),
            }
        )
    combined_raw.extend(intake_records)

    phrases, terms, query_bigrams = _extract_search_tokens(queries)
    has_query = bool(phrases or terms or query_bigrams)
    if not has_query and not target_module_ids:
        raise ValueError("请至少传入 --query 搜索词或 --module 模块名")

    open_matches: list[dict[str, Any]] = []
    closed_matches: list[dict[str, Any]] = []
    same_module_pool: list[dict[str, Any]] = []
    hidden_closed_matches = 0

    for entry in combined_raw:
        iss = entry["issue"]
        iid = iss["id"]
        seq = iss.get("sequence_id")
        key = f"{identifier}-{seq}" if seq is not None else iid
        title = (iss.get("name") or "").strip()
        clean_title = _strip_title_tag(title)
        plain_desc = html_to_text(iss.get("description_html"))
        summary = _summarize_description(iss.get("description_html"))
        iss_labels = [label_map.get(lid, lid) for lid in (iss.get("labels") or [])]
        mods = issue_to_modules.get(iid, [])
        cycs = issue_to_cycles.get(iid, [])
        mod_ids = {m["id"] for m in mods if m.get("id")}
        same_module = bool(target_module_ids and (target_module_ids & mod_ids))

        if has_query:
            score, reasons = _score_search_candidate(
                clean_title=clean_title,
                plain_desc=plain_desc,
                labels=iss_labels,
                phrases=phrases,
                terms=terms,
                query_bigrams=query_bigrams,
                same_module=same_module,
            )
        else:
            score = 1.0 if same_module else 0.0
            reasons = ["同模块筛选"] if same_module else []

        item_dict = {
            "id": iid,
            "key": key,
            "sequence_id": seq or 0,
            "source": entry["source"],
            "title": title,
            "state_name": entry["state_name"],
            "state_group": entry["state_group"],
            "is_closed": entry["is_closed"],
            "priority": iss.get("priority") or "none",
            "labels": iss_labels,
            "modules": [m.get("name") or m["id"] for m in mods],
            "cycles": [c.get("name") or c["id"] for c in cycs],
            "summary": summary,
            "browse_url": f"{base_url.rstrip('/')}/{workspace}/browse/{key}/" if base_url and workspace else "",
            "score": score,
            "reasons": reasons,
            "same_module": same_module,
        }

        if score > 0:
            if entry["is_closed"]:
                if include_closed:
                    closed_matches.append(item_dict)
                else:
                    hidden_closed_matches += 1
            else:
                open_matches.append(item_dict)
        elif same_module and not entry["is_closed"]:
            same_module_pool.append(item_dict)

    open_matches.sort(key=lambda x: (-x["score"], -x["sequence_id"]))
    closed_matches.sort(key=lambda x: (-x["score"], -x["sequence_id"]))
    same_module_pool.sort(key=lambda x: -x["sequence_id"])

    if has_query:
        selected_open = open_matches[:limit]
        shown_ids = {it["id"] for it in selected_open}
        same_module_extra = [it for it in same_module_pool if it["id"] not in shown_ids]
        same_module_total = len(same_module_extra)
        same_module_items = same_module_extra[:same_module_limit]
    else:
        selected_open = open_matches[: max(limit, same_module_limit)]
        same_module_total = 0
        same_module_items = []

    return {
        "project": {
            "id": pid,
            "identifier": identifier,
            "name": project.get("name"),
        },
        "queries": phrases,
        "target_modules": [m.get("name") for m in target_modules],
        "scanned_formal_count": len(formal_issues),
        "scanned_intake_count": len(intake_records),
        "intake_warning": intake_warning,
        "open_match_total": len(open_matches),
        "closed_match_total": len(closed_matches),
        "hidden_closed_matches": hidden_closed_matches,
        "open_matches": selected_open,
        "closed_matches": closed_matches[:limit],
        "same_module_open_total": same_module_total,
        "same_module_open_items": same_module_items,
    }


def print_search_results(res: dict[str, Any], *, header: str | None = None) -> None:
    """以易读的研发摘要格式输出查重检索结果。"""
    proj = res["project"]
    title_hdr = header or (
        f"=== 工作项查重检索：{proj['identifier']} · {proj.get('name')} "
        f"(已扫描 {res['scanned_formal_count']} 正式 + {res['scanned_intake_count']} 收集箱) ==="
    )
    print(title_hdr)
    q_txt = ", ".join(res["queries"]) if res["queries"] else "(仅按模块列出)"
    m_txt = ", ".join(res["target_modules"]) if res["target_modules"] else "(全项目)"
    print(f"检索条件: 关键词=[{q_txt}] | 模块=[{m_txt}]")
    if res.get("intake_warning"):
        print(f"收集箱提示: 跳过收集箱检索（{res['intake_warning']}）")

    def _print_group(group_title: str, items: list[dict[str, Any]], total: int) -> None:
        print(f"\n--- {group_title} ({len(items)}" + (f"/{total}" if total > len(items) else "") + ") ---")
        if not items:
            print("(无匹配)")
            return
        for idx, it in enumerate(items, 1):
            mods = ", ".join(it["modules"]) if it["modules"] else "未归属模块"
            cyc_part = f" | 周期: {', '.join(it['cycles'])}" if it["cycles"] else ""
            lbl_part = f" | 标签: {', '.join(it['labels'])}" if it["labels"] else ""
            print(
                f"{idx}. [匹配分 {it['score']}] {it['key']} [{it['state_name']}] "
                f"{mods}{cyc_part}{lbl_part}"
            )
            print(f"   标题: {it['title']}")
            if it["reasons"]:
                print(f"   命中: {' · '.join(it['reasons'])}")
            if it["summary"]:
                print(f"   摘要: {it['summary']}")
            if it["browse_url"]:
                print(f"   链接: {it['browse_url']}")

    _print_group("未关闭 / 收集箱匹配", res["open_matches"], res["open_match_total"])
    if res["closed_matches"] or res["hidden_closed_matches"] == 0:
        _print_group("已完成 / 已取消匹配", res["closed_matches"], res["closed_match_total"])
    elif res["hidden_closed_matches"]:
        print(f"\n（另有 {res['hidden_closed_matches']} 条已完成/已取消匹配项，去掉 --open-only 可查看）")

    if res["same_module_open_items"]:
        shown = len(res["same_module_open_items"])
        total = res["same_module_open_total"]
        mod_label = ", ".join(res["target_modules"])
        print(f"\n--- 同模块其余未关闭存量（{mod_label}，显示 {shown}/{total} 项，防换词功能重复）---")
        for it in res["same_module_open_items"]:
            print(f"- {it['key']} [{it['state_name']}] {it['title']}")


def cmd_search(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    if not ws:
        raise ValueError("未配置 default_workspace，请通过 --workspace 指定")
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)

    module_queries = parse_label_args(args.module)
    res = search_project_work_items(
        client,
        project,
        queries=args.query,
        module_queries=module_queries,
        include_intake=not args.no_intake,
        include_closed=not args.open_only,
        include_modules=not args.no_modules,
        limit=args.limit,
        same_module_limit=args.module_limit,
        base_url=cfg["base_url"],
        workspace=ws,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print_search_results(res)
    return 0


def cmd_create(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    if not ws:
        raise ValueError("未配置 default_workspace，请通过 --workspace 指定")
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    project = resolve_project(client, args.project)
    pid = project["id"]
    identifier = project.get("identifier") or pid

    if args.body_file:
        raw_body = Path(args.body_file).read_text(encoding="utf-8")
    else:
        raw_body = args.body or ""

    if args.comment_file:
        raw_comment = Path(args.comment_file).read_text(encoding="utf-8")
    else:
        raw_comment = args.comment or ""

    # 1. 解析并校验所有远程元数据（任意不合法项在写库前立即拦截）
    states = get_project_states(client, pid)
    if args.state:
        chosen_state = resolve_state(client, pid, args.state)
    else:
        unstarted = [s for s in states if (s.get("group") or "").lower() == "unstarted"]
        chosen_state = unstarted[0] if unstarted else (states[0] if states else None)

    label_queries = parse_label_args(args.label)
    chosen_labels: list[dict[str, Any]] = []
    if label_queries:
        all_labels = get_project_labels(client, pid)
        for q in label_queries:
            lb = resolve_label(all_labels, q)
            if all(x["id"] != lb["id"] for x in chosen_labels):
                chosen_labels.append(lb)

    module_queries = parse_label_args(args.module)
    chosen_modules: list[dict[str, Any]] = []
    if module_queries:
        all_modules = get_project_modules(client, pid)
        for q in module_queries:
            m = resolve_module(all_modules, q)
            if all(x["id"] != m["id"] for x in chosen_modules):
                chosen_modules.append(m)

    chosen_cycle: dict[str, Any] | None = None
    if args.cycle:
        all_cycles = get_project_cycles(client, pid)
        chosen_cycle = resolve_cycle(all_cycles, args.cycle)

    assignee_queries = parse_label_args(args.assignee)
    chosen_assignees: list[dict[str, Any]] = []
    if assignee_queries:
        all_members = get_project_members(client, pid)
        for q in assignee_queries:
            mb = resolve_member(all_members, q)
            if all(x["id"] != mb["id"] for x in chosen_assignees):
                chosen_assignees.append(mb)

    image_paths = [Path(p) for p in (args.image or [])]
    for p in image_paths:
        if not p.is_file():
            raise FileNotFoundError(f"附件文件不存在: {p}")

    parent_info: dict[str, str] | None = None
    if getattr(args, "parent", None):
        p_ws, p_kind, p_val = parse_target(args.parent, ws)
        if p_ws != ws:
            raise ValueError(f"父工作项 {args.parent} 所在工作区 ({p_ws}) 与当前工作区 ({ws}) 不一致")
        parent_raw = client.resolve_issue(p_kind, p_val, pid)
        if parent_raw.get("project") != pid:
            raise ValueError(f"父工作项 {args.parent} 不属于当前项目 {identifier}")
        p_seq = parent_raw.get("sequence_id")
        p_key = f"{identifier}-{p_seq}" if identifier and p_seq else parent_raw["id"]
        parent_info = {
            "id": parent_raw["id"],
            "key": p_key,
            "title": (parent_raw.get("name") or "").strip(),
        }

    body_char_count = len(re.sub(r"\s+", "", raw_body))

    if args.dry_run:
        dedup_res: dict[str, Any] | None = None
        dedup_error: str | None = None
        if not getattr(args, "skip_dedup", False):
            try:
                dedup_query = _strip_title_tag(args.title.strip())
                if not dedup_query:
                    dedup_query = _summarize_description(text_to_html(raw_body), max_len=60)
                if dedup_query or module_queries:
                    dedup_res = search_project_work_items(
                        client,
                        project,
                        queries=[dedup_query] if dedup_query else None,
                        module_queries=module_queries or None,
                        include_intake=True,
                        include_closed=True,
                        include_modules=True,
                        include_cycles=False,
                        limit=5,
                        same_module_limit=10,
                        base_url=cfg["base_url"],
                        workspace=ws,
                        preloaded_states=states,
                        preloaded_modules=all_modules if module_queries else None,
                    )
            except Exception as exc:
                dedup_error = str(exc)

        preview = {
            "dry_run": True,
            "project": f"{project.get('name')} ({identifier})",
            "title": args.title.strip(),
            "priority": args.priority,
            "state": chosen_state.get("name") if chosen_state else None,
            "labels": [lb.get("name") for lb in chosen_labels],
            "modules": [m.get("name") for m in chosen_modules],
            "cycle": chosen_cycle.get("name") if chosen_cycle else None,
            "parent": parent_info,
            "assignees": [
                m.get("display_name") or m.get("first_name") or m.get("email")
                for m in chosen_assignees
            ],
            "images": [str(p) for p in image_paths],
            "body_char_count": body_char_count,
            "body": raw_body.strip(),
            "has_initial_comment": bool(raw_comment.strip()),
            "dedup_check": dedup_res,
            "dedup_error": dedup_error,
        }
        if args.json:
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            return 0
        print("=== 新建工作项预览（Dry Run，未写入 Plane）===")
        print(f"项目: {preview['project']}")
        print(f"标题: {preview['title']}")
        print(f"状态: {preview['state'] or '(默认)'} | 优先级: {preview['priority']}")
        print(f"标签: {', '.join(preview['labels']) or '未打标签'}")
        print(f"模块: {', '.join(preview['modules']) or '未归属'}")
        print(f"周期: {preview['cycle'] or '未关联'}")
        if parent_info:
            print(f"父工作项: {parent_info['key']} {parent_info['title']}")
        print(f"负责人: {', '.join(preview['assignees']) or '未分配'}")
        if image_paths:
            print(f"拟上传附件: {', '.join(p.name for p in image_paths)}")
        warn = " [提示：正文超过 400 字，建议精简，将排查细节移至首条评论]" if body_char_count > 400 else ""
        print(f"\n--- 精简正文（{body_char_count} 字）{warn} ---")
        print(preview["body"] or "(无正文)")
        if raw_comment.strip():
            print("\n--- 首条外置评论（不污染正文）---")
            print(raw_comment.strip())
        if dedup_res:
            print()
            print_search_results(
                dedup_res,
                header=(
                    f"=== 建前自动查重扫描（已扫描 {dedup_res['scanned_formal_count']} 正式"
                    f" + {dedup_res['scanned_intake_count']} 收集箱）==="
                ),
            )
        elif dedup_error:
            print(f"\n[查重提示] 自动查重扫描跳过: {dedup_error}")
        return 0

    # 2. 创建工作项
    desc_html = text_to_html(raw_body) if raw_body.strip() else "<p></p>"
    create_payload: dict[str, Any] = {
        "name": args.title.strip(),
        "description_html": desc_html,
        "priority": args.priority,
    }
    if chosen_state:
        create_payload["state"] = chosen_state["id"]
    if chosen_labels:
        create_payload["labels"] = [lb["id"] for lb in chosen_labels]
    if chosen_assignees:
        create_payload["assignees"] = [m["id"] for m in chosen_assignees]
    if parent_info:
        create_payload["parent"] = parent_info["id"]

    created = client.request("POST", f"/projects/{pid}/issues/", payload=create_payload)
    issue_id = created["id"]
    seq = created.get("sequence_id")
    issue_key = f"{identifier}-{seq}" if identifier and seq else issue_id
    browse_url = f"{cfg['base_url']}/{ws}/browse/{issue_key}/"

    # 3. 上传附件并内嵌图片到正文
    uploaded_items: list[dict[str, Any]] = []
    for p in image_paths:
        uploaded_items.append(upload_attachment(client, pid, issue_id, p))
    if uploaded_items:
        updated_html = desc_html + build_image_blocks(uploaded_items)
        client.request(
            "PATCH",
            f"/projects/{pid}/issues/{issue_id}/",
            payload={"description_html": updated_html},
        )

    # 4. 关联模块
    for m in chosen_modules:
        client.request(
            "POST",
            f"/projects/{pid}/modules/{m['id']}/module-issues/",
            payload={"issues": [issue_id]},
        )

    # 5. 关联周期
    if chosen_cycle:
        client.request(
            "POST",
            f"/projects/{pid}/cycles/{chosen_cycle['id']}/cycle-issues/",
            payload={"issues": [issue_id]},
        )

    # 6. 可选发表首条外置线索评论
    initial_comment_id: str | None = None
    if raw_comment.strip():
        c_res = client.request(
            "POST",
            f"/projects/{pid}/issues/{issue_id}/comments/",
            payload={"comment_html": text_to_html(raw_comment)},
        )
        initial_comment_id = c_res.get("id")

    out = {
        "issue_key": issue_key,
        "issue_id": issue_id,
        "browse_url": browse_url,
        "title": args.title.strip(),
        "state": chosen_state.get("name") if chosen_state else None,
        "priority": args.priority,
        "labels": [lb.get("name") for lb in chosen_labels],
        "modules": [m.get("name") for m in chosen_modules],
        "cycle": chosen_cycle.get("name") if chosen_cycle else None,
        "parent": parent_info,
        "uploaded_attachments": len(uploaded_items),
        "initial_comment_id": initial_comment_id,
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"工作项创建成功: {issue_key}")
    print(f"- 标题: {out['title']}")
    print(f"- 链接: {browse_url}")
    print(f"- 状态: {out['state']} | 优先级: {out['priority']}")
    if out["labels"]:
        print(f"- 标签: {', '.join(out['labels'])}")
    if out["modules"]:
        print(f"- 模块: {', '.join(out['modules'])}")
    if out["cycle"]:
        print(f"- 周期: {out['cycle']}")
    if parent_info:
        print(f"- 父工作项: {parent_info['key']} {parent_info['title']}")
    if uploaded_items:
        print(f"- 附件/内嵌图: 已上传 {len(uploaded_items)} 个")
    if initial_comment_id:
        print(f"- 首条线索评论: comment_id={initial_comment_id}")
    return 0


def apply_issue_metadata_updates(
    client: PlaneClient,
    issue: dict[str, Any],
    *,
    modules_to_add: list[str] | None = None,
    modules_to_remove: list[str] | None = None,
    assignees: list[str] | None = None,
    replace_assignees: bool = False,
    cycle: str | None = None,
    remove_cycle: bool = False,
    priority: str | None = None,
    add_labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
) -> list[str]:
    """为已有工作项应用模块归属、负责人、周期、优先级与标签更新，返回变更说明列表。"""
    pid = issue["project"]
    issue_id = issue["id"]
    notes: list[str] = []
    patch_payload: dict[str, Any] = {}

    if priority:
        patch_payload["priority"] = priority
        notes.append(f"优先级 -> {priority}")

    assignee_q = parse_label_args(assignees)
    if assignee_q:
        all_members = get_project_members(client, pid)
        chosen_members: list[dict[str, Any]] = []
        for q in assignee_q:
            mb = resolve_member(all_members, q)
            if all(x["id"] != mb["id"] for x in chosen_members):
                chosen_members.append(mb)
        existing_ids = [] if replace_assignees else list(issue.get("assignees") or [])
        merged_ids = list(dict.fromkeys(existing_ids + [m["id"] for m in chosen_members]))
        patch_payload["assignees"] = merged_ids
        names = ", ".join(
            m.get("display_name") or m.get("first_name") or m.get("email") or m["id"]
            for m in chosen_members
        )
        notes.append(f"负责人 -> {names}")

    add_q = parse_label_args(add_labels)
    remove_q = parse_label_args(remove_labels)
    if add_q or remove_q:
        all_labels = get_project_labels(client, pid)
        new_ids, added, removed = compute_updated_labels(
            issue.get("labels") or [], all_labels, add_q, remove_q
        )
        if added or removed:
            patch_payload["labels"] = new_ids
            parts: list[str] = []
            if added:
                parts.append("+" + ", +".join(added))
            if removed:
                parts.append("-" + ", -".join(removed))
            notes.append(f"标签 -> {' | '.join(parts)}")

    if patch_payload:
        client.request("PATCH", f"/projects/{pid}/issues/{issue_id}/", payload=patch_payload)

    mod_add_q = parse_label_args(modules_to_add)
    mod_rm_q = parse_label_args(modules_to_remove)
    if mod_add_q or mod_rm_q:
        all_modules = get_project_modules(client, pid)
        added_mod_names: list[str] = []
        for q in mod_add_q:
            mod = resolve_module(all_modules, q)
            client.request(
                "POST",
                f"/projects/{pid}/modules/{mod['id']}/module-issues/",
                payload={"issues": [issue_id]},
            )
            added_mod_names.append(mod.get("name") or mod["id"])
        if added_mod_names:
            notes.append(f"归属模块 -> {', '.join(added_mod_names)}")

        removed_mod_names: list[str] = []
        for q in mod_rm_q:
            mod = resolve_module(all_modules, q)
            client.request(
                "DELETE",
                f"/projects/{pid}/modules/{mod['id']}/module-issues/{issue_id}/",
            )
            removed_mod_names.append(mod.get("name") or mod["id"])
        if removed_mod_names:
            notes.append(f"移出模块 -> {', '.join(removed_mod_names)}")

    if remove_cycle:
        all_cycles = get_project_cycles(client, pid)
        current_cycles = find_issue_cycles(client, pid, issue_id, cycles=all_cycles)
        removed_cycle_names: list[str] = []
        for cyc in current_cycles:
            client.request(
                "DELETE",
                f"/projects/{pid}/cycles/{cyc['id']}/cycle-issues/{issue_id}/",
            )
            removed_cycle_names.append(cyc.get("name") or cyc["id"])
        if removed_cycle_names:
            notes.append(f"移出周期 -> {', '.join(removed_cycle_names)}")
        else:
            notes.append("移出周期 -> 当前未归属任何周期")

    if cycle:
        all_cycles = get_project_cycles(client, pid)
        chosen_cycle = resolve_cycle(all_cycles, cycle)
        current_cycles = find_issue_cycles(client, pid, issue_id, cycles=all_cycles)
        for old_cyc in current_cycles:
            if old_cyc["id"] != chosen_cycle["id"]:
                client.request(
                    "DELETE",
                    f"/projects/{pid}/cycles/{old_cyc['id']}/cycle-issues/{issue_id}/",
                )
        client.request(
            "POST",
            f"/projects/{pid}/cycles/{chosen_cycle['id']}/cycle-issues/",
            payload={"issues": [issue_id]},
        )
        notes.append(f"关联周期 -> {chosen_cycle.get('name') or chosen_cycle['id']}")

    return notes


def cmd_intake(args: argparse.Namespace) -> int:
    """将收集箱（Intake）中的工作项接受（升级为正式工作项）或拒绝，并可一步流转与补全元数据。"""
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    if kind != "key":
        raise ValueError("intake 命令请传入工作项编号或浏览链接（如 RX003-129）")
    proj_identifier, seq_str = val.rsplit("-", 1)
    seq_num = int(seq_str)
    project = resolve_project(client, proj_identifier)
    pid = project["id"]

    intake_res = client.request("GET", f"/projects/{pid}/intake-issues/")
    intake_items = intake_res.get("results", intake_res) if isinstance(intake_res, dict) else intake_res
    target_intake = None
    for it in intake_items or []:
        det = it.get("issue_detail") or it.get("issue") or {}
        if isinstance(det, dict) and det.get("sequence_id") == seq_num:
            target_intake = it
            break

    status_code = -1 if args.reject else 1
    action_label = "拒绝" if args.reject else "接受并升级为正式工作项"

    if target_intake:
        det = target_intake.get("issue_detail") or {}
        issue_id = det.get("id") or target_intake.get("issue") or target_intake.get("id")
        client.request(
            "PATCH",
            f"/projects/{pid}/intake-issues/{issue_id}/",
            payload={"status": status_code},
        )
        print(f"收集箱已处理 [{action_label}]: {val} (issue_id={issue_id})")
    else:
        if args.reject:
            raise RuntimeError(f"收集箱中未找到 {val}，无法拒绝")
        # 若已被接受为正式工作项，允许幂等继续执行后续流转与元数据更新
        client.resolve_issue(kind, val, args.project)
        print(f"收集箱提示: {val} 已是正式工作项，跳过升级步骤")

    if args.reject:
        return 0

    issue = client.resolve_issue(kind, val, args.project)
    if args.stage:
        advanced, msg = advance_issue_stage(client, issue, args.stage)
        if advanced:
            print(f"状态已推进 [{args.stage}]: {val} ({msg}) | state_id={advanced['id']}")
        else:
            print(f"状态未变更 [{args.stage}]: {val} ({msg})")

    notes = apply_issue_metadata_updates(
        client,
        issue,
        modules_to_add=args.module,
        assignees=args.assignee,
        replace_assignees=args.replace_assignees,
        cycle=args.cycle,
        priority=args.priority,
        add_labels=args.add_label,
        remove_labels=args.remove_label,
    )
    for note in notes:
        print(f"- {note}")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    """更新已有工作项的归属模块、负责人、周期、优先级或标签。"""
    cfg = load_config()
    ws, kind, val = parse_target(args.target, args.workspace or cfg["workspace"])
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)

    issue = client.resolve_issue(kind, val, args.project)
    notes = apply_issue_metadata_updates(
        client,
        issue,
        modules_to_add=args.module,
        modules_to_remove=args.remove_module,
        assignees=args.assignee,
        replace_assignees=args.replace_assignees,
        cycle=args.cycle,
        remove_cycle=args.remove_cycle,
        priority=args.priority,
        add_labels=args.add_label,
        remove_labels=args.remove_label,
    )
    if notes:
        print(f"工作项已更新: {val}")
        for note in notes:
            print(f"- {note}")
    else:
        print(f"未指定任何更新项: {val}")
    return 0


# =============================================================================
# 版本周期（Cycle）规范化管理与批量分拣命令
# =============================================================================

CYCLE_THEME_BLACKLIST = (
    "常规迭代",
    "综合优化",
    "日常更新",
    "杂项",
    "其他",
    "修复bug",
    "修复 bug",
    "bug修复",
    "迭代",
)
CYCLE_RECOMMENDED_FALLBACK_THEMES = ("稳定性修复", "体验优化", "热修复")
CYCLE_VERSION_RE = re.compile(
    r"^v?(\d+\.\d+\.\d+(?:\.\d+)?)(?:-([a-zA-Z][a-zA-Z0-9]*)\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?)?$"
)
CYCLE_NAME_RE = re.compile(
    r"^(v\d+\.\d+\.\d+(?:\.\d+)?(?:-[a-z][a-z0-9]*\.(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*))?)?)\s*\(([^)]+)\)(?:\s*[·•]\s*(.+))?$",
    re.IGNORECASE,
)
ROLLOVER_BLOCK_RE = re.compile(
    r"^\s*(?:<div\b[^>]*>\s*)*(<blockquote\b[^>]*>.*?</blockquote>)",
    re.IGNORECASE | re.DOTALL,
)
VERSION_TOKEN_RE = re.compile(
    r"\bv\d+\.\d+\.\d+(?:\.\d+)?(?:-[a-z][a-z0-9]*\.(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*))?)?\b",
    re.IGNORECASE,
)


def extract_cycle_version_label(cycle: dict[str, Any]) -> str:
    """提取周期的紧凑版本号（如 v0.2.54-test.1），非规范命名则回退周期名。"""
    name = (cycle.get("name") or "").strip()
    parsed = parse_cycle_name(name)
    return str(parsed["version"]) if parsed and parsed.get("version") else name


def short_cycle_round_label(version_str: str) -> str:
    """将 v0.2.54-test.7.0 / v0.2.54-test.1 压缩为 test.7.0 / test.1（若无预发布通道则返回完整版本号）。"""
    try:
        info = split_cycle_version(version_str)
        if info.get("channel") and info.get("iteration") is not None:
            if info.get("sub_iteration") is not None:
                return f"{info['channel']}.{info['iteration']}.{info['sub_iteration']}"
            return f"{info['channel']}.{info['iteration']}"
        return str(info["version"])
    except ValueError:
        return version_str


def extract_completed_date_beijing(issue_like: dict[str, Any]) -> str:
    """提取工作项的完成日期（北京时间 YYYY-MM-DD）：优先 completed_at -> target_date -> 今日。"""
    completed_at = issue_like.get("completed_at")
    if completed_at:
        raw = str(completed_at).strip()
        try:
            iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone(timedelta(hours=8))).date().isoformat()
        except ValueError:
            m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw)
            if m:
                return m.group(1)
    target_date = issue_like.get("target_date")
    if target_date:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(target_date).strip())
        if m:
            return m.group(1)
    return today_beijing()


def parse_rollover_banner(description_html: str | None) -> dict[str, Any] | None:
    """解析正文顶部的「周期流转」引用块（兼容 TipTap 外层 div 包裹及历史连续堆叠块）。"""
    raw = (description_html or "").strip()
    if not raw:
        return None
    m = ROLLOVER_BLOCK_RE.match(raw)
    if not m:
        return None
    block_start = m.start(1)
    block_end = m.end(1)
    blocks = [m.group(1)]

    # 若正文最前面连续出现多个历史「周期流转」引用块，合并消费整个连续片段避免堆叠
    while True:
        tail = raw[block_end:]
        m_next = ROLLOVER_BLOCK_RE.match(tail)
        if not m_next:
            break
        next_plain = html_to_text(m_next.group(1))
        if "周期流转" not in next_plain:
            break
        blocks.append(m_next.group(1))
        block_end += m_next.end(1)

    parsed_blocks: list[dict[str, Any]] = []
    for block_html in blocks:
        plain = html_to_text(block_html)
        if "周期流转" not in plain:
            continue
        lines = [ln.strip() for ln in plain.splitlines() if ln.strip()]
        flow_line = next((ln for ln in lines if "周期流转" in ln), plain)
        done_line = next((ln for ln in lines if "完成版本" in ln), "")

        unfinished: list[str] = []
        to_ver: str | None = None
        if "未完成" in flow_line:
            before_part, after_part = flow_line.split("未完成", 1)
            unfinished = VERSION_TOKEN_RE.findall(before_part)
            after_vers = VERSION_TOKEN_RE.findall(after_part)
            if after_vers:
                to_ver = after_vers[0]
        else:
            all_vers = VERSION_TOKEN_RE.findall(flow_line)
            if len(all_vers) >= 2:
                unfinished = all_vers[:-1]
                to_ver = all_vers[-1]
            elif all_vers:
                unfinished = all_vers

        status_match = re.search(r"移入时状态[:：]\s*([^）)]+)", flow_line)
        status_val = status_match.group(1).strip() if status_match else None
        done_vers = VERSION_TOKEN_RE.findall(done_line)
        completed_ver = done_vers[0] if done_vers else None
        done_date_match = re.search(r"(\d{4}-\d{2}-\d{2})", done_line)
        completed_date = done_date_match.group(1) if done_date_match else None
        parsed_blocks.append(
            {
                "unfinished": unfinished,
                "to_ver": to_ver,
                "status": status_val,
                "completed_ver": completed_ver,
                "completed_date": completed_date,
            }
        )

    if not parsed_blocks:
        return None

    # 合并链路：保留最久来源版本在链首，取最顶部的目标版本与移入时状态
    merged_unfinished: list[str] = []
    for pb in reversed(parsed_blocks):
        for v in pb["unfinished"]:
            if v and v not in merged_unfinished:
                merged_unfinished.append(v)
        tv = pb["to_ver"]
        if pb is not parsed_blocks[0] and tv and tv not in merged_unfinished:
            merged_unfinished.append(tv)

    top = parsed_blocks[0]
    return {
        "block_html": raw[block_start:block_end],
        "span": (block_start, block_end),
        "unfinished_versions": merged_unfinished,
        "to_version": top["to_ver"],
        "status": top["status"],
        "completed_version": top["completed_ver"],
        "completed_date": top["completed_date"],
    }


def build_rollover_banner_html(
    unfinished_versions: list[str],
    to_version: str,
    *,
    state_name: str | None = None,
    completed_version: str | None = None,
    completed_date: str | None = None,
) -> str:
    """生成 Plane 正文顶部的两行结构化「周期流转」引用块（样式 B：完成版本 + 日期）。"""
    dedup_unfinished: list[str] = []
    for v in unfinished_versions:
        if v and v not in dedup_unfinished:
            dedup_unfinished.append(v)
    chain_html = " → ".join(f"<code>{html.escape(v)}</code>" for v in dedup_unfinished)
    status_suffix = f"（移入时状态：{html.escape(state_name)}）" if state_name else ""
    line1 = (
        f"<p><strong>周期流转</strong>：{chain_html} 未完成移入 "
        f"<code>{html.escape(to_version)}</code>{status_suffix}</p>"
    )
    if completed_version:
        date_suffix = f"（{html.escape(completed_date)}）" if completed_date else ""
        line2 = f"<p><strong>完成版本</strong>：<code>{html.escape(completed_version)}</code>{date_suffix}</p>"
    else:
        line2 = "<p><strong>完成版本</strong>：待定（<code>.x</code>）</p>"
    return f"<blockquote>{line1}{line2}</blockquote>"


def upsert_rollover_banner(
    description_html: str | None,
    from_version: str,
    to_version: str,
    *,
    state_name: str | None = None,
) -> tuple[str, str]:
    """在正文最前面插入或原地更新「周期流转」引用块，返回 (new_html, preview_line)。"""
    raw = (description_html or "").strip()
    existing = parse_rollover_banner(raw)
    if existing:
        unfinished = list(existing["unfinished_versions"])
        if from_version and from_version not in unfinished:
            unfinished.append(from_version)
        banner = build_rollover_banner_html(
            unfinished,
            to_version,
            state_name=state_name or existing.get("status"),
            completed_version=None,
        )
        prefix = raw[: existing["span"][0]]
        rest = raw[existing["span"][1] :].lstrip()
        new_html = f"{prefix}{banner}{rest}" if rest else f"{prefix}{banner}"
    else:
        unfinished = [from_version]
        banner = build_rollover_banner_html(
            unfinished,
            to_version,
            state_name=state_name,
            completed_version=None,
        )
        new_html = f"{banner}{raw}" if raw and raw != "<p></p>" else banner
    chain_txt = " → ".join(unfinished)
    status_txt = f"（移入时状态：{state_name}）" if state_name else ""
    preview = f"周期流转：{chain_txt} 未完成移入 {to_version}{status_txt} | 完成版本：待定（.x）"
    return new_html, preview


def fill_rollover_completed_version(
    description_html: str | None,
    completed_version: str,
    *,
    completed_date: str | None = None,
) -> tuple[str, bool]:
    """闭环完成时，若正文顶部存在未回填的「周期流转」块，自动回填完成版本与完成日期（样式 B）。"""
    raw = (description_html or "").strip()
    existing = parse_rollover_banner(raw)
    if not existing:
        return raw, False
    eff_date = completed_date or today_beijing()
    if (
        existing.get("completed_version") == completed_version
        and existing.get("completed_date") == eff_date
    ):
        return raw, False
    unfinished = existing["unfinished_versions"]
    to_ver = existing.get("to_version") or completed_version
    banner = build_rollover_banner_html(
        unfinished,
        to_ver,
        state_name=existing.get("status"),
        completed_version=completed_version,
        completed_date=eff_date,
    )
    prefix = raw[: existing["span"][0]]
    rest = raw[existing["span"][1] :].lstrip()
    return (f"{prefix}{banner}{rest}" if rest else f"{prefix}{banner}"), True


def split_cycle_version(raw: str) -> dict[str, Any]:
    """解析版本号为基线版本与预发布通道信息，支持 v0.2.54 / v0.2.54.1 / v0.2.54-test.1 / v0.2.54-test.7.0 / v0.2.54-beta.1。"""
    val = (raw or "").strip()
    if not val:
        raise ValueError("版本号不能为空，示例: v0.2.54 或 v0.2.54-test.7.0")
    m = CYCLE_VERSION_RE.match(val)
    if not m:
        raise ValueError(
            f"版本号格式不规范: '{raw}'（应为三段式/四段热修或预发布格式，"
            "如 v0.2.54、v0.2.54.1、v0.2.54-test.1、v0.2.54-test.7.0、v0.2.54-beta.1；预发布数字段禁止前导零）"
        )
    base = f"v{m.group(1)}"
    channel = m.group(2).lower() if m.group(2) else None
    iteration = int(m.group(3)) if m.group(3) is not None else None
    sub_iteration = int(m.group(4)) if m.group(4) is not None else None
    if channel is not None:
        full = (
            f"{base}-{channel}.{iteration}.{sub_iteration}"
            if sub_iteration is not None
            else f"{base}-{channel}.{iteration}"
        )
    else:
        full = base
    return {
        "version": full,
        "base_version": base,
        "channel": channel,
        "iteration": iteration,
        "sub_iteration": sub_iteration,
    }


def normalize_cycle_version(raw: str) -> str:
    """将版本号规范为 vX.Y.Z（支持四段热修 vX.Y.Z.H 与预发布 vX.Y.Z-test.N / vX.Y.Z-beta.N）。"""
    return str(split_cycle_version(raw)["version"])


def parse_iso_date(raw: str) -> date:
    """解析 YYYY-MM-DD / YYYY.MM.DD / ISO 时间戳为 date 对象。"""
    s = (raw or "").strip()
    if not s:
        raise ValueError("日期不能为空，请传入 YYYY-MM-DD（如 2026-11-25）")
    m = re.match(r"^(\d{4})[-./](\d{1,2})[-./](\d{1,2})", s)
    if not m:
        raise ValueError(f"无法解析日期 '{raw}'，请使用 YYYY-MM-DD 格式（如 2026-11-25）")
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def format_cycle_date_range(start_raw: str | date, end_raw: str | date) -> str:
    """按 A 规范生成紧凑起止日期区间：2026.11.25~11.28 / 2026.11.29~12.03 / 2026.12.29~2027.01.03。"""
    s = start_raw if isinstance(start_raw, date) else parse_iso_date(start_raw)
    e = end_raw if isinstance(end_raw, date) else parse_iso_date(end_raw)
    if s > e:
        raise ValueError(f"周期开始日期 ({s.isoformat()}) 不能晚于结束日期 ({e.isoformat()})")
    if s == e:
        return f"{s.year:04d}.{s.month:02d}.{s.day:02d}"
    if s.year == e.year:
        return f"{s.year:04d}.{s.month:02d}.{s.day:02d}~{e.month:02d}.{e.day:02d}"
    return f"{s.year:04d}.{s.month:02d}.{s.day:02d}~{e.year:04d}.{e.month:02d}.{e.day:02d}"


def format_cycle_name(
    version: str,
    start_raw: str | date,
    end_raw: str | date,
    theme: str | None = None,
    allow_blacklist: bool = False,
) -> str:
    """生成规范周期名称：v0.2.54 (2026.11.25~11.28)[ · <可选主题>]。"""
    norm_ver = normalize_cycle_version(version)
    date_range = format_cycle_date_range(start_raw, end_raw)
    base = f"{norm_ver} ({date_range})"
    if theme is None:
        return base
    clean_theme = re.sub(r"^[·•\-\s]+|[·•\s]+$", "", theme.strip())
    if not clean_theme:
        return base
    if not allow_blacklist and clean_theme.lower() in {b.lower() for b in CYCLE_THEME_BLACKLIST}:
        raise ValueError(
            f"周期主题 '{clean_theme}' 命中无意义词黑名单。"
            f"零散改动请直接留白，或使用固定兜底词: {', '.join(CYCLE_RECOMMENDED_FALLBACK_THEMES)}"
        )
    return f"{base} · {clean_theme}"


def parse_cycle_name(name: str) -> dict[str, Any] | None:
    """解析符合规范的周期名称，返回 {version, base_version, channel, iteration, sub_iteration, date_range, theme}；不符合返回 None。"""
    m = CYCLE_NAME_RE.match((name or "").strip())
    if not m:
        return None
    parts = split_cycle_version(m.group(1))
    return {
        "version": parts["version"],
        "base_version": parts["base_version"],
        "channel": parts["channel"],
        "iteration": parts["iteration"],
        "sub_iteration": parts.get("sub_iteration"),
        "date_range": m.group(2).strip(),
        "theme": m.group(3).strip() if m.group(3) else None,
    }


def extract_cycle_dates(cycle: dict[str, Any]) -> tuple[date | None, date | None]:
    """提取 Plane 周期对象的 (start_date, end_date)。"""
    s_raw = cycle.get("start_date")
    e_raw = cycle.get("end_date")
    s_dt = parse_iso_date(str(s_raw)) if s_raw else None
    e_dt = parse_iso_date(str(e_raw)) if e_raw else None
    return s_dt, e_dt


def classify_cycle_status(cycle: dict[str, Any], today: date | None = None) -> str:
    """判断周期状态：active / upcoming / completed / draft。"""
    s_dt, e_dt = extract_cycle_dates(cycle)
    if not s_dt or not e_dt:
        return "draft"
    ref = today or parse_iso_date(today_beijing())
    if ref < s_dt:
        return "upcoming"
    if ref > e_dt:
        return "completed"
    return "active"


def check_cycle_overlap(
    cycles: list[dict[str, Any]],
    start_dt: date,
    end_dt: date,
    exclude_cycle_id: str | None = None,
) -> list[dict[str, Any]]:
    """检查目标日期区间是否与项目内已有周期重叠（Plane 禁止同项目周期日期重叠）。"""
    conflicts: list[dict[str, Any]] = []
    for cyc in cycles:
        if exclude_cycle_id and cyc.get("id") == exclude_cycle_id:
            continue
        s_dt, e_dt = extract_cycle_dates(cyc)
        if not s_dt or not e_dt:
            continue
        if start_dt <= e_dt and end_dt >= s_dt:
            conflicts.append(cyc)
    return conflicts


def format_overlap_error(conflicts: list[dict[str, Any]], start_dt: date, end_dt: date) -> str:
    """生成带调整建议的日期重叠错误提示。"""
    lines = [f"日期区间 {start_dt.isoformat()} ~ {end_dt.isoformat()} 与以下已有周期重叠（Plane 禁止同项目周期日期重叠）："]
    for c in conflicts:
        cs, ce = extract_cycle_dates(c)
        lines.append(
            f"  - {c.get('name')} ({cs.isoformat() if cs else '?'} ~ {ce.isoformat() if ce else '?'})"
        )
        if cs and ce:
            if cs < start_dt <= ce:
                shorten_to = (start_dt - timedelta(days=1)).isoformat()
                shift_to = (ce + timedelta(days=1)).isoformat()
                lines.append(
                    f"    建议 A：先将旧周期结束日期缩短至 {shorten_to}；"
                    f"或建议 B：将新周期开始日期顺延至 {shift_to}"
                )
            elif start_dt <= cs <= end_dt:
                shorten_new = (cs - timedelta(days=1)).isoformat()
                lines.append(f"    建议：将当前周期结束日期调整为 {shorten_new}（早于后续周期）")
    return "\n".join(lines)


def to_plane_cycle_timestamps(start_dt: date, end_dt: date) -> tuple[str, str]:
    """转为 Plane Cycle API 使用的起止时间戳（与 Web 端保持一致）。"""
    return f"{start_dt.isoformat()}T00:00:01Z", f"{end_dt.isoformat()}T23:59:00Z"


def parse_issue_keys(raw_values: list[str] | None, project_identifier: str) -> list[str]:
    """解析逗号/空格/换行分隔的工作项编号，支持省略项目前缀（如 132,133 -> RX003-132, RX003-133）。"""
    out: list[str] = []
    prefix = project_identifier.upper()
    for raw in raw_values or []:
        for token in re.split(r"[,;，；\s]+", raw.strip()):
            t = token.strip()
            if not t:
                continue
            m_url = BROWSE_URL_RE.match(t)
            if m_url:
                key = m_url.group(2).upper()
            elif re.match(r"^\d+$", t):
                key = f"{prefix}-{t}"
            elif KEY_RE.match(t):
                key = t.upper()
            else:
                raise ValueError(f"无法识别的工作项编号: '{t}'（支持 {prefix}-132 或 132）")
            if key not in out:
                out.append(key)
    return out


def build_project_issue_index(
    client: PlaneClient,
    project: dict[str, Any],
    *,
    include_modules: bool = True,
) -> dict[str, Any]:
    """拉取项目完整工作项、状态、标签、周期归属与模块归属索引。"""
    pid = project["id"]
    identifier = (project.get("identifier") or "").upper()
    states = get_project_states(client, pid)
    labels = get_project_labels(client, pid)
    cycles = get_project_cycles(client, pid)
    modules = get_project_modules(client, pid) if include_modules else []
    issues = fetch_all_pages(client, f"/projects/{pid}/issues/")

    state_map = {s["id"]: s for s in states if s.get("id")}
    label_map = {lb["id"]: lb.get("name") or lb["id"] for lb in labels if lb.get("id")}

    # 并发反查周期 -> 工作项映射
    issue_to_cycles: dict[str, list[dict[str, Any]]] = {}
    cycle_to_issue_ids: dict[str, set[str]] = {}
    non_empty_cycles = [
        c for c in cycles if c.get("total_issues") is None or int(c.get("total_issues") or 0) > 0
    ]

    def _fetch_cyc(cyc: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        items = fetch_all_pages(client, f"/projects/{pid}/cycles/{cyc['id']}/cycle-issues/")
        return cyc, items

    if non_empty_cycles:
        with ThreadPoolExecutor(max_workers=min(6, len(non_empty_cycles))) as pool:
            for cyc, items in pool.map(_fetch_cyc, non_empty_cycles):
                id_set: set[str] = set()
                for it in items:
                    iid = it.get("id") or it.get("issue")
                    if iid:
                        id_set.add(iid)
                        issue_to_cycles.setdefault(iid, []).append(cyc)
                cycle_to_issue_ids[cyc["id"]] = id_set

    # 并发反查模块 -> 工作项映射
    issue_to_modules: dict[str, list[dict[str, Any]]] = {}
    if include_modules:
        non_empty_mods = [
            m for m in modules if m.get("total_issues") is None or int(m.get("total_issues") or 0) > 0
        ]

        def _fetch_mod(mod: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            items = fetch_all_pages(client, f"/projects/{pid}/modules/{mod['id']}/module-issues/")
            return mod, items

        if non_empty_mods:
            with ThreadPoolExecutor(max_workers=min(6, len(non_empty_mods))) as pool:
                for mod, items in pool.map(_fetch_mod, non_empty_mods):
                    for it in items:
                        iid = it.get("id") or it.get("issue")
                        if iid:
                            issue_to_modules.setdefault(iid, []).append(mod)

    enriched: list[dict[str, Any]] = []
    key_to_item: dict[str, dict[str, Any]] = {}
    for iss in issues:
        iid = iss["id"]
        seq = iss.get("sequence_id")
        key = f"{identifier}-{seq}" if seq is not None else iid
        st = state_map.get(iss.get("state") or "", {})
        cycs = issue_to_cycles.get(iid, [])
        mods = issue_to_modules.get(iid, [])
        rollover_info = parse_rollover_banner(iss.get("description_html"))
        item = {
            "id": iid,
            "key": key,
            "sequence_id": seq,
            "name": (iss.get("name") or "").strip(),
            "priority": iss.get("priority") or "none",
            "state_id": iss.get("state"),
            "state_name": st.get("name") or "未知",
            "state_group": (st.get("group") or "").lower(),
            "state_sequence": float(st.get("sequence") or 0),
            "start_date": iss.get("start_date"),
            "target_date": iss.get("target_date"),
            "completed_at": iss.get("completed_at"),
            "labels": [label_map.get(lid, lid) for lid in (iss.get("labels") or [])],
            "modules": [m.get("name") or m["id"] for m in mods],
            "module_ids": [m["id"] for m in mods],
            "cycles": [c.get("name") or c["id"] for c in cycs],
            "cycle_ids": [c["id"] for c in cycs],
            "has_rollover_banner": rollover_info is not None,
            "rollover_from": rollover_info["unfinished_versions"] if rollover_info else [],
            "rollover_completed": rollover_info.get("completed_version") if rollover_info else None,
            "rollover_completed_date": rollover_info.get("completed_date") if rollover_info else None,
        }
        enriched.append(item)
        key_to_item[key.upper()] = item

    enriched.sort(key=lambda x: (x["state_sequence"], -(x["sequence_id"] or 0)))
    return {
        "project": project,
        "states": states,
        "labels": labels,
        "cycles": cycles,
        "modules": modules,
        "items": enriched,
        "key_map": key_to_item,
        "cycle_to_issue_ids": cycle_to_issue_ids,
    }


def _match_status_filters(item: dict[str, Any], status_queries: list[str]) -> bool:
    if not status_queries:
        return True
    sname = item["state_name"].strip().lower()
    sgrp = item["state_group"].strip().lower()
    for q in status_queries:
        ql = q.strip().lower()
        if ql == sname or ql == sgrp or ql in sname:
            return True
    return False


def _match_module_filters(item: dict[str, Any], module_queries: list[str]) -> bool:
    if not module_queries:
        return True
    item_mods = [m.strip().lower() for m in item["modules"]]
    for q in module_queries:
        ql = q.strip().lower()
        if ql in ("none", "无", "未归属") and not item_mods:
            return True
        if any(ql == m or ql in m for m in item_mods):
            return True
    return False


def cmd_cycle_list(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    pid = project["id"]
    cycles = get_project_cycles(client, pid)
    today = parse_iso_date(today_beijing())

    def _sort_key(c: dict[str, Any]) -> tuple[int, str]:
        s_dt, _ = extract_cycle_dates(c)
        return (0 if s_dt else 1, s_dt.isoformat() if s_dt else (c.get("name") or ""))

    cycles_sorted = sorted(cycles, key=_sort_key)
    status_zh = {"active": "进行中", "upcoming": "即将到来", "completed": "已结束", "draft": "未设日期"}
    rows: list[dict[str, Any]] = []
    for c in cycles_sorted:
        st = classify_cycle_status(c, today)
        s_dt, e_dt = extract_cycle_dates(c)
        parsed = parse_cycle_name(c.get("name") or "")
        rows.append(
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "status": st,
                "status_zh": status_zh.get(st, st),
                "start_date": s_dt.isoformat() if s_dt else None,
                "end_date": e_dt.isoformat() if e_dt else None,
                "total_issues": c.get("total_issues"),
                "completed_issues": c.get("completed_issues"),
                "started_issues": c.get("started_issues"),
                "unstarted_issues": c.get("unstarted_issues"),
                "backlog_issues": c.get("backlog_issues"),
                "is_standard_name": parsed is not None,
                "parsed": parsed,
                "description": (c.get("description") or "").strip(),
            }
        )

    if args.json:
        print(
            json.dumps(
                {
                    "project": {"id": pid, "identifier": project.get("identifier"), "name": project.get("name")},
                    "today": today.isoformat(),
                    "cycles": rows,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"=== 项目周期列表: {project.get('identifier')} · {project.get('name')} (今日 {today.isoformat()}) ===")
    if not rows:
        print("（当前无任何周期）")
        return 0
    for r in rows:
        date_span = f"{r['start_date'] or '?'} ~ {r['end_date'] or '?'}"
        norm_tag = "规范" if r["is_standard_name"] else "待规范命名"
        print(
            f"- [{r['status_zh']}] {r['name']} | {date_span} | "
            f"完成 {r['completed_issues'] or 0}/{r['total_issues'] or 0} "
            f"(进行中 {r['started_issues'] or 0}, 待开始 {r['unstarted_issues'] or 0}, 待规划 {r['backlog_issues'] or 0}) | {norm_tag}"
        )
        if r["description"]:
            brief = r["description"].replace("\n", " ")[:90]
            print(f"  描述: {brief}")
    return 0


def cmd_cycle_create(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    pid = project["id"]

    start_dt = parse_iso_date(args.start)
    end_dt = parse_iso_date(args.end)
    name = format_cycle_name(
        args.version,
        start_dt,
        end_dt,
        theme=args.theme,
        allow_blacklist=args.allow_blacklist,
    )

    existing = get_project_cycles(client, pid)
    no_plane_dates = bool(getattr(args, "no_plane_dates", False))
    if not no_plane_dates:
        conflicts = check_cycle_overlap(existing, start_dt, end_dt)
        if conflicts:
            raise RuntimeError(
                format_overlap_error(conflicts, start_dt, end_dt)
                + "\n  （提示：若不想改动已有周期，可追加 --no-plane-dates 创建无日期版本周期，仅在标题保留规范日期区间）"
            )

    owner_id: str | None = None
    owner_label = "当前用户"
    if args.owner:
        members = get_project_members(client, pid)
        mb = resolve_member(members, args.owner)
        owner_id = mb["id"]
        owner_label = mb.get("display_name") or mb.get("email") or owner_id
    else:
        owner_id = get_current_user_id(client)
        if not owner_id and existing and existing[0].get("owned_by"):
            owner_id = existing[0]["owned_by"]

    start_ts, end_ts = to_plane_cycle_timestamps(start_dt, end_dt)
    if no_plane_dates:
        status_zh = "未设日期(草稿周期，不与已有周期冲突)"
    else:
        status = classify_cycle_status({"start_date": start_ts, "end_date": end_ts})
        status_zh = {"active": "进行中", "upcoming": "即将到来", "completed": "已结束"}.get(status, status)

    preview = {
        "project": f"{project.get('identifier')} ({project.get('name')})",
        "name": name,
        "start_date": None if no_plane_dates else start_dt.isoformat(),
        "end_date": None if no_plane_dates else end_dt.isoformat(),
        "title_date_range": f"{start_dt.isoformat()} ~ {end_dt.isoformat()}",
        "status": status_zh,
        "description": (args.description or "").strip(),
        "owned_by": owner_id,
        "owner_label": owner_label,
        "overlap_check": "跳过（未设 Plane 日期字段，零冲突）" if no_plane_dates else "通过（无冲突）",
    }

    if args.dry_run:
        if args.json:
            print(json.dumps({"dry_run": True, "preview": preview}, ensure_ascii=False, indent=2))
        else:
            print("=== 新建版本周期预览 (--dry-run，未写入 Plane) ===")
            print(f"项目: {preview['project']}")
            print(f"规范周期名: {preview['name']}")
            if no_plane_dates:
                print(f"Plane 日期字段: 留空 [{preview['status']}]（标题区间 {preview['title_date_range']}）")
            else:
                print(f"起止日期: {preview['start_date']} ~ {preview['end_date']} [{preview['status']}]")
            print(f"负责人: {preview['owner_label']} ({preview['owned_by'] or '-'})")
            print(f"重叠校验: {preview['overlap_check']}")
            if preview["description"]:
                print(f"描述: {preview['description']}")
        return 0

    payload: dict[str, Any] = {
        "name": name,
        "description": (args.description or "").strip(),
        "project_id": pid,
    }
    if not no_plane_dates:
        payload["start_date"] = start_ts
        payload["end_date"] = end_ts
    if owner_id:
        payload["owned_by"] = owner_id

    created = client.request("POST", f"/projects/{pid}/cycles/", payload=payload)
    if args.json:
        print(json.dumps(created, ensure_ascii=False, indent=2))
    else:
        print(f"版本周期创建成功: {created.get('name')} (id={created.get('id')})")
        if no_plane_dates:
            print(f"- Plane 日期字段: 留空 [{status_zh}]")
        else:
            print(f"- 起止日期: {start_dt.isoformat()} ~ {end_dt.isoformat()} [{status_zh}]")
    return 0


def cmd_cycle_update(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    pid = project["id"]
    cycles = get_project_cycles(client, pid)
    target = resolve_cycle(cycles, args.cycle)
    cid = target["id"]

    old_start, old_end = extract_cycle_dates(target)
    old_status = classify_cycle_status(target)
    if old_status == "completed":
        raise RuntimeError(
            f"周期 '{target.get('name')}' 已结束，Plane 后端会永久锁定已完成周期禁止编辑。"
        )
    new_start = parse_iso_date(args.start) if args.start else old_start
    new_end = parse_iso_date(args.end) if args.end else old_end
    if not new_start or not new_end:
        raise ValueError("更新周期需要有效的开始与结束日期，请传入 --start 与 --end")
    if new_start > new_end:
        raise ValueError(f"开始日期 ({new_start.isoformat()}) 不能晚于结束日期 ({new_end.isoformat()})")

    today_dt = parse_iso_date(today_beijing())
    if new_end < today_dt and not getattr(args, "force_complete", False):
        raise RuntimeError(
            f"拦截高危操作：将周期结束日期改到今天 ({today_dt.isoformat()}) 之前（{new_end.isoformat()}）"
            "会立即触发 Plane 将该周期永久锁定为只读，无法再修改名称或日期。"
            "如确认提前归档，请显式追加 --force-complete。"
        )

    conflicts = check_cycle_overlap(cycles, new_start, new_end, exclude_cycle_id=cid)
    if conflicts:
        raise RuntimeError(format_overlap_error(conflicts, new_start, new_end))

    old_name = target.get("name") or ""
    parsed_old = parse_cycle_name(old_name)

    if args.name:
        new_name = args.name.strip()
    elif args.version or args.start or args.end or args.theme is not None or args.clear_theme:
        ver = args.version or (parsed_old["version"] if parsed_old else None)
        if not ver:
            raise ValueError(
                f"原周期名 '{old_name}' 不含版本号，调整日期或主题时请同时传入 --version（如 --version v0.2.53）"
            )
        if args.clear_theme:
            theme: str | None = None
        elif args.theme is not None:
            theme = args.theme
        else:
            theme = parsed_old["theme"] if parsed_old else None
        new_name = format_cycle_name(
            ver,
            new_start,
            new_end,
            theme=theme,
            allow_blacklist=args.allow_blacklist,
        )
    else:
        new_name = old_name

    start_ts, end_ts = to_plane_cycle_timestamps(new_start, new_end)
    patch_payload: dict[str, Any] = {
        "name": new_name,
        "start_date": start_ts,
        "end_date": end_ts,
    }
    if args.description is not None:
        patch_payload["description"] = args.description.strip()

    preview = {
        "cycle_id": cid,
        "old_name": old_name,
        "new_name": new_name,
        "old_dates": f"{old_start.isoformat() if old_start else '?'} ~ {old_end.isoformat() if old_end else '?'}",
        "new_dates": f"{new_start.isoformat()} ~ {new_end.isoformat()}",
        "overlap_check": "通过（无冲突）",
        "description": patch_payload.get("description"),
    }

    if args.dry_run:
        if args.json:
            print(json.dumps({"dry_run": True, "preview": preview}, ensure_ascii=False, indent=2))
        else:
            print("=== 更新版本周期预览 (--dry-run，未写入 Plane) ===")
            print(f"名称: {preview['old_name']} -> {preview['new_name']}")
            print(f"日期: {preview['old_dates']} -> {preview['new_dates']}")
            print(f"重叠校验: {preview['overlap_check']}")
            if preview["description"] is not None:
                print(f"描述: {preview['description']}")
        return 0

    updated = client.request("PATCH", f"/projects/{pid}/cycles/{cid}/", payload=patch_payload)
    if args.json:
        print(json.dumps(updated, ensure_ascii=False, indent=2))
    else:
        print(f"版本周期已更新: {updated.get('name')} (id={cid})")
        print(f"- 起止日期: {new_start.isoformat()} ~ {new_end.isoformat()}")
    return 0


def cmd_cycle_items(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    idx = build_project_issue_index(client, project, include_modules=not args.no_modules)

    target_cycle: dict[str, Any] | None = None
    items = idx["items"]
    if args.cycle:
        target_cycle = resolve_cycle(idx["cycles"], args.cycle)
        cid = target_cycle["id"]
        items = [it for it in items if cid in it["cycle_ids"]]
    elif args.unassigned:
        items = [it for it in items if not it["cycle_ids"]]
    elif not args.all:
        # 默认若不传周期也不传 --all，优先展示当前活跃周期；无活跃周期则展示全量
        active = [c for c in idx["cycles"] if classify_cycle_status(c) == "active"]
        if len(active) == 1:
            target_cycle = active[0]
            cid = target_cycle["id"]
            items = [it for it in items if cid in it["cycle_ids"]]

    status_q = parse_label_args(args.status)
    module_q = parse_label_args(args.module)
    if status_q:
        items = [it for it in items if _match_status_filters(it, status_q)]
    if module_q:
        items = [it for it in items if _match_module_filters(it, module_q)]
    if args.completed_only:
        items = [it for it in items if it["state_group"] == "completed"]
    elif args.pending_only:
        items = [it for it in items if it["state_group"] not in ("completed", "cancelled")]

    by_state: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_state.setdefault(it["state_name"], []).append(it)

    if args.json:
        print(
            json.dumps(
                {
                    "project": {"id": project["id"], "identifier": project.get("identifier"), "name": project.get("name")},
                    "scope": target_cycle.get("name") if target_cycle else ("未归属周期" if args.unassigned else "全项目"),
                    "total": len(items),
                    "counts_by_state": {k: len(v) for k, v in by_state.items()},
                    "items": items,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    scope_label = target_cycle.get("name") if target_cycle else ("未归属周期" if args.unassigned else "全项目")
    print(f"=== 工作项盘点: {project.get('identifier')} · {scope_label} (共 {len(items)} 项) ===")
    if by_state:
        summary = " | ".join(f"{k}: {len(v)}" for k, v in by_state.items())
        print(f"状态分布: {summary}")
    for st_name, group_items in by_state.items():
        print(f"\n--- {st_name} ({len(group_items)}) ---")
        for it in group_items:
            mods = ", ".join(it["modules"]) if it["modules"] else "未归属模块"
            cycs = ", ".join(it["cycles"]) if it["cycles"] else "无周期"
            dates = ""
            if it["start_date"] or it["target_date"]:
                dates = f" | {it['start_date'] or '-'}~{it['target_date'] or '-'}"
            cyc_part = "" if target_cycle else f" | 周期: {cycs}"
            print(f"- {it['key']} [{it['priority']}] {it['name']} ({mods}{dates}{cyc_part})")
    return 0


def cmd_cycle_assign(args: argparse.Namespace) -> int:
    mode_count = sum(bool(x) for x in (args.to, args.remove_from, args.clear))
    if mode_count != 1:
        raise ValueError("请在 --to <目标周期>、--remove-from <周期>、--clear（移出当前周期）中恰好指定一个动作")

    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    pid = project["id"]
    identifier = (project.get("identifier") or "").upper()
    idx = build_project_issue_index(client, project, include_modules=bool(args.module))

    target_cycle = resolve_cycle(idx["cycles"], args.to) if args.to else None
    remove_from_cycle = resolve_cycle(idx["cycles"], args.remove_from) if args.remove_from else None
    from_cycle = resolve_cycle(idx["cycles"], args.from_cycle) if args.from_cycle else None

    explicit_keys = parse_issue_keys(args.issues, identifier)
    exclude_keys = set(parse_issue_keys(args.exclude, identifier))
    status_q = parse_label_args(args.status)
    module_q = parse_label_args(args.module)

    if not explicit_keys and not (from_cycle or status_q or module_q or args.unassigned):
        raise ValueError("请至少传入 --issues 编号列表，或 --from-cycle / --status / --module / --unassigned 筛选条件")

    selected: list[dict[str, Any]] = []
    if explicit_keys:
        missing = [k for k in explicit_keys if k not in idx["key_map"]]
        if missing:
            raise RuntimeError(f"未在项目 {identifier} 中找到以下工作项: {', '.join(missing)}")
        selected = [idx["key_map"][k] for k in explicit_keys]
    else:
        selected = list(idx["items"])
        if from_cycle:
            selected = [it for it in selected if from_cycle["id"] in it["cycle_ids"]]
        if args.unassigned:
            selected = [it for it in selected if not it["cycle_ids"]]
        if status_q:
            selected = [it for it in selected if _match_status_filters(it, status_q)]
        if module_q:
            selected = [it for it in selected if _match_module_filters(it, module_q)]

    if exclude_keys:
        selected = [it for it in selected if it["key"].upper() not in exclude_keys]

    # 计算实际需要执行的变更清单（自动跳过无变化项）
    plan: list[dict[str, Any]] = []
    skipped = 0
    for it in selected:
        cur_ids = it["cycle_ids"]
        cur_names = it["cycles"]
        if target_cycle:
            tid = target_cycle["id"]
            if cur_ids == [tid]:
                skipped += 1
                continue
            plan.append(
                {
                    "id": it["id"],
                    "key": it["key"],
                    "name": it["name"],
                    "state_name": it["state_name"],
                    "from_cycles": cur_names or ["无周期"],
                    "remove_cycle_ids": [c for c in cur_ids if c != tid],
                    "add_cycle_id": tid if tid not in cur_ids else None,
                    "to_cycle": target_cycle.get("name") or tid,
                }
            )
        elif remove_from_cycle:
            rid = remove_from_cycle["id"]
            if rid not in cur_ids:
                skipped += 1
                continue
            plan.append(
                {
                    "id": it["id"],
                    "key": it["key"],
                    "name": it["name"],
                    "state_name": it["state_name"],
                    "from_cycles": cur_names,
                    "remove_cycle_ids": [rid],
                    "add_cycle_id": None,
                    "to_cycle": "无周期",
                }
            )
        else:  # --clear
            if not cur_ids:
                skipped += 1
                continue
            plan.append(
                {
                    "id": it["id"],
                    "key": it["key"],
                    "name": it["name"],
                    "state_name": it["state_name"],
                    "from_cycles": cur_names,
                    "remove_cycle_ids": list(cur_ids),
                    "add_cycle_id": None,
                    "to_cycle": "无周期",
                }
            )

    action_desc = (
        f"归入周期 -> {target_cycle.get('name')}"
        if target_cycle
        else (f"移出周期 -> {remove_from_cycle.get('name')}" if remove_from_cycle else "清空周期归属（移至无周期池）")
    )

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "action": action_desc,
                        "matched_count": len(selected),
                        "change_count": len(plan),
                        "skipped_count": skipped,
                        "changes": plan,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"=== 批量周期分类预览 (--dry-run，未写入 Plane) ===")
            print(f"操作: {action_desc}")
            print(f"命中: {len(selected)} 项 | 实际变更: {len(plan)} 项 | 已在目标状态跳过: {skipped} 项")
            for p in plan:
                print(
                    f"- {p['key']} [{p['state_name']}] {p['name']} | "
                    f"{', '.join(p['from_cycles'])} -> {p['to_cycle']}"
                )
        return 0

    if not plan:
        print(f"无需变更（命中 {len(selected)} 项，均已处于目标状态）。")
        return 0

    # 1. 先移出旧周期
    removed_ops = 0
    for p in plan:
        for old_cid in p["remove_cycle_ids"]:
            client.request("DELETE", f"/projects/{pid}/cycles/{old_cid}/cycle-issues/{p['id']}/")
            removed_ops += 1

    # 2. 若有目标周期，按每批 10 条安全写入（避免 Plane 单批过大时静默截断）
    added_ids = [p["id"] for p in plan if p["add_cycle_id"]]
    if target_cycle and added_ids:
        tid = target_cycle["id"]
        for i in range(0, len(added_ids), 10):
            chunk = added_ids[i : i + 10]
            client.request(
                "POST",
                f"/projects/{pid}/cycles/{tid}/cycle-issues/",
                payload={"issues": chunk},
            )

    if args.json:
        print(
            json.dumps(
                {
                    "action": action_desc,
                    "changed_count": len(plan),
                    "removed_links": removed_ops,
                    "added_links": len(added_ids),
                    "skipped_count": skipped,
                    "keys": [p["key"] for p in plan],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"批量周期分类已完成: {action_desc}")
        print(f"- 实际变更: {len(plan)} 项（移除旧关联 {removed_ops} 次，新增关联 {len(added_ids)} 项，跳过 {skipped} 项）")
        print(f"- 涉及编号: {', '.join(p['key'] for p in plan)}")
    return 0


def cmd_cycle_transfer(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    pid = project["id"]
    idx = build_project_issue_index(client, project, include_modules=False)

    src = resolve_cycle(idx["cycles"], args.from_cycle)
    dst = resolve_cycle(idx["cycles"], args.to_cycle)
    if src["id"] == dst["id"]:
        raise ValueError("源周期与目标周期不能相同")

    src_items = [it for it in idx["items"] if src["id"] in it["cycle_ids"]]
    completed_items = [it for it in src_items if it["state_group"] == "completed"]
    backlog_items = [it for it in src_items if it["state_group"] == "backlog"]
    movable_items = [
        it
        for it in src_items
        if it["state_group"] not in ("completed", "cancelled")
        and (args.include_backlog or it["state_group"] != "backlog")
    ]

    src_ver = extract_cycle_version_label(src)
    dst_ver = extract_cycle_version_label(dst)
    write_banner = not bool(getattr(args, "no_banner", False))
    backfill_candidates = [
        it
        for it in completed_items
        if write_banner
        and it.get("has_rollover_banner")
        and (
            it.get("rollover_completed") != src_ver
            or not it.get("rollover_completed_date")
        )
    ]

    if args.dry_run:
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "from_cycle": src.get("name"),
                        "to_cycle": dst.get("name"),
                        "from_version": src_ver,
                        "to_version": dst_ver,
                        "write_banner": write_banner,
                        "stay_completed_count": len(completed_items),
                        "backfill_completed_count": len(backfill_candidates),
                        "backfill_keys": [it["key"] for it in backfill_candidates],
                        "skipped_backlog_count": 0 if args.include_backlog else len(backlog_items),
                        "transfer_count": len(movable_items),
                        "items": movable_items,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print("=== 未完成项结转预览 (--dry-run，未写入 Plane) ===")
            print(f"源周期: {src.get('name')} -> 目标周期: {dst.get('name')}")
            print(
                f"保留在源周期（已完成）: {len(completed_items)} 项（其中待自动回填完成版本: {len(backfill_candidates)} 项） | "
                f"拟结转未完成项: {len(movable_items)} 项 | "
                f"正文顶部周期流转标记: {'开启' if write_banner else '关闭(--no-banner)'}"
            )
            if backfill_candidates:
                print("\n--- 源周期已完成顺延项自动回填预览 ---")
                for it in backfill_candidates:
                    done_dt = extract_completed_date_beijing(it)
                    print(f"- {it['key']} [已完成] {it['name']} -> 完成版本：{src_ver}（{done_dt}）")
            if not args.include_backlog and backlog_items:
                print(
                    f"默认跳过待规划(backlog): {len(backlog_items)} 项"
                    "（建议用 cycle assign --clear 移出周期，或追加 --include-backlog 一并结转）"
                )
            if movable_items:
                print("\n--- 拟结转未完成项 ---")
            for it in movable_items:
                print(f"- {it['key']} [{it['state_name']}] {it['name']}")
                if write_banner:
                    prev_chain = list(it.get("rollover_from") or [])
                    if src_ver not in prev_chain:
                        prev_chain.append(src_ver)
                    print(
                        f"  ↳ 正文顶部写入: 周期流转：{' → '.join(prev_chain)} 未完成移入 {dst_ver}"
                        f"（移入时状态：{it['state_name']}） | 完成版本：待定（.x）"
                    )
        return 0

    if not movable_items and not backfill_candidates:
        print(f"源周期 '{src.get('name')}' 没有需要结转的未完成项，也没有待回填的已完成顺延项。")
        return 0

    # 1. 自动回填留在源周期中已完成的顺延项（把 待定(.x) 闭合为 src_ver（YYYY-MM-DD））
    backfilled: list[dict[str, str]] = []
    for it in backfill_candidates:
        detail = client.request("GET", f"/projects/{pid}/issues/{it['id']}/")
        cur_html = detail.get("description_html") or ""
        done_dt = extract_completed_date_beijing(detail)
        new_html, did_fill = fill_rollover_completed_version(
            cur_html,
            src_ver,
            completed_date=done_dt,
        )
        if did_fill:
            client.request(
                "PATCH",
                f"/projects/{pid}/issues/{it['id']}/",
                payload={"description_html": new_html},
            )
            backfilled.append({"key": it["key"], "completed": f"{src_ver}（{done_dt}）"})

    # 2. 执行未完成项迁移：先移出源周期，再按每批 10 条安全加入目标周期（防 Plane 批量静默截断）
    for it in movable_items:
        client.request("DELETE", f"/projects/{pid}/cycles/{src['id']}/cycle-issues/{it['id']}/")
    ids = [it["id"] for it in movable_items]
    for i in range(0, len(ids), 10):
        client.request(
            "POST",
            f"/projects/{pid}/cycles/{dst['id']}/cycle-issues/",
            payload={"issues": ids[i : i + 10]},
        )

    # 3. 在被结转工作项的正文最前面插入或原地更新「周期流转」引用块（留好完成版本 .x 口子）
    banner_updated: list[dict[str, str]] = []
    if write_banner:
        for it in movable_items:
            detail = client.request("GET", f"/projects/{pid}/issues/{it['id']}/")
            cur_html = detail.get("description_html") or ""
            new_html, preview_line = upsert_rollover_banner(
                cur_html,
                src_ver,
                dst_ver,
                state_name=it["state_name"],
            )
            client.request(
                "PATCH",
                f"/projects/{pid}/issues/{it['id']}/",
                payload={"description_html": new_html},
            )
            banner_updated.append({"key": it["key"], "banner": preview_line})

    if args.json:
        print(
            json.dumps(
                {
                    "from_cycle": src.get("name"),
                    "to_cycle": dst.get("name"),
                    "transferred_count": len(movable_items),
                    "keys": [it["key"] for it in movable_items],
                    "banner_updated_count": len(banner_updated),
                    "banners": banner_updated,
                    "backfilled_count": len(backfilled),
                    "backfilled": backfilled,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"未完成项结转完成: {src.get('name')} -> {dst.get('name')}")
        if movable_items:
            print(f"- 已结转: {len(movable_items)} 项（{', '.join(it['key'] for it in movable_items)}）")
            if write_banner:
                print(f"- 正文顶部周期流转块已写入/更新: {len(banner_updated)} 项（已留好「完成版本：待定（.x）」口子）")
        if backfilled:
            print(
                f"- 源周期已完成顺延项已自动回填完成版本: {len(backfilled)} 项"
                f"（{', '.join(b['key'] for b in backfilled)} -> {src_ver}）"
            )
        if not args.include_backlog and backlog_items:
            print(f"- 未动待规划项: {len(backlog_items)} 项（如需清空周期归属请执行 cycle assign --clear）")
    return 0


def cmd_cycle_backfill(args: argparse.Namespace) -> int:
    """批量回填指定周期（默认当前活跃周期）中已完成顺延项的顶部「完成版本（YYYY-MM-DD）」。"""
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    pid = project["id"]
    idx = build_project_issue_index(client, project, include_modules=False)

    if args.cycle:
        target_cycle = resolve_cycle(idx["cycles"], args.cycle)
    else:
        active = [c for c in idx["cycles"] if classify_cycle_status(c) == "active"]
        if len(active) != 1:
            names = ", ".join(c.get("name") or "" for c in idx["cycles"])
            raise RuntimeError(
                f"未能唯一确定当前活跃周期（匹配到 {len(active)} 个），请显式传入周期名称。可用周期: {names or '(无)'}"
            )
        target_cycle = active[0]

    cyc_ver = extract_cycle_version_label(target_cycle)
    cyc_items = [it for it in idx["items"] if target_cycle["id"] in it["cycle_ids"]]
    completed_items = [it for it in cyc_items if it["state_group"] == "completed"]
    candidates = [
        it
        for it in completed_items
        if it.get("has_rollover_banner")
        and (
            it.get("rollover_completed") != cyc_ver
            or not it.get("rollover_completed_date")
        )
    ]

    if args.dry_run:
        plan = [
            {
                "key": it["key"],
                "name": it["name"],
                "completed_version": cyc_ver,
                "completed_date": extract_completed_date_beijing(it),
            }
            for it in candidates
        ]
        if args.json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "cycle": target_cycle.get("name"),
                        "version": cyc_ver,
                        "completed_total": len(completed_items),
                        "backfill_count": len(plan),
                        "items": plan,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print("=== 已完成顺延项回填预览 (--dry-run，未写入 Plane) ===")
            print(
                f"目标周期: {target_cycle.get('name')} | "
                f"已完成总计: {len(completed_items)} 项 | 待回填顶部完成版本: {len(plan)} 项"
            )
            for p in plan:
                print(
                    f"- {p['key']} {p['name']} -> 完成版本：{p['completed_version']}（{p['completed_date']}）"
                )
        return 0

    if not candidates:
        print(f"周期 '{target_cycle.get('name')}' 没有需要回填完成版本的已完成顺延项。")
        return 0

    updated_records: list[dict[str, str]] = []
    for it in candidates:
        detail = client.request("GET", f"/projects/{pid}/issues/{it['id']}/")
        cur_html = detail.get("description_html") or ""
        done_dt = extract_completed_date_beijing(detail)
        new_html, did_fill = fill_rollover_completed_version(
            cur_html,
            cyc_ver,
            completed_date=done_dt,
        )
        if did_fill:
            client.request(
                "PATCH",
                f"/projects/{pid}/issues/{it['id']}/",
                payload={"description_html": new_html},
            )
            updated_records.append(
                {
                    "key": it["key"],
                    "name": it["name"],
                    "completed": f"{cyc_ver}（{done_dt}）",
                }
            )

    if args.json:
        print(
            json.dumps(
                {
                    "cycle": target_cycle.get("name"),
                    "version": cyc_ver,
                    "updated_count": len(updated_records),
                    "items": updated_records,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"已完成顺延项顶部完成版本回填完毕: {target_cycle.get('name')}")
        print(f"- 已回填: {len(updated_records)} 项")
        for r in updated_records:
            print(f"  - {r['key']} -> {r['completed']} | {r['name']}")
    return 0


def _classify_report_item(item: dict[str, Any]) -> str:
    """将工作项归类为 verify(核验) / fix(修复) / optimize(优化) / feature(新增更新)。"""
    name = (item.get("name") or "").strip()
    lower_name = name.lower()
    labels_lower = [str(lb).strip().lower() for lb in (item.get("labels") or [])]

    if (
        re.match(r"^[\[【](?:核验|验收|测试验收|qa)[\]】]", name, re.IGNORECASE)
        or any(k in lb for lb in labels_lower for k in ("核验", "验收", "测试验证"))
    ):
        return "verify"
    if (
        re.match(r"^[\[【](?:缺陷|bug|修复|故障|问题)[\]】]", name, re.IGNORECASE)
        or re.match(r"^(?:修复|解决|fix\b)", lower_name)
        or any(k in lb for lb in labels_lower for k in ("缺陷", "bug", "修复", "故障"))
    ):
        return "fix"
    if (
        re.match(r"^[\[【](?:优化|体验|改进|重构|调整|性能)[\]】]", name, re.IGNORECASE)
        or re.match(r"^(?:优化|改进|美化|调整|提升|重构|精简)", name)
        or any(k in lb for lb in labels_lower for k in ("优化", "体验", "改进", "性能"))
    ):
        return "optimize"
    return "feature"


def _strip_title_tag(title: str) -> str:
    """去除标题开头的 [缺陷] / [优化] / [功能] 等分类前缀，便于生成更新日志草稿。"""
    return re.sub(r"^[\[【][^\]】]{1,10}[\]】]\s*", "", (title or "").strip()).strip()


def cmd_cycle_report(args: argparse.Namespace) -> int:
    cfg = load_config()
    ws = args.workspace or cfg["workspace"]
    client = PlaneClient(cfg["base_url"], cfg["api_key"], ws)
    project = resolve_project(client, args.project)
    idx = build_project_issue_index(client, project, include_modules=not args.no_modules)

    target_raw = (args.target or "").strip()
    channel_filter = (args.channel or "").strip().lower() or None

    matched_cycles: list[dict[str, Any]] = []
    report_title_ver = target_raw
    try:
        ver_info = split_cycle_version(target_raw)
    except ValueError:
        ver_info = None

    if ver_info and ver_info["channel"] is None:
        # 传入基线版本号（如 v0.2.54）：自动聚合该基线下全部测试/灰度/正式周期
        base_ver = ver_info["base_version"].lower()
        report_title_ver = ver_info["base_version"]
        for cyc in idx["cycles"]:
            parsed = parse_cycle_name(cyc.get("name") or "")
            if not parsed:
                continue
            if parsed["base_version"].lower() != base_ver:
                continue
            if channel_filter and (parsed.get("channel") or "stable") != channel_filter:
                continue
            matched_cycles.append(cyc)
    else:
        matched_cycles = [resolve_cycle(idx["cycles"], target_raw)]
        parsed_single = parse_cycle_name(matched_cycles[0].get("name") or "")
        if parsed_single:
            report_title_ver = parsed_single["version"]

    if not matched_cycles:
        available = ", ".join(c.get("name") or "" for c in idx["cycles"])
        raise RuntimeError(
            f"未找到与 '{target_raw}' 匹配的版本周期（channel={channel_filter or 'all'}）。"
            f"当前项目周期: {available or '(无)'}"
        )

    def _cyc_sort_key(c: dict[str, Any]) -> tuple[int, int, int, str]:
        p = parse_cycle_name(c.get("name") or "") or {}
        ch = p.get("channel") or "zzz"
        ch_rank = {"alpha": 1, "test": 2, "beta": 3, "rc": 4, "zzz": 5}.get(ch, 6)
        it_num = int(p.get("iteration") or 0)
        sub_num = -1 if p.get("sub_iteration") is None else int(p["sub_iteration"])
        s_dt, _ = extract_cycle_dates(c)
        return (ch_rank, it_num, sub_num, s_dt.isoformat() if s_dt else (c.get("name") or ""))

    matched_cycles.sort(key=_cyc_sort_key)
    matched_ids = {c["id"] for c in matched_cycles}
    cyc_name_by_id = {c["id"]: c.get("name") or c["id"] for c in matched_cycles}

    cyc_ver_by_id = {c["id"]: extract_cycle_version_label(c) for c in matched_cycles}

    completed_items: list[dict[str, Any]] = []
    pending_items: list[dict[str, Any]] = []
    backlog_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for it in idx["items"]:
        hit_cids = [cid for cid in it["cycle_ids"] if cid in matched_ids]
        if not hit_cids or it["id"] in seen_ids:
            continue
        seen_ids.add(it["id"])
        rec = dict(it)
        rec["matched_cycles"] = [cyc_name_by_id[cid] for cid in hit_cids]
        rec["matched_versions"] = [cyc_ver_by_id[cid] for cid in hit_cids]
        rec["category"] = _classify_report_item(it)
        if it["state_group"] == "completed":
            completed_items.append(rec)
        elif it["state_group"] == "backlog":
            backlog_items.append(rec)
        elif it["state_group"] != "cancelled":
            pending_items.append(rec)

    buckets: dict[str, list[dict[str, Any]]] = {
        "feature": [],
        "optimize": [],
        "fix": [],
        "verify": [],
    }
    for it in completed_items:
        buckets[it["category"]].append(it)

    for grp in buckets.values():
        grp.sort(key=lambda x: -(x.get("sequence_id") or 0))
    pending_items.sort(key=lambda x: (x["state_sequence"], -(x.get("sequence_id") or 0)))

    cycle_summaries = []
    for c in matched_cycles:
        s_dt, e_dt = extract_cycle_dates(c)
        c_items = [it for it in idx["items"] if c["id"] in it["cycle_ids"]]
        c_done = sum(1 for it in c_items if it["state_group"] == "completed")
        cycle_summaries.append(
            {
                "id": c["id"],
                "name": c.get("name"),
                "status": classify_cycle_status(c),
                "start_date": s_dt.isoformat() if s_dt else None,
                "end_date": e_dt.isoformat() if e_dt else None,
                "completed": c_done,
                "total": len(c_items),
            }
        )

    # 拼装 Markdown 汇总报告
    today_str = today_beijing()
    md_lines: list[str] = [
        f"# {project.get('identifier')} · {report_title_ver} 测试周期汇总与发版报告",
        "",
        f"- **生成日期**：{today_str}",
        f"- **覆盖周期（{len(cycle_summaries)} 个）**：",
    ]
    for cs in cycle_summaries:
        span = f"{cs['start_date'] or '?'} ~ {cs['end_date'] or '?'}"
        md_lines.append(f"  - `{cs['name']}`（{span}，已完成 {cs['completed']}/{cs['total']}）")

    md_lines.extend(
        [
            f"- **完成总计**：**{len(completed_items)} 项**（新增/更新 {len(buckets['feature'])}｜优化 {len(buckets['optimize'])}｜修复 {len(buckets['fix'])}｜核验 {len(buckets['verify'])}）",
            f"- **尚有未完成**：**{len(pending_items)} 项**（另待规划 {len(backlog_items)} 项）",
            "",
        ]
    )

    section_meta = [
        ("feature", "一、新增与更新"),
        ("optimize", "二、体验与工程优化"),
        ("fix", "三、问题修复"),
    ]
    multi_cycle_report = len(matched_cycles) > 1

    def _format_round_suffix(it: dict[str, Any]) -> str:
        done_ver = it.get("rollover_completed") or (it.get("matched_versions") or [""])[0]
        roll_from = it.get("rollover_from") or []
        parts: list[str] = []
        if multi_cycle_report and done_ver:
            parts.append(short_cycle_round_label(done_ver))
        if roll_from:
            short_from = "→".join(short_cycle_round_label(v) for v in roll_from)
            parts.append(f"原 {short_from} 未完成")
        return f" `{' · '.join(parts)}`" if parts else ""

    for key, heading in section_meta:
        grp = buckets[key]
        md_lines.append(f"## {heading}（{len(grp)}）")
        if not grp:
            md_lines.append("- 无")
        else:
            for it in grp:
                mods = f" `{' / '.join(it['modules'])}`" if it["modules"] else ""
                rnd = _format_round_suffix(it)
                md_lines.append(f"- `{it['key']}` {it['name']}{mods}{rnd}")
        md_lines.append("")

    verify_grp = buckets["verify"]
    md_lines.append(f"## 四、核验通过项（{len(verify_grp)}）")
    if not verify_grp:
        md_lines.append("- 无")
    elif args.include_verify:
        for it in verify_grp:
            md_lines.append(f"- `{it['key']}` {it['name']}")
    else:
        keys_preview = ", ".join(it["key"] for it in verify_grp[:12])
        more = f" 等共 {len(verify_grp)} 项" if len(verify_grp) > 12 else ""
        md_lines.append(f"- 已通过 {len(verify_grp)} 项内部核验（{keys_preview}{more}；追加 `--include-verify` 可展开全量明细）")
    md_lines.append("")

    if pending_items or backlog_items:
        md_lines.append(f"## 五、未完成 / 待结转事项（{len(pending_items)} 项进行中/待办，{len(backlog_items)} 项待规划）")
        for it in pending_items:
            md_lines.append(f"- `{it['key']}` [{it['state_name']}] {it['name']}")
        if backlog_items:
            md_lines.append(f"- 待规划（建议不进正式版）：{', '.join(it['key'] for it in backlog_items)}")
        md_lines.append("")

    # 对外正式版 CHANGELOG 参考草稿（自动剔除核验项，更新在前、修复在后）
    clean_ver = report_title_ver.lstrip("vV")
    md_lines.extend(
        [
            "---",
            "",
            "## 正式版 `CHANGELOG.md` 候选草稿（自动过滤 `[核验]` 项，请按 AGENTS.md 润色为 2–5 条单行用户文案）",
            "",
            "```markdown",
            f"## {clean_ver} - {today_str}",
            "",
        ]
    )
    changelog_candidates = buckets["feature"] + buckets["optimize"] + buckets["fix"]
    if not changelog_candidates:
        md_lines.append("- （本周期仅有内部核验项，请根据实际用户感知补充更新日志）")
    else:
        for it in buckets["feature"] + buckets["optimize"]:
            md_lines.append(f"- {_strip_title_tag(it['name'])}")
        for it in buckets["fix"]:
            txt = _strip_title_tag(it["name"])
            if not txt.startswith("修复"):
                txt = f"修复{txt}"
            md_lines.append(f"- {txt}")
    md_lines.extend(["", "发布公司：GZRX", "```"])

    report_md = "\n".join(md_lines)

    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md + "\n", encoding="utf-8")

    if args.json:
        print(
            json.dumps(
                {
                    "project": {
                        "id": project["id"],
                        "identifier": project.get("identifier"),
                        "name": project.get("name"),
                    },
                    "target": report_title_ver,
                    "generated_at": today_str,
                    "cycles": cycle_summaries,
                    "counts": {
                        "completed": len(completed_items),
                        "feature": len(buckets["feature"]),
                        "optimize": len(buckets["optimize"]),
                        "fix": len(buckets["fix"]),
                        "verify": len(buckets["verify"]),
                        "pending": len(pending_items),
                        "backlog": len(backlog_items),
                    },
                    "buckets": buckets,
                    "pending": pending_items,
                    "backlog": backlog_items,
                    "markdown": report_md,
                    "out_file": str(Path(args.out).expanduser().resolve()) if args.out else None,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(report_md)
    if args.out:
        print(f"\n[已保存汇总报告]: {Path(args.out).expanduser().resolve()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Plane 工作项需求拉取、传图与闭环交付 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="拉取指定工作项详情、所属模块上下文、评论与截图附件")
    p_fetch.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_fetch.add_argument("--workspace", help="工作区标识（默认读配置）")
    p_fetch.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_fetch.add_argument("--out-dir", help="附件下载目录（默认系统临时目录）")
    p_fetch.add_argument("--images-only", action="store_true", help="仅下载图片类型附件")
    p_fetch.add_argument("--no-download", action="store_true", help="不下载附件文件")
    p_fetch.add_argument("--no-modules", action="store_true", help="跳过动态拉取所属模块上下文")
    p_fetch.add_argument(
        "--stage",
        choices=["plan", "start"],
        help="拉取时顺带安全推进状态（plan->Todo/待实现，start->In Progress/开发中，仅向前流转）",
    )
    p_fetch.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_fetch.set_defaults(func=cmd_fetch)

    p_modules = sub.add_parser("modules", help="实时查询指定项目的最新模块列表或指定模块完整资料")
    p_modules.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_modules.add_argument(
        "--name",
        action="append",
        help="按模块名称（支持模糊匹配）或 UUID 筛选并输出完整说明（可多次传入）",
    )
    p_modules.add_argument("--all-details", action="store_true", help="输出全部模块的完整说明")
    p_modules.add_argument("--workspace", help="工作区标识（默认读配置）")
    p_modules.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_modules.set_defaults(func=cmd_modules)

    p_meta = sub.add_parser("meta", help="一键拉取项目最新远程元数据（状态/标签/模块/周期/成员）")
    p_meta.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_meta.add_argument("--workspace", help="工作区标识（默认读配置）")
    p_meta.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_meta.set_defaults(func=cmd_meta)

    p_search = sub.add_parser(
        "search",
        help="检索项目内重复或功能相近的工作项（覆盖正式看板与收集箱，支持同模块存量清单）",
    )
    p_search.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_search.add_argument(
        "--query",
        "-q",
        action="append",
        help="搜索关键词或同义短语（可多次传入或用空格/逗号分隔）",
    )
    p_search.add_argument("--module", action="append", help="按模块筛选并顺带列出同模块未关闭存量（支持逗号分隔或多次传入）")
    p_search.add_argument("--open-only", action="store_true", help="仅查看未关闭项（跳过已完成/已取消）")
    p_search.add_argument("--no-intake", action="store_true", help="跳过收集箱（Intake）检索")
    p_search.add_argument("--no-modules", action="store_true", help="跳过反查全部工作项所属模块以加速输出")
    p_search.add_argument("--limit", type=int, default=15, help="每组匹配结果最大返回条数（默认 15）")
    p_search.add_argument("--module-limit", type=int, default=25, help="同模块存量兜底清单最大显示条数（默认 25）")
    p_search.add_argument("--workspace", help="工作区标识（默认读配置）")
    p_search.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_search.set_defaults(func=cmd_search)

    p_create = sub.add_parser("create", help="规范化创建工作项（支持传图、挂模块/周期/标签与首条线索评论）")
    p_create.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_create.add_argument("--title", required=True, help="工作项标题（如 [缺陷] 触发条件与异常现象）")
    p_create.add_argument("--body", help="工作项精简正文（支持 Markdown 或 HTML）")
    p_create.add_argument("--body-file", help="从文件读取工作项正文")
    p_create.add_argument(
        "--priority",
        default="medium",
        choices=["urgent", "high", "medium", "low", "none"],
        help="优先级（默认 medium）",
    )
    p_create.add_argument("--state", help="初始状态名/group/UUID（默认自动匹配 unstarted 即 待开始）")
    p_create.add_argument("--label", action="append", help="远程已有标签（逗号分隔或多次传入，严禁自造）")
    p_create.add_argument("--module", action="append", help="归属模块名称或 UUID（逗号分隔或多次传入）")
    p_create.add_argument("--cycle", help="关联周期名称或 UUID")
    p_create.add_argument("--parent", help="可选：父工作项编号（如 RX003-10）、浏览链接或 UUID")
    p_create.add_argument("--assignee", action="append", help="负责人显示名/邮箱/UUID")
    p_create.add_argument("--image", action="append", help="本地截图或附件路径（可多次传入，自动内嵌正文）")
    p_create.add_argument("--comment", help="可选首条评论（用于外置深度排查线索，不污染正文）")
    p_create.add_argument("--comment-file", help="从文件读取首条外置评论")
    p_create.add_argument("--dry-run", action="store_true", help="仅校验远程元数据、自动查重并预览，不实际写入 Plane")
    p_create.add_argument("--skip-dedup", action="store_true", help="跳过 --dry-run 时的建前自动查重扫描")
    p_create.add_argument("--workspace", help="工作区标识（默认读配置）")
    p_create.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_create.set_defaults(func=cmd_create)

    p_advance = sub.add_parser("advance", help="按执行阶段安全向前推进工作项状态（单向不回退）")
    p_advance.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_advance.add_argument(
        "stage",
        choices=["plan", "start", "test", "done"],
        help="执行阶段：plan(待开始)、start(进行中)、test(待测试)、done(已完成)",
    )
    p_advance.add_argument("--add-label", action="append", help="顺带添加标签（支持逗号分隔或多次传入）")
    p_advance.add_argument("--remove-label", action="append", help="顺带移除标签（如 需评审，支持逗号分隔或多次传入）")
    p_advance.add_argument("--workspace", help="工作区标识")
    p_advance.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_advance.set_defaults(func=cmd_advance)

    p_intake = sub.add_parser(
        "intake",
        help="升级接受/拒绝收集箱（Intake）工作项，并可一步流转状态、归属模块与指派负责人",
    )
    p_intake.add_argument("target", help="工作项编号 (如 RX003-129) 或浏览链接")
    p_intake.add_argument("--reject", action="store_true", help="拒绝该收集箱条目（默认行为为接受并升级为正式工作项）")
    p_intake.add_argument(
        "--stage",
        choices=["plan", "start", "test", "done"],
        help="升级后顺带推进状态（如 plan / start）",
    )
    p_intake.add_argument("--module", action="append", help="升级后归属模块名称或 UUID（支持逗号分隔或多次传入）")
    p_intake.add_argument("--assignee", action="append", help="升级后指派负责人显示名/邮箱/UUID（支持逗号分隔或多次传入）")
    p_intake.add_argument("--replace-assignees", action="store_true", help="替换而非追加负责人列表")
    p_intake.add_argument("--cycle", help="升级后关联周期名称或 UUID")
    p_intake.add_argument(
        "--priority",
        choices=["urgent", "high", "medium", "low", "none"],
        help="升级后同步调整优先级",
    )
    p_intake.add_argument("--add-label", action="append", help="顺带添加远程已有标签")
    p_intake.add_argument("--remove-label", action="append", help="顺带移除标签")
    p_intake.add_argument("--workspace", help="工作区标识")
    p_intake.add_argument("--project", help="项目 UUID（可选）")
    p_intake.set_defaults(func=cmd_intake)

    p_update = sub.add_parser("update", help="更新已有工作项的归属模块、负责人、周期、优先级或标签")
    p_update.add_argument("target", help="工作项编号 (如 RX003-129)、浏览链接或 UUID")
    p_update.add_argument("--module", action="append", help="归属模块名称或 UUID（支持逗号分隔或多次传入）")
    p_update.add_argument("--remove-module", action="append", help="从指定模块移除（名称或 UUID）")
    p_update.add_argument("--assignee", action="append", help="指派负责人显示名/邮箱/UUID（默认追加，支持逗号分隔或多次传入）")
    p_update.add_argument("--replace-assignees", action="store_true", help="替换而非追加负责人列表")
    p_update.add_argument("--cycle", help="关联周期名称或 UUID（若原先在旧周期会自动迁移）")
    p_update.add_argument("--remove-cycle", action="store_true", help="移出当前所属周期（设为无周期）")
    p_update.add_argument(
        "--priority",
        choices=["urgent", "high", "medium", "low", "none"],
        help="调整优先级",
    )
    p_update.add_argument("--add-label", action="append", help="添加远程已有标签")
    p_update.add_argument("--remove-label", action="append", help="移除标签")
    p_update.add_argument("--workspace", help="工作区标识")
    p_update.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_update.set_defaults(func=cmd_update)

    p_label = sub.add_parser("label", help="查看或增删指定工作项的标签")
    p_label.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_label.add_argument("--add", action="append", help="添加标签（名称或 UUID，支持逗号分隔或多次传入）")
    p_label.add_argument("--remove", action="append", help="移除标签（名称或 UUID，支持逗号分隔或多次传入）")
    p_label.add_argument("--workspace", help="工作区标识")
    p_label.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_label.set_defaults(func=cmd_label)

    p_state = sub.add_parser("state", help="流转指定工作项的状态")
    p_state.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_state.add_argument("state", help="目标状态名称（如 In Progress / Done / 开发中）或 UUID")
    p_state.add_argument("--workspace", help="工作区标识")
    p_state.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_state.set_defaults(func=cmd_state)

    p_comment = sub.add_parser("comment", help="在指定工作项下发表交付/进展评论")
    p_comment.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_comment.add_argument("--text", help="评论文本或 HTML")
    p_comment.add_argument("--file", help="从文件读取评论文本或 HTML")
    p_comment.add_argument("--workspace", help="工作区标识")
    p_comment.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_comment.set_defaults(func=cmd_comment)

    p_attach = sub.add_parser("attach", help="上传修复截图或文件到指定工作项附件区")
    p_attach.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_attach.add_argument("files", nargs="+", help="要上传的本地文件路径")
    p_attach.add_argument("--comment", help="上传后顺带发表一条图文说明评论")
    p_attach.add_argument("--workspace", help="工作区标识")
    p_attach.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_attach.set_defaults(func=cmd_attach)

    p_close = sub.add_parser("close", help="一键闭环工作项：上传截图 + 发表交付评论 + 勾选验收项 + 流转状态")
    p_close.add_argument("target", help="工作项编号 (如 RX003-1)、浏览链接或 UUID")
    p_close.add_argument("--summary", required=True, help="修复或优化摘要说明")
    p_close.add_argument("--files", action="append", help="涉及修改的文件（可逗号分隔或多次传入）")
    p_close.add_argument("--test", help="本地测试与验证结果说明")
    p_close.add_argument("--commit", help="关联的 Git Commit 信息")
    p_close.add_argument("--auto-git", action="store_true", help="自动读取当前目录最近一次 Git Commit")
    p_close.add_argument("--notes", help="补充备注或遗留注意事项")
    p_close.add_argument("--image", action="append", help="附带上传的验证截图路径（可多次传入）")
    p_close.add_argument(
        "--mode",
        choices=["done", "qa"],
        default="done",
        help="交付模式：done(默认，流转至已完成并记录完成日期) 或 qa(提测交付，自动流转至待测试且不覆盖截止日期)",
    )
    p_close.add_argument(
        "--state",
        default=None,
        help="目标流转状态（默认随 --mode 自动匹配 Done 或 待测试，传 none 可跳过改状态）",
    )
    p_close.add_argument("--add-label", action="append", help="闭环时顺带补打标签（支持逗号分隔或多次传入）")
    p_close.add_argument("--remove-label", action="append", help="闭环时顺带移除标签（如 需评审，支持逗号分隔或多次传入）")
    p_close.add_argument("--cycle", help="闭环时顺带补挂至指定版本周期（名称或 UUID）")
    p_close.add_argument("--check-criteria", action="store_true", help="将正文验收标准 [ ] 同步勾选为 [x]")
    p_close.add_argument("--keep-target-date", action="store_true", help="保留原有截止日期，不自动覆盖为今日完成日期")
    p_close.add_argument("--workspace", help="工作区标识")
    p_close.add_argument("--project", help="项目 UUID（仅传工作项 UUID 时需要）")
    p_close.set_defaults(func=cmd_close)

    # 版本周期（Cycle）管理子命令组
    p_cycle = sub.add_parser("cycle", help="版本周期规范化管理：列表、创建、更新、盘点、人工批量分类与发版结转")
    c_sub = p_cycle.add_subparsers(dest="cycle_action", required=True)

    p_clist = c_sub.add_parser("list", help="列出项目所有版本周期、起止日期、完成进度与命名规范检查")
    p_clist.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_clist.add_argument("--workspace", help="工作区标识")
    p_clist.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_clist.set_defaults(func=cmd_cycle_list)

    p_ccreate = c_sub.add_parser("create", help="按规范创建版本周期（自动生成 vX.Y.Z (YYYY.MM.DD~MM.DD) 并校验日期不重叠）")
    p_ccreate.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_ccreate.add_argument("--version", required=True, help="版本号（如 v0.2.54 或 0.2.54）")
    p_ccreate.add_argument("--start", required=True, help="开始日期（YYYY-MM-DD，如 2026-11-25）")
    p_ccreate.add_argument("--end", required=True, help="结束日期（YYYY-MM-DD，如 2026-11-28）")
    p_ccreate.add_argument("--theme", help="可选核心主题（开周期建议留白；发版归档时再补）")
    p_ccreate.add_argument("--description", help="周期描述说明")
    p_ccreate.add_argument("--owner", help="周期负责人显示名/邮箱/UUID（默认当前 API 用户）")
    p_ccreate.add_argument(
        "--no-plane-dates",
        action="store_true",
        help="不写入 Plane 开始/结束日期字段（创建无日期版本周期，仅在标题保留规范日期区间，与已有大周期零冲突）",
    )
    p_ccreate.add_argument("--allow-blacklist", action="store_true", help="允许绕过主题黑名单校验")
    p_ccreate.add_argument("--dry-run", action="store_true", help="仅校验并预览，不实际写入 Plane")
    p_ccreate.add_argument("--workspace", help="工作区标识")
    p_ccreate.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_ccreate.set_defaults(func=cmd_cycle_create)

    p_cupdate = c_sub.add_parser("update", help="更新周期日期、重命名为规范格式或在发版收口时补全可选主题")
    p_cupdate.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_cupdate.add_argument("cycle", help="目标周期名称（支持模糊匹配）或 UUID")
    p_cupdate.add_argument("--version", help="更新或指定版本号（改造旧周期名时必填）")
    p_cupdate.add_argument("--start", help="新的开始日期（YYYY-MM-DD）")
    p_cupdate.add_argument("--end", help="新的结束日期（YYYY-MM-DD）")
    p_cupdate.add_argument("--theme", help="补全或修改可选主题（如 稳定性修复 / 体验优化 / C端上线验收）")
    p_cupdate.add_argument("--clear-theme", action="store_true", help="清除周期名中的可选主题后缀")
    p_cupdate.add_argument("--name", help="直接指定完整周期名称（覆盖自动生成）")
    p_cupdate.add_argument("--description", help="更新周期描述说明")
    p_cupdate.add_argument("--allow-blacklist", action="store_true", help="允许绕过主题黑名单校验")
    p_cupdate.add_argument("--force-complete", action="store_true", help="显式确认将周期结束日改到今天之前（会触发 Plane 永久只读锁定）")
    p_cupdate.add_argument("--dry-run", action="store_true", help="仅校验并预览，不实际写入 Plane")
    p_cupdate.add_argument("--workspace", help="工作区标识")
    p_cupdate.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_cupdate.set_defaults(func=cmd_cycle_update)

    p_citems = c_sub.add_parser("items", help="盘点全项目或指定版本周期的工作项清单（支持查看某版本已完成项或待分拣清单）")
    p_citems.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_citems.add_argument("cycle", nargs="?", help="可选：指定周期名称或 UUID（不传且不加 --all 时默认查当前活跃周期）")
    p_citems.add_argument("--all", action="store_true", help="盘点项目下全部工作项及其当前周期归属")
    p_citems.add_argument("--unassigned", action="store_true", help="仅查看尚未归属任何周期的工作项")
    p_citems.add_argument("--status", action="append", help="按状态名或组筛选（如 待规划,待开始 或 completed）")
    p_citems.add_argument("--module", action="append", help="按模块名筛选（传 无 可筛未归属模块）")
    p_citems.add_argument("--completed-only", action="store_true", help="仅输出已完成工作项（适合生成版本交付清单 / CHANGELOG）")
    p_citems.add_argument("--pending-only", action="store_true", help="仅输出未完成工作项")
    p_citems.add_argument("--no-modules", action="store_true", help="跳过反查模块以加速输出")
    p_citems.add_argument("--workspace", help="工作区标识")
    p_citems.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_citems.set_defaults(func=cmd_cycle_items)

    p_cassign = c_sub.add_parser("assign", help="按人工指定编号或状态/模块规则，批量将工作项归入目标周期或移出周期")
    p_cassign.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_cassign.add_argument("--to", help="目标周期名称或 UUID（自动从旧周期迁出并归入目标周期）")
    p_cassign.add_argument("--remove-from", help="从指定周期中移出命中的工作项")
    p_cassign.add_argument("--clear", action="store_true", help="清空命中工作项的周期归属（移至无周期/待规划池）")
    p_cassign.add_argument("--issues", action="append", help="显式工作项编号列表（逗号或空格分隔，如 RX003-132,133,107）")
    p_cassign.add_argument("--from-cycle", help="按来源周期筛选工作项")
    p_cassign.add_argument("--unassigned", action="store_true", help="仅筛选当前无周期归属的工作项")
    p_cassign.add_argument("--status", action="append", help="按状态名或状态组筛选（如 待规划,待开始）")
    p_cassign.add_argument("--module", action="append", help="按所属模块名筛选")
    p_cassign.add_argument("--exclude", action="append", help="排除指定工作项编号（逗号或空格分隔，如 RX003-130,131）")
    p_cassign.add_argument("--dry-run", action="store_true", help="仅输出变更预览矩阵，不实际写入 Plane")
    p_cassign.add_argument("--workspace", help="工作区标识")
    p_cassign.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_cassign.set_defaults(func=cmd_cycle_assign)

    p_ctransfer = c_sub.add_parser("transfer", help="发版收口时将源周期未完成工作项结转到下一版本周期（默认跳过待规划）")
    p_ctransfer.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_ctransfer.add_argument("from_cycle", help="源周期名称或 UUID")
    p_ctransfer.add_argument("to_cycle", help="目标下一版本周期名称或 UUID")
    p_ctransfer.add_argument("--include-backlog", action="store_true", help="同时结转待规划(backlog)状态项（默认跳过）")
    p_ctransfer.add_argument("--no-banner", action="store_true", help="结转时不向工作项正文顶部写入「周期流转」引用块")
    p_ctransfer.add_argument("--dry-run", action="store_true", help="仅预览结转清单，不实际写入 Plane")
    p_ctransfer.add_argument("--workspace", help="工作区标识")
    p_ctransfer.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_ctransfer.set_defaults(func=cmd_cycle_transfer)

    p_cbackfill = c_sub.add_parser(
        "backfill",
        help="一键批量回填指定周期（默认当前活跃周期）中已完成顺延项正文顶部的「完成版本（YYYY-MM-DD）」",
    )
    p_cbackfill.add_argument("project", help="项目标识 (如 RX003)、项目名称或项目 UUID")
    p_cbackfill.add_argument("cycle", nargs="?", help="可选：目标周期名称或 UUID（不传默认当前活跃周期）")
    p_cbackfill.add_argument("--dry-run", action="store_true", help="仅预览待回填清单，不实际写入 Plane")
    p_cbackfill.add_argument("--workspace", help="工作区标识")
    p_cbackfill.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_cbackfill.set_defaults(func=cmd_cycle_backfill)

    p_creport = c_sub.add_parser(
        "report",
        help="按基线版本号聚合多轮测试周期（如 v0.2.54-test.1/.2/.3）生成新增/优化/修复汇总报告与 CHANGELOG 草稿",
    )
    p_creport.add_argument(
        "project",
        help="项目标识 (如 RX003)、项目名称或项目 UUID",
    )
    p_creport.add_argument(
        "target",
        help="正式基线版本号（如 v0.2.54，自动聚合 v0.2.54-test.*）或单个周期名/UUID",
    )
    p_creport.add_argument(
        "--channel",
        help="仅筛选指定预发布通道（如 test / beta / stable，默认聚合该基线下全部周期）",
    )
    p_creport.add_argument(
        "--include-verify",
        action="store_true",
        help="在报告中展开全部 [核验] 类工作项明细（默认折叠为计数摘要）",
    )
    p_creport.add_argument("--out", help="可选：将 Markdown 汇总报告写入本地文件")
    p_creport.add_argument("--no-modules", action="store_true", help="跳过反查模块以加速输出")
    p_creport.add_argument("--workspace", help="工作区标识")
    p_creport.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    p_creport.set_defaults(func=cmd_cycle_report)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
