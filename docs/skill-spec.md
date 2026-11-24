# Agent Skill 编写规范

本文档定义 `agent-skills` 仓库内技能的分类目录结构、元数据格式、编写原则与安全红线。

## 1. 目录结构规范

每个技能必须作为独立子目录存放在 `skills/<category>/` 下：

```text
skills/
└── <category>/                 # 预设分类：3d / frontend / workflow / release / general
    └── <skill-name>/
        ├── SKILL.md            # 必需：技能核心指令与 YAML frontmatter
        ├── agents/             # 可选：跨客户端元数据（如 openai.yaml）
        ├── assets/             # 可选：前端/场景复用组件或静态资源
        ├── scripts/            # 可选：可执行辅助脚本（Python / Shell / PowerShell）
        ├── references/         # 可选：较长的参考手册、API 说明、规范文档
        ├── resources/          # 可选：静态模板、配置文件、样例数据
        └── examples/           # 可选：典型输入输出或参考用例
```

### 命名与唯一性规则
- 目录名必须为小写字母、数字与短横线（正则：`^[a-z0-9]+(?:-[a-z0-9]+)*$`）。
- 长度建议控制在 3~48 个字符，语义清晰。
- 技能名在全仓库内必须**跨分类全局唯一**，因为 `scripts/sync_skills.py` 在同步到 Agent 客户端时会将技能扁平化复制到 `<target>/<skill-name>/`。

## 2. `SKILL.md` 格式规范

`SKILL.md` 顶部必须以标准 YAML frontmatter 开头：

```markdown
---
name: your-skill-name
description: 一句话精准描述技能做什么，以及在什么用户意图或关键词下触发。
---
```

### 字段说明
- `name`（必填）：与所在目录名完全一致。
- `description`（必填）：建议 20~200 字，包含核心能力与明确触发场景，便于 Agent 准确判断是否加载该技能。

### 正文推荐结构
1. **概述**：一句话定位该技能解决什么问题。
2. **适用与不适用场景**：明确边界，防止误触发。
3. **执行工作流**：按步骤写出清晰、可落地的操作顺序与判断分支。
4. **约束与红线**：列出禁止事项、破坏性操作前的确认要求。
5. **输出规范 / 示例**：说明交付物格式与典型示例。

## 3. 脚本与资源规范

- `scripts/` 中的脚本应尽量使用标准库，避免隐式全局依赖；若确需第三方包，须在 `SKILL.md` 中明确注明依赖与安装方式。
- 脚本需支持非交互模式与清晰的错误退出码，避免无故阻塞 Agent 执行。
- 避免将大体积二进制文件、缓存目录（如 `__pycache__/`、`node_modules/`）提交进仓库。

## 4. 安全红线

严禁在任何技能文档、脚本或示例中包含：
- 明文密码、API Key、Access Token、Cookie、私钥证书；
- 仅限个人本机有效的硬编码路径（如 `C:\Users\某人\...`），应改用环境变量或参数传入；
- 未经用户确认即执行数据破坏、强制推送（`git push --force`）或绕过安全校验的默认行为。
