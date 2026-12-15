"""scp-xmartchem: the SCP-Lab XmartChem tools, run in-process by the FounDryClaw backend.

All logic lives in tools/tool-service/scp_lab_bridge/bridge.py (shared by scp-xmartchem, scp-oasis and scp-ib), which
loads the vendored SCP-Lab runtime and the XmartChem adapter and talks to the devices from this server. This file only
loads the bridge and builds the MCP server for the chat user: tool_backing_service sets FOUNDRYCLAW_USER_ID on this
module before it runs, once per chat session.

If the bridge cannot be loaded the tool still registers, with one tool that reports why, rather than disappearing.
"""
import importlib.util
import json
import sys
from pathlib import Path

from claude_agent_sdk import create_sdk_mcp_server, tool

FOUNDRYCLAW_USER_ID = globals().get("FOUNDRYCLAW_USER_ID")

NOTES = 'XmartChem: the manager device `xmartchem` holds the 23 capabilities (tasks, trays, chemicals, notices, fetch_report); the 13 `xmartchem-*` instances only report status. get_device_state on `xmartchem` returns the status of all 13 instruments (observation.values.devices): one call answers for every device.'


def _bridge():
    name = "foundryclaw_scp_lab_bridge"
    module = sys.modules.get(name)
    if module is None:
        try:
            from app.core.paths import TOOL_LIBRARY_ROOT
            root = Path(TOOL_LIBRARY_ROOT)
        except Exception:
            root = Path(__file__).resolve().parents[5]
        spec = importlib.util.spec_from_file_location(name, root / "tool-service" / "scp_lab_bridge" / "bridge.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return module


try:
    SERVER = _bridge().build_server("xmartchem", "scp-xmartchem", FOUNDRYCLAW_USER_ID, NOTES)
except Exception as exc:  # keep the tool visible and say what is wrong
    _reason = f"{type(exc).__name__}: {str(exc)[:300]}"

    @tool("list_devices", "Report why the SCP-Lab XmartChem tools could not load.", {"type": "object", "properties": {}})
    async def _unavailable(args: dict) -> dict:
        return {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": {"code": "bridge_unavailable", "message": _reason}})}],
                "is_error": True}

    SERVER = create_sdk_mcp_server(name="scp-xmartchem", tools=[_unavailable])
