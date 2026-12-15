"""Read platform settings: environment, the user credentials file, then the package configuration file."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CREDENTIALS_FILE_ENV = "SCP_LAB_CREDENTIALS_FILE"


def credentials_path():
    """Secrets live outside the project: ~/.scp-lab/credentials.json unless SCP_LAB_CREDENTIALS_FILE names another file."""
    selected = os.environ.get(CREDENTIALS_FILE_ENV)
    if selected:
        return Path(selected).expanduser()
    try:
        return Path.home() / ".scp-lab" / "credentials.json"
    except RuntimeError:  # no home directory in this environment
        return None


def user_credential(name):
    path = credentials_path()
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError("SCP-Lab credentials file cannot be read or is invalid JSON: " + str(path)) from exc
    if not isinstance(data, dict):
        raise ValueError("SCP-Lab credentials file must contain a JSON object: " + str(path))
    value = data.get(name)
    return value if isinstance(value, str) and value else None


def get_setting(name, default=None):
    value = os.environ.get(name)
    if value:
        return value
    value = user_credential(name)
    if value:
        return value
    path = ROOT / "mcp-env.json"
    if not path.is_file():
        return default
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    value = data.get(name, default)
    if value is None or value == "":
        return default
    if name in ("SCP_LAB_RUN_DIR", "SCP_LAB_DEVICES_DIR"):
        value = Path(value).expanduser()
        return str(value if value.is_absolute() else (ROOT / value).resolve())
    return value
