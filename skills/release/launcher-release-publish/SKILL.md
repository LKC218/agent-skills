---
name: launcher-release-publish
description: >-
  智匠云 Launcher 桌面客户端全自动打包、加签、上传、激活上线与双端闭环发布流水线。
  支持正式服（stable 三段号）与测试服（test 四段小版本号 x.y.z-test.N.M / -Sub）完全隔离发布、
  Fail-Fast 编前预检、CHANGELOG 门禁、线上四重验收及联动 plane-work-item-closeout / plane-cycle-release 收口。
  当用户输入“发布最新安装包和更新日志文案”、“打包发布 Launcher”、“发布测试服版本”、“使用 -Sub 发测试热修”或请求发布新版本客户端时触发。
metadata:
  version: "1.0.0"
---

# 智匠云 Launcher 客户端自动化发布技能

本技能负责智匠云桌面客户端（Launcher）在正式服（`stable`）与测试服（`test`）双隔离通道下的全自动发布闭环，覆盖：**Plane 已完成项取数 → `CHANGELOG.md` 白话编审与人工确认 → Fail-Fast 编前预检 → Tauri NSIS 与独立安装器编译 → RSA-2048 加签 → FSS / WinSCP 上传 → Authority 预检导入/激活/最低版本同步 → 线上四重验收 → Plane 结单与周期流转**。

---

## 一、适用与不适用边界

- **仅在用户明确下达发版/打包上线指令时执行**：日常开发与界面验收统一使用本机 `vite build` + `vite preview`，严禁擅自打测试/正式包、传 CDN 或修改线上状态。
- **发布入口唯一**：必须复用仓库 `tools/auto-publish-launcher.ps1` 与 `tools/build/build-launcher-release.ps1`（及根目录 `.cmd` 入口），禁止另起第二套打包/加签流程。
- **双通道严格物理隔离**：
  - `test`（测试服）：构建产物输出至 `releases/launcher-test/`，提交目标 `https://test-api.propanda.cn`，仅读取未入库的 `.env.release.test.local`（`ZJY_TEST_AUTHORITY_*` + `FSS_DIRECTORY_*` 或 `ZJY_FTP_*`），绝不读取正式服凭据；
  - `stable`（正式服）：构建产物输出至 `releases/launcher/`，提交目标 `https://api.propanda.cn`，脚本默认拦截跨环境误发（除非显式 `-AllowCrossEnv`）。

---

## 二、发版前三大硬门禁（未过禁止打包）

### 门禁 1：Plane 数据口径唯一真源
- 必须先核对目标 Plane 周期内**真实处于「已完成（`completed`）」状态**的工作项（通过 `plane-cycle-release` 技能调用 `plane_cli.py cycle items <项目> "<周期>" --completed-only` 或 `cycle report`）；
- **已合入代码但 Plane 仍为 `待测试 / 测试中 / 进行中` 或已结转至下周期的工作项，严禁提前写入 `CHANGELOG.md`**（测试包可包含其代码供 QA 验证，但更新日志只记录当前周期已完成内容）。

### 门禁 2：`CHANGELOG.md` 编写与格式红线
1. **标题与日期**：
   - 正式版（`stable`）：必须包含标准日期，如 `## 0.2.55 - 2026-12-12`；
   - 测试版（`-test.`）：**允许省略标题日期**（如 `## 0.2.54-test.7.0`），客户端更新日志弹窗会自动隐藏日期标签，若填写日期仍须为 `YYYY-MM-DD`。
2. **正文口径**：
   - 同类项合并为 **2–5 条**单行要点，每条 **≤ 42 字**，禁止 `【小标题】` 前缀，**更新在前、问题修复在后**，末尾保留 `发布公司：GZRX`；
   - 面向终端用户用大白话编写，**严禁**出现 `UI`/`API`/`SVG`/`OCR`/`IPC`/`SQLite`/`WebView`/`Mock`、微岛、瓷砖、浮章、安装态、吸顶态、一级入口、健康检查、接口暴露、模拟支付、价格归属、组件重构等研发/设计黑话；
   - 安全/风控加固项不得暴露内部漏洞细节，统一转译为「保障账号与交易安全」等通俗表述；无终端用户感知的纯工程运维项可省略。

### 门禁 3：人工展示确认与编前自检
- 写入 `CHANGELOG.md` 后，**必须先向用户展示最终更新日志全文（以及拟设置的 `-MinimumVersion`、Plane 周期联动计划）并获得明确确认**，才能运行发布脚本；
- 发布脚本内部已接入编前校验：会自动验证 `CHANGELOG.md` 顶部版本号与目标 `$Version` 一致，并在同步 4 处版本号（`apps/desktop/package.json`、`apps/desktop/src-tauri/Cargo.toml`、`apps/desktop/src-tauri/Cargo.lock`、`CHANGELOG.md`）后自动执行 `pnpm run check:rules`（测试通道额外执行 `check:test-build`）。

---

## 三、版本号与强制兼容策略

| 通道 | 允许格式 | 自动递增逻辑 | 严禁红线 |
| --- | --- | --- | --- |
| `test` | 四段周期+小号 `x.y.z-test.N.M`（兼容旧三段 `-test.N`） | **默认**：推进下一周期首包 `x.y.z-test.(N+1).0`<br>**加 `-Sub`**：同周期内连续热修 `x.y.z-test.N.(M+1)` | 禁止前导零（`.01`/`.00`）；禁止 `-Sub` 与 `-Version` 同传；禁止先发 `.7.1` 后发 `.7` |
| `stable` | 纯三段语义号 `x.y.z` | 末位 patch `+1` | 禁止带 `-test`/`-beta` 后缀；禁止传 `-Sub` |
| `beta` | `x.y.z` 或 `x.y.z-beta.N` | 末位 patch `+1`（显式 `-Version` 指定预发布号） | 禁止传 `-Sub`；数字段禁止前导零 |

- **最低兼容版本（`-MinimumVersion` / `-Mandatory`）**：脚本默认 `$Mandatory = $true`（未指定 `-MinimumVersion` 时自动以当前 `$Version` 作为服务端最低兼容版本并同步至 `/api/admin/v2/launcher/minimum-version`）；若仅允许推荐更新而不阻断旧测试端，需显式下调 `-MinimumVersion` 或传 `-Mandatory:$false`。

---

## 四、自动化执行工作流

### 1. 常用发布命令（非交互推荐用法）

```powershell
# 1) 测试服 · 默认推进下一测试周期首包 (如 0.2.54-test.7.x -> 0.2.54-test.8.0)
pwsh -NoProfile -ExecutionPolicy Bypass -File "tools\auto-publish-launcher.ps1" -Channel test

# 2) 测试服 · 同周期内连续发布热修/再测子版本 (如 0.2.54-test.7.0 -> 0.2.54-test.7.1)
pwsh -NoProfile -ExecutionPolicy Bypass -File "tools\auto-publish-launcher.ps1" -Channel test -Sub

# 3) 测试服 · 显式指定版本与最低兼容版本（跨基线或首包启用四段时使用）
pwsh -NoProfile -ExecutionPolicy Bypass -File "tools\auto-publish-launcher.ps1" `
  -Channel test -Version "0.2.54-test.7.0" -MinimumVersion "0.2.54-test.7.0"

# 4) 正式服（默认同步 patch +1；也可显式传 -Version）
pwsh -NoProfile -ExecutionPolicy Bypass -File "tools\auto-publish-launcher.ps1" -Channel stable -Version "0.2.55"
```

### 2. Fail-Fast 预检与同版本旧产物保护参数
- 脚本在编译前先按顺序检查：**版本格式 → 私钥文件存在 → Authority 管理后台凭据（非 `-SkipActivate`） → 上传通道配置（`FSS_DIRECTORY_*` 优先，其次 `WinSCP + ZJY_FTP_PASSWORD`；非交互终端缺上传配置且未传 `-ManualUpload` 直接失败） → 本地同版本产物冲突 → `CHANGELOG.md` 顶部版本对齐 → 同步 4 处版本号 → `check:rules` / `check:test-build`**。
- **防呆处理同版本旧产物**：若本地 `releases/launcher[-test]/` 已存在同版本独立安装器或 CDN Setup 包，默认直接拦截阻断（防止静默复用未更新代码的半成品）：
  - 需要清理旧包彻底重编：追加 **`-CleanExisting`**；
  - 确需直接复签上传已编好的独立包：追加 **`-ReuseBuild`**；
  - 跳过编译，直接上传并激活已签名的就绪制品与清单：追加 **`-SkipBuild`**；
  - 特殊排查需要跳过规则校验：追加 **`-SkipChecks`**（正式发布慎用）。

---

## 五、发布后线上四重验收与 Plane 双闭环

发布脚本返回成功后，**必须执行以下线上四重核验**（禁止仅凭脚本退出码 0 宣布验收通过）：

1. **Manifest 接口核对**：请求 `GET <AuthorityUrl>/v1/launcher/manifest?platform=windows-x86_64&channel=<ch>`，确认返回 `version`、`mandatory`、`minimumVersion`、`size`、`sha256`、`artifactPath` 与本次签名清单一致；
2. **Bootstrap 最低版本核对**：请求 `GET <AuthorityUrl>/v1/bootstrap`，确认 `launcher.minimumVersions.<ch>` 已更新为目标最低版本；
3. **302 下载与文件真实完整性校验**：请求 `GET <AuthorityUrl>/v1/launcher/download?channel=<ch>` 拦截 `302 Location`，将真实 CDN 文件下载至系统临时目录（`%TEMP%`），核对实测字节数与 `SHA-256` 完全一致，随后立即删除临时安装包；
4. **通道隔离反向验证**：发布 `test` 时核对正式服 `https://api.propanda.cn/v1/launcher/manifest?platform=windows-x86_64&channel=stable` 与 `/v1/bootstrap` 保持原版本纹丝不动，且测试服 `channel=stable` 不含未授权制品。

**联动 Plane 收口**：
- 若本次包含待结单工作项（含发版工程单或本轮修复项），**先**按 `plane-work-item-closeout` 完成取证截图、目视自检与 `--mode done --check-criteria` 闭环（确保记入当前发布周期）；
- 再按 `plane-cycle-release` 场景 4 清理误挂 `待规划`、执行 `cycle transfer` 结转未完成项并回填源周期已完成顺延项；若用户要求立即结束当前活动周期并切换下一周期接力，严格按模式 B 执行 `--force-complete` 归档与新周期起算日切活。

---

## 六、交付汇报清单

向用户报告发布结果时，必须精简列出以下 5 项真实实测数据：
1. **已发布版本号、渠道及最低兼容版本**（含 `CHANGELOG.md` 最终采用条目）；
2. **安装包路径、实测字节大小 / MB 与 `SHA-256`**；
3. **线上四重验收实测结果**（Manifest、Bootstrap、302 CDN 下载比对与非目标通道隔离确认）；
4. **Plane 结单与周期流转状态**（如已联动执行）；
5. **工作区洁净与 Git 边界确认**（未擅自执行 `commit` / `push`，无临时截图/下载包残留）。
