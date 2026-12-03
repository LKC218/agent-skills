#!/usr/bin/env python3
"""通用 Unity / 团结引擎实机验收截图辅助脚本（供 plane-work-item-closeout 调用）。

能力与防坑设计：
1. 强制绕过系统 HTTP/HTTPS 代理直连本地 UnitySkills REST 服务（默认 http://127.0.0.1:8090）。
2. game 模式调用 scene_screenshot 截 Game View 最终合成帧（含 UI Toolkit / Canvas + 3D），
   不传 returnImage=true，避开同步帧捕获报错，异步等待落盘。
3. camera 模式调用 camera_screenshot 进行离屏渲染，不依赖编辑器窗口焦点。
4. 自动将 PNG 搬运至系统临时目录 %TEMP%/plane_closeout/<KEY>/，并彻底删除
   Assets/Screenshots/ 下本次生成的临时图片及其 .meta，保证业务仓库零污染。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def build_direct_opener() -> urllib.request.OpenerDirector:
    """构造绕过环境变量与系统代理的直连 HTTP Opener。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def post_skill(
    opener: urllib.request.OpenerDirector,
    endpoint: str,
    skill: str,
    payload: dict[str, Any],
    timeout: float = 25.0,
) -> dict[str, Any]:
    """向 UnitySkills REST 服务发送 POST 请求并解析 JSON。"""
    url = f"{endpoint.rstrip('/')}/skill/{skill}"
    body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_unity_project_root(start_dir: Path) -> Path:
    """向上查找包含 ProjectSettings/ProjectVersion.txt 的 Unity 工程根目录。"""
    cur = start_dir.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / "ProjectSettings" / "ProjectVersion.txt").is_file():
            return candidate
    raise RuntimeError(f"未在 {cur} 及其上级目录找到 Unity 工程（缺少 ProjectSettings/ProjectVersion.txt）")


def sanitize_token(value: str, fallback: str) -> str:
    """将工作项编号或文件名净化为跨平台安全文件名片段。"""
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", value.strip()).strip("._-")
    return cleaned or fallback


def read_png_size(path: Path) -> tuple[int, int]:
    """读取 PNG IHDR 头获取真实像素宽高，校验其为有效 PNG 文件。"""
    with path.open("rb") as fh:
        header = fh.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError(f"截图文件不是有效 PNG：{path}")
    width, height = struct.unpack(">II", header[16:24])
    return width, height


def wait_for_stable_file(path: Path, timeout_sec: float) -> bool:
    """等待 Unity 异步写盘完成且文件大小在连续检查中保持稳定非空。"""
    deadline = time.monotonic() + timeout_sec
    last_size = -1
    stable_ticks = 0
    while time.monotonic() < deadline:
        if path.is_file():
            size = path.stat().st_size
            if size > 128:
                if size == last_size:
                    stable_ticks += 1
                    if stable_ticks >= 2:
                        return True
                else:
                    last_size = size
                    stable_ticks = 0
        time.sleep(0.2)
    return path.is_file() and path.stat().st_size > 128


def cleanup_asset_shot(asset_path: Path) -> list[str]:
    """删除 Assets/Screenshots 下的临时图与 .meta，返回已清理路径。"""
    removed: list[str] = []
    for target in (asset_path, Path(str(asset_path) + ".meta")):
        if target.exists():
            try:
                target.unlink()
                removed.append(str(target))
            except OSError:
                pass
    return removed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="截取 Unity / 团结引擎验收截图并搬运至系统临时目录（零仓库污染）。"
    )
    parser.add_argument("--key", required=True, help="Plane 工作项编号，例如 RX002-195")
    parser.add_argument("--name", required=True, help="截图语义短名，例如 decision_default")
    parser.add_argument(
        "--mode",
        choices=("game", "camera"),
        default="game",
        help="game=scene_screenshot(含 UI 合成帧)；camera=camera_screenshot(离屏相机)",
    )
    parser.add_argument("--camera", default="", help="mode=camera 时的目标相机对象名")
    parser.add_argument("--width", type=int, default=1920, help="game 模式截图宽度，默认 1920")
    parser.add_argument("--height", type=int, default=1080, help="game 模式截图高度，默认 1080")
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("UNITY_SKILLS_URL", "http://127.0.0.1:8090"),
        help="UnitySkills REST 地址，默认 http://127.0.0.1:8090",
    )
    parser.add_argument(
        "--project-root",
        default="",
        help="Unity 工程根目录；留空时从当前工作目录自动向上查找",
    )
    parser.add_argument(
        "--out",
        default="",
        help="自定义输出 PNG 路径；留空时写入 %%TEMP%%/plane_closeout/<KEY>/<key>_<name>.png",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=6.0,
        help="等待异步截图落盘的最大秒数，默认 6.0",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    project_root = (
        Path(args.project_root).resolve()
        if args.project_root
        else find_unity_project_root(Path.cwd())
    )
    key_slug = sanitize_token(args.key, "ITEM")
    name_slug = sanitize_token(args.name, "shot")
    bare_filename = f"plane_closeout_{key_slug}_{name_slug}_{int(time.time() * 1000)}.png"

    shots_dir = project_root / "Assets" / "Screenshots"
    temp_asset_file = shots_dir / bare_filename

    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = Path(tempfile.gettempdir()) / "plane_closeout" / key_slug
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{key_slug}_{name_slug}.png"

    opener = build_direct_opener()
    try:
        ctx = post_skill(opener, args.endpoint, "editor_get_context", {})
    except Exception as exc:
        print(
            json.dumps(
                {
                    "success": False,
                    "error": f"无法连接 UnitySkills REST 服务 ({args.endpoint}): {exc}",
                },
                ensure_ascii=False,
            )
        )
        return 1

    ctx_res = ctx.get("result") or {}
    is_playing = bool(ctx_res.get("isPlaying", False))

    try:
        if args.mode == "game":
            shot_resp = post_skill(
                opener,
                args.endpoint,
                "scene_screenshot",
                {
                    "filename": bare_filename,
                    "width": args.width,
                    "height": args.height,
                },
            )
        else:
            if not args.camera:
                raise RuntimeError("mode=camera 时必须传入 --camera <相机对象名>")
            rel_save_path = f"Assets/Screenshots/{bare_filename}"
            shot_resp = post_skill(
                opener,
                args.endpoint,
                "camera_screenshot",
                {
                    "name": args.camera,
                    "savePath": rel_save_path,
                },
            )
    except Exception as exc:
        cleanup_asset_shot(temp_asset_file)
        print(
            json.dumps(
                {"success": False, "error": f"调用截图 skill 失败: {exc}"},
                ensure_ascii=False,
            )
        )
        return 1

    if not wait_for_stable_file(temp_asset_file, timeout_sec=args.wait):
        cleanup_asset_shot(temp_asset_file)
        print(
            json.dumps(
                {
                    "success": False,
                    "error": f"等待 Unity 写出截图超时 ({args.wait}s): {temp_asset_file}",
                    "skillResponse": shot_resp,
                },
                ensure_ascii=False,
            )
        )
        return 1

    try:
        shutil.copy2(temp_asset_file, out_path)
        width, height = read_png_size(out_path)
        size_bytes = out_path.stat().st_size
    finally:
        # 无论后续处理如何，立即清理 Assets/Screenshots 临时文件与 .meta。
        cleaned = cleanup_asset_shot(temp_asset_file)
        # 延迟片刻再清一次 .meta，防止 Unity 晚半拍生成 .meta 残留。
        time.sleep(0.3)
        cleaned.extend(cleanup_asset_shot(temp_asset_file))

    result = {
        "success": True,
        "mode": args.mode,
        "isPlaying": is_playing,
        "activeScene": (ctx_res.get("activeScene") or {}).get("name"),
        "savedPath": str(out_path),
        "width": width,
        "height": height,
        "bytes": size_bytes,
        "cleanedAssets": sorted(set(cleaned)),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
