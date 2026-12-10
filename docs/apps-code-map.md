# 技能与共享脚本导航

完整技能清单见 [仓库首页](../README.md#技能清单)。技能文档与目录规范见 [技能编写规范](skill-spec.md)。

## Plane 工作流

| 维护内容 | 模块说明 | 代码入口 |
| --- | --- | --- |
| 工作项查重、创建、元数据与排期 | [工作项创建](../skills/workflow/plane-work-item-create/SKILL.md) | [共享 CLI](../skills/workflow/plane-work-item-exec/scripts/plane_cli.py) 的 `meta`、`search` 和 `create` |
| 收集箱、工作项读取与交付闭环 | [工作项执行](../skills/workflow/plane-work-item-exec/SKILL.md) | [共享 CLI](../skills/workflow/plane-work-item-exec/scripts/plane_cli.py) 的 `intake`、`fetch`、`advance`、`update` 和 `close` |
| 跨项目验收取证、补图与状态闭环 | [验收闭环流转](../skills/workflow/plane-work-item-closeout/SKILL.md) | [Unity 截图脚本](../skills/workflow/plane-work-item-closeout/scripts/capture_unity_shot.py) 与 [共享 CLI](../skills/workflow/plane-work-item-exec/scripts/plane_cli.py) 的 `close`、`attach` |
| 版本周期命名、分拣与结转 | [版本周期管理](../skills/workflow/plane-cycle-release/SKILL.md) | [共享 CLI](../skills/workflow/plane-work-item-exec/scripts/plane_cli.py) 的 `cycle` |
| Plane 连接方式与示例 | [工作项执行](../skills/workflow/plane-work-item-exec/SKILL.md) | [配置示例](../skills/workflow/plane-work-item-exec/resources/plane-api.example.json) |
