"""Shared SCP-Lab device runtime behind the FounDryClaw device tools scp-xmartchem, scp-oasis and scp-ib.

Each of those tool folders (tools/Device/<device>/.claude/tools/scp-*/) is a few lines that call build_server()
here. This module is imported once per backend process; the tool files are re-executed for every chat session.

What it does
  * Loads the vendored SCP-Lab runtime and the platform adapters (vendor/, copied from the SCP-Lab kit by
    refresh_vendor.py) and builds ONE runtime per platform (per event loop), so run records live in one place.
    The three adapters declare platform_managed_concurrency: the runtime keeps no local busy lock for them;
    exclusion is the platform side's job (the XmartChem worker's device.lock, IB's mcp.lock, Oasis's scheduler).
  * Runs the adapters from the FounDryClaw server itself. In the kit they reach the devices through an SSH
    "gateway" and that gateway is this server, so here the gateway hop is replaced by local calls: the worker
    scripts in /home/vipuser/scp-*/ for XmartChem and IB, direct SSH over Tailscale for Oasis and for the
    IB / report / result-file hosts. On any other machine (a dev PC) every call answers "server only".
  * Takes the device passwords from the tool's own .env, tools/Device/<Name>/.env (a separate file from the
    skills' skills/Device/<Name>/.env, which these tools never read; chats cannot read .env files), read fresh
    on every call and only for the keys listed in ENV_KEYS. They are never put into os.environ (the chat CLI
    inherits the backend's environment).
  * Keeps each user's downloads in their own workspace (workspace/<device>/<user>/scp_lab/<platform>/) and
    lists them in `written_files`, which the chat turns into download links.
  * Records which user submitted which run; get_execution refuses another user's run_id, and idempotency keys
    are namespaced per user so one user's key can never return another user's run.

Nothing here starts an experiment by itself: write capabilities keep the adapters' own `confirm` argument, and
the three IB write capabilities, which had no such argument (the terminal client asked instead), get a required
top-level `confirm` in submit_execution.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import importlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor"
DEVICES = HERE / "devices"
SERVER_HOME = Path("/home/vipuser")
TERMINAL = {"succeeded", "failed", "cancelled", "unknown"}
MAX_RESULT_BYTES = 24_000          # larger answers are saved to a file; Claude Code stores >~30 KB results aside
MAX_WAIT_SECONDS = 120
PLACEHOLDER_GATEWAY_PASSWORD = "local-transport"   # the adapters check it is set; the local transport never uses it
IB_CONFIRM_CAPABILITIES = {"momentum.import_process", "momentum.import_process_file", "momentum.start_process"}


@dataclass(frozen=True)
class Platform:
    key: str                    # xmartchem | oasis | ib
    folder: str                 # devices/<folder>
    scope: str                  # Device/<Name>: the tool library folder (tools/Device/<Name>/) whose .env holds this platform's passwords
    device_id: str              # the platform manager device
    package: str                # vendored adapter package
    marker: Path                # exists only on the FounDryClaw server
    worker: tuple[str, ...] | None = None   # command of the server-side worker script, if the platform has one


def build_platforms(home: Path) -> dict[str, Platform]:
    return {
        "xmartchem": Platform("xmartchem", "xmartchem", "Device/XmartChem", "xmartchem", "xmartchem_backend",
                              home / "scp-xmartchem", (str(home / "scp-xmartchem" / "run-api.sh"),)),
        "oasis": Platform("oasis", "oasis", "Device/Oasis", "oasis", "oasis_backend", home / "scp-oasis"),
        "ib": Platform("ib", "ib", "Device/iBioFoundry", "ibiofoundry", "ibiofoundry_backend",
                       home / "scp-ib", (str(home / "scp-ib" / "run-retry-api.sh"),)),
    }


PLATFORMS = build_platforms(SERVER_HOME)

# Keys the adapters ask for as settings, kept as plain KEY=value lines in tools/Device/<Name>/.env. These are the
# adapters' own setting names; nothing else in that file is ever returned. The XmartChem device API login
# (FDU_DEVICE_*, in the skills' .env, and the server-side worker's own private/env) is not used by these tools.
ENV_KEYS: dict[str, tuple[str, ...]] = {
    "xmartchem": ("FDU_REPORT_SSH_PASSWORD",),
    "oasis": ("OASIS_SSH_PASSWORD", "OASIS_FILE_SSH_PASSWORD"),
    "ib": ("IB_MOMENTUM_USERNAME", "IB_MOMENTUM_PASSWORD", "MOMENTUM_API_USERNAME", "MOMENTUM_API_PASSWORD"),
}

# Hooks the validator replaces; in the backend they stay None and the real backend modules are imported lazily.
env_file_provider: Callable[["Platform"], Path] | None = None
workspace_provider: Callable[[int], tuple[Path, Path]] | None = None   # user id -> (workspace, uploads)

_USER_ID: contextvars.ContextVar[int | None] = contextvars.ContextVar("scp_user_id", default=None)
_RUN_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar("scp_run_dir", default=None)
_RUNTIMES: dict[tuple[str, int], Any] = {}
_OWNERS: dict[tuple[str, str], int] = {}
_patched: set[str] = set()


def configure_server_home(home: Path) -> None:
    """For tests: point the worker locations somewhere else and forget every runtime."""
    global PLATFORMS
    PLATFORMS = build_platforms(Path(home))
    _RUNTIMES.clear()
    _OWNERS.clear()


class BridgeError(Exception):
    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def payload(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


# ── settings and credentials ──────────────────────────────────────────────────────────────

def _plain_settings() -> dict:
    path = HERE / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and not k.startswith("_")} if isinstance(data, dict) else {}


def env_file_for(platform: Platform) -> Path:
    if env_file_provider is not None:
        return env_file_provider(platform)
    from app.core.paths import TOOL_LIBRARY_ROOT
    return Path(TOOL_LIBRARY_ROOT) / platform.scope / ".env"


def _env_values(platform: Platform) -> dict[str, str]:
    """This platform's keys from the tool's .env, read fresh (an edit applies on the next call)."""
    try:
        from dotenv import dotenv_values
        raw = dotenv_values(env_file_for(platform), interpolate=False)   # no ${...} expansion inside passwords
    except Exception:
        return {}
    return {name: raw[name] for name in ENV_KEYS.get(platform.key, ()) if raw.get(name)}


def _setting_getter(platform: Platform) -> Callable[..., Any]:
    plain = _plain_settings()

    def get_setting(name, default=None):
        if name == "SCP_LAB_RUN_DIR":
            run_dir = _RUN_DIR.get()
            return str(run_dir) if run_dir else default
        if name == "SCP_LAB_GATEWAY_PASSWORD":
            return PLACEHOLDER_GATEWAY_PASSWORD
        if name in plain:
            return plain[name]
        if name in ENV_KEYS.get(platform.key, ()):
            return _env_values(platform).get(name, default)
        return default

    return get_setting


def missing_env_keys(platform_key: str) -> list[str]:
    """Keys this platform needs that are not set in its .env (names only)."""
    platform = PLATFORMS[platform_key]
    present = _env_values(platform)
    return [name for name in ENV_KEYS.get(platform_key, ()) if name not in present]


# ── local transports (the kit's gateway hop, done on this server) ─────────────────────────

def _worker_run(platform: Platform, payload: bytes, timeout: float) -> tuple[int, bytes, bytes]:
    result = subprocess.run(list(platform.worker), input=payload, capture_output=True, timeout=timeout)
    return result.returncode, result.stdout, result.stderr


def _known_hosts_file(host: str, port: int, timeout: float) -> str:
    """The pinned host key the server user already trusts for `host` (ssh-keygen -F), in a temp file."""
    lookup = host if port == 22 else f"[{host}]:{port}"
    found = subprocess.run(["ssh-keygen", "-F", lookup], capture_output=True, text=True, timeout=timeout)
    lines = [line for line in found.stdout.splitlines() if line and not line.startswith("#") and len(line.split()) >= 3]
    if not lines:
        raise ValueError(f"The host key of {host} is not in this server user's known_hosts; connect to it once from the server to trust it")
    handle, name = tempfile.mkstemp(prefix="scp-known-hosts-")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    return name


_XMARTCHEM_CALLS = threading.Lock()   # one worker call at a time from this process (the worker takes flock -n)
_LOCK_RETRIES = 4


def _patch_xmartchem(platform: Platform) -> None:
    from xmartchem_backend import report_fetch, result_files, transport

    def request(config, payload):
        sent = False
        timeout = config.get("timeout_seconds", 45)
        try:
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            sent = True
            for attempt in range(_LOCK_RETRIES):
                with _XMARTCHEM_CALLS:
                    code, out, err = _worker_run(platform, data, timeout)
                # flock -n failing (another process holds device.lock) exits 1 with no output at all and runs nothing,
                # so repeating the request is safe; any other failure is reported as it is.
                if code == 1 and not out and not err and attempt < _LOCK_RETRIES - 1:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                break
        except subprocess.TimeoutExpired as exc:
            raise transport.TransportError("Server worker did not answer in time", sent) from exc
        except OSError as exc:
            raise transport.TransportError(f"Server worker cannot be started: {type(exc).__name__}", sent) from exc
        if code:
            hint = " (another request still holds the device lock)" if code == 1 and not out and not err else ""
            raise transport.TransportError("Server worker exited unsuccessfully" + hint, sent)
        try:
            return json.loads(out)
        except ValueError as exc:
            raise transport.TransportError("Server worker returned invalid JSON", sent) from exc

    def download_report(connection, arguments):
        import paramiko

        config_path = Path(report_fetch.__file__).parent / "config" / "report-source.json"
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if "patterns" in arguments:
            config["patterns"] = arguments["patterns"]
        password = _setting_getter(platform)("FDU_REPORT_SSH_PASSWORD")
        if not password:
            raise report_fetch.ReportError("AUTH: FDU_REPORT_SSH_PASSWORD is not set in tools/Device/XmartChem/.env")
        run_dir = _RUN_DIR.get()
        if run_dir is None:
            raise report_fetch.ReportError("CONFIG: no user folder for the download")
        timeout = config.get("timeout", 30)
        port = config.get("port", 22)
        hosts = _known_hosts_file(config["host"], port, timeout)
        client = None
        try:
            config.update(password_env=None, password_file=None, known_hosts_file=hosts)
            report_fetch.validate_config(config)
            client = paramiko.SSHClient()
            client.load_host_keys(hosts)
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            client.connect(hostname=config["host"], port=port, username=config["username"], password=password,
                           timeout=timeout, banner_timeout=timeout, auth_timeout=timeout, look_for_keys=False, allow_agent=False)
            with client.open_sftp() as sftp:
                sftp.get_channel().settimeout(timeout)
                return report_fetch.fetch_report(sftp, config, run_dir / "xmartchem-reports")
        finally:
            if client is not None:
                client.close()
            Path(hosts).unlink(missing_ok=True)

    transport.request = request
    result_files.download_report = download_report


def _patch_oasis(platform: Platform) -> None:
    from oasis_backend import backend, package_config, result_files, transport

    getter = _setting_getter(platform)
    for module, name in ((package_config, "get_setting"), (backend, "get_package_setting"),
                         (transport, "get_package_setting"), (result_files, "get_package_setting")):
        setattr(module, name, getter)

    @contextlib.contextmanager
    def file_session(connection, options):
        import paramiko

        timeout = int(connection.get("timeout_seconds", 30))
        host, port = options["file_host"], int(options.get("file_port", 22))
        password = result_files.file_password()
        hosts = _known_hosts_file(host, port, timeout)
        target = sftp = None
        try:
            target = paramiko.SSHClient()
            target.load_host_keys(hosts)
            target.set_missing_host_key_policy(paramiko.RejectPolicy())
            target.connect(host, port=port, username=options["file_username"], password=password, timeout=timeout,
                           banner_timeout=timeout, auth_timeout=timeout, look_for_keys=False, allow_agent=False)
            sftp = target.open_sftp()
            sftp.get_channel().settimeout(timeout)
            yield sftp
        finally:
            if sftp is not None:
                sftp.close()
            if target is not None:
                target.close()
            Path(hosts).unlink(missing_ok=True)

    result_files.file_session = file_session


def _patch_ib(platform: Platform) -> None:
    from ibiofoundry_backend import backend, credentials, package_config, result_files, status_backend, transport

    getter = _setting_getter(platform)
    for module, name in ((package_config, "get_setting"), (credentials, "get_setting"), (credentials, "package_setting"),
                         (backend, "get_setting"), (status_backend, "get_setting"), (transport, "get_setting"),
                         (result_files, "get_package_setting")):
        setattr(module, name, getter)

    class LocalGateway:
        """Stands in for the paramiko gateway client; the work happens on this machine."""

    @contextlib.contextmanager
    def gateway(connection, *, acquire_lock=True):
        handle = None
        if acquire_lock:
            import fcntl  # the server is Linux; a dev PC never gets here (see server_available)

            lock_path = platform.marker / "private" / "mcp.lock"
            handle = open(lock_path, "a")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                raise RuntimeError("IB gateway is already in use or lock unavailable") from None
        try:
            yield LocalGateway()
        finally:
            if handle is not None:
                handle.close()   # closing the file releases the flock

    class Opener:
        def __init__(self, _gateway, host):
            self.host = host

        def request(self, url, method, body, headers, timeout):
            parsed = urlsplit(url)
            path = parsed.path + ("?" + parsed.query if parsed.query else "")
            message = {"host": self.host, "method": method, "path": path,
                       "body": base64.b64encode(body).decode("ascii") if body is not None else None,
                       "headers": headers, "timeout": timeout}
            code, out, err = _worker_run(platform, json.dumps(message).encode("utf-8"), 3 * timeout + 10)
            if code != 0:
                raise RuntimeError("Momentum gateway worker failed: " + err.decode("utf-8", errors="replace")[:300])
            response = json.loads(out)
            if "error" in response:
                raise RuntimeError("Momentum request failed: " + response["error"])
            return response["status"], base64.b64decode(response["body"]).decode("utf-8", errors="replace")

    def target_ssh(_gateway, connection, password):
        import paramiko

        host = connection["host"]
        target_key = connection.get("target_host_key")
        if not target_key:
            raise ValueError("A verified target_host_key must be configured for IB SSH")
        username = getter("IB_MOMENTUM_USERNAME", connection.get("username"))
        if not username:
            raise ValueError("IB_MOMENTUM_USERNAME is not configured")
        client = paramiko.SSHClient()
        client.get_host_keys().add(host, "ssh-ed25519", paramiko.Ed25519Key(data=base64.b64decode(target_key)))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            client.connect(host, username=username, password=password, timeout=15, banner_timeout=15, auth_timeout=15,
                           look_for_keys=False, allow_agent=False)
            return client
        except Exception:
            client.close()
            raise

    transport.gateway = gateway
    transport.GatewayOpener = Opener
    transport.target_ssh = target_ssh


_PATCHERS = {"xmartchem": _patch_xmartchem, "oasis": _patch_oasis, "ib": _patch_ib}


def _xmartchem_read_state(self):
    """The kit's check wants a gateway password in the environment; the local transport has no gateway."""
    from scp_lab.execution_models import BackendState

    if self._state_error:
        return BackendState(available=False, availability_message=self._state_error)
    return BackendState(available=True, observation=self._state_observation,
                        availability_message="Platform status has not been queried" if self._state_observation is None else None)


# ── runtimes ──────────────────────────────────────────────────────────────────────────────

def server_available(platform_key: str) -> bool:
    platform = PLATFORMS[platform_key]
    return platform.marker.is_dir() and (platform.worker is None or Path(platform.worker[-1]).exists())


def _load_adapters(platform: Platform) -> None:
    if str(VENDOR) not in sys.path:
        sys.path.insert(0, str(VENDOR))
    if platform.key not in _patched:
        _PATCHERS[platform.key](platform)
        _patched.add(platform.key)


def _runtime(platform: Platform):
    loop_id = id(asyncio.get_running_loop())
    existing = _RUNTIMES.get((platform.key, loop_id))
    if existing is not None:
        return existing
    _load_adapters(platform)
    from scp_lab.backend import DeviceBackend
    from scp_lab.device_config import load_device_configs
    from scp_lab.runtime import LocalExecutionRuntime

    backends = []
    for source, config in load_device_configs(DEVICES / platform.folder):
        if not config.enabled:
            continue
        if platform.key == "oasis":   # direct SSH to the Oasis host; the kit's default goes through the gateway
            config = config.model_copy(update={"connection": {**config.connection, "via_gateway": False}}, deep=True)
        module, function = config.backend.split(":")
        try:
            backend = getattr(importlib.import_module(module), function)(config.model_copy(deep=True))
            if not isinstance(backend, DeviceBackend) or backend.description.device_id != config.device_id:
                raise ValueError("backend does not match its instance configuration")
            if config.display_name is not None:
                backend.description = backend.description.model_copy(update={"display_name": config.display_name})
            if platform.key == "xmartchem" and hasattr(backend, "_state_error"):   # the manager; the 13 instruments read their own state
                backend.read_state = types.MethodType(_xmartchem_read_state, backend)
        except Exception as error:
            raise ValueError(f"Cannot load device {config.device_id!r} from {source}: {error}") from error
        backends.append(backend)
    runtime = LocalExecutionRuntime(backends)
    _RUNTIMES[(platform.key, loop_id)] = runtime
    return runtime


# ── per-user context and file rules ───────────────────────────────────────────────────────

def _workspace(user_id: int) -> tuple[Path, Path]:
    if workspace_provider is not None:
        return workspace_provider(user_id)
    from app.services.storage_paths import agent_workdir_for_user, files_dir_for_user
    return agent_workdir_for_user(user_id).resolve(), files_dir_for_user(user_id).resolve()


def _allowed_file(user_id: int, value: Any) -> Path:
    path = Path(str(value or "")).expanduser()
    if not str(value or "").strip() or not path.is_absolute():
        raise BridgeError("invalid_file", f"Give the absolute path of the uploaded file, not `{value}`.")
    path = path.resolve()
    roots = _workspace(user_id)
    if not any(path == root or root in path.parents for root in roots):
        raise BridgeError("file_not_allowed", f"{path} is outside the folders this chat can read: the user's uploads and workspace. "
                                              "Upload the file into the chat first.")
    if not path.is_file():
        raise BridgeError("file_not_found", f"{path} is not a file.")
    return path


def _run_dir(user_id: int, platform: Platform) -> Path:
    path = _workspace(user_id)[0] / "scp_lab" / platform.key
    path.mkdir(parents=True, exist_ok=True)
    return path


def _inside(path: Any, root: Path) -> str | None:
    try:
        resolved = Path(str(path)).resolve()
    except (OSError, ValueError):
        return None
    return str(resolved) if root.resolve() in resolved.parents and resolved.is_file() else None


# ── the calls behind the tools ────────────────────────────────────────────────────────────

def _ensure_owner(platform: Platform, user_id: int, run_id: str) -> None:
    if _OWNERS.get((platform.key, run_id)) != user_id:
        from scp_lab.execution_models import ProtocolError
        raise ProtocolError("unknown_run", "Run does not exist in this server process", run_id=run_id)


def _first_sentence(text: str, limit: int = 220) -> str:
    text = " ".join(str(text).split())
    cut = min([i for i in (text.find("。"), text.find(". ")) if i > 0] or [len(text)])
    return text[: min(cut + 1, limit)]


def _describe(runtime, device_id: str, capability_id: str | None, full: bool) -> dict:
    descriptor = runtime.describe_device(device_id)
    header = {k: v for k, v in descriptor.items() if k not in ("capabilities", "state_schema")}
    capabilities = descriptor.get("capabilities", [])
    if capability_id:
        for item in capabilities:
            if item["capability_id"] == capability_id:
                return {"device": header, "capability": item}
        raise BridgeError("unknown_capability", f"{device_id} has no capability {capability_id}",
                          available=[c["capability_id"] for c in capabilities])
    if full and len(json.dumps(descriptor, ensure_ascii=False).encode("utf-8")) <= MAX_RESULT_BYTES:
        return descriptor
    summary = [{"capability_id": c["capability_id"], "version": c.get("version"), "access_level": c.get("access_level"),
                "summary": _first_sentence(c.get("description", "")),
                "required_arguments": (c.get("input_schema") or {}).get("required", []),
                "needs_confirm": "confirm" in ((c.get("input_schema") or {}).get("properties") or {})} for c in capabilities]
    note = ("Compact view. Pass capability_id for one capability's full description and input_schema."
            + (" The full descriptor is larger than the tool result limit." if full else " Pass full=true for the whole descriptor when it fits."))
    return {**header, "capabilities": summary, "note": note}


TASK_ENVELOPE_KEYS = ("layout_list", "task_template_id_list", "is_audit_log", "is_copy")   # what AddTask accepts around the steps


def _protocol_from_file(name: str, content: Any) -> Any:
    """The protocol a task file stands for. Three shapes, all handed to the adapter, which checks the steps:
    a task object (its `layout_list` plus the optional envelope keys; any other top-level key is dropped),
    a list of steps (what fdu-unit-orchestration-json writes), or one step object."""
    if isinstance(content, dict) and "layout_list" in content:
        return {key: content[key] for key in TASK_ENVELOPE_KEYS if key in content}
    if isinstance(content, (dict, list)):
        return content
    raise BridgeError("invalid_file", f"{name} must hold a task object with layout_list, a list of steps or one step.")


def _read_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise BridgeError("invalid_file", f"{path.name} is not readable JSON: {type(exc).__name__}") from None


def _oasis_parameters(name: str, content: Any) -> str:
    """The `parameters` text of oasis.save_order_progress from a file: either the saved answer of get_sub_workflow (the step tree
    sits at data.result.response.data) or the step tree itself (stepId -> list of steps). The adapter wants it as a JSON string."""
    tree = content
    if isinstance(content, dict) and content.get("ok") is True and isinstance(content.get("data"), dict):
        response = (content["data"].get("result") or {}).get("response")
        tree = response.get("data") if isinstance(response, dict) else None
    if not isinstance(tree, dict) or not tree or not all(isinstance(steps, list) for steps in tree.values()):
        raise BridgeError("invalid_file", f"{name} must hold the step tree of get_sub_workflow (stepId -> list of steps), "
                                          "or the saved answer of that call.")
    return json.dumps(tree, ensure_ascii=False)


def _prepare_file_arguments(user_id: int, capability_id: str, arguments: dict, file: Any) -> dict:
    arguments = dict(arguments or {})
    if capability_id == "momentum.import_process_file":
        arguments["file_path"] = str(_allowed_file(user_id, file or arguments.get("file_path")))
        return arguments
    if file:
        if capability_id not in ("xmartchem.create_task", "xmartchem.update_task", "oasis.save_order_progress"):
            raise BridgeError("file_not_supported", "`file` is only used by momentum.import_process_file, xmartchem.create_task, "
                                                    "xmartchem.update_task and oasis.save_order_progress.")
        path = _allowed_file(user_id, file)
        content = _read_json_file(path)
        if capability_id == "oasis.save_order_progress":
            arguments["parameters"] = _oasis_parameters(path.name, content)
        else:
            arguments["protocol"] = _protocol_from_file(path.name, content)
            arguments.setdefault("task_name", path.stem)
    return arguments


async def _submit(platform: Platform, runtime, user_id: int, args: dict) -> dict:
    from scp_lab.execution_models import ExecutionRequest

    capability_id = str(args.get("capability_id") or "")
    if platform.key == "ib" and capability_id in IB_CONFIRM_CAPABILITIES and args.get("confirm") is not True:
        raise BridgeError("confirmation_required",
                          f"{capability_id} changes the IB platform. Describe what will be imported or started, wait for the "
                          "user's explicit approval of that operation, then call again with confirm=true.")
    arguments = _prepare_file_arguments(user_id, capability_id, args.get("arguments") or {}, args.get("file"))
    key = args.get("idempotency_key")
    if key is not None and not (isinstance(key, str) and 0 < len(key) <= 200):
        raise BridgeError("invalid_arguments", "idempotency_key must be a text of 1-200 characters")
    request = ExecutionRequest.model_validate({"device_id": args.get("device_id"), "capability_id": capability_id,
                                               "arguments": arguments, "idempotency_key": f"u{user_id}:{key}" if key else None})
    record = await runtime.submit(request)
    _OWNERS[(platform.key, record["run_id"])] = user_id
    wait = max(0, min(int(args.get("wait_seconds") or 0), MAX_WAIT_SECONDS))
    deadline = time.monotonic() + wait
    while record["status"] not in TERMINAL and time.monotonic() < deadline:
        await asyncio.sleep(1)
        record = runtime.get_execution(record["run_id"])
    return record


def _outline(protocol: Any) -> dict:
    """What stands in for a task protocol in an answer: how many steps, not the steps."""
    steps = protocol.get("layout_list") if isinstance(protocol, dict) else protocol
    return {"steps": len(steps) if isinstance(steps, list) else 1, "omitted": "the protocol is in the file that was submitted; not repeated here"}


def _slim_record(record: Any) -> Any:
    """The run record without its copies of a task protocol (the request, the effective arguments and the layout the worker
    echoes back): a real protocol is tens of kB, three copies push the answer over the size limit and bury `result`.
    The caller has the protocol file; the task id and name stay in `result.response`. Returns a new dict."""
    if not isinstance(record, dict):
        return record
    slim = dict(record)
    request = slim.get("request")
    if isinstance(request, dict) and isinstance(request.get("arguments"), dict) and "protocol" in request["arguments"]:
        slim["request"] = {**request, "arguments": {**request["arguments"], "protocol": _outline(request["arguments"]["protocol"])}}
    effective = slim.get("effective_arguments")
    if isinstance(effective, dict) and "protocol" in effective:
        slim["effective_arguments"] = {**effective, "protocol": _outline(effective["protocol"])}
    result = slim.get("result")
    response = result.get("response") if isinstance(result, dict) else None
    if isinstance(response, dict) and isinstance(response.get("submitted_layout_list"), list):
        slim["result"] = {**result, "response": {**response, "submitted_layout_list": _outline(response["submitted_layout_list"])}}
    return slim


def _written_files(record: Any, run_dir: Path) -> list[str]:
    result = record.get("result") if isinstance(record, dict) else None
    path = result.get("local_path") if isinstance(result, dict) else None
    inside = _inside(path, run_dir) if path else None
    return [inside] if inside else []


def _finish(action: str, payload: dict, run_dir: Path | None, save: bool = False) -> dict:
    """The answer as the model sees it. Over the size limit it is saved to a file and replaced by a pointer; with `save`
    the whole answer is written to that file even when it is small, and `saved_to` says where (for a script to read)."""
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    small = len(text.encode("utf-8")) <= MAX_RESULT_BYTES
    if run_dir is None or (small and not save):
        return payload
    folder = run_dir / "responses"
    folder.mkdir(parents=True, exist_ok=True)
    saved = folder / f"{action}_{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns() % 1_000_000:06d}.json"
    saved.write_text(text, encoding="utf-8")
    if small:
        return {**payload, "saved_to": str(saved)}
    return {"ok": payload.get("ok", True), "truncated": True, "bytes": len(text.encode("utf-8")), "saved_to": str(saved),
            "note": "The answer is larger than the tool result limit; the whole JSON is in saved_to (read that file), "
                    "or ask again with narrower arguments (offset/limit, capability_id).",
            "preview": text[:4000]}


async def invoke(platform_key: str, user_id: int | None, action: str, args: dict) -> tuple[dict, bool]:
    """Run one tool call. Returns (payload, is_error); never raises."""
    platform = PLATFORMS[platform_key]
    run_dir = None
    try:
        if not server_available(platform_key):
            raise BridgeError("server_only", f"The {platform_key} device tools run only on the FounDryClaw server "
                                             f"(this machine has no {platform.marker}). Nothing was sent to any device.")
        if not user_id:
            raise BridgeError("no_user", "These tools need the chat user's workspace, which is only known inside a FounDryClaw chat.")
        run_dir = _run_dir(user_id, platform)
        tokens = (_USER_ID.set(user_id), _RUN_DIR.set(run_dir))
        try:
            runtime = _runtime(platform)
            if action == "list_devices":
                data = runtime.list_devices(args.get("device_class"))
            elif action == "describe_device":
                data = _describe(runtime, args["device_id"], args.get("capability_id"), bool(args.get("full")))
            elif action == "get_device_state":
                data = await runtime.refresh_device_state(args["device_id"])
            elif action == "submit_execution":
                data = _slim_record(await _submit(platform, runtime, user_id, args))
            elif action == "get_execution":
                _ensure_owner(platform, user_id, args["run_id"])
                data = _slim_record(runtime.get_execution(args["run_id"]))
            elif action == "get_platform_task":
                data = await runtime.get_platform_task(args["device_id"], str(args["platform_task_id"]))
            elif action == "get_platform_inventory":
                data = await runtime.get_platform_inventory(args["device_id"])
            elif action == "get_platform_notices":
                data = await runtime.get_platform_notices(args["device_id"])
            else:
                raise BridgeError("unknown_action", action)
        finally:
            _USER_ID.reset(tokens[0])
            _RUN_DIR.reset(tokens[1])
        payload: dict = {"ok": True, "data": data}
        if action in ("submit_execution", "get_execution"):
            files = _written_files(data, run_dir)
            if files:
                payload["written_files"] = files
        return _finish(action, payload, run_dir, save=bool(args.get("save")) and action in ("submit_execution", "get_execution")), False
    except BridgeError as error:
        return {"ok": False, "error": error.payload()}, True
    except KeyError as error:
        return {"ok": False, "error": {"code": "invalid_arguments", "message": f"Missing argument {error}"}}, True
    except Exception as error:   # ProtocolError and pydantic ValidationError land here too
        from_protocol = getattr(error, "error", None)
        if from_protocol is not None and hasattr(from_protocol, "model_dump"):
            return {"ok": False, "error": from_protocol.model_dump()}, True
        return {"ok": False, "error": {"code": "tool_error", "message": f"{type(error).__name__}: {str(error)[:600]}"}}, True


# ── the MCP server the three tool folders expose ──────────────────────────────────────────

SAFETY = ("Rules: a write capability needs the user's explicit go-ahead for that specific operation before you set confirm=true; "
          "`accepted`/`running` is not `completed`; a status is the platform's report, not a physical check; after a failure, "
          "`unknown` or a timeout do not resubmit - check the platform and ask the user first.")

PLATFORM_QUERIES = {"xmartchem": ("get_platform_task", "get_platform_inventory", "get_platform_notices"),
                    "oasis": ("get_platform_task",), "ib": ()}


def build_server(platform_key: str, server_name: str, user_id: int | None, notes: str = ""):
    from claude_agent_sdk import create_sdk_mcp_server, tool

    def reply(payload: dict, is_error: bool) -> dict:
        return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "is_error": is_error}

    def handler(action: str):
        async def run(args: dict) -> dict:
            return reply(*await invoke(platform_key, user_id, action, dict(args or {})))
        return run

    obj, string = {"type": "object"}, {"type": "string"}
    schema = lambda props, required=(): {"type": "object", "properties": props, **({"required": list(required)} if required else {})}  # noqa: E731
    tools = [
        tool("list_devices", "List this platform's device instances. The state shown is only the last observation this server process has recorded and is "
                             "not refreshed here: a device whose state says it has not been queried has simply not been asked yet, which is not a fault "
                             "and not its current state. For the current state of a device call get_device_state for it; when the user asks about all "
                             "devices, the platform notes below say how many calls that takes. " + notes,
             schema({"device_class": string}))(handler("list_devices")),
        tool("describe_device", "Describe one device instance. Default: a compact list of its capabilities (id, summary, required arguments, "
                                "whether they need confirm). Pass capability_id for one capability's full description and input_schema.",
             schema({"device_id": string, "capability_id": string, "full": {"type": "boolean"}}, ["device_id"]))(handler("describe_device")),
        tool("get_device_state", "Refresh and read one device instance's state (idle / busy / unavailable / needs_attention) with its observation. "
                                 "An observation is the platform's record, not independent proof the instrument is ready or has finished.",
             schema({"device_id": string}, ["device_id"]))(handler("get_device_state")),
        tool("submit_execution", "Submit one capability call to a device instance and get a run_id. " + SAFETY + " "
                                 "arguments follow the capability's input_schema (describe_device with capability_id). `file` is the absolute path of an "
                                 "uploaded file the tool reads itself (momentum.import_process_file, xmartchem.create_task/update_task, oasis.save_order_progress), so file "
                                 "contents are never retyped. wait_seconds (0-120) waits for a quick capability to finish; otherwise poll get_execution. "
                                 "save=true also writes the whole answer to a file and gives its path in saved_to, for a skill script to read "
                                 "(an answer over ~24 KB is always saved). " + notes,
             schema({"device_id": string, "capability_id": string, "arguments": obj, "file": string,
                     "confirm": {"type": "boolean"}, "wait_seconds": {"type": "integer"}, "idempotency_key": string,
                     "save": {"type": "boolean"}},
                    ["device_id", "capability_id"]))(handler("submit_execution")),
        tool("get_execution", "Read the status, result, error and completion evidence of a run you submitted in this server process. "
                              "A downloaded file is listed in written_files. save=true also writes the whole answer to a file (saved_to).",
             schema({"run_id": string, "save": {"type": "boolean"}}, ["run_id"]))(handler("get_execution")),
    ]
    queries = {
        "get_platform_task": tool("get_platform_task", "Read an existing platform task without submitting anything. Oasis: device_id of the instrument "
                                  "and the order UUID (order_id). XmartChem: device_id xmartchem and the numeric task_id as text.",
                                  schema({"device_id": string, "platform_task_id": string}, ["device_id", "platform_task_id"]))(handler("get_platform_task")),
        "get_platform_inventory": tool("get_platform_inventory", "Read the platform's whole device inventory (all pages), read-only.",
                                       schema({"device_id": string}, ["device_id"]))(handler("get_platform_inventory")),
        "get_platform_notices": tool("get_platform_notices", "Read the platform's notices, faults and alarms, read-only.",
                                     schema({"device_id": string}, ["device_id"]))(handler("get_platform_notices")),
    }
    tools += [queries[name] for name in PLATFORM_QUERIES[platform_key]]
    return create_sdk_mcp_server(name=server_name, tools=tools)
