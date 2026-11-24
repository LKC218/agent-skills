"""plane-pages-mcp 单元测试（纯离线，不依赖内网 Plane 服务）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plane_pages_mcp.config import load_config
from plane_pages_mcp.markdown_utils import (
    html_to_plain_preview,
    markdown_to_plane_html,
    resolve_page_html,
)


def test_markdown_to_plane_html_strips_h1_and_table_wrappers() -> None:
    src = """# 页面总标题

## 1. 概述

| 模块 | 状态 |
| --- | --- |
| 账号 | 已完成 |

> 引用提示

```python
print("你好")
```
"""
    html = markdown_to_plane_html(src, strip_leading_h1=True)
    assert "<h1>" not in html
    assert "<h2>1. 概述</h2>" in html
    assert "<thead>" not in html
    assert "<tbody>" not in html
    assert "<table>" in html
    assert "<th>模块</th>" in html
    assert "<td>已完成</td>" in html
    assert "<blockquote>" in html
    assert "你好" in html


def test_resolve_page_html_from_utf8_file(tmp_path: Path) -> None:
    md_file = tmp_path / "台账.md"
    md_file.write_text("# 标题\n\n## 内容\n\n中文测试段落。", encoding="utf-8")
    html = resolve_page_html(markdown_file=str(md_file))
    assert "<h1>" not in html
    assert "<h2>内容</h2>" in html
    assert "中文测试段落。" in html


def test_resolve_page_html_validates_mutually_exclusive_inputs() -> None:
    with pytest.raises(ValueError, match="必须提供"):
        resolve_page_html()
    with pytest.raises(ValueError, match="只能传一个"):
        resolve_page_html(markdown="a", description_html="<p>b</p>")


def test_load_config_prefers_env_over_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "base_url": "http://192.168.31.13:8080/",
                "workspace_slug": "rx",
                "email": "file@example.com",
                "password": "file-password",
                "timeout": 15,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PLANE_PAGES_CONFIG", str(cfg_file))
    monkeypatch.setenv("PLANE_EMAIL", "env@example.com")
    monkeypatch.delenv("PLANE_BASE_URL", raising=False)
    monkeypatch.delenv("PLANE_WORKSPACE_SLUG", raising=False)
    monkeypatch.delenv("PLANE_PASSWORD", raising=False)

    cfg = load_config()
    assert cfg.base_url == "http://192.168.31.13:8080"
    assert cfg.workspace_slug == "rx"
    assert cfg.email == "env@example.com"
    assert cfg.password == "file-password"
    assert cfg.timeout == 15.0


def test_html_to_plain_preview_truncates() -> None:
    preview = html_to_plain_preview("<h2>标题</h2><p>" + "测试" * 200 + "</p>", max_chars=20)
    assert preview.endswith("...")
    assert len(preview) <= 23


def test_mcp_server_registers_expected_tools() -> None:
    import asyncio

    from plane_pages_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    names = {tool.name for tool in tools}
    expected = {
        "check_connection",
        "list_projects",
        "list_pages",
        "get_page",
        "create_page",
        "update_page_meta",
        "replace_page_content",
        "archive_page",
        "delete_page",
        "set_page_lock",
    }
    assert expected.issubset(names)
