---
name: scp-ib
description: 通过 SCP-Lab 操作 iBioFoundry 的 Momentum 平台：查询设备状态，导入 Momentum 脚本，经用户确认后启动流程，列出并下载结果文件。只在 FounDryClaw 服务器上可用。
---

# scp-ib (local/in-process tool)

Operates the iBioFoundry Momentum platform through SCP-Lab: read device state, import a Momentum script, start a process after the user's go-ahead, and list or download result files. Runs in this backend's own process via `claude_agent_sdk.create_sdk_mcp_server()`, through the shared bridge
`tools/tool-service/scp_lab_bridge/bridge.py`; this folder only holds the loader (`scp_ib.py`, `backing.json`).

Tools (all take the platform's own device ids; `describe_device` lists them):
`list_devices`, `describe_device` (compact by default; `capability_id` gives one capability's full input_schema; `full` for everything when it fits),
`get_device_state`, `submit_execution` (a capability call, returns a `run_id`; `file`, `confirm`, `wait_seconds`, `idempotency_key`),
`get_execution` (status, result, error, completion evidence of a run you submitted).

Not offered: the kit's OT-2 simulation tools and `cancel_execution` (none of the three platforms supports cancellation: stop a run on the platform itself).

## Typical flow

1. `list_devices` (`ibiofoundry` plus one instance per instrument, e.g. `ibiofoundry-thermo-atc-pcr`); `describe_device` for `ibiofoundry` (6 capabilities).
2. Device state follows the shared Momentum work queue: empty means idle, non-empty busy, a failed query unavailable. It is not a single instrument's telemetry,
   and historic or finished entries can keep it busy. Check it before, during and after a run and compare with what is physically happening.
3. Import: `submit_execution(device_id="ibiofoundry", capability_id="momentum.import_process_file", file="<uploaded script .txt>", confirm=true)`
   (or `momentum.import_process` with `arguments.script_text`). This only imports into Momentum; check `status=completed`, `exit_code=0`.
   It needs Momentum running and the IB desktop unlocked.
4. Ask the user to confirm the actual process name, devices and consumables in Momentum. Only then `momentum.start_process` with `arguments.process_name` and `confirm=true`.
   `accepted` does not mean the experiment finished; the user may still have to confirm in Momentum.
5. Results: `momentum.list_result_files` and `momentum.download_result_file` (relative paths under the results root); the file is listed in `written_files`.
6. `momentum.get_skill_reference` returns the bundled operating notes (paged).

## Rules the tool keeps

- A write capability needs the user's explicit go-ahead for that specific operation before `confirm=true` is set (agent contract rule 2).
  The IB capabilities that change the platform (`momentum.import_process`, `momentum.import_process_file`, `momentum.start_process`) had no `confirm` in the kit (its terminal client asked instead), so `submit_execution` requires a top-level `confirm=true` for them.
- `accepted` / `running` is not `completed`; a platform status is the platform's report, not a physical check.
- After a failure, `unknown` or a timeout, do not resubmit: check the platform and ask the user. This tool keeps no busy lock of its own
  for these adapters; exclusion is the platform side's (the worker's device lock, IB's mcp.lock), so check `get_device_state` and the
  platform before starting something, and never start two runs on one device.
- `get_execution` only answers for runs the same user submitted in this server process; a run_id does not survive a backend restart.
- Files: `file` is the absolute path of something the user uploaded; the tool reads it itself, restricted to the user's uploads and workspace,
  so a model never retypes a script or a task. Downloads are saved under `workspace/<device>/<user>/scp_lab/ib/` and listed in `written_files`.
  An answer larger than ~24 KB is saved to `scp_lab/ib/responses/` and the result says where; `save=true` on `submit_execution` / `get_execution`
  does the same for a small answer too (path in `saved_to`), so a skill script can read the whole answer instead of the model copying it.

## Where it works

Only on the FounDryClaw server. The kit's "gateway" host is this server, so the adapter's SSH hop is replaced by local calls (`/home/vipuser/scp-ib/run-retry-api.sh` for the Momentum web API and `mcp.lock` (flock) for exclusive use; direct SSH over Tailscale to the IB machine).
On any other machine (a dev PC) every call returns `server_only` and nothing is sent to a device. Source: `tools/tool-service/scp_lab_bridge/`
(`bridge.py` shared logic, `vendor/` the SCP-Lab runtime and adapters copied from the SCP-Lab kit by `refresh_vendor.py`, `devices/` the
instance configs, `VENDOR_MANIFEST.json` what was copied). To update, run `refresh_vendor.py <kit root>` and re-run the checks.

## Credentials

Plain `KEY=value` lines in `tools/Device/iBioFoundry/.env` on the server, the tool's own env file. The skills' separate
`skills/Device/iBioFoundry/.env` is never read by this tool. Chats cannot read `.env` files. Keys: `IB_MOMENTUM_USERNAME`, `IB_MOMENTUM_PASSWORD`, `MOMENTUM_API_USERNAME`, `MOMENTUM_API_PASSWORD`.
`IB_MOMENTUM_*` is the SSH account of the IB test machine (host in the device config); it is not the `IB_MOMENTUM_SSH_*` pair in the skills' `.env`, which belongs to the B machine used by the momentum-import-process skill, `MOMENTUM_API_*` the Momentum web API account. The results root is the plain setting `IB_RESULTS_ROOT` in `scp_lab_bridge/settings.json`.

An administrator creates or edits that file by hand (`touch` it and `chmod 600` if it does not exist yet). One `KEY=value`
per line. A value containing spaces, ` #`, quotes or leading/trailing blanks goes in single quotes, e.g. `KEY='my pass #1'`
(a `'` inside is written `\'`); `${...}` is not expanded. The tool reads the file on every call, so a change needs no restart;
it reads only the keys above, never puts them in the environment, and names a missing one in its error (`get_device_state`
shows it as the availability message).
