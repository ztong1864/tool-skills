"""Resolve local IB credentials without including them in device descriptions."""
import json
import os
from pathlib import Path
from .package_config import get_setting as package_setting

DEFAULT_PATH = Path(__file__).resolve().parents[1] / 'credentials.local.json'


def get_setting(name, default=None):
    """Nonempty MCP environment variables take precedence over the local file."""
    value = os.environ.get(name)
    if value:
        return value
    selected = os.environ.get('IB_CREDENTIALS_FILE') or package_setting('IB_CREDENTIALS_FILE')
    if not selected:
        value = package_setting(name)
        if value:
            return value
    path = Path(selected).expanduser() if selected else DEFAULT_PATH
    if selected and not path.is_absolute():
        raise ValueError('IB_CREDENTIALS_FILE must be an absolute path')
    if not path.is_file():
        if selected:
            raise ValueError('IB_CREDENTIALS_FILE does not point to a readable file')
        return default
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError('IB credentials file cannot be read or is invalid JSON') from exc
    if not isinstance(data, dict):
        raise ValueError('IB credentials file must contain a JSON object')
    value = data.get(name)
    if value is None or value == '':
        return default
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a string')
    return value
