---
name: plane-cycle-release
description: >-
  Plane 版本周期（Cycle）规范化管理、存量工作项人工批量周期分拣、版本已完成工作项盘点与发版收口结转。
  适用于“新建版本周期”、“给工作项分类/排期到对应周期”、“查看 v0.2.54 完成了哪些工作项”、“发版收口并结转未完成项”、“按周期生成更新日志草稿”等场景。
---

# Plane 版本周期规范化管理与人工分拣执行流

本技能用于在任意 Plane 项目中，以**「版本号 + 紧凑起止日期区间」**规范管理发版周期，支持人工批量将工作项分拣至各版本周期（或将待规划移出周期），并在每次版本更新时一键查看该周期已完成的工作项清单与执行发版收口。

所有命令统一复用共享 CLI：`$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py`（`cycle` 子命令组）。

---

## 核心规范（必须严格遵守）

### 1. 周期命名唯一规范（A 方案：紧凑区间 + 可选主题）

```text
v<主.次.修订> (<起止日期区间>)[ · <可选主题>]
```

- **版本号**：统一小写 `v` 前缀 + 三段式 SemVer（紧急热修支持四段 `v0.2.54.1`），与客户端/仓库 `CHANGELOG.md` 保持一致。
- **日期区间规则**（日期用点号 `.`，区间用波浪号 `~`，月/日两位补零）：
  - **同月**：`v0.2.54 (2026.11.25~11.28)`
  - **跨月**：`v0.2.55 (2026.11.29~12.03)`
  - **跨年**：`v0.3.0 (2026.12.29~2027.01.03)`
  - **单日发版**（起止同一天）：`v0.2.54 (2026.11.25)`
- **可选主题规则（延迟定名，禁止硬凑）**：
  - **开周期时**：默认**不填主题**，仅保留必填主干 `v0.2.54 (2026.11.25~11.28)`。
  - **发版收口归档时**：
    - 有明确核心亮点/大里程碑 → 补上 ` · <6~14字业务主题>`（如 `v0.3.0 (2026.12.01~12.05) · 面向C端用户上线`）；
    - 零散改动合集 → **直接留白**，或统一选用 3 个标准兜底词之一：`稳定性修复` / `体验优化` / `热修复`。
  - **黑名单（严禁使用）**：`常规迭代`、`综合优化`、`日常更新`、`杂项`、`其他`、`修复bug`。
- **禁止冗余**：周期名中不重复写项目名（已在项目下），零散细节说明放入 Plane 周期的 `description` 字段。

### 2. Plane 周期防呆红线

1. **同项目周期日期严禁重叠**：新建或修改周期日期前，必须通过脚本自动检测冲突；若与现有周期重叠，优先顺延新周期开始日期，**默认严禁改动已有/他人创建的周期**。
2. **禁止将活动周期缩短为过去日期（Plane 永久只读锁定坑）**：Plane 一旦将周期的 `end_date` 改到今天之前，会立即归入「已完成的周期」并**永久锁定不可再编辑**（`400: The Cycle has already been completed so it cannot be edited`）。脚本默认拦截此类操作，仅在明确确认归档时才允许传 `--force-complete`。
3. **Backlog（待规划）不进版本周期**：`待规划` 状态工作项默认不挂入版本周期（应保持在无周期待规划池），仅确认排入某版本交付的工作项才归入对应周期；防止燃尽图和版本清单失真。
4. **写前必预览（人工确认卡点）**：所有写操作（`cycle create`、`cycle update`、`cycle assign`、`cycle transfer`）**必须先加 `--dry-run` 展示预览表/变更矩阵**，经用户明确确认后，再去掉 `--dry-run` 写入 Plane。
5. **批量关联限片防截断**：Plane `POST /cycle-issues/` 单次过大可能静默丢项，`plane_cli.py` 已强制每批最多 10 条提交。

---

## 四大标准执行场景

### 场景 1：查看现有周期 & 新建 / 规范化改造版本周期

```powershell
# 1. 先实时查看项目全部周期、状态与规范化情况
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle list "<项目标识，如 RX003>"

# 2. 新建版本周期（先 --dry-run 校验日期不重叠与命名规范，开周期默认不传 --theme）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle create "<项目标识>" `
  --version "v0.2.54" `
  --start "2026-11-25" `
  --end "2026-11-28" `
  --dry-run

# 2b. 若已有大周期占用当前日期窗口且严禁改动旧周期，追加 --no-plane-dates 创建无日期版本周期（标题仍严格规范，零冲突且永不锁死）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle create "<项目标识>" `
  --version "v0.2.54" `
  --start "2026-11-25" `
  --end "2026-11-26" `
  --no-plane-dates `
  --dry-run

# 3. 改造已有旧周期（缩短日期 + 重命名为规范格式）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle update "<项目标识>" "<旧周期名或关键词>" `
  --version "v0.2.53" `
  --start "2026-11-22" `
  --end "2026-11-24" `
  --dry-run
```

> 可提前创建连续不重叠的「即将到来的周期」（如 `v0.2.55`、`v0.3.0`），便于在场景 2 中直接做多版本桶的人工分拣。

---

### 场景 2：现有工作项人工批量周期分拣（Triage / Plan）

当用户需要对当前看板工作项（或某个大周期内的存量工作项）进行人工周期分类时，严格按 **“盘点分组 → 人工拍板 → 预览矩阵 → 批量执行”** 四步推进：

1. **拉取全量/指定范围工作项并分组呈报**：

```powershell
# 盘点项目全部工作项及其状态、模块、当前所属周期
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle items "<项目标识>" --all

# 或仅看未归属周期 / 指定状态列（如 待规划、待开始）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle items "<项目标识>" --status "待规划,待开始"
```

- 将拉取结果按 **状态列（已完成 / 进行中 / 不通过 / 待测试 / 待开始 / 待规划）** 分组，呈报精简编号清单，并给出初步分桶建议（例如建议把 `待规划` 移出周期、`已完成` 归入已发版周期、`进行中/不通过` 归入当前活跃周期）。

2. **接收用户的自然语言分类指令**：
   - 支持按编号指定（如 `RX003-132,133,107 进 v0.2.54`）、按状态整批（如 `待规划全部移出周期`）、按模块筛选及 `--exclude` 排除项。
3. **先 `--dry-run` 展示最终变更矩阵，确认后一键执行**：

```powershell
# 示例 A：按编号批量归入目标版本周期（自动从旧周期迁出）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle assign "<项目标识>" `
  --issues "RX003-132,133,107" `
  --to "v0.2.54" `
  --dry-run

# 示例 B：按状态+来源周期整批归类，并排除个别项
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle assign "<项目标识>" `
  --from-cycle "能猫平台面向C端用户上线" `
  --status "待测试,测试中" `
  --exclude "RX003-130,131" `
  --to "v0.2.54" `
  --dry-run

# 示例 C：将“待规划”工作项批量移出周期（回到无周期池）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle assign "<项目标识>" `
  --status "待规划" `
  --clear `
  --dry-run
```

---

### 场景 3：查看某版本周期完成的工作项（& 草拟更新日志）

每次版本更新或复盘时，一键查看该版本周期实际完成了哪些工作项：

```powershell
# 查看指定版本号周期内所有已完成工作项（按模块与标签清晰展示）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle items "<项目标识>" "v0.2.54" --completed-only

# 查看该周期全量进度（含未完成项核对）
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle items "<项目标识>" "v0.2.54"
```

- 若当前工作区存在 `CHANGELOG.md`（如客户端项目），可顺带根据该周期 `Completed` 工作项自动提炼符合项目 `AGENTS.md` 规范的更新日志草稿供用户审阅。

---

### 场景 4：发版收口与未完成项结转

每次版本正式发布后执行收口闭环（均需先 `--dry-run` 确认）：

1. **对齐实际发版日期 & 决定可选主题**（有大亮点补 `--theme "<亮点>"`，零散维护可留白或传 `稳定性修复` / `体验优化`）：

```powershell
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle update "<项目标识>" "v0.2.54" `
  --end "2026-11-27" `
  --theme "稳定性修复" `
  --dry-run
```

2. **将残留未完成项结转到下一个版本周期**（默认跳过 `待规划`，避免 Backlog 滚雪球；如确需连同待规划结转可追加 `--include-backlog`）：

```powershell
python "$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py" cycle transfer "<项目标识>" "v0.2.54" "v0.2.55" --dry-run
```

3. **输出最终干净的版本交付摘要**：列出留在该已归档版本周期中的 `Completed` 总数与核心清单，以及已结转至下一版本的事项数量。
