---
name: oasis-order-code
description: 在 Oasis 中新建实验并获取新的 orderCode。当用户要“新建实验、创建新的实验单、开始一条新的实验流程、获取实验编号”时调用本技能；如果实验已经存在，只是要查询流程、入库或保存进度，不要重复调用它，会覆盖掉先前创建完成的实验。
when: 当任务需要创建一个全新的实验记录并生成唯一 orderCode 时调用；已有 orderCode 的后续操作应使用其他 Oasis 子技能。
---
# 新建实验：获取实验编号

## 说明

通过 `scp-oasis` 工具获取一个唯一的新实验编号（orderCode），格式为 `BSO + 年月日 + 序号`，例如 `BSO2026041500001`。
**获取到的 `orderCode` 是后续所有步骤的必要参数，必须保存好。**

---

## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.create_order_code",
                 arguments={"confirm": true}, wait_seconds=60)
```

虽然平台接口本身是 GET，它会产生业务状态，所以按写操作处理。这是写操作：必须先得到用户对这一步的明确同意，才在 `arguments` 里写 `"confirm": true`；没有同意不要调用，也不要把 `confirm` 设成 true 去试。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。失败、状态 `unknown` 或超时之后**不要重新提交**：先用查询类的能力核对平台上的实际状态，再问用户；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

实验编号是平台原始返回里的 `data`（`data.result.response.data`），例如 `BSO2026041500001`。它是 `orderCode`，不是 `commonlyOrderId`，不要混淆。

---

## 返回参数

| 字段名 | 类型 | 描述 |
|--------|------|------|
| code | int | 1=成功，0=失败 |
| message | string | 失败时的错误信息 |
| data | string | 实验编号，例如 `BSO2026041500001` |
| timestamp | long | 时间戳 |

**平台原始返回示例**（在 `data.result.response` 里）
```json
{
  "code": 1,
  "message": "Ok",
  "data": "BSO2026041500001",
  "error": null,
  "timestamp": 1775635894878,
  "path": "/api/order/order/order-code"
}
```
---

## 强制前置规则补充

- 在调用本技能之前，必须先执行一次 `oasis-reset-location`。
- 这是“新建实验”的固定前置步骤，不是可选建议。
- 即使在同一段对话里刚刚新建过别的实验、刚刚做过一次位置重置，只要现在要再新建一个实验，也必须重新执行一次 `oasis-reset-location`。
- 如果还没做位置重置，不要直接获取 `orderCode`，应先切到 `oasis-reset-location`。
