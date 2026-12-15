# 设备提交说明

## 概述

这是化学实验流程的一部分，用于把协议 JSON 通过 `scp-xmartchem` 工具提交到设备并记录结果。

## 流程视图

先取得协议 JSON 文件的绝对路径，再用 `scp-xmartchem` 工具的 `submit_execution`（`xmartchem.create_task`，带 `file` 和 `confirm`）在设备上创建任务；任务创建后写提交记录（回执），流程结束，不启动执行。

## 常见输入

- 协议 JSON 文件：步骤数组、单个步骤对象，或含 `layout_list` 的任务对象

## 常见输出

- 任务创建结果（提交记录 / 设备任务回执 `submit.json`）

## 相关文件

- `SKILL.md`
- 工具：`tools/Device/XmartChem/.claude/tools/scp-xmartchem/`（说明在它的 `TOOL.md`）
