#!/usr/bin/env python3
"""按技能版本将仓库技能同步到本地 Agent 客户端目录。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path

from validate_skills import VERSION_PATTERN, parse_frontmatter

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"
INSTALL_RECORD = ".agent-skills-install.json"
TEXT_SUFFIXES = {".md", ".py", ".sh", ".json", ".yml", ".yaml", ".toml", ".js", ".mjs", ".css", ".html", ".txt"}
SKIP_FILES = shutil.ignore_patterns(INSTALL_RECORD, "__pycache__", "*.pyc", "*.pyo")
VERSION_ONLY_METADATA = re.compile(rb"(?m)^metadata:[ \t]*\n[ \t]+version:[^\n]*\n(?=\S|\Z)")


@dataclass(frozen=True)
class InstallRecord:
    version: str
    source_commit: str | None
    sha256: str


def discover_skills() -> dict[str, tuple[str, Path]]:
    found: dict[str, tuple[str, Path]] = {}
    for skill_md in sorted(SKILLS_DIR.glob("*/*/SKILL.md")):
        folder = skill_md.parent
        category = folder.parent.name
        name = folder.name
        if category.startswith(".") or name.startswith("."):
            continue
        if name in found:
            raise ValueError(f"技能 '{name}' 在 {found[name][0]} 和 {category} 下重名")
        found[name] = (category, folder)
    return found


def source_commit(sources: list[Path]) -> str | None:
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT_DIR, stderr=subprocess.DEVNULL)
        changes = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all", "--ignored=matching", "--"]
            + [source.relative_to(ROOT_DIR).as_posix() for source in sources],
            cwd=ROOT_DIR, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return None if changes else revision.decode("ascii").strip()


def skill_version(folder: Path) -> str:
    parsed = parse_frontmatter((folder / "SKILL.md").read_text(encoding="utf-8"))
    return parsed[0].get("metadata.version", "") if parsed else ""


def check_path(path: Path) -> None:
    info = path.lstat()
    reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if stat.S_ISLNK(info.st_mode) or reparse_point:
        raise ValueError(f"技能目录包含链接或重解析点：{path}")


def content_digest(folder: Path, *, legacy: bool = False) -> str:
    files = []
    pending = [folder]
    while pending:
        current = pending.pop()
        check_path(current)
        if current.is_dir():
            entries = list(current.iterdir())
            skipped = SKIP_FILES(str(current), [entry.name for entry in entries])
            pending.extend(entry for entry in entries if entry.name not in skipped)
        elif current.is_file():
            files.append(current)
        else:
            raise ValueError(f"技能目录包含不支持的文件：{current}")

    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(folder).as_posix()):
        relative = path.relative_to(folder).as_posix()
        data = path.read_bytes()
        if path.suffix.lower() in TEXT_SUFFIXES:
            data = data.replace(b"\r\n", b"\n")
        if legacy and relative == "SKILL.md":
            frontmatter, end, body = data[4:].partition(b"\n---\n")
            if data.startswith(b"---\n") and end:
                frontmatter = VERSION_ONLY_METADATA.sub(b"", frontmatter + b"\n").removesuffix(b"\n")
                data = b"---\n" + frontmatter + end + body
        digest.update(relative.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def installed_record(folder: Path) -> InstallRecord | None:
    record_path = folder / INSTALL_RECORD
    if not record_path.exists() and not record_path.is_symlink():
        return None
    check_path(record_path)
    try:
        record = InstallRecord(**json.loads(record_path.read_text(encoding="utf-8")))
        if not VERSION_PATTERN.fullmatch(record.version) or not re.fullmatch(r"[0-9a-f]{64}", record.sha256):
            raise ValueError("版本或摘要无效")
        if record.source_commit is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", record.source_commit):
            raise ValueError("来源提交无效")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"安装记录无效：{record_path}") from exc
    return record


def sync_action(
    source: Path,
    destination: Path,
    wanted: InstallRecord,
    existing: InstallRecord | None,
    current_digest: str | None,
) -> tuple[str, str]:
    if current_digest is None:
        return "安装", wanted.version
    if existing and existing.version == wanted.version and existing.sha256 != wanted.sha256:
        return "冲突", f"{wanted.version} 同版本内容不同"
    if current_digest == wanted.sha256:
        if existing and (existing.version, existing.sha256) == (wanted.version, wanted.sha256):
            if existing.source_commit or not wanted.source_commit:
                return "跳过", f"{wanted.version} 内容一致"
        return "登记", f"{wanted.version} 内容一致"
    if existing is None:
        if not skill_version(destination) and current_digest == content_digest(source, legacy=True):
            return "迁移", f"无版本 → {wanted.version}"
        return "冲突", "已有技能与来源不同，请合并本机改动后再同步"

    if current_digest != existing.sha256:
        if (existing.version, existing.sha256) == (wanted.version, wanted.sha256):
            return "保留", f"{existing.version} 含本机改动"
        return "冲突", f"{existing.version} 含本机改动，暂缓同步 {wanted.version}"

    current_version = tuple(map(int, existing.version.split(".")))
    wanted_version = tuple(map(int, wanted.version.split(".")))
    if wanted_version <= current_version:
        return "冲突", f"{existing.version} → {wanted.version}，来源版本更低"
    return "升级", f"{existing.version} → {wanted.version}"


@contextmanager
def lock_target(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / ".agent-skills-sync.lock"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError(f"同步已锁定：{lock}") from exc
    try:
        yield
    finally:
        lock.rmdir()


def install(source: Path, destination: Path, wanted: InstallRecord, current_digest: str | None) -> None:
    with tempfile.TemporaryDirectory(prefix=".agent-skills-sync-", dir=destination.parent) as temp_dir:
        workspace = Path(temp_dir).resolve()
        if workspace.parent != destination.parent:
            raise ValueError(f"暂存目录超出同步目标：{workspace}")
        staged = workspace / "new"
        shutil.copytree(source, staged, symlinks=True, ignore=SKIP_FILES)
        if content_digest(staged) != wanted.sha256:
            raise ValueError(f"来源在同步期间发生变化：{source}")
        (staged / INSTALL_RECORD).write_text(
            json.dumps(asdict(wanted), indent=2) + "\n", encoding="utf-8"
        )
        exists = destination.exists() or destination.is_symlink()
        if (content_digest(destination) if exists else None) != current_digest:
            raise ValueError(f"目标在同步期间发生变化：{destination}")

        # Keep recovery data outside the staging directory until replacement succeeds.
        backup = workspace.with_name(workspace.name + ".previous")
        if exists:
            destination.rename(backup)
        published = False
        try:
            staged.rename(destination)
            published = True
        finally:
            if exists:
                if published:
                    if backup.resolve(strict=True) != backup or backup.parent != destination.parent:
                        raise ValueError(f"保留旧副本：{backup}")
                    shutil.rmtree(backup)
                elif not destination.exists():
                    backup.rename(destination)
                else:
                    print(f"保留旧副本：{backup}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="按版本扁平同步 Agent Skills")
    parser.add_argument("--target", required=True, help="客户端技能根目录，例如 ~/.agents/skills")
    parser.add_argument("--category", nargs="*", help="仅同步指定分类下的技能")
    parser.add_argument("--skills", nargs="*", help="仅同步指定名称的技能，可与分类组合")
    parser.add_argument("--dry-run", action="store_true", help="预览同步结果，不写入文件")
    args = parser.parse_args()

    try:
        available = discover_skills()
        categories = set(args.category or [])
        names = set(args.skills or [])
        unknown = names - available.keys()
        if unknown:
            raise ValueError(f"未找到技能：{', '.join(sorted(unknown))}")
        selected = [
            (name, category, source) for name, (category, source) in available.items()
            if not (names or categories) or name in names or category in categories
        ]
        if not selected:
            print("未匹配到符合条件的技能。")
            return 0

        target = Path(args.target).expanduser().resolve()
        if target == SKILLS_DIR or SKILLS_DIR in target.parents:
            raise ValueError(f"同步目标须位于仓库技能目录之外：{target}")
        revision = source_commit([source for _, _, source in selected])
        print(f"来源提交：{revision or '无可确认的提交（工作区副本）'}")
        prefix = "[DRY-RUN] " if args.dry_run else ""
        failures = 0
        target_lock = nullcontext() if args.dry_run else lock_target(target)
        with target_lock:
            for name, category, source in selected:
                destination = target / name
                try:
                    version = skill_version(source)
                    if not VERSION_PATTERN.fullmatch(version):
                        raise ValueError("来源缺少有效的 metadata.version")
                    wanted = InstallRecord(version, revision, content_digest(source))
                    exists = destination.exists() or destination.is_symlink()
                    current_digest = content_digest(destination) if exists else None
                    existing = installed_record(destination) if exists else None
                    action, detail = sync_action(source, destination, wanted, existing, current_digest)
                    if not args.dry_run and action in {"安装", "登记", "迁移", "升级"}:
                        install(source, destination, wanted, current_digest)
                    print(f"{prefix}{action} [{category}] {name}（{detail}）→ {destination}")
                    failures += action == "冲突"
                except (OSError, ValueError) as exc:
                    print(f"ERROR: [{category}] {name}：{exc}", file=sys.stderr)
                    failures += 1
        return int(bool(failures))
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
