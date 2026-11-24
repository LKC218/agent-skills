# Agent Skills

用于统一存放、版本管理与共享团队及个人使用的 Agent Skills（智能体技能）。

## 目录结构

```text
agent-skills/
├── .gitignore
├── README.md
└── skills/
    └── <skill-name>/
        ├── SKILL.md          # 必需：技能说明与 YAML frontmatter
        ├── scripts/          # 可选：辅助脚本与工具
        ├── references/       # 可选：参考文档与规范说明
        ├── resources/        # 可选：模板、静态资源或数据文件
        └── examples/         # 可选：示例输入输出或参考实现
```

## 技能编写规范

1. 每个技能在 `skills/` 下使用独立的小写短横线目录名（kebab-case），例如 `skills/git-safe-publish/`。
2. 每个技能目录必须包含 `SKILL.md`，顶部包含标准 YAML frontmatter：

```markdown
---
name: your-skill-name
description: 一句话说明该技能的用途及适用触发场景。
---

# Skill Title

编写清晰的执行步骤、约束条件与示例。
```

3. 切勿在技能目录或脚本中硬编码账号密码、API Key、Token 等敏感信息，应通过环境变量或本地配置读取。

## 使用方式

克隆仓库后，可将 `skills/` 下的单个技能目录复制到对应 Agent 客户端的技能目录（或通过软链接挂载），例如：

```powershell
git clone http://git.vicfun/RuiXuan/agent-skills.git
```

## 提交规范

建议遵循 Conventional Commits 风格：

- `feat:` 新增技能或为现有技能增加能力
- `fix:` 修复技能脚本或说明中的问题
- `docs:` 仅更新文档与使用说明
- `refactor:` 重构技能结构或脚本实现
- `chore:` 仓库配置、目录维护等杂项改动
