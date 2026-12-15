---
name: scp-xmartchem
description: 通过 SCP-Lab 操作 XmartChem 自动化合成平台：查询设备/任务/资源/通知，用上传的任务 JSON 创建任务，经用户确认后启动，并下载检测报告。只在 FounDryClaw 服务器上可用。
---

# scp-xmartchem (local/in-process tool)

Operates the XmartChem platform through SCP-Lab: read status, tasks, resources and notices, create a task from an uploaded protocol JSON, start it after the user's go-ahead, and fetch detection reports. Runs in this backend's own process via `claude_agent_sdk.create_sdk_mcp_server()`, through the shared bridge
`tools/tool-service/scp_lab_bridge/bridge.py`; this folder only holds the loader (`scp_xmartchem.py`, `backing.json`).

Tools (all take the platform's own device ids; `describe_device` lists them):
`list_devices`, `describe_device` (compact by default; `capability_id` gives one capability's full input_schema; `full` for everything when it fits),
`get_device_state`, `submit_execution` (a capability call, returns a `run_id`; `file`, `confirm`, `wait_seconds`, `idempotency_key`),
`get_execution` (status, result, error, completion evidence of a run you submitted), plus `get_platform_task`, `get_platform_inventory`, `get_platform_notices` (read-only platform queries).

Not offered: the kit's OT-2 simulation tools and `cancel_execution` (none of the three platforms supports cancellation: stop a run on the platform itself).

## Typical flow

1. `list_devices`, then `describe_device` for `xmartchem` (23 capabilities) and `capability_id` for the one you need.
2. Read-only first: `xmartchem.list_devices`, `list_tasks`, `get_resources`, `get_notices` through `submit_execution` (no `confirm`).
3. Create a task: `submit_execution(device_id="xmartchem", capability_id="xmartchem.create_task", file="<uploaded task JSON>", arguments={"confirm": true})`.
   The file is the protocol: a list of steps (what `fdu-unit-orchestration-json` writes), one step, or a task object with `layout_list` (its `task_template_id_list`, `is_audit_log`, `is_copy` are kept, other top-level keys dropped); `task_name` defaults to the file name and gets a unique suffix. Creating does not start anything. The new task's id is in `result.response.task_id` (the platform's own answer is in `result.response.response`); note it.
4. After the user approves starting: `xmartchem.start_task` with `task_id` and `confirm`. The request being accepted does not mean the experiment finished.
5. Follow it with `get_platform_task(device_id="xmartchem", platform_task_id="<task_id>")` and `get_device_state` on the instrument
   (`xmartchem-shaker`, `xmartchem-solid-dispenser`, `xmartchem-robot-arm`, ...).
6. Reports: `xmartchem.fetch_report` with `patterns` (e.g. `["A001_*.pdf"]`); the downloaded file is listed in `written_files`.

Device status codes: 0 available, 1 running, 2 unavailable; 3 open, 4 closed, 5 external, 6 home are position states and do not by themselves show the device is ready.
A status query can miss a short action, so not seeing 1 does not prove the device did not run.

## Rules the tool keeps

- A write capability needs the user's explicit go-ahead for that specific operation before `confirm=true` is set (agent contract rule 2).
  Every XmartChem write capability carries its own `confirm` argument (set only after the user's go-ahead).
- `accepted` / `running` is not `completed`; a platform status is the platform's report, not a physical check.
- After a failure, `unknown` or a timeout, do not resubmit: check the platform and ask the user. This tool keeps no busy lock of its own
  for these adapters; exclusion is the platform side's (the worker's device lock, IB's mcp.lock), so check `get_device_state` and the
  platform before starting something, and never start two runs on one device.
- `get_execution` only answers for runs the same user submitted in this server process; a run_id does not survive a backend restart.
- Files: `file` is the absolute path of something the user uploaded; the tool reads it itself, restricted to the user's uploads and workspace,
  so a model never retypes a script or a task. Downloads are saved under `workspace/<device>/<user>/scp_lab/xmartchem/` and listed in `written_files`.
  An answer larger than ~24 KB is saved to `scp_lab/xmartchem/responses/` and the result says where; `save=true` on `submit_execution` / `get_execution`
  does the same for a small answer too (path in `saved_to`), so a skill script can read the whole answer instead of the model copying it.

## Where it works

Only on the FounDryClaw server. The kit's "gateway" host is this server, so the adapter's SSH hop is replaced by local calls (`/home/vipuser/scp-xmartchem/run-api.sh`, the worker that already holds the device API login).
On any other machine (a dev PC) every call returns `server_only` and nothing is sent to a device. Source: `tools/tool-service/scp_lab_bridge/`
(`bridge.py` shared logic, `vendor/` the SCP-Lab runtime and adapters copied from the SCP-Lab kit by `refresh_vendor.py`, `devices/` the
instance configs, `VENDOR_MANIFEST.json` what was copied). To update, run `refresh_vendor.py <kit root>` and re-run the checks.

## Credentials

Plain `KEY=value` lines in `tools/Device/XmartChem/.env` on the server, the tool's own env file. The skills' separate
`skills/Device/XmartChem/.env` is never read by this tool. Chats cannot read `.env` files. Keys: `FDU_REPORT_SSH_PASSWORD`.
`FDU_REPORT_SSH_PASSWORD` is the SSH password of the report host and is only needed for `xmartchem.fetch_report`. The device API login (`FDU_DEVICE_*` and `FDU_FETCH_*` in the skills' `.env`, and the worker's own `private/env`) is not read by this tool; nothing else is needed.

An administrator creates or edits that file by hand (`touch` it and `chmod 600` if it does not exist yet). One `KEY=value`
per line. A value containing spaces, ` #`, quotes or leading/trailing blanks goes in single quotes, e.g. `KEY='my pass #1'`
(a `'` inside is written `\'`); `${...}` is not expanded. The tool reads the file on every call, so a change needs no restart;
it reads only the keys above, never puts them in the environment, and names a missing one in its error (`get_device_state`
shows it as the availability message).
