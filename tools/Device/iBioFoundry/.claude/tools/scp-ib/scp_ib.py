"""scp-ib: the SCP-Lab IB (Momentum) tools, run in-process by the FounDryClaw backend.

All logic lives in tools/tool-service/scp_lab_bridge/bridge.py (shared by scp-xmartchem, scp-oasis and scp-ib), which
loads the vendored SCP-Lab runtime and the IB (Momentum) adapter and talks to the devices from this server. This file only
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

NOTES = "IB: the platform device is `ibiofoundry`. Importing or starting a Momentum process needs confirm=true after the user's explicit approval. Device state follows the shared Momentum work queue, not single instruments: all devices read that one queue, so a single get_device_state on `ibiofoundry` answers for every device; do not query the instruments one by one, and if it fails (the IB machine is unreachable, each try takes about a minute) tell the user once. This tool talks to the IB test machine named in its device config; the momentum-import-process and momentum-web-services skills use the B machine instead, so an import or start through this tool lands on the test machine: say which machine a step goes to before asking the user to confirm it."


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
    SERVER = _bridge().build_server("ib", "scp-ib", FOUNDRYCLAW_USER_ID, NOTES)
except Exception as exc:  # keep the tool visible and say what is wrong
    _reason = f"{type(exc).__name__}: {str(exc)[:300]}"

    @tool("list_devices", "Report why the SCP-Lab IB (Momentum) tools could not load.", {"type": "object", "properties": {}})
    async def _unavailable(args: dict) -> dict:
        return {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": {"code": "bridge_unavailable", "message": _reason}})}],
                "is_error": True}

    SERVER = create_sdk_mcp_server(name="scp-ib", tools=[_unavailable])
