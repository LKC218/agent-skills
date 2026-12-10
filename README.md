# Agent Skills

用于统一存放、分类管理、校验与共享团队及个人使用的 Agent Skills（智能体技能）。

## 目录结构

仓库内部按**领域二级目录**组织，同步到各 Agent 客户端时由脚本自动**扁平化**为 `<client-skills>/<skill-name>/`，兼顾可读性与跨客户端兼容性。

```text
agent-skills/
├── .editorconfig                 # 统一编码、缩进与换行符规范
├── .gitattributes                # 统一 Git 跨平台换行符与二进制文件策略
├── .gitignore                    # 忽略系统临时文件、IDE 配置、依赖与敏感信息
├── AGENTS.md                     # 仓库自动化协作与中文推送规则
├── CONTRIBUTING.md               # 团队贡献与提交规范
├── README.md                     # 仓库总览与技能清单
├── docs/
│   ├── apps-code-map.md         # 技能与共享脚本导航
│   └── skill-spec.md             # Agent Skill 详细编写与安全规范
├── scripts/
│   ├── new_skill.py              # 按分类一键基于模板创建新技能骨架
│   ├── validate_skills.py        # 校验分类、命名、重名、frontmatter 与违禁文件
│   └── sync_skills.py            # 按分类或名称扁平同步技能到本地 Agent 客户端目录
├── templates/
│   └── skill-template/
│       └── SKILL.md              # 标准技能模板
├── mcps/                         # 团队共享的轻量 MCP Server（支持 uvx 直连）
│   └── plane-pages-mcp/          # 自托管 Plane 社区版页面文档 MCP Server
└── skills/
    ├── 3d/                       # 3D 建模、图形渲染与引擎（Three.js / Unity 等）
    ├── frontend/                 # 前端开发、UI/UX 与交互设计
    ├── workflow/                 # Git、项目管理、团队协作规范
    ├── release/                  # 打包、构建与自动化发布流水线
    └── general/                  # 跨领域通用工具技能
```

## 快速开始

### 1. 克隆仓库

```powershell
git clone http://git.vicfun/RuiXuan/agent-skills.git
cd agent-skills
```

### 2. 新增技能

使用脚手架按指定分类生成技能骨架：

```powershell
python scripts/new_skill.py my-new-skill --category 3d --description "说明该技能的用途与触发场景" --with-dirs scripts references
```

### 3. 校验规范

提交前运行校验脚本，检查二级分类结构、全局技能名唯一性、frontmatter 完整性及违禁文件：

```powershell
python scripts/validate_skills.py
```

### 4. 扁平同步到本地 Agent 客户端

```powershell
# 预览将同步的技能
python scripts/sync_skills.py --target ~/.gemini/config/skills --dry-run

# 仅同步指定分类（自动扁平化到目标目录）
python scripts/sync_skills.py --category 3d --target ~/.gemini/config/skills

# 仅同步指定技能到某个项目的 .agents/skills
python scripts/sync_skills.py --skills threejs-reference-scene --target path/to/project/.agents/skills
```

## 技能清单

### `3d/` — 3D 建模、渲染与引擎

| 技能名称 | 路径 | 简介 |
| --- | --- | --- |
| `threejs-reference-scene` | [skills/3d/threejs-reference-scene](skills/3d/threejs-reference-scene/SKILL.md) | 用 Three.js 根据概念图、多视图或尺寸基准程序化搭建场景，按截图修正轮廓/装配/动画并进行同机位视觉验收 |

### `frontend/` — 前端与设计

_（暂无）_

### `workflow/` — 研发协作与工作流

| 技能名称 | 路径 | 简介 |
| --- | --- | --- |
| `plane-work-item-exec` | [skills/workflow/plane-work-item-exec](skills/workflow/plane-work-item-exec/SKILL.md) | 按编号或链接读取需求与附件，经审核实施并回写 Plane，支持收集箱升级以及工作项归属和版本周期维护 |
| `plane-work-item-create` | [skills/workflow/plane-work-item-create](skills/workflow/plane-work-item-create/SKILL.md) | 将口述需求、缺陷反馈或截图整理成工作项，建前拉取远程元数据并跨看板与收集箱查重去重，经人工预览确认后建单并按排期归入周期 |
| `plane-work-item-closeout` | [skills/workflow/plane-work-item-closeout](skills/workflow/plane-work-item-closeout/SKILL.md) | 跨项目通用 Plane 工作项提测与验收闭环，自动抓取实机截图并目视自检，零仓库污染清理后一键附图评论与状态流转 |
| `plane-cycle-release` | [skills/workflow/plane-cycle-release](skills/workflow/plane-cycle-release/SKILL.md) | 规范化管理 Plane 版本周期（含四段测试小号、`CHANGELOG` 口径门禁），支持批量分拣、结转与立即切活，写入前预览确认 |

### `release/` — 构建与发布流水线

| 技能名称 | 路径 | 简介 |
| --- | --- | --- |
| `launcher-release-publish` | [skills/release/launcher-release-publish](skills/release/launcher-release-publish/SKILL.md) | 智匠云 Launcher 双通道打包加签上传激活全自动流水线（含四段测试号、Fail-Fast 预检、线上四重验收与 Plane 联动闭环） |

### `general/` — 通用工具

_（暂无）_

## MCP 服务清单

存放在 `mcps/<mcp-name>/`，支持团队成员通过 `uvx --from git+http://git.vicfun/RuiXuan/agent-skills.git#subdirectory=mcps/<mcp-name>` 零克隆直接接入。

| MCP 名称 | 路径 | 简介 |
| --- | --- | --- |
| `plane-pages-mcp` | [mcps/plane-pages-mcp](mcps/plane-pages-mcp/README.md) | 面向自托管 Plane 社区版（CE）的页面文档 MCP Server，通过会话鉴权调用内部页面接口，支持 Markdown / 本地 `.md` 文件直建、读取、替换与归档页面 |

## 相关文档

- 技能与共享脚本导航：[docs/apps-code-map.md](docs/apps-code-map.md)
- 详细编写与安全规范：[docs/skill-spec.md](docs/skill-spec.md)
- 贡献流程与自查清单：[CONTRIBUTING.md](CONTRIBUTING.md)
