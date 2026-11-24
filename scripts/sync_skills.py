#!/usr/bin/env python3
"""将仓库 skills/<category>/<skill-name>/ 中的技能扁平同步到指定本地 Agent 客户端目录。"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"


def discover_skills() -> dict[str, tuple[str, Path]]:
    """发现所有二级分类下的技能，返回 {skill_name: (category, path)}。"""
    found: dict[str, tuple[str, Path]] = {}
    if not SKILLS_DIR.is_dir():
        return found

    for cat_dir in sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for skill_dir in sorted(p for p in cat_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if (skill_dir / "SKILL.md").is_file():
                if skill_dir.name in found:
                    prev_cat, _ = found[skill_dir.name]
                    raise RuntimeError(
                        f"发现重名技能 '{skill_dir.name}'（位于 {prev_cat} 与 {cat_dir.name}），请先解决冲突。"
                    )
                found[skill_dir.name] = (cat_dir.name, skill_dir)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="将分类存放的 Agent Skills 扁平同步到目标客户端目录")
    parser.add_argument(
        "--target",
        required=True,
        help="目标客户端技能根目录（例如 ~/.gemini/config/skills 或 <project>/.agents/skills）",
    )
    parser.add_argument(
        "--category",
        nargs="*",
        default=None,
        help="仅同步指定分类下的技能（例如 --category 3d frontend）",
    )
    parser.add_argument(
        "--skills",
        nargs="*",
        default=None,
        help="仅同步指定的技能名称（可与 --category 组合）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览将要同步的内容，不实际写入文件",
    )
    args = parser.parse_args()

    try:
        available = discover_skills()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not available:
        print("skills/ 目录下暂无可同步的技能。")
        return 0

    selected: list[tuple[str, str, Path]] = []

    if args.category or args.skills:
        cat_set = set(args.category or [])
        skill_set = set(args.skills or [])

        unknown_skills = [s for s in skill_set if s not in available]
        if unknown_skills:
            print(f"ERROR: 未找到以下技能: {', '.join(sorted(unknown_skills))}", file=sys.stderr)
            return 1

        for name, (cat, path) in available.items():
            if cat in cat_set or name in skill_set:
                selected.append((name, cat, path))
    else:
        for name, (cat, path) in available.items():
            selected.append((name, cat, path))

    if not selected:
        print("未匹配到符合条件的技能。")
        return 0

    target_root = Path(args.target).expanduser().resolve()
    if not args.dry_run:
        target_root.mkdir(parents=True, exist_ok=True)

    for name, cat, src in selected:
        dst = target_root / name
        if args.dry_run:
            print(f"[DRY-RUN] [{cat}] {src} -> {dst}")
            continue
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        print(f"已同步: [{cat}] {name} -> {dst}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
