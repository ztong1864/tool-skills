---
name: scp-oasis
description: 通过 SCP-Lab 操作绿洲(Oasis)平台：查询工作流和设备状态，按步骤新建实验单、入库并（经用户确认后）启动实验，查询订单和下载高内涵结果文件。只在 FounDryClaw 服务器上可用。
---

# scp-oasis (local/in-process tool)

Operates the Oasis platform through SCP-Lab: list workflows and device state, build an order step by step, start it after the user's go-ahead, query orders and read or download high-content imaging results. Runs in this backend's own process via `claude_agent_sdk.create_sdk_mcp_server()`, through the shared bridge
`tools/tool-service/scp_lab_bridge/bridge.py`; this folder only holds the loader (`scp_oasis.py`, `backing.json`).

Tools (all take the platform's own device ids; `describe_device` lists them):
`list_devices`, `describe_device` (compact by default; `capability_id` gives one capability's full input_schema; `full` for everything when it fits),
`get_device_state`, `submit_execution` (a capability call, returns a `run_id`; `file`, `confirm`, `wait_seconds`, `idempotency_key`),
`get_execution` (status, result, error, completion evidence of a run you submitted), plus `get_platform_task` (read-only order query).

Not offered: the kit's OT-2 simulation tools and `cancel_execution` (none of the three platforms supports cancellation: stop a run on the platform itself).

## Typical flow

1. `list_devices`; `describe_device` for `oasis` (13 capabilities). `oasis.get_create_experiment_guide` returns the exact order of the steps.
2. Read-only: `oasis.list_workflows`, `get_sub_workflow`, `get_material_requirements`; `get_device_state` on `oasis-liquid-handler-a`,
   `oasis-high-content-imager-a`, `oasis-mobile-robot`, ...
3. Build the order (each step is a write with `confirm`): `reset_locations` -> `create_order_code` -> `save_order_progress` (its `parameters` come from `file`: the saved answer of `get_sub_workflow` called with `save=true`, or a step-tree JSON file you edited; never retyped) -> `get_empty_locations` (read)
   -> `material_in` -> `save_order_step` -> `get_assigned_samples` (read). A new experiment always starts from `reset_locations`; do not repeat it for the same experiment.
4. Only after the user explicitly approves starting: `oasis.start_experiment` with the `holdMId` list from `get_assigned_samples`.
5. Follow it with `get_platform_task(device_id=<instrument>, platform_task_id=<order UUID>)` (the order `id`, not the order code) and `get_device_state`.
   A missing or empty step list does not mean the experiment finished.
6. Results: on `oasis-high-content-imager-a`, `oasis.list_result_files`, `read_result_file`, `read_result_table`, `download_result_file` (relative paths).
   Being able to download a file does not prove the background processing finished.

## Rules the tool keeps

- A write capability needs the user's explicit go-ahead for that specific operation before `confirm=true` is set (agent contract rule 2).
  Every Oasis write capability carries its own `confirm` argument (set only after the user's go-ahead).
- `accepted` / `running` is not `completed`; a platform status is the platform's report, not a physical check.
- After a failure, `unknown` or a timeout, do not resubmit: check the platform and ask the user. This tool keeps no busy lock of its own
  for these adapters; exclusion is the platform side's (the worker's device lock, IB's mcp.lock), so check `get_device_state` and the
  platform before starting something, and never start two runs on one device.
- `get_execution` only answers for runs the same user submitted in this server process; a run_id does not survive a backend restart.
- Files: `file` is the absolute path of something the user uploaded or a file in the user's workspace (for `oasis.save_order_progress`, the step tree or the saved `get_sub_workflow` answer); the tool reads it itself, restricted to the user's uploads and workspace,
  so a model never retypes a script or a task. Downloads are saved under `workspace/<device>/<user>/scp_lab/oasis/` and listed in `written_files`.
  An answer larger than ~24 KB is saved to `scp_lab/oasis/responses/` and the result says where; `save=true` on `submit_execution` / `get_execution`
  does the same for a small answer too (path in `saved_to`), so a skill script can read the whole answer instead of the model copying it.

## Where it works

Only on the FounDryClaw server. The kit's "gateway" host is this server, so the adapter's SSH hop is replaced by local calls (direct SSH over Tailscale to the Oasis host and to the result-file host, using this server user's known_hosts for host keys).
On any other machine (a dev PC) every call returns `server_only` and nothing is sent to a device. Source: `tools/tool-service/scp_lab_bridge/`
(`bridge.py` shared logic, `vendor/` the SCP-Lab runtime and adapters copied from the SCP-Lab kit by `refresh_vendor.py`, `devices/` the
instance configs, `VENDOR_MANIFEST.json` what was copied). To update, run `refresh_vendor.py <kit root>` and re-run the checks.

## Credentials

Plain `KEY=value` lines in `tools/Device/Oasis/.env` on the server, the tool's own env file. The skills' separate
`skills/Device/Oasis/.env` is never read by this tool. Chats cannot read `.env` files. Keys: `OASIS_SSH_PASSWORD`, `OASIS_FILE_SSH_PASSWORD`.
`OASIS_SSH_PASSWORD` is the SSH password of the Oasis platform host; `OASIS_FILE_SSH_PASSWORD` the SSH password of the result-file host (only for result files).

An administrator creates or edits that file by hand (`touch` it and `chmod 600` if it does not exist yet). One `KEY=value`
per line. A value containing spaces, ` #`, quotes or leading/trailing blanks goes in single quotes, e.g. `KEY='my pass #1'`
(a `'` inside is written `\'`); `${...}` is not expanded. The tool reads the file on every call, so a change needs no restart;
it reads only the keys above, never puts them in the environment, and names a missing one in its error (`get_device_state`
shows it as the availability message).
