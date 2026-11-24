# 贡献指南

欢迎向 `agent-skills` 提交新的技能或改进现有技能。提交前请遵循以下规范。

## 新增技能流程

1. 使用脚手架快速生成标准技能目录：

```powershell
python scripts/new_skill.py <skill-name> --description "一句话描述该技能的用途与触发场景"
```

2. 编辑生成的 `skills/<skill-name>/SKILL.md`，补充清晰的工作流、约束与示例；如有需要，可添加 `scripts/`、`references/`、`resources/` 或 `examples/`。
3. 在提交前运行规范校验脚本，确保所有检查通过：

```powershell
python scripts/validate_skills.py
```

4. 在 `README.md` 的「技能清单」表格中登记新增技能。

## 命名与目录要求

- 技能目录名与 `SKILL.md` frontmatter 中的 `name` 必须完全一致，采用小写短横线格式（`kebab-case`，如 `git-safe-publish`）。
- 每个技能应聚焦单一明确领域，避免把互不相关的流程堆叠在同一个 `SKILL.md` 中。
- 禁止提交任何账号密码、API Key、Token、内网私钥或个人本地绝对路径。

## 提交信息规范

采用 Conventional Commits 格式：

- `feat(<skill-name>):` 新增技能或为技能增加能力
- `fix(<skill-name>):` 修复技能说明或脚本缺陷
- `docs:` 更新仓库或技能文档
- `refactor:` 调整技能结构或脚本实现
- `chore:` 仓库工程配置、模板、校验脚本维护

## 合并前自查清单

- [ ] `python scripts/validate_skills.py` 全部通过
- [ ] 无敏感信息、临时文件或个人路径泄漏
- [ ] `README.md` 技能清单已同步更新
- [ ] 脚本已在实际环境验证可运行
