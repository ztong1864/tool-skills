# scp_lab_bridge

Shared code behind the three SCP-Lab device tools: `tools/Device/XmartChem/.claude/tools/scp-xmartchem`,
`tools/Device/Oasis/.claude/tools/scp-oasis` and `tools/Device/iBioFoundry/.claude/tools/scp-ib`. Not a tool itself
(no TOOL.md), so it is never offered to users. See each tool's TOOL.md for what the model sees.

| File | What it is |
| --- | --- |
| `bridge.py` | Loads the vendored runtime and adapters, swaps the kit's SSH-gateway hop for local calls on the server, reads device passwords from the tool's own `.env` (`tools/Device/<Name>/.env`), keeps each user's downloads in their workspace, records run ownership, builds the MCP server. |
| `vendor/` | Six core modules of SCP-Lab (`scp_lab/`) and the three adapter packages, **copied unmodified** from the SCP-Lab kit. |
| `devices/<xmartchem|oasis|ib>/` | The kit's `lab-devices/*.json` instance configs without `connection.gateway_host/gateway_port/gateway_username` (the tools never use the kit's gateway, and those fields name the server's public SSH endpoint); private network addresses and pinned host keys stay, no passwords. |
| `settings.json` | Plain settings the adapters read (`IB_RESULTS_ROOT`). |
| `VENDOR_MANIFEST.json` | What was copied and its SHA-256 (of the LF text, so it holds on any checkout). Source: SCP-Lab kit, scp-lab 0.1.0, 83 files. |
| `refresh_vendor.py` | `python refresh_vendor.py <kit root>` re-copies `vendor/`, `devices/` and the manifest. |

## Updating

1. Change the adapters in the kit (`scp-lab/scp-lab/*-platform/`), keep its tests green.
2. `python tools/tool-service/scp_lab_bridge/refresh_vendor.py <kit root>`.
3. Run `301-group-agent-issue/test_kit/dev_checks/validate_scp_tools.py` in a venv with paramiko and claude-agent-sdk.
4. Never edit `vendor/` by hand: the bridge changes behaviour by replacing functions at runtime (`_patch_*` in `bridge.py`), so a
   vendored file always matches the kit. If an adapter starts calling a function the bridge replaces under a new name, the validator fails.

## Where it runs

Only on the FounDryClaw server (the worker folders `/home/vipuser/scp-xmartchem`, `scp-oasis`, `scp-ib` must exist); anywhere else
every call returns `server_only`. Passwords: plain `KEY=value` lines in the tool's own env file `tools/Device/<Name>/.env` (separate from the skills' `skills/Device/<Name>/.env`, which these tools never read)
(`ENV_KEYS` in `bridge.py` lists the keys; the file is created and edited by hand, `chmod 600`).
They are read on every call, only for those keys, and never put in the environment.

`tools/` is not under git in FounDryClaw_Web; the tracked copy is the `tool-skills` repo (public). `devices/` and `vendor/` carry internal
network addresses (Tailscale IPs, worker paths) but no secrets; do not copy them to a public repo without deciding that deliberately.
