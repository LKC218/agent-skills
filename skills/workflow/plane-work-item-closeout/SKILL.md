---
name: plane-work-item-closeout
description: >-
  通用 Plane 工作项验收与闭环流转技能（跨项目适用：Unity/团结引擎、Web/前端、Electron、移动端及后端工程）。
  在开发自测完成提测或人工验收通过后，自动按当前项目类型抓取实时运行截图（引擎内 Game View/离屏相机、浏览器快照、模拟器截屏等），
  强制执行截图目视自检与仓库零污染清理，组装结构化交付说明文案，并一步完成 Plane 附图上传、图文评论、验收勾选、状态流转（待测试/已完成）与周期防漏收口。
  适用于“验收通过”“通过”“闭环 RX002-195”“提测并补充截图”“流转完成并附引擎内截图”“补充完成效果图”等场景。
metadata:
  version: "1.0.0"
---

# Plane 工作项通用闭环流转（取证截图 + 说明文案 + 状态闭环）

本技能适用于**任意业务代码仓库**，与 `plane-work-item-create`、`plane-work-item-exec`、`plane-cycle-release` 组成 Plane 全生命周期工具链，专职负责工作项的**提测交付、验收终结与补图闭环**。

## 核心规则（必须严格遵守）

1. **高效一步闭环原则（默认直达）**：
   - 当用户明确表示「通过」「验收通过」「闭环」「流转完成」「提测」「补充完成截图」时，直接执行完整闭环链路（取证 → 自检 → 清理 → 回写 Plane → 内嵌结果复核），无需反复打断确认；
   - 仅当工作项编号不明、关键运行环境未就绪无法取证、或需要用户决定业务归属（如多工作项/敏感发布动作）时才停下来提问。
2. **复用全局 Plane CLI，零业务仓污染**：
   - 所有 Plane API 操作统一复用全局脚本：
     `"$HOME/.gemini/config/skills/plane-work-item-exec/scripts/plane_cli.py"`（支持环境变量 `PLANE_CLI_PATH` 覆盖）。
   - 所有临时验证截图统一存放在系统临时目录 `%TEMP%\plane_closeout\<KEY>\`（macOS/Linux 为 `/tmp/plane_closeout/<KEY>/`），**严禁把验收截图或其 `.meta` 留在业务代码仓库中**。
3. **强制截图目视自检红线**：
   - 每一张拟上传到 Plane 的截图，在调用 `plane_cli.py` 前**必须先通过 `read_file` 目视检查**，确认画面清晰、无黑屏/白屏、无旧帧、目标 UI/3D 状态已正确呈现；发现废图必须重拍，绝不盲传。
4. **真实证据与失败显式阻断**：
   - 说明文案中的构建、测试、实机/界面核验数据必须来自真实执行结果；
   - 遇到 Plane 接口返回 `502`、网络超时或鉴权失败时，立即如实报告错误与当前进度，绝不伪造流转成功。

---

## 第一步：判定闭环模式与收集上下文

先确定**目标工作项编号**（如 `RX002-195`、`RX003-12`；上下文已有则直接沿用，没有则向用户询问）以及**闭环模式**：

| 用户意图 | 闭环模式 | CLI 子命令与效果 |
| --- | --- | --- |
| 「提测」「提交测试」「改好了请验收」 | `qa`（提测交付） | `close --mode qa`：附图 + 图文评论 + 流转 `待测试`（不覆盖完成日期） |
| 「通过」「验收通过」「闭环」「完成」「流转完成」 | `done`（终结闭环） | `close --mode done --check-criteria`：附图 + 图文评论 + 勾选 `[ ]→[x]` + 自动匹配 `completed` 状态组（`已完成`/`Done`）+ 记完成日期 |
| 工作项已流转，仅需「补充截图」「补效果图」 | `attach`（增量补图） | `attach <KEY> <img1> [img2...] --comment "..."`：上传附件并发表配图说明评论，不重复改状态 |

同步快速收集真实交付素材：
- 用 `git status --short` / `git diff --stat` 汇总本次涉及修改的文件清单（过滤无关未跟踪文件）；
- 汇总本轮已执行的编译、单测、Lint 或实机验证结果。

---

## 第二步：按项目类型自适应取证截图

根据当前工作区特征自动判断项目类型并选择对应取证方式；交互或双态改动优先截取**多张关键状态图**（如“默认态 + 成功/反馈态”或“修改后关键视角”）：

| 项目类型 | 自动识别信号 | 取证方式 | 关键防坑要点 |
| --- | --- | --- | --- |
| **Unity / 团结引擎** | 存在 `ProjectSettings/ProjectVersion.txt` 且本机 UnitySkills REST (`127.0.0.1:8090`) 在线 | 优先调用配套脚本 `scripts/capture_unity_shot.py`：<br>- **UI / 弹窗 / HUD / 综合画面**：`--mode game`（调 `scene_screenshot` 截 Game View 最终合成帧）<br>- **纯 3D 模型 / 高亮 / 空间结构**：`--mode camera --camera <名>`（离屏渲染，不受前景窗口遮挡） | ① 必须绕过本机代理（`--noproxy` / 空 `ProxyHandler`）；<br>② 禁用 `returnImage=true` 避免 EndOfFrame 同步读帧报错；<br>③ PlayMode 下若目标 UI 未展开，先通过场景交互或组件方法展开目标态再拍；<br>④ 拍完自动搬至 `%TEMP%\plane_closeout\<KEY>\` 并清理 `Assets/Screenshots/` 临时图与 `.meta`。 |
| **Web / 前端 / Electron 渲染页** | 存在 `package.json` 或可用浏览器预览工具（`preview_*`） | 若浏览器/预览已打开且请求涉及页面取证，使用 `preview_snapshot(save=true)` 或本地自动化截屏工具捕获关键页面/状态 | 截图复制到 `%TEMP%\plane_closeout\<KEY>\`，关闭临时打开的预览 Tab |
| **移动端（iOS / Android）** | 存在活跃模拟器或 `device_screenshot` 可用 | 调用 `device_screenshot` 截取关键页面 | 存至 `%TEMP%\plane_closeout\<KEY>\` |
| **桌面原生 / 无自动截屏通道** | 未探测到上述自动化截图接口 | 检查用户本轮对话是否已提供截图；若无且工作项属 UI/视觉类，先用文字完成闭环或提示用户补图（事后可用 `attach` 补传） | 不强行伪造截图 |
| **纯后端 / 脚本 / 配置 / 无界面任务** | `git diff` 不含任何 UI/视觉/场景改动 | **显式跳过截图**，改在交付文案中附上核心单测/构建/接口验证输出 | 说明跳过原因（纯逻辑/无界面变更） |

### Unity 通用截图脚本用法

脚本位于本技能同目录 `scripts/capture_unity_shot.py`（全自动处理代理绕过、异步落盘、尺寸校验与 `Assets/Screenshots` 清理）：

```powershell
$shot = "$HOME\.gemini\config\skills\plane-work-item-closeout\scripts\capture_unity_shot.py"

# 1) 截取当前 Game View 合成画面（含 UI Toolkit / Canvas + 3D）
python $shot --key RX002-195 --name decision_default --mode game --width 1920 --height 1080

# 2) 截取指定 Camera 离屏画面（适合纯 3D 模型/高亮，不受窗口焦点遮挡）
python $shot --key RX002-195 --name model_highlight --mode camera --camera "Main Camera"
```

脚本输出 JSON 中的 `savedPath` 即 `%TEMP%\plane_closeout\<KEY>\<name>.png`，直接交给下一步自检与上传。

---

## 第三步：目视自检截图

对每一张生成或待上传的截图执行 `read_file`：
1. 确认图像完整清晰、分辨率正常、无渲染异常或黑屏；
2. 确认画面准确展示了本次工作项的核心改动状态（例如弹窗已打开、按钮/文字居中、高亮清晰）；
3. 若发现状态未切到位或取景偏斜，修正后重拍，确保只把高质量效果图写入 Plane。

---

## 第四步：组装 4 段式交付说明文案并回写 Plane

### 交付文案规范（简洁、信息密度高、跨角色可读）
- **`--summary`（改造与效果摘要）**：用 1~3 条短句写清**解决了什么 + 最终呈现效果**；若附带多张图，按序说明每张图对应状态（如 `图1 默认答题态：…；图2 答对成功态：…`）。
- **`--files`（改动文件清单）**：本次实际修改的核心文件相对路径（逗号分隔）。
- **`--test`（验证结果）**：构建/重导结果、具体单测类名与通过数、实机/界面核验结论。
- **`--notes`（可选边界说明）**：如有非本次引入的既有告警/测试遗留项、或需要人工知晓的注意事项，单独列出。

### 一键回写命令（复用全局 `plane_cli.py`）

```powershell
$cli = "$HOME\.gemini\config\skills\plane-work-item-exec\scripts\plane_cli.py"

# 场景 1：验收通过，终结闭环（自动匹配项目 completed 状态组：已完成 / Done）
python $cli close "<KEY>" `
  --mode done `
  --summary "<改造与效果摘要，对应每张截图状态>" `
  --files "<file1,file2,...>" `
  --test "<构建、单测与实机验证结果>" `
  --image "<截图1绝对路径>" `
  --image "<截图2绝对路径>" `
  --check-criteria

# 场景 2：开发自测完成，提交测试（自动匹配 待测试 状态，不改完成日期）
python $cli close "<KEY>" `
  --mode qa `
  --summary "<改造与效果摘要>" `
  --files "<file1,file2,...>" `
  --test "<构建、单测与自测结果>" `
  --image "<截图1绝对路径>"

# 场景 3：工作项已流转，仅补充完成截图与图文说明
python $cli attach "<KEY>" "<截图1绝对路径>" "<截图2绝对路径>" `
  --comment "<结合截图编号的清晰效果说明>"
```

> **提示**：
> - 若项目有多个 `completed` 状态导致未唯一匹配，再显式传 `--state "已完成"`；
> - 如需同步摘除流转标签（如 `需评审`）或补挂版本周期，可直接追加 `--remove-label "需评审"` 或 `--cycle "<周期名>"`；
> - 正文顶部若存在跨周期结转的「周期流转」引用块，`plane_cli.py close` 会自动保护并原地回填完成版本，严禁手工删除。

---

## 第五步：收口核查与汇报

闭环回写成功后，在回复中简洁交付 4 项内容：
1. **Plane 流转回执**：工作项可点击链接、状态变化（如 `待测试 → 已完成`）、验收勾选数量、`comment_id` 与日期记录；
2. **内嵌实机截图**：在对话中直接用绝对路径 Markdown 图片语法展示刚上传的截图，方便用户一眼复核；
3. **工作区洁净确认**：确认无临时截图/未预期脏场景残留；
4. **周期防漏提醒**：若 `plane_cli.py` 提示该工作项尚未归属任何版本周期，把当前活跃周期名称透出给用户，询问是否顺手补挂（`update <KEY> --cycle "<周期名>"`）。
