#!/usr/bin/env python3
"""根据标准模板快速创建新的 Agent Skill 目录（skills/<category>/<skill-name>/）。"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"
TEMPLATE_MD = ROOT_DIR / "templates" / "skill-template" / "SKILL.md"
NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
CATEGORIES = ("3d", "frontend", "workflow", "release", "general")


def to_title(skill_name: str) -> str:
    return " ".join(part.capitalize() for part in skill_name.split("-"))


def main() -> int:
    parser = argparse.ArgumentParser(description="创建符合仓库分类规范的新技能目录")
    parser.add_argument("name", help="技能名称（kebab-case，例如 threejs-reference-scene）")
    parser.add_argument(
        "-c",
        "--category",
        choices=CATEGORIES,
        default="general",
        help="所属分类目录（默认: general）",
    )
    parser.add_argument(
        "-d",
        "--description",
        default="请补充该技能的核心能力与适用触发场景。",
        help="技能简介（写入 SKILL.md frontmatter）",
    )
    parser.add_argument(
        "--with-dirs",
        nargs="*",
        choices=["scripts", "references", "resources", "assets", "examples", "agents"],
        default=[],
        help="可选：一并创建的标准子目录",
    )
    args = parser.parse_args()

    skill_name = args.name.strip()
    if not NAME_PATTERN.match(skill_name):
        print("ERROR: 技能名称必须为 kebab-case（仅小写字母、数字和短横线）。", file=sys.stderr)
        return 1

    # 检查跨分类重名
    for cat_dir in SKILLS_DIR.iterdir():
        if cat_dir.is_dir() and (cat_dir / skill_name).exists():
            print(f"ERROR: 技能 '{skill_name}' 已存在于分类 '{cat_dir.name}' 中。", file=sys.stderr)
            return 1

    target_dir = SKILLS_DIR / args.category / skill_name
    if not TEMPLATE_MD.is_file():
        print(f"ERROR: 模板文件缺失: {TEMPLATE_MD}", file=sys.stderr)
        return 1

    template_text = TEMPLATE_MD.read_text(encoding="utf-8")
    rendered = (
        template_text.replace("{{SKILL_NAME}}", skill_name)
        .replace("{{SKILL_DESCRIPTION}}", args.description.strip())
        .replace("{{SKILL_TITLE}}", to_title(skill_name))
    )

    target_dir.mkdir(parents=True, exist_ok=False)
    (target_dir / "SKILL.md").write_text(rendered, encoding="utf-8", newline="\n")

    for subdir in args.with_dirs:
        sub_path = target_dir / subdir
        sub_path.mkdir(parents=True, exist_ok=True)
        (sub_path / ".gitkeep").write_text("", encoding="utf-8")

    print(f"已创建技能: {target_dir}")
    print("下一步：编辑 SKILL.md 后运行 `python scripts/validate_skills.py` 进行校验。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
