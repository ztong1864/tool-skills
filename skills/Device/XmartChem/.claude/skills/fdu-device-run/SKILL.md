---
name: fdu-device-run
description: 这是化学实验流程的一部分，用于通过 scp-xmartchem 工具把协议 JSON 提交给设备、在设备上创建任务并记录提交结果；任务创建后流程即结束，不启动执行，也不负责协议生成或字段修正。
---

# fdu-device-run

## 功能

通过 `scp-xmartchem` 工具把协议 JSON 提交到设备，在设备上创建任务（平台的 `AddTask`）。任务推送到设备后整个实验流程就结束了：本技能不启动执行，也不询问用户是否启动。

**执行方式：调用 `scp-xmartchem` 工具**（进程内 MCP 工具，只在 FounDryClaw 服务器上可用）。设备的账号和接口地址都在工具那一侧，本技能不需要也不会碰任何设备口令；不要自己写脚本、用 curl 或别的办法直接调设备接口。

## 强制执行顺序

1. 找到协议文件：`fdu-unit-orchestration-json` 生成的协议 JSON 的**绝对路径**（在 LabOntology 中是 mission 的 artifacts 目录下的文件）。文件必须在这次对话的工作区或用户上传的文件夹里；工具自己读文件，**不要把协议内容抄进工具参数里**（抄写会改动内容）。
2. 调用 `submit_execution`：

   ```
   submit_execution(
     device_id="xmartchem",
     capability_id="xmartchem.create_task",
     file="<协议 JSON 的绝对路径>",
     arguments={"task_name": "<任务名>", "confirm": true},
     wait_seconds=30)
   ```

   - `file` 可以是步骤数组（`fdu-unit-orchestration-json` 的输出）、单个步骤对象，或含 `layout_list` 的任务对象。
   - `task_name` 不填时用文件名；平台任务名会自动加唯一后缀，实际的任务名以返回里的为准。
   - 创建任务总会重写每一步的 `unit_id`（避免和历史任务重复），没有保留原 `unit_id` 的选项。
   - `confirm=true` 只在用户已经明确同意创建这个设备任务之后才设：在 LabOntology 中就是本步的批准（`resume --confirm`）已经记录之后。没有这个批准不要调用，也不要把 `confirm` 设成 true 去试。
3. 看返回：`ok` 为 true 且 `data.status` 是 `succeeded` 才算创建成功。平台新任务的 ID 在 `data.result.response.task_id`，实际任务名在 `data.result.response.task_name`，`data.result.response.started` 应为 false，平台自己的回答在 `data.result.response.response`。返回里不重复协议内容，只给步骤数。`data.status` 仍是 `running` 时用 `get_execution(run_id=...)` 取结果，不要再提交一次。
4. 写回执：把下面这份 JSON 写成提交记录。在 LabOntology 中写到 mission 的 artifacts 目录下的 `submit.json`，这份记录就是设备任务回执，`fdu-execution-monitoring` 用 `--submit-result-file` 读它的 `task_id`：

   ```json
   {
     "task_id": 494,
     "task_name": "<data.result.response.task_name>",
     "run_id": "<data.run_id>",
     "step_count": 12,
     "protocol_source": "<协议文件的路径>",
     "submitted_at": "<提交的时间>",
     "note": "The device task was created and not started; starting it is not part of this process."
   }
   ```

   `task_id`、`task_name`、`run_id` 照返回里的值写（上面的 494 和 12 只是示例的格式，不是要写的值）；`step_count` 是返回里 `request.arguments.protocol.steps` 的步骤数。
5. 把任务 ID、任务名和回执路径告诉用户，流程到此结束。

## 失败怎么办

- `server_only`：这台机器不是 FounDryClaw 服务器，工具不会向任何设备发请求。照实告诉用户，不要换别的办法提交。
- `invalid_file`、`file_not_allowed`、`invalid_arguments`：协议文件不在允许的文件夹里，或协议结构无效（缺 `layout_code`、`process_json` 等必填字段）。把工具给的原话告诉用户；本技能不修改协议，字段要改的话回到上游步骤去改。
- 状态是 `failed`：看 `data.error`，如实转述；没有创建任务。
- 状态是 `unknown`，或调用超时：**不要重新提交**，任务可能已经创建了。用 `submit_execution(device_id="xmartchem", capability_id="xmartchem.list_tasks", arguments={})`（只读，不需要 `confirm`）看平台的任务列表里有没有刚才那个任务名，把查到的情况告诉用户，由用户决定。
- 一次只创建一个任务；不得为了“再试一次”重复调用 `create_task`。

## 输入输出

- 输入：协议 JSON 文件（步骤数组、单个步骤对象，或含 `layout_list` 的任务对象）。
- 输出：提交记录（设备任务回执）`submit.json`，以及回复里的任务信息。

## 注意事项

- 不启动设备任务，也不问用户要不要启动；不要调用 `xmartchem.start_task`。用户问到启动时，说明启动不在本流程内，任务已在设备上等待现场处理。
- 协议结构无效或任务 ID 缺失时应直接失败，不要补字段、不要改协议再试。
- 需要保持协议输入与实际提交内容一致：只传文件路径，不改内容。
- 回复里不要写设备接口的地址、账号或口令。
