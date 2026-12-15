---
name: oasis-empty-location-by-type
description: 为 Oasis 中的样品、试剂或耗材查询可用空库位。当用户要“分配库位、找空位、按物料类型找能放哪、入库前先找位置”时调用本技能；如果用户已经拿到了库位并要真正执行入库，不要停留在本技能，而应切换到入库技能。
when: 当目标是查询某类物料当前可用的空闲库位时调用；它只负责找位置，不负责实际入库，也不负责保存实验步骤。
---
# 获取空闲库位

## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
# 样品库位（material_type_mode=1）；耗材是 0，试剂是 2；数量用 loc_count，默认 1
submit_execution(device_id="oasis", capability_id="oasis.get_empty_locations",
                 arguments={"workflow_id": "<subWorkflowId>", "order_id": "<commonlyOrderId>",
                            "material_type_mode": 1, "loc_count": 1}, wait_seconds=60)
```

只读，不需要 `confirm`。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。`data.status` 不是 `succeeded` 时看 `data.error`，如实转述；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

**`material_type_mode` 枚举：`0`=耗材，`1`=样品，`2`=试剂**

成功后从返回中取出 `locationId` 和 `materialTypeId`，传给入库接口。

执行本技能后不要自动继续后续步骤，必须先做下面这件事：

- 先向用户汇报是否分配到了可用库位，以及拿到了哪些 `locationId` / `materialTypeId`
- 如果返回为空、数量不足，或缺少后续必需字段，立即停止，不要继续入库
- 只有在库位分配结果完整且用户确认继续后，才能进入入库步骤

## 别名提醒

- `workflow_id`：这里传的是子工作流 ID，也就是别处的 `subWorkflowId`，不是父工作流 ID
- `order_id`：这里传的是临时实验 ID，也就是 `commonlyOrderId`
- 返回里的 `locations[].id`：后续入库接口里通常叫 `locationId`
- 返回里的 `materialTypeId`：后续入库接口里同名继续使用
---

## 参数说明

| 工具参数 | 类型 | 描述 |
|------|------|------|
| `material_type_mode` | int | 0=耗材，1=样品，2=试剂 |
| `loc_count` | int | 需要分配的数量，默认 1 |
| `workflow_id` | guid | 子工作流 ID |
| `order_id` | guid | 临时实验 ID，也就是 `commonlyOrderId` |
| `material_type_id` | string | 可选，默认留空 |

## 返回说明

`data[]` 数组，每项包含：
- `materialTypeId` -> 传给入库接口
- `locations[].id` -> `locationId`，传给入库接口
- `locations[].code` -> 库位编号，例如 `2-10`
```json
{
  "data": [{
    "materialTypeId": "8fe77e43-...",
    "materialTypeName": "药板",
    "locations": [{"id": "3a47f06b-...", "code": "2-10"}]
  }],
  "code": 1
}
```
