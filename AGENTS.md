# Agent Skills 仓库协作与发布规则

在本仓库中新增、修改或发布任何技能与文档时，必须遵循以下规则：

## 1. 推送必须使用 `git-safe-publish` 技能且使用中文提交

- 所有 Git 暂存、提交与推送操作必须遵循 `git-safe-publish` 技能流程（先检查状态与忽略规则、显式暂存、核对 `git diff --cached --stat`、禁止未经要求强推或覆盖历史）。
- **统一中文提交信息**：遵循 Conventional Commits 风格，保留英文类型前缀（`feat:`、`fix:`、`perf:`、`refactor:`、`docs:`、`test:`、`chore:`），**标题与正文必须全部使用简体中文**（专有名词、技能名、文件名除外）。

示例：

```text
feat(workflow): 收录 Plane 工作项创建与执行双技能

- 迁入 plane-work-item-exec 与 plane-work-item-create 技能
- 附带脱敏配置模板 plane-api.example.json
- 更新 README 技能清单并通过规范校验
```

## 2. 技能入库与校验要求

- 所有技能必须按领域归类存放在 `skills/<category>/<skill-name>/`（预设分类：`3d`、`frontend`、`workflow`、`release`、`general`），且技能名跨分类全局唯一。
- 修改随技能分发的内容时，必须按[版本迭代规范](docs/skill-spec.md#版本迭代)递增 `metadata.version`，并在同一提交中更新 README 的对应版本。
- 入库前必须排查并清除明文密码、API 令牌、私钥及个人本机绝对路径。
- 提交前必须执行 `python scripts/validate_skills.py` 确保 0 错误，并同步更新 `README.md` 中的技能清单。
