---
name: oasis-work-flow-need-material-type-mode
description: 查询 Oasis 某个工作流或子工作流所需的物料类型。当用户要弄清楚“这个流程需要样品、试剂还是耗材，各自是否需要”时调用本技能；如果目标已经变成找具体库位或执行入库，就应该转去后续技能。
when: 当需要在执行前确认某个流程的物料需求类型时调用；它负责回答“需要什么物料”，不负责回答“放到哪里”或“怎么入库”。
---
## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.get_material_requirements",
                 arguments={"sub_workflow_id": "<subWorkflowId>"}, wait_seconds=60)
```

只读，不需要 `confirm`。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。`data.status` 不是 `succeeded` 时看 `data.error`，如实转述；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

## 别名提醒

- 工具参数 `sub_workflow_id` 就是 `subWorkflowId`
- 不是父工作流 `workflowId`

## 返回说明

平台原始返回（`data.result.response`）：

```json
{
  "code": 1,
  "message": "Ok",
  "data": "101",
  "error": null,
  "timestamp": 1775636268002
}
```

`data` 是一个三位字符串：
- 第 1 位表示样品是否需要
- 第 2 位表示试剂是否需要
- 第 3 位表示耗材是否需要

一般约定为：`1` 表示需要，`0` 表示不需要。

注意：这个三位字符串从左到右是样品、试剂、耗材；而查询空库位时的 `material_type_mode` 枚举是 0 耗材、1 样品、2 试剂，两者顺序不同，不要混淆。
