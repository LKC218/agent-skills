"""Markdown / HTML 正文规范化工具，适配 Plane (Tiptap / ProseMirror) 编辑器。"""

from __future__ import annotations

import re
from pathlib import Path

import markdown as md_lib

_LEADING_H1_RE = re.compile(r"^\s*<h1>.*?</h1>\s*", re.IGNORECASE | re.DOTALL)
_TABLE_SECTION_RE = re.compile(r"</?(?:thead|tbody|tfoot)\b[^>]*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def normalize_plane_html(html: str, *, strip_leading_h1: bool = False) -> str:
    """将 HTML 规范化为 Plane Tiptap 编辑器更容易正确解析的格式。"""
    cleaned = html.replace("\r\n", "\n").replace("\r", "\n").strip()
    if strip_leading_h1:
        cleaned = _LEADING_H1_RE.sub("", cleaned, count=1).strip()
    # Plane 社区版 Tiptap 表格解析在去除 thead/tbody 包裹后表现更稳定
    cleaned = _TABLE_SECTION_RE.sub("", cleaned)
    return cleaned


def markdown_to_plane_html(markdown_text: str, *, strip_leading_h1: bool = True) -> str:
    """将 Markdown 转换为适配 Plane 页面编辑器的 HTML。"""
    normalized = markdown_text.replace("\r\n", "\n").replace("\r", "\n")
    rendered = md_lib.markdown(
        normalized,
        extensions=["tables", "fenced_code", "sane_lists"],
        output_format="html",
    )
    return normalize_plane_html(rendered, strip_leading_h1=strip_leading_h1)


def resolve_page_html(
    *,
    markdown: str = "",
    markdown_file: str = "",
    description_html: str = "",
    strip_leading_h1: bool = True,
) -> str:
    """从 markdown / markdown_file / description_html 三者中解析最终 HTML 正文。"""
    provided = [
        name
        for name, value in (
            ("markdown", markdown),
            ("markdown_file", markdown_file),
            ("description_html", description_html),
        )
        if value and value.strip()
    ]
    if len(provided) == 0:
        raise ValueError("必须提供 markdown、markdown_file 或 description_html 其中之一。")
    if len(provided) > 1:
        raise ValueError(f"markdown、markdown_file、description_html 只能传一个，当前同时传入了: {', '.join(provided)}")

    if markdown_file.strip():
        path = Path(markdown_file).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"指定的 Markdown 文件不存在: {path}")
        content = path.read_text(encoding="utf-8")
        return markdown_to_plane_html(content, strip_leading_h1=strip_leading_h1)

    if markdown.strip():
        return markdown_to_plane_html(markdown, strip_leading_h1=strip_leading_h1)

    return normalize_plane_html(description_html, strip_leading_h1=False)


def html_to_plain_preview(html: str, max_chars: int = 240) -> str:
    """提取简短纯文本预览。"""
    text = _HTML_TAG_RE.sub(" ", html or "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "..."
