# 贡献指南

欢迎向 `agent-skills` 提交新的技能或改进现有技能。提交前请遵循以下规范。

## 分类目录约定

仓库统一使用二级目录 `skills/<category>/<skill-name>/`，当前预设 5 个分类：

- `3d`：3D 建模、图形渲染与引擎（Three.js / Unity 等）
- `frontend`：前端开发、UI/UX 与交互设计
- `workflow`：Git、项目管理与研发协作规范
- `release`：打包、构建与自动化发布流水线
- `general`：跨领域通用工具技能

## 新增技能流程

1. 使用脚手架在对应分类下生成标准技能目录：

```powershell
python scripts/new_skill.py <skill-name> --category <category> --description "一句话描述该技能的用途与触发场景"
```

2. 编辑生成的 `skills/<category>/<skill-name>/SKILL.md`，补充清晰的工作流、约束与示例；按需添加 `scripts/`、`references/`、`resources/`、`assets/`、`examples/` 或 `agents/`。
3. 在提交前运行规范校验脚本，确保所有检查通过：

```powershell
python scripts/validate_skills.py
```

4. 在 `README.md` 的「技能清单」中登记新增技能和版本 `1.0.0`。

## 更新已有技能

根据[版本迭代规范](docs/skill-spec.md#版本迭代)选择递增级别，在提交技能变更时一并更新 `SKILL.md` 的 `metadata.version` 和 README 中的对应版本。

## 命名与目录要求

- 技能目录名与 `SKILL.md` frontmatter 中的 `name` 必须完全一致，采用小写短横线格式（`kebab-case`，如 `threejs-reference-scene`）。
- 技能名在**全仓库跨分类保持全局唯一**，确保扁平同步到客户端时不发生覆盖冲突。
- 禁止提交任何账号密码、API Key、Token、内网私钥或个人本地绝对路径。

## 提交信息规范

推送变更请遵循 `git-safe-publish` 技能流程，采用 Conventional Commits 格式，且**标题与正文统一使用简体中文**（专有名词与代码标识符除外）：

- `feat(<skill-name>):` 新增技能或为技能增加能力
- `fix(<skill-name>):` 修复技能说明或脚本缺陷
- `docs:` 更新仓库或技能文档
- `refactor:` 调整技能结构或脚本实现
- `chore:` 仓库工程配置、模板、校验脚本维护

示例：

```text
feat(3d): 新增 threejs-reference-scene 技能

- 迁入技能正文、参考文档与验收脚本
- 更新 README 技能清单并通过规范校验
```

## 合并前自查清单

- [ ] `python scripts/validate_skills.py` 全部通过
- [ ] 无敏感信息、临时文件或个人路径泄漏
- [ ] 受影响技能的版本已按规则递增，`SKILL.md` 与 `README.md` 中的版本一致
- [ ] 脚本已在实际环境验证可运行
