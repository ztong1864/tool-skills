---
name: oasis-reset-location
description: 在 Oasis 中执行位置重置。当用户明确要求“重置位置、重置库位、执行 reset-location、把 location 状态恢复”这类动作时调用本技能；它会直接调用 `/api/storage/location/reset-location`，不负责查询空位、不负责入库，也不负责保存实验步骤。
when: 当目标是执行位置重置本身时调用；如果用户还在查库位、查物料、查预分样结果或做实验步骤保存，不要误用本技能。
---
# 执行位置重置

## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.reset_locations",
                 arguments={"confirm": true}, wait_seconds=60)
```

这是写操作：必须先得到用户对这一步的明确同意，才在 `arguments` 里写 `"confirm": true`；没有同意不要调用，也不要把 `confirm` 设成 true 去试。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。失败、状态 `unknown` 或超时之后**不要重新提交**：先用查询类的能力核对平台上的实际状态，再问用户；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

## 请求说明

- 平台接口：`POST /api/storage/location/reset-location`（由工具发出）
- 当前技能不要求额外业务参数，只要 `confirm`

## 使用提醒

- 本技能会直接执行位置重置动作。
- 不要把它误当成查询接口或入库接口。
- 如果用户只是想确认某个库位状态，先用查询类技能，不要直接重置。
---

## 新建实验前置规则补充

- 本技能除了用于用户显式要求“重置位置”外，还是所有新建实验流程的强制前置步骤。
- 只要接下来要走“新建实验”链路，就应先执行本技能，再去 `oasis-order-code`。
- 这个规则对同一段对话里的重复新建同样生效；每新建一个新的实验，都要重新执行一次本技能。
