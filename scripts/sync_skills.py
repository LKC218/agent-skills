#!/usr/bin/env python3
"""将仓库 skills/ 中的技能同步到指定本地 Agent 客户端目录。"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"


def main() -> int:
    parser = argparse.ArgumentParser(description="同步仓库内的 Agent Skills 到目标目录")
    parser.add_argument(
        "--target",
        required=True,
        help="目标客户端技能根目录（例如 ~/.gemini/config/skills）",
    )
    parser.add_argument(
        "--skills",
        nargs="*",
        default=None,
        help="仅同步指定的技能名称；省略则同步全部技能",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览将要同步的内容，不实际写入文件",
    )
    args = parser.parse_args()

    target_root = Path(args.target).expanduser().resolve()
    available = {
        p.name: p
        for p in sorted(SKILLS_DIR.iterdir())
        if p.is_dir() and not p.name.startswith(".") and (p / "SKILL.md").is_file()
    }

    if not available:
        print("skills/ 目录下暂无可同步的技能。")
        return 0

    selected_names = args.skills if args.skills else list(available.keys())
    missing = [name for name in selected_names if name not in available]
    if missing:
        print(f"ERROR: 未找到以下技能: {', '.join(missing)}", file=sys.stderr)
        return 1

    if not args.dry_run:
        target_root.mkdir(parents=True, exist_ok=True)

    for name in selected_names:
        src = available[name]
        dst = target_root / name
        if args.dry_run:
            print(f"[DRY-RUN] {src} -> {dst}")
            continue
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        print(f"已同步: {name} -> {dst}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
