<div align="center">

# Agent Skills

**可复用的智能体技能与 MCP 服务**

选择任务所需的技能，同步到本地 Agent 客户端，或接入自托管 Plane 的页面文档服务。

[技能清单](#技能清单) · [快速开始](#快速开始) · [MCP 服务](#mcp-服务) · [参与贡献](#参与贡献)

</div>

## 技能清单

| 分类 | 技能 | 版本 | 适用场景 |
| :--- | :--- | :--- | :--- |
| `3d` | [`threejs-reference-scene`](skills/3d/threejs-reference-scene/SKILL.md) | `1.1.0` | 根据概念图、多视图或尺寸基准建模，支持几何审计、多通道诊断、同机位视觉复核及 GLB / Blender 导出校验。 |
| `workflow` | [`plane-work-item-create`](skills/workflow/plane-work-item-create/SKILL.md) | `1.0.0` | 把需求、缺陷或截图整理成 Plane 工作项，创建前查重，确认后建单并归入周期。 |
| `workflow` | [`plane-work-item-exec`](skills/workflow/plane-work-item-exec/SKILL.md) | `1.0.0` | 读取 Plane 工作项和附件，经审核实施并回写，维护工作项归属与版本周期。 |
| `workflow` | [`plane-work-item-closeout`](skills/workflow/plane-work-item-closeout/SKILL.md) | `1.0.0` | 提测或验收时抓取实机截图，提交附图评论并更新 Plane 工作项状态。 |
| `workflow` | [`plane-cycle-release`](skills/workflow/plane-cycle-release/SKILL.md) | `1.0.0` | 管理 Plane 版本周期和四段测试版本号，预览批量分拣、结转及切换操作。 |
| `release` | [`launcher-release-publish`](skills/release/launcher-release-publish/SKILL.md) | `1.0.0` | 为智匠云 Launcher 执行双通道打包、加签、上传与激活，并完成线上验收和 Plane 回写。 |

## 快速开始

安装 Git 和 Python 3.10 或更新版本后，在 PowerShell 中克隆仓库。以下命令预览同步到全局技能目录的结果。

```powershell
git clone https://github.com/LKC218/agent-skills.git
cd agent-skills

$target = "$HOME/.agents/skills"
python scripts/sync_skills.py --target $target --dry-run
```

确认预览后去掉 `--dry-run` 执行同步。同步到单个项目时，将 `$target` 改为该项目的 `.agents/skills`。

<details>
<summary>按技能或分类同步</summary>

以下命令使用上面设置的 `$target`。确认预览后去掉 `--dry-run` 执行同步。

```powershell
# 预览单个技能
python scripts/sync_skills.py --target $target --skills threejs-reference-scene --dry-run

# 从同一提交预览依赖共享 CLI 的 Plane 工作流
python scripts/sync_skills.py --target $target --category workflow --dry-run
```

</details>

每个技能目录中的 `.agent-skills-install.json` 记录安装版本、来源 Git 提交和文件摘要。来源存在未提交文件或来自源码压缩包时，提交字段为 `null`。

同步会跳过相同内容，自动迁移仅缺少版本字段的旧副本。同版本内容不同、来源版本较低，或旧副本有其他差异时，会保留对应技能并继续处理其余技能。

## MCP 服务

[**Plane Pages MCP**](mcps/plane-pages-mcp/README.md) 面向自托管 Plane 社区版（CE），支持查询页面、从 Markdown 创建页面、替换正文以及归档页面。

安装 `uv` 和 Git 后，可将 `uvx` 用作 MCP 客户端的启动命令，参数如下。

```text
--from
git+https://github.com/LKC218/agent-skills.git#subdirectory=mcps/plane-pages-mcp
plane-pages-mcp
```

各客户端的配置和 Plane 会话登录方式见 [Plane Pages MCP 接入指南](mcps/plane-pages-mcp/README.md#快速接入推荐直接分享给同事)。

## 参与贡献

使用脚手架生成技能目录，填写 `SKILL.md` 并在清单登记版本。修改已有技能时，更新 `metadata.version` 和清单中的对应版本。版本规则见[技能编写规范](docs/skill-spec.md#版本迭代)。

```powershell
python scripts/new_skill.py my-new-skill --category general --description "一句话说明技能用途"
python scripts/validate_skills.py
```

[贡献指南](CONTRIBUTING.md) · [技能编写规范](docs/skill-spec.md) · [技能与共享脚本导航](docs/apps-code-map.md)

<details>
<summary>仓库结构</summary>

```text
agent-skills/
├── skills/<category>/<skill-name>/  # 技能与配套脚本、资料
├── mcps/<mcp-name>/                # MCP 服务
├── scripts/                        # 创建、校验与同步脚本
├── templates/                      # 技能模板
└── docs/                           # 编写规范和代码导航
```

技能分类包括 `3d`、`frontend`、`workflow`、`release` 和 `general`。

</details>
