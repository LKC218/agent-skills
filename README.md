# Agent Skills

用于统一存放、版本管理、校验与共享团队及个人使用的 Agent Skills（智能体技能）。

## 目录结构

```text
agent-skills/
├── .editorconfig                 # 统一编码、缩进与换行符规范
├── .gitattributes                # 统一 Git 跨平台换行符与二进制文件策略
├── .gitignore                    # 忽略系统临时文件、IDE 配置、依赖与敏感信息
├── CONTRIBUTING.md               # 团队贡献与提交规范
├── README.md                     # 仓库总览与技能清单
├── docs/
│   └── skill-spec.md             # Agent Skill 详细编写与安全规范
├── scripts/
│   ├── new_skill.py              # 一键基于模板创建新技能骨架
│   ├── validate_skills.py        # 校验 skills/ 下所有技能是否符合规范
│   └── sync_skills.py            # 将仓库技能同步到本地 Agent 客户端目录
├── templates/
│   └── skill-template/
│       └── SKILL.md              # 标准技能模板
└── skills/
    └── <skill-name>/             # 各独立技能目录（kebab-case）
        ├── SKILL.md              # 必需：技能指令与 YAML frontmatter
        ├── scripts/              # 可选：辅助脚本
        ├── references/           # 可选：参考手册与规范文档
        ├── resources/            # 可选：静态模板与数据资源
        └── examples/             # 可选：示例输入输出
```

## 快速开始

### 1. 克隆仓库

```powershell
git clone http://git.vicfun/RuiXuan/agent-skills.git
cd agent-skills
```

### 2. 新增技能

使用脚手架按规范生成技能骨架：

```powershell
python scripts/new_skill.py my-new-skill --description "说明该技能的用途与触发场景" --with-dirs scripts references
```

### 3. 校验规范

提交前运行校验脚本，检查目录命名、frontmatter 完整性及违禁文件：

```powershell
python scripts/validate_skills.py
```

### 4. 同步到本地 Agent 客户端

```powershell
# 预览将同步的技能
python scripts/sync_skills.py --target ~/.gemini/config/skills --dry-run

# 同步全部技能（或使用 --skills 指定部分技能）
python scripts/sync_skills.py --target ~/.gemini/config/skills
```

## 技能清单

| 技能名称 | 路径 | 简介 |
| --- | --- | --- |
| _（暂无）_ | `skills/` | 待导入或新增技能 |

## 相关文档

- 详细编写与安全规范：[docs/skill-spec.md](docs/skill-spec.md)
- 贡献流程与自查清单：[CONTRIBUTING.md](CONTRIBUTING.md)
