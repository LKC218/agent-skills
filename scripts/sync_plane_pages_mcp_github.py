"""把 mcps/plane-pages-mcp 脱敏后同步到 GitHub 公开镜像仓库。

镜像只包含 plane-pages-mcp 目录，不带内网提交历史；内网地址会替换为占位地址或 GitHub 地址。
每次在内网仓库提交 plane-pages-mcp 的修改后执行：

    python scripts/sync_plane_pages_mcp_github.py            # 导出并预览差异，不推送
    python scripts/sync_plane_pages_mcp_github.py --push     # 导出、提交并推送到 GitHub

导出内容取自当前仓库的 HEAD（未提交的修改不会同步）。推送使用本机已保存的 GitHub 凭据。
"""

from __future__ import annotations

import argparse
import io
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = "mcps/plane-pages-mcp"
DEFAULT_GITHUB_REPO = "https://github.com/Hooooyu/plane-custom-mcp"

INTERNAL_GIT_FROM = "git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/plane-pages-mcp"
LEAK_PATTERN = re.compile(r"192\.168\.|vicfun|RuiXuan|rx\.git")
TEXT_SUFFIXES = {".md", ".json", ".py", ".toml", ".lock", ".txt", ".cfg", ".ini", ".yaml", ".yml"}

SCOPE_NOTE = (
    "\n> **适用范围**：页面相关工具适用于官方 Plane 社区版（CE）。"
    "`get_guest_allowed_states` / `set_guest_allowed_states` 依赖二次开发版 Plane 的项目字段 "
    "`guest_allowed_state_ids`，在官方版本上不可用。\n"
)
GITIGNORE = "__pycache__/\n*.py[cod]\n.venv/\ndist/\nbuild/\n*.egg-info/\n.pytest_cache/\nconfig.json\n"


def run(cmd: list[str], cwd: Path, *, capture: bool = False) -> str:
    result = subprocess.run(cmd, cwd=cwd, check=True, capture_output=capture)
    return result.stdout.decode("utf-8", "replace").strip() if capture else ""


def export_snapshot(target: Path) -> str:
    """把 HEAD 中的 plane-pages-mcp 目录导出到 target 根目录，返回内网提交短哈希。"""
    sha = run(["git", "rev-parse", "--short", "HEAD"], REPO_ROOT, capture=True)
    data = subprocess.run(
        ["git", "archive", "--format=tar", f"HEAD:{MCP_DIR}"], cwd=REPO_ROOT, check=True, capture_output=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(target, filter="data")
    return sha


def sanitize(target: Path, github_repo: str) -> None:
    repo_name = github_repo.rsplit("/", 1)[-1]
    replacements = [
        (INTERNAL_GIT_FROM, f"git+{github_repo}.git"),
        ("git clone http://git.vicfun/RuiXuan/agent-skills.git", f"git clone {github_repo}.git"),
        ("D:/path/to/agent-skills/mcps/plane-pages-mcp", f"D:/path/to/{repo_name}"),
        ("（适合内网免认证或二次开发）", "（适合二次开发）"),
        ("cd mcps/plane-pages-mcp\n", f"cd {repo_name}\n"),
        ("http://192.168.31.13:8080", "https://plane.example.com"),
    ]
    for path in target.rglob("*"):
        if path.is_file() and path.suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8")
            new = text
            for old, rep in replacements:
                new = new.replace(old, rep)
            if new != text:
                path.write_text(new, encoding="utf-8", newline="\n")

    readme = target / "README.md"
    text = readme.read_text(encoding="utf-8")
    # 「同步到 GitHub 公开镜像」是内网维护说明，镜像中不保留
    text = re.sub(r"\n### 同步到 GitHub 公开镜像\n.*?(?=\n#{1,3} |\Z)", "\n", text, flags=re.S).rstrip() + "\n"
    marker = "\n## 为什么需要这个 MCP？"
    if SCOPE_NOTE.strip() not in text and marker in text:
        text = text.replace(marker, SCOPE_NOTE + marker, 1)
    readme.write_text(text, encoding="utf-8", newline="\n")
    (target / ".gitignore").write_text(GITIGNORE, encoding="utf-8", newline="\n")


def find_leaks(target: Path) -> list[str]:
    leaks = []
    for path in target.rglob("*"):
        if ".git" in path.parts or not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if LEAK_PATTERN.search(line):
                leaks.append(f"{path.relative_to(target)}:{lineno}: {line.strip()[:120]}")
    return leaks


def prepare_clone(github_repo: str, workdir: Path) -> None:
    if (workdir / ".git").is_dir():
        run(["git", "fetch", "origin"], workdir)
        if run(["git", "ls-remote", "--heads", "origin", "main"], workdir, capture=True):
            run(["git", "checkout", "-B", "main", "origin/main"], workdir)
    else:
        run(["git", "clone", f"{github_repo}.git", str(workdir)], REPO_ROOT)
        run(["git", "checkout", "-B", "main"], workdir)
    # 清空工作区（保留 .git），保证镜像与内网目录完全一致
    for child in workdir.iterdir():
        if child.name == ".git":
            continue
        shutil.rmtree(child) if child.is_dir() else child.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=DEFAULT_GITHUB_REPO, help="GitHub 仓库 https 地址（不带 .git）")
    parser.add_argument("--workdir", type=Path, help="镜像仓库本地目录，默认使用临时目录")
    parser.add_argument("--push", action="store_true", help="提交并推送到 GitHub main 分支")
    args = parser.parse_args()

    github_repo = args.repo.rstrip("/").removesuffix(".git")
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="plane-custom-mcp-"))
    prepare_clone(github_repo, workdir)
    sha = export_snapshot(workdir)
    sanitize(workdir, github_repo)

    leaks = find_leaks(workdir)
    if leaks:
        print("发现未脱敏的内网信息，已中止：", *leaks, sep="\n  ")
        return 1

    run(["git", "add", "-A"], workdir)
    status = run(["git", "status", "--short"], workdir, capture=True)
    if not status:
        print(f"GitHub 镜像已是最新（内网提交 {sha}），无需同步。")
        return 0
    print(f"镜像目录：{workdir}\n待同步的变更：\n{status}")

    if not args.push:
        print("\n预览完成，未推送。确认无误后加 --push 执行提交与推送。")
        return 0

    run(["git", "commit", "-m", f"chore: 同步内网 plane-pages-mcp（{sha}）"], workdir)
    run(["git", "push", "-u", "origin", "main"], workdir)
    print(f"已推送到 {github_repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
