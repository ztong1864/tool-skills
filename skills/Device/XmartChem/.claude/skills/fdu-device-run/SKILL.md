---
name: fdu-device-run
description: 这是化学实验流程的一部分，用于将协议 JSON 提交给设备 API、在设备上创建任务并记录提交结果；任务创建后流程即结束，不启动执行，也不负责协议生成或字段修正。
---

# fdu-device-run

## 功能

将协议 JSON 提交到设备 API，在设备上创建任务（`AddTask`）。任务推送到设备后整个实验流程就结束了：本技能不启动执行，也不询问用户是否启动。

## 强制执行顺序

1. 使用 `python scripts/run_protocol.py --protocol-file <协议 JSON> --output <回执文件>` 提交协议。在 LabOntology 中 `--output` 写 mission 的 artifacts 目录下的文件（例如 `<artifacts 目录>/submit.json`），这份提交记录就是设备任务回执；不带时写进本技能目录的 `output/`（所有用户共用）。
   设备接口的配置（`FDU_DEVICE_BASE_URL`、`FDU_DEVICE_USERNAME`、`FDU_DEVICE_PASSWORD`，可选 `FDU_DEVICE_TIMEOUT`）是服务器环境变量，由管理员配置；缺少时脚本报“设备接口没有配置”并列出缺少的项：照实告诉用户需要管理员处理，不要自己去找或填写这些值。
2. 优先接受 `--protocol-file` 或 `--protocol-json`。
3. 如两者都未提供，再按标准输入或默认回退路径读取。
4. 只调用 `AddTask` 创建任务；成功后把任务 ID、任务名和回执路径告诉用户，流程到此结束。

## 输入输出

- 输入：协议文件、内联 JSON、标准输入或默认回退协议文件。
- 输入既可以是单个 JSON 对象，也可以是 JSON 数组；单个对象会自动包装成列表。
- 输出：`--output` 指定的提交记录（不带时为 `output/submit_<timestamp>.json`），以及终端中的任务信息。
- 约束：默认会重写 `unit_id`，以避免重复冲突。
- 额外可选参数包括 `--output`、`--task-name`、`--base-url`、`--username`、`--password`、`--timeout` 和 `--keep-unit-ids`。

## 注意事项

- 不启动设备任务，也不问用户要不要启动；用户问到启动时，说明启动不在本流程内，任务已在设备上等待现场处理。
- 协议结构无效或任务 ID 缺失时应直接失败。
- 需要保持协议输入与实际提交内容一致。
