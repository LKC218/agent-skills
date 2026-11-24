#!/usr/bin/env python3
"""校验 skills/ 目录下所有 Agent Skill 是否符合仓库规范。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"
NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FORBIDDEN_NAMES = {".env", ".DS_Store", "Thumbs.db", "__pycache__", "node_modules"}
ALLOWED_TOP_LEVEL = {"SKILL.md", "scripts", "references", "resources", "examples", "assets"}


def parse_frontmatter(text: str) -> tuple[dict[str, str], str] | None:
    """解析 SKILL.md 顶部的简化 YAML frontmatter。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None

    end_index = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_index = idx
            break

    if end_index is None:
        return None

    meta: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in lines[1:end_index]:
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if ":" in raw_line and not raw_line.startswith((" ", "\t")):
            key, value = raw_line.split(":", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            meta[key] = value
            current_key = key
        elif current_key and raw_line.startswith((" ", "\t")):
            meta[current_key] = f"{meta[current_key]} {raw_line.strip()}".strip()

    body = "\n".join(lines[end_index + 1 :]).strip()
    return meta, body


def validate_skill_dir(skill_dir: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    dir_name = skill_dir.name

    if not NAME_PATTERN.match(dir_name):
        errors.append(f"[{dir_name}] 目录名必须为 kebab-case（小写字母、数字和短横线）")

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        errors.append(f"[{dir_name}] 缺少必需文件 SKILL.md")
        return errors, warnings

    try:
        content = skill_md.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        errors.append(f"[{dir_name}] SKILL.md 必须使用 UTF-8 编码")
        return errors, warnings

    parsed = parse_frontmatter(content)
    if parsed is None:
        errors.append(f"[{dir_name}] SKILL.md 缺少有效的 YAML frontmatter（需以 --- 包裹）")
    else:
        meta, body = parsed
        name = meta.get("name", "").strip()
        description = meta.get("description", "").strip()

        if not name:
            errors.append(f"[{dir_name}] frontmatter 缺少必填字段 name")
        elif name != dir_name:
            errors.append(f"[{dir_name}] frontmatter.name ({name}) 与目录名不一致")

        if not description:
            errors.append(f"[{dir_name}] frontmatter 缺少必填字段 description")
        elif len(description) < 10:
            warnings.append(f"[{dir_name}] description 过短，建议补充用途与触发场景")

        if not body:
            errors.append(f"[{dir_name}] SKILL.md 正文不能为空")

    for child in skill_dir.iterdir():
        if child.name in FORBIDDEN_NAMES:
            errors.append(f"[{dir_name}] 包含禁止提交的文件或目录: {child.name}")
        elif child.name not in ALLOWED_TOP_LEVEL and not child.name.startswith("."):
            warnings.append(
                f"[{dir_name}] 存在非标准顶层条目 '{child.name}'（推荐放入 scripts/references/resources/examples）"
            )

    for item in skill_dir.rglob("*"):
        if item.name in FORBIDDEN_NAMES:
            rel = item.relative_to(skill_dir)
            errors.append(f"[{dir_name}] 包含禁止提交的嵌套项: {rel}")

    return errors, warnings


def main() -> int:
    if not SKILLS_DIR.is_dir():
        print(f"ERROR: 未找到 skills 目录: {SKILLS_DIR}", file=sys.stderr)
        return 1

    skill_dirs = sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir() and not p.name.startswith("."))

    if not skill_dirs:
        print("OK: skills/ 目录当前为空，结构检查通过。")
        return 0

    all_errors: list[str] = []
    all_warnings: list[str] = []

    for skill_dir in skill_dirs:
        errs, warns = validate_skill_dir(skill_dir)
        all_errors.extend(errs)
        all_warnings.extend(warns)

    for warn in all_warnings:
        print(f"WARN: {warn}")

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        print(f"\n校验失败：共检查 {len(skill_dirs)} 个技能，发现 {len(all_errors)} 个错误。", file=sys.stderr)
        return 1

    print(f"OK: 共检查 {len(skill_dirs)} 个技能，全部符合规范（{len(all_warnings)} 条警告）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
