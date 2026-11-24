"""配置加载模块。

优先级（高 -> 低）：
1. 环境变量：PLANE_BASE_URL / PLANE_WORKSPACE_SLUG / PLANE_EMAIL / PLANE_PASSWORD / PLANE_TIMEOUT
2. PLANE_PAGES_CONFIG 指定的 JSON 配置文件
3. 默认用户级配置文件：
   - ~/.config/plane-pages-mcp/config.json
   - ~/.gemini/config/plane-pages.json
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CONFIG_CANDIDATES = (
    Path.home() / ".config" / "plane-pages-mcp" / "config.json",
    Path.home() / ".gemini" / "config" / "plane-pages.json",
)


@dataclass(frozen=True)
class PlanePagesConfig:
    base_url: str
    workspace_slug: str
    email: str
    password: str
    timeout: float = 30.0
    source: str = "env"


def _load_json_file(path: Path) -> dict[str, object]:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"配置文件格式错误（应为 JSON 对象）: {path}")
    return data


def _read_file_config() -> tuple[dict[str, object], str]:
    explicit = os.getenv("PLANE_PAGES_CONFIG", "").strip()
    if explicit:
        cfg_path = Path(explicit).expanduser()
        if not cfg_path.is_file():
            raise FileNotFoundError(f"PLANE_PAGES_CONFIG 指向的文件不存在: {cfg_path}")
        return _load_json_file(cfg_path), str(cfg_path)

    for candidate in DEFAULT_CONFIG_CANDIDATES:
        if candidate.is_file():
            return _load_json_file(candidate), str(candidate)

    return {}, "env"


def load_config() -> PlanePagesConfig:
    """加载并校验 Plane 页面 MCP 配置。"""
    file_data, file_source = _read_file_config()

    def pick(env_keys: tuple[str, ...], file_keys: tuple[str, ...], default: str = "") -> str:
        for key in env_keys:
            val = os.getenv(key, "").strip()
            if val:
                return val
        for key in file_keys:
            val = file_data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return default

    base_url = pick(("PLANE_BASE_URL",), ("base_url", "PLANE_BASE_URL")).rstrip("/")
    workspace_slug = pick(
        ("PLANE_WORKSPACE_SLUG", "PLANE_WORKSPACE"),
        ("workspace_slug", "workspace", "PLANE_WORKSPACE_SLUG"),
    )
    email = pick(("PLANE_EMAIL",), ("email", "PLANE_EMAIL"))
    password = pick(("PLANE_PASSWORD",), ("password", "PLANE_PASSWORD"))

    timeout_raw = os.getenv("PLANE_TIMEOUT", "").strip()
    if timeout_raw:
        timeout = float(timeout_raw)
    elif isinstance(file_data.get("timeout"), (int, float)):
        timeout = float(file_data["timeout"])
    else:
        timeout = 30.0

    missing: list[str] = []
    if not base_url:
        missing.append("PLANE_BASE_URL (base_url)")
    if not workspace_slug:
        missing.append("PLANE_WORKSPACE_SLUG (workspace_slug)")
    if not email:
        missing.append("PLANE_EMAIL (email)")
    if not password:
        missing.append("PLANE_PASSWORD (password)")

    if missing:
        joined = ", ".join(missing)
        raise ValueError(
            f"缺少必要的 Plane 登录配置: {joined}。"
            "请通过 MCP 环境变量配置，或在 ~/.config/plane-pages-mcp/config.json 中填写。"
        )

    return PlanePagesConfig(
        base_url=base_url,
        workspace_slug=workspace_slug,
        email=email,
        password=password,
        timeout=timeout,
        source=file_source if file_data else "env",
    )
