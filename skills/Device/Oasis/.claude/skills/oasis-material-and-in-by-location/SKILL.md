---
name: oasis-material-and-in-by-location
description: 在 Oasis 中执行样品、试剂或耗材入库，并把指定物料放入指定库位。当用户已经明确了 order、物料和 location，目标是“正式入库/放入库位/提交入库结果”时调用本技能；如果还在查询空位或只是在同步步骤，不要误用它。
when: 当用户要把具体物料入到具体库位时调用；通常发生在已拿到空库位之后。不要把它用于查询库位，也不要把它用于仅保存实验步骤。
---
## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
# 工具参数里的 order_id 会在请求体里写入 associateId
submit_execution(device_id="oasis", capability_id="oasis.material_in",
                 arguments={"order_id": "<commonlyOrderId>",
                            "location_ids": ["<locationId1>", "<locationId2>"],
                            "material_type_id": "<materialTypeId>",
                            "confirm": true}, wait_seconds=60)
```

这是写操作：必须先得到用户对这一步的明确同意，才在 `arguments` 里写 `"confirm": true`；没有同意不要调用，也不要把 `confirm` 设成 true 去试。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。失败、状态 `unknown` 或超时之后**不要重新提交**：先用查询类的能力核对平台上的实际状态，再问用户；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。`data.result.response.data` 为 `true` 才表示平台登记入库成功；它不证明物料已经实际放到位置上。

## 别名提醒

- `order_id`：这里传的是临时实验 ID，也就是 `commonlyOrderId`
- `associateId`：请求体里实际写入的就是这个字段；工具参数里的 `order_id` 会映射到请求体里的 `associateId`
- `location_ids`：一个或多个库位 ID；这些 ID 一般来自空库位查询结果里的 `locations[].id`
- `material_type_id`：一般来自空库位查询结果里的 `materialTypeId`

注意：**请求体是数组格式；当前协议写法是在单个对象里传 `locationIds` 数组。**工具会按这个格式组装，你只需要给出上面三个参数。

```json
[
  {
    "associateId": "<commonlyOrderId>",
    "locationIds": ["<locationId1>", "<locationId2>"],
    "materialTypeId": "<materialTypeId>",
    "verifyLocs": null
  }
]
```

## 请求参数

| 字段名 | 类型 | 描述 |
|--------|------|------|
| associateId | guid | 临时实验 ID（`commonlyOrderId`），对应工具参数 `order_id` |
| locationIds | guid[] | 库位 ID 数组，对应工具参数 `location_ids` |
| materialTypeId | guid | 物料类型 ID，对应工具参数 `material_type_id` |
| verifyLocs | null | 固定传 `null`，工具自己会带上 |

## 返回示例

平台原始返回（在 `data.result.response` 里）：

```json
{"data": true, "code": 1, "message": "", "timestamp": 1775637122504}
```

`data=true` 表示入库成功。
