---
name: oasis-order-progess
description: 在 Oasis 中覆盖保存当前实验流程或步骤状态。它适合“用完整最新状态重写当前实验进度”的场景；这是覆盖更新，不是追加更新，所以只有在你确定要用当前内容整体替换已有步骤时才调用。若只是入库后顺手同步到某一步，优先考虑更轻量的 only-step 技能。
when: 当用户明确要求保存或覆盖更新当前实验步骤，且你持有完整、应被视为最新真值的步骤数据时调用；不要把它当成追加写入接口使用。
---
# 保存实验步骤（覆盖更新）

注意：**这个接口是覆盖更新，会重写整个实验流程，必须谨慎使用。**

## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
# 新建实验（commonly_order_id 不传）；步骤参数从 file 读，不要自己抄
submit_execution(device_id="oasis", capability_id="oasis.save_order_progress",
                 file="<步骤树文件的绝对路径>",
                 arguments={"order_code": "BSO2026041500001",
                            "order_name": "AI测试2",
                            "workflow_id": "3a1e2d7a-6587-4baf-af10-1f20a3ab5885",
                            "workflow_name": "展示20251214-细胞板从固定堆栈",
                            "confirm": true}, wait_seconds=60)

# 更新已有实验：多传 commonly_order_id
submit_execution(device_id="oasis", capability_id="oasis.save_order_progress",
                 file="<步骤树文件的绝对路径>",
                 arguments={"order_code": "BSO2026041500001", "order_name": "AI测试2",
                            "workflow_id": "3a1e2d7a-...", "workflow_name": "展示20251214",
                            "commonly_order_id": "3a207e5b-03c2-5f96-744f-5a21d054fb1f",
                            "confirm": true}, wait_seconds=60)
```

**步骤参数一律通过 `file` 交给工具读**（工具把它转成平台要的 JSON 字符串），不要把整棵步骤树抄进 `arguments`，也不要自己拼 `parameters`。`file` 必须在这次对话的工作区或用户上传的文件夹里，可以是下面两种之一：

- **不改参数**：`oasis-sub-workflow` 调用 `get_sub_workflow` 时带 `save=true`，返回里的 `saved_to` 就是那份回答文件，直接把它交给 `file`；工具自己从里面取出步骤树（`data.result.response.data`）。
- **要改 `Editable` 参数**：先用一小段 Python 把步骤树从那份回答文件里取出来，只改要改的值，写成一个新的 JSON 文件（只含步骤树本身，顶层是 stepId 到步骤数组），再把这个文件交给 `file`：

  ```bash
  python3 - <<'PY'
  import json
  answer = json.load(open("<saved_to>", encoding="utf-8"))
  tree = answer["data"]["result"]["response"]["data"]      # stepId -> 步骤数组
  # 只改 type 为 Editable 的参数的 value（按 stepId、key 定位），其余原样保留；字段名的大小写按实际返回，例如：
  # for step in tree["<stepId>"]:
  #     for item in step["parameterList"]:
  #         if item.get("Key") == "DelayTime":
  #             item["Value"] = "30"
  json.dump(tree, open("parameters.json", "w", encoding="utf-8"), ensure_ascii=False)
  PY
  ```

这是写操作：必须先得到用户对这一步的明确同意，才在 `arguments` 里写 `"confirm": true`；没有同意不要调用，也不要把 `confirm` 设成 true 去试。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。失败、状态 `unknown` 或超时之后**不要重新提交**：先用查询类的能力核对平台上的实际状态，再问用户；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。

**成功后务必保存返回的 `commonlyOrderId`（即 `data.result.response.data.id`），后续入库步骤必需。**

## 编辑工作流程前先参考结构化文档

如果用户要“编辑工作流程”“调整某个现有模板的参数”“按实验语义改流程”，不要直接盯着 `parameters` 改。先参考：

- `../oasis-ontology/references/workflow-docs/`
- `../oasis-ontology/references/Oasis-结构化MD实体规范.md`

推荐顺序：

1. 在结构化 MD 中确认目标流程每一步的实验语义、设备关系、物料条件和数据产物
2. 用 `oasis-sub-workflow`（`get_sub_workflow`，带 `save=true`）获取原始步骤参数
3. 只改需要变更的 `Editable` 参数
4. 用本技能整体覆盖保存

结构化 MD 里的 `Step / Condition / Instrument / Data / Relation` 是解释层，不是 Oasis API 请求体字段；不要把这些节点直接拼回 `parameters`。

## 别名提醒

- 工具参数 `workflow_id`（请求体里叫 `workflowId`）：这里虽然叫 `workflowId`，但**必须填写子工作流 ID**，也就是别处的 `subWorkflowId`
- 工具参数 `workflow_name`（请求体里叫 `workflowName`）：这里要填的是子工作流名称，不是父工作流名称
- 返回里的 `data.id`：这就是后续接口要用的 `commonlyOrderId`
- 同一个 ID 在别的接口中可能会改名叫 `associateId`（工具参数 `associate_id`）或 `order_id`

---

## 请求参数

| 工具参数 | 平台字段 | 必填 | 描述 |
|--------|------|------|------|
| `commonly_order_id` | commonlyOrderId | 新建时可不传，更新时必填 | 临时实验 ID |
| `concurrency_stamp` | concurrencyStamp | 否 | 新建时不传（工具发空字符串）；更新时用平台返回的值 |
| `current_step` | currentStep | 否 | 新建时不传（工具发 `2`） |
| `order_code` | orderCode | 是 | 实验编号 |
| `order_name` | orderName | 是 | 实验名称 |
| `file`（工具读成 `parameters`） | parameters | 是 | 步骤参数，工具把文件里的步骤树转成 JSON 字符串 |
| `step_material_records` | stepMaterialRecords | 否 | 物料记录 JSON 字符串；无物料时不传（工具发 `"{}"`）；更新已有实验要保留真实记录 |
| `workflow_id` | workflowId | 是 | **这里实际填写的是子工作流 ID**，也就是别处的 `subWorkflowId` |
| `workflow_name` | workflowName | 是 | 这里填写的是子工作流名称 |

## parameters 修改规则

步骤树来自 `oasis-sub-workflow`（`get_sub_workflow`）返回的 `data`。需要改实验流程参数时，按上面“要改 `Editable` 参数”的办法，在文件里改，再用 `file` 传入。

- 文件里应是原始 JSON 对象（顶层是 stepId），不要提前转成带转义的 JSON 字符串；工具会在请求体里自动序列化成 `parameters` 字符串。
- 只修改 `parameterList` 中 `type` 为 `"Editable"` 的参数，通常改它的 `value` 字段。
- 不要修改 `type` 为 `"Hidden"` 的参数，不要删除 `stepId`、步骤数组、`parameterList` 或其它原始字段。
- 如果只是调整流程参数，不要顺手改 `step_material_records`；物料记录仍按当前实验实际入库状态处理。
- 这是覆盖保存接口，传入的步骤树会被视为当前完整最新状态，而不是局部补丁。

## 保存前检查

在调用本技能前，至少确认下面几点：

- 目标 `workflow_id` 实际上传的是 `subWorkflowId`
- `workflow_name` 实际上传的是子工作流名称
- 文件里的步骤树仍然是原始 Oasis JSON 结构
- 被修改的字段确实来自 `Editable`
- 解释性结构化文档内容没有混入文件

## 返回说明

成功后 `data.result.response.data.id` 即为 `commonlyOrderId`（临时实验 ID）。在其它接口中，这个 ID 也可能叫 `associateId` 或 `order_id`。

```json
{
  "data": {
    "orderCode": "BSO2026041500001",
    "id": "3a207e5b-03c2-5f96-744f-5a21d054fb1f",
    "currentStep": 2
  },
  "code": 1
}
```
