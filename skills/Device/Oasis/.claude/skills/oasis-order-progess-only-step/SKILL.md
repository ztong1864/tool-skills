---
name: oasis-order-progess-only-step
description: 在样品、试剂或耗材入库完成后，仅同步实验当前所处的步骤号。适合“入库结束，把实验推进到某一步”这类轻量更新；如果需要重写整条实验流程或完整步骤内容，不要用它，应改用覆盖保存的 oasis-order-progess。
when: 当用户只需要在入库后把实验步骤更新到指定 step，而不是整体覆盖实验流程时调用。
---
## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.save_order_step",
                 arguments={"order_code": "<orderCode>", "order_name": "实验名称", "step": 3,
                            "confirm": true}, wait_seconds=60)
```

这是写操作：必须先得到用户对这一步的明确同意，才在 `arguments` 里写 `"confirm": true`；没有同意不要调用，也不要把 `confirm` 设成 true 去试。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。失败、状态 `unknown` 或超时之后**不要重新提交**：先用查询类的能力核对平台上的实际状态，再问用户；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

## 请求参数

| 工具参数 | 类型 | 描述 |
|--------|------|------|
| `step` | int | 3/4/5，3 表示样品放置完成，4 表示试剂已放置完成，5 表示耗材已放置完成 |
| `order_code` | string | 实验编号（`orderCode`，不是 `commonlyOrderId`） |
| `order_name` | string | 实验名称 |

平台请求体里的 `materialParameter` 固定为 `null`，工具自己会带上。

## 返回说明

平台原始返回（在 `data.result.response` 里）：

```json
{
  "data": {"orderCode": "BSO2026041500001", "currentStep": 3},
  "code": 1
}
```
