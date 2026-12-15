---
name: oasis-pre-distribute-sample
description: 查询 Oasis 中某个临时实验已经分配好的样品信息。当用户已经拿到了 commonlyOrderId / associateId，想看“已分配样品是什么、对应哪个库位、样品 ID 是什么、预分样结果长什么样”时调用本技能；不要把它误当成入库接口或步骤保存接口。
when: 当目标是根据 associateId 查询预分样结果时调用；它只负责读取已分配样品，不负责执行入库、不负责保存步骤，也不负责启动实验。
---
# 获取已分配的样品

## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.get_assigned_samples",
                 arguments={"associate_id": "<commonlyOrderId>"}, wait_seconds=60)
```

只读，不需要 `confirm`。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。`data.status` 不是 `succeeded` 时看 `data.error`，如实转述；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

## 请求参数

| 工具参数 | 类型 | 描述 |
|--------|------|------|
| `associate_id` | string | 临时实验 ID，也就是 `commonlyOrderId` |

## 别名提醒

- `associate_id`：和别处的 `commonlyOrderId`、`order_id` 是同一个 ID
- 返回里的 `holdMId`：语义上就是当前已分配样品的主 `materialId`
- 后续如果要启动实验，通常要把这里的 `holdMId` 作为 `material_ids` 传给 `oasis-start`
- 要把药物名字和执行时真正要传的 `materialId` 对上：自己把返回体里出现的每个 `holdMId` 和对应的 `holdMName` 整理成 `{"materialId": "holdMName"}` 的对照表，核对后再用，不要凭名称猜 ID

## 返回说明

返回的是已分配样品所在库位及样品详情对象。重点字段包括：

- `id`：库位 ID
- `code`：库位编码
- `holdMId`：已分配样品 ID，与 `materialId` / `material_ids` 语义一致
- `holdMName`：已分配样品名称
- `holdMBarcode`：样品条码
- `holdMCode`：样品编码
- `holdMTypeId` / `holdMTypeName`：样品类型
- `material`：样品主对象详情
- `detail[]`：样品明细列表

```json
{
  "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "code": "2-10",
  "holdMId": "3a207e65-25d1-9fc7-9bdb-77c8202df2d9",
  "holdMName": "string",
  "holdMBarcode": "string",
  "holdMCode": "string",
  "holdMTypeId": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "holdMTypeName": "string",
  "material": {},
  "detail": []
}
```

对照表示例：

```json
{
  "3a207e65-25d1-9fc7-9bdb-77c8202df2d9": "Drug A",
  "4b207e65-25d1-9fc7-9bdb-77c8202df2da": "Drug B"
}
```

## 使用提醒

- 这里查的是“已经分配好的样品”，不是空库位。
- `holdMId` 很关键，后续如果要启动实验，通常要用到这个样品 ID 列表。
- `associate_id` 就是临时实验 ID，通常来自 `oasis-order-progess` 返回的 `data.id`。
