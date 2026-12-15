---
name: oasis-workflow-category-label
description: 查询 Oasis 中可用的实验流程或工作流列表。当用户还处在“有哪些流程可选、先列出流程、按名称找流程、先选 workflow”阶段时调用本技能；确定了具体流程后，再继续查询子工作流、物料需求或后续执行动作。
when: 当需要先获取流程列表、查找某个实验流程的候选项或确定 workflow 身份时调用；不要把它用于读取单个步骤参数或执行实验动作。
---
# 获取实验流程列表

## 调用（scp-oasis 工具）

执行方式：调用 `scp-oasis` 工具的 `submit_execution`（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。Oasis 的账号、口令和接口地址都在工具那一侧；不要自己写脚本、用 curl 或 SSH 直接调 Oasis 接口。

```
submit_execution(device_id="oasis", capability_id="oasis.list_workflows", arguments={}, wait_seconds=60)
```

只读，不需要 `confirm`。看返回：`data.status` 是 `succeeded` 才算成功，平台的原始返回在 `data.result.response`，下文的 `data`、`code` 都指它里面的字段（`code` 为 1 表示业务成功）。`data.status` 不是 `succeeded` 时看 `data.error`，如实转述；`server_only` 表示这台机器不是 FounDryClaw 服务器，什么都没有发出。工作流列表可能很大：回答超过约 24 KB 时，返回里只有 `truncated`、`saved_to` 和开头一段预览，没有 `data.status`：读 `saved_to` 那个文件，里面的 `data.status` 和 `data.result.response` 才是完整的。

**重要输出字段**
- `workflowId`
- `subWorkflowId`

## 别名提醒

- `workflowId`：这里是父工作流 ID
- `subWorkflowId`：这里才是后续大多数执行类接口真正要用的子工作流 ID
- 后续如果进入 `oasis-order-progess`，请求体字段名虽然叫 `workflowId`，但应填这里的 `subWorkflowId`

---

## 返回结构

`data.items[].workflows[]` 每个工作流包含：
- `id` -> `workflowId`
- `name` -> 工作流名称
- `subWorkflows[].id` -> `subWorkflowId`，后续所有步骤使用这个 ID
- `subWorkflows[].name` -> 子工作流名称
