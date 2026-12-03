# Plane Pages MCP (`plane-pages-mcp`)

面向自托管 **Plane 社区版（CE）** 的页面文档（Pages）MCP Server。

## 为什么需要这个 MCP？

官方 `plane-mcp-server` 通过 `X-API-Key` 调用 `/api/v1/workspaces/{slug}/.../pages/`，而自托管 **Plane 社区版（CE）** 并未开放 Pages 的 v1 公开接口（请求直接返回 `404`）。

本 MCP 采用**账号会话登录（Session Cookie + CSRF Token）**调用 Plane 内部页面接口 `/api/workspaces/{slug}/projects/{project_id}/pages/`，无需打开浏览器即可让 AI 助手直接：

- 列出项目与项目页面（支持直接传 `RX003` 等项目标识，无需记 UUID）
- 读取页面详情与正文，自动检测页面是否已生成协同二进制内容（`description_binary`）
- 直接从 **Markdown 文本**、**本地 UTF-8 `.md` 文件路径** 或 **HTML** 创建页面（自动做 Tiptap 表格与标题规范化）
- 更新页面标题/可见性、安全替换页面正文（已生成协同二进制时自动走“新建 + 归档旧页”）、归档/恢复、锁定/解锁、删除页面

---

## 提供的工具列表

| 工具名 | 说明 |
| --- | --- |
| `check_connection` | 检查 Plane 登录状态、当前账号与工作区项目连通性 |
| `list_projects` | 列出当前工作区的所有项目（`id`、`identifier`、`name`） |
| `list_pages` | 列出指定项目下的页面（支持按标题搜索、是否含归档） |
| `get_page` | 读取指定页面详情、HTML 正文及 `description_binary` 状态 |
| `create_page` | 创建页面，支持 `markdown` / `markdown_file` / `description_html` 三选一 |
| `update_page_meta` | 修改页面标题、可见性（`0`=公开，`1`=私有）或颜色 |
| `replace_page_content` | 替换页面正文：无协同二进制时原地 PATCH；已有二进制时自动新建并归档旧页 |
| `archive_page` | 归档或恢复归档页面 |
| `delete_page` | 永久删除页面（需先归档，或传 `auto_archive=true`） |
| `set_page_lock` | 锁定或解锁页面 |
| `get_guest_allowed_states` | 查询项目的“外协可操作状态”配置与当前生效状态白名单 |
| `set_guest_allowed_states` | 配置或恢复默认项目的“外协可操作状态”白名单（支持状态名或 UUID，仅管理员） |

---

## 快速接入（推荐直接分享给同事）

前置依赖：本机已安装 [`uv`](https://docs.astral.sh/uv/)（提供 `uvx` 命令）与 `git`。

### 方式一：通过 Git 仓库零克隆直连（推荐）

无需手动克隆仓库，`uvx` 会直接从团队 Git 仓库拉取并隔离运行 `mcps/plane-pages-mcp`。

#### 1. 准备个人登录配置（二选一）

- **推荐（避免在 MCP 配置文件里明文写密码）**：新建本机文件 `~/.config/plane-pages-mcp/config.json`（Windows 路径为 `%USERPROFILE%\.config\plane-pages-mcp\config.json`），参考 [config.example.json](config.example.json)：

```json
{
  "base_url": "http://192.168.31.13:8080",
  "workspace_slug": "rx",
  "email": "你的Plane邮箱",
  "password": "你的Plane密码"
}
```

- **或直接写在 MCP 的 `env` 字段中**：`PLANE_BASE_URL`、`PLANE_WORKSPACE_SLUG`、`PLANE_EMAIL`、`PLANE_PASSWORD`（环境变量优先级高于配置文件）。

#### 2. 配置到各 AI 客户端

##### Claude Code（命令行一键添加）

```powershell
# 若已配置 ~/.config/plane-pages-mcp/config.json，无需传 -e 密码
claude mcp add -s user plane-pages -- uvx --from "git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/plane-pages-mcp" plane-pages-mcp
```

或在 `~/.claude.json` 的 `mcpServers` 中加入：

```json
{
  "mcpServers": {
    "plane-pages": {
      "type": "stdio",
      "command": "uvx",
      "args": [
        "--from",
        "git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/plane-pages-mcp",
        "plane-pages-mcp"
      ]
    }
  }
}
```

##### Codex（`~/.codex/config.toml`）

```toml
[mcp_servers.plane-pages]
command = "uvx"
args = [
  "--from",
  "git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/plane-pages-mcp",
  "plane-pages-mcp",
]
```

##### Cursor / Antigravity / 其他 JSON MCP 客户端

```json
{
  "mcpServers": {
    "plane-pages": {
      "command": "uvx",
      "args": [
        "--from",
        "git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/plane-pages-mcp",
        "plane-pages-mcp"
      ]
    }
  }
}
```

> **提示（团队更新后刷新缓存）**：当仓库里的 `plane-pages-mcp` 有新版本提交后，执行一次 `uvx --refresh --from "git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/plane-pages-mcp" plane-pages-mcp --help`（或加上 `--refresh` 参数）即可更新到最新版本。

---

### 方式二：本地克隆仓库运行（适合内网免认证或二次开发）

```powershell
git clone http://git.vicfun/RuiXuan/agent-skills.git
```

MCP 配置指向本地目录：

```json
{
  "mcpServers": {
    "plane-pages": {
      "command": "uv",
      "args": [
        "--directory",
        "D:/path/to/agent-skills/mcps/plane-pages-mcp",
        "run",
        "plane-pages-mcp"
      ]
    }
  }
}
```

---

### 外网使用说明（GitHub 公开镜像）

外网无法访问内网 Git 仓库，可改用 GitHub 公开镜像安装（无需 GitHub 账号）：<https://github.com/Hooooyu/plane-custom-mcp>

```bash
claude mcp add -s user plane-pages -- uvx --from "git+https://github.com/Hooooyu/plane-custom-mcp.git" plane-pages-mcp
```

其他客户端把上文配置中 `--from` 后面的地址换成 `git+https://github.com/Hooooyu/plane-custom-mcp.git` 即可，更新时同样加 `--refresh`。

- `base_url` 要填 Plane 的**公网域名**（如 `https://plane.example.com`），不能填内网地址。
- 公网域名必须已加入 Plane 服务端的 `CSRF_TRUSTED_ORIGINS` / `CORS_ALLOWED_ORIGINS`，否则登录或写操作会被 CSRF 校验拦截。
- GitHub 镜像由内网仓库单向同步（内网地址已脱敏），只读；问题与修改请提交到内网仓库。

---

## 安全注意事项

1. **严禁将包含真实 `email` / `password` 的 `config.json` 提交到 Git 仓库**；每位同事在自己本机 `~/.config/plane-pages-mcp/config.json` 维护自己的账号，这样在 Plane 中创建页面时「创建人」会自动记录为对应同事本人。
2. 如需给不同项目或环境切换配置，可通过环境变量 `PLANE_PAGES_CONFIG` 指定自定义配置文件路径。

---

## 错误提示与会话重登

- **错误原因直接返回**：Plane 拒绝操作或参数有误时，工具会返回 Plane 给出的中文原因，例如「外协用户无权将该工作项流转到此状态」「The page should be archived before deleting」「Page is locked」，不再只显示 `Error executing tool xxx`。只有代码异常才会隐藏细节。
- **只在会话失效时重新登录**：遇到 `401`、CSRF 校验失败，或 `403` 且当前会话已失效时，会自动重新登录并重试一次；普通的 `403` 权限拒绝不再重新登录，直接返回原因。
- **为什么要这样做**：重新登录要先以匿名身份获取 CSRF Token，而 Plane 对同一 IP 的匿名请求有限流（默认每分钟 30 次）。原来每次 `403` 都重新登录，用外协账号连续操作时很容易触发 `429 RATE_LIMIT_EXCEEDED`，导致同一 IP 约 1 分钟内无法登录。现在遇到限流也会给出明确提示。

---

## 本地开发与自测

```powershell
cd mcps/plane-pages-mcp
uv run --with pytest pytest
```

### 同步到 GitHub 公开镜像

修改提交到内网仓库后，在仓库根目录执行（导出 HEAD 内容并自动脱敏内网地址，发现残留会中止）：

```powershell
python scripts/sync_plane_pages_mcp_github.py          # 预览待同步的变更
python scripts/sync_plane_pages_mcp_github.py --push   # 提交并推送到 GitHub
```
