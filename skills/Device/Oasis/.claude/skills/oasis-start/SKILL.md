---
name: oasis-start
description: 在 Oasis 中真正启动实验执行。这个技能会触发真实实验或仪器运行，只能在用户已经明确授权“开始执行、现在启动、确认开跑”之后调用；如果用户只是查询信息、准备参数、分配库位、入库或保存步骤，绝不能提前调用它。
when: 仅在用户对启动实验给出明确确认后调用；任何含糊表达、推测意图或准备阶段都不能使用本技能。
---
## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.start_experiment",
                 arguments={"material_ids": ["<holdMId1>", "<holdMId2>"], "confirm": true}, wait_seconds=60)
```

这会触发真实实验或仪器运行。必须先得到用户明确说“开始执行、现在启动、确认开跑”，才能在 `arguments` 里写 `"confirm": true`；任何含糊的表达、推测的意图，或者还在准备、查询、分配库位、入库、保存步骤的阶段，都不能调用，也不要把 `confirm` 设成 true 去试。

**平台受理启动请求之后，工具返回的 `data.status` 是 `unknown`，这是正常的，不是失败**：它的意思是“平台接受了命令，实验是否真的在跑要另外核实”，不能当成已经完成，也不能当成失败而重新提交。**不要重新提交**；用 `get_platform_task(device_id="<仪器的设备 ID，如 oasis-liquid-handler-a>", platform_task_id="<实验的订单 UUID，即 commonlyOrderId>")` 和 `get_device_state` 查看实际进展，查不到步骤列表也不代表实验已经结束。真的出错（`data.status` 为 `failed`，或 `ok` 为 false）时看 `data.error`，如实转述；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

## 别名提醒

- `material_ids`：这里要传的是样品/物料主 ID 列表
- 在预分样结果里，这个 ID 往往叫 `holdMId`
- 也可以把它理解成“当前要启动实验的 materialId 列表”

## 请求参数

| 工具参数 | 类型 | 描述 |
|--------|------|------|
| `material_ids` | guid[] | 物料 ID 列表，是 `oasis-pre-distribute-sample` 技能返回的 `holdMId` |
| `confirm` | true | 只在用户明确授权启动之后写 true |

## 返回说明

平台原始返回（在 `data.result.response` 里，工具给出的 `data.status` 见上面的说明）：

```json
{"data": null, "code": 1, "message": "成功", "timestamp": 1775638291766}
```
