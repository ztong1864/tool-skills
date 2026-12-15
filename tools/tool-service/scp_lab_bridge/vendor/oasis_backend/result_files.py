"""Read-only SFTP access to the Oasis result file directory."""
from .package_config import get_setting as get_package_setting
import base64
import contextlib
import csv
import hashlib
import io
import json
import math
import os
import paramiko
import posixpath
import re
import shlex
import stat
import tempfile
from pathlib import Path
from uuid import uuid4

from .transport import connect_gateway

MAX_READ_BYTES = 1024 * 1024
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
MAX_TABLE_BYTES = 20 * 1024 * 1024


def file_password():
    password = get_package_setting('OASIS_FILE_SSH_PASSWORD')
    if password:
        return password
    configured = get_package_setting('OASIS_FILE_CREDENTIALS_FILE')
    path = Path(configured).expanduser() if configured else Path(__file__).resolve().parents[1] / 'file-credentials.local.json'
    if configured and not path.is_absolute():
        raise ValueError('OASIS_FILE_CREDENTIALS_FILE must be an absolute path')
    if not path.is_file():
        raise ValueError('OASIS_FILE_SSH_PASSWORD is not configured')
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (ValueError, OSError) as exc:
        raise ValueError('File host credentials cannot be read or are invalid JSON') from exc
    value = data.get('OASIS_FILE_SSH_PASSWORD') if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        raise ValueError('OASIS_FILE_SSH_PASSWORD is not configured')
    return value


def _relative(path):
    if not isinstance(path, str) or not path or '\\' in path or '\x00' in path or path.startswith('/') or ':' in path:
        raise ValueError('Use a relative path within the result file directory with forward slashes')
    parts = path.split('/')
    if any(part in ('..', '') for part in parts):
        raise ValueError('Parent or empty path segments are not allowed')
    return [p for p in parts if p != '.']


def _resolve(sftp, root, relative):
    base = posixpath.normpath(sftp.normalize(root))
    parts = _relative(relative)
    candidate = base
    for part in parts:
        candidate = posixpath.join(candidate, part)
        if stat.S_ISLNK(sftp.lstat(candidate).st_mode):
            raise ValueError('Symbolic links are not supported for result files')
    actual = posixpath.normpath(sftp.normalize(candidate))
    if actual.casefold() != base.casefold() and not actual.casefold().startswith(base.casefold().rstrip('/') + '/'):
        raise ValueError('Result path resolves outside the configured root')
    return actual


@contextlib.contextmanager
def file_session(connection, options):
    gateway_password = get_package_setting('SCP_LAB_GATEWAY_PASSWORD')
    if not gateway_password:
        raise ValueError('SCP_LAB_GATEWAY_PASSWORD is not configured')
    password = file_password()
    timeout = int(connection.get('timeout_seconds', 30))
    gateway = None
    host = options['file_host']; port = int(options.get('file_port', 22))
    target = None
    sftp = None
    try:
        gateway = connect_gateway(connection['gateway_host'], int(connection.get('gateway_port', 22)),
                                  connection['gateway_username'], gateway_password, timeout)
        # Reuse the target host key already trusted by the gateway account.
        host_lookup = host if port == 22 else f'[{host}]:{port}'
        command = 'ssh-keygen -F ' + shlex.quote(host_lookup)
        _, key_stdout, _ = gateway.exec_command(command, timeout=timeout)
        known_hosts_text = key_stdout.read().decode('utf-8', errors='strict')
        key_lines = [line for line in known_hosts_text.splitlines() if line and not line.startswith('#') and len(line.split()) >= 3]
        if not key_lines:
            raise ValueError('File host key was not found in gateway user known_hosts')
        fd, known_hosts_path = tempfile.mkstemp(prefix='oasis-file-known-hosts-')
        os.close(fd)
        known_hosts_temp = Path(known_hosts_path)
        known_hosts_temp.write_text('\n'.join(key_lines) + '\n', encoding='utf-8')
        target = paramiko.SSHClient()
        target.load_host_keys(str(known_hosts_temp))
        target.set_missing_host_key_policy(paramiko.RejectPolicy())
        channel = gateway.get_transport().open_channel('direct-tcpip', (host,port), ('127.0.0.1',0), timeout=timeout)
        target.connect(host, port=port, username=options['file_username'], password=password, sock=channel,
                       timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                       look_for_keys=False, allow_agent=False)
        sftp = target.open_sftp()
        sftp.get_channel().settimeout(timeout)
        yield sftp
    finally:
        if sftp is not None: sftp.close()
        if target is not None: target.close()
        if gateway: gateway.close()
        if 'known_hosts_temp' in locals(): known_hosts_temp.unlink(missing_ok=True)


def _entry(attr):
    mode = attr.st_mode
    kind = 'directory' if stat.S_ISDIR(mode) else 'file' if stat.S_ISREG(mode) else 'other'
    return {'name':attr.filename, 'type':kind, 'size_bytes':attr.st_size, 'modified_at_unix':attr.st_mtime}


def list_results(sftp, root, relative, offset, limit):
    path = _resolve(sftp, root, relative)
    entries = sorted((_entry(x) for x in sftp.listdir_attr(path)), key=lambda x:x['name'].casefold())
    selected = entries[offset:offset+limit]
    return {'relative_path':relative, 'entries':selected, 'total':len(entries),
            'next_offset':offset+len(selected) if offset+len(selected)<len(entries) else None,
            'ready':None}


def _regular_file(sftp, root, relative, max_size):
    remote = _resolve(sftp, root, relative)
    attrs = sftp.stat(remote)
    if not stat.S_ISREG(attrs.st_mode): raise ValueError('Result path is not a regular file')
    if attrs.st_size is None or attrs.st_size > max_size: raise ValueError(f'File exceeds {max_size} byte limit')
    return remote, attrs


def _unchanged(before, after):
    return before.st_size == after.st_size and before.st_mtime == after.st_mtime


def read_result(sftp, root, relative, encoding):
    remote, before = _regular_file(sftp, root, relative, MAX_READ_BYTES)
    with sftp.open(remote,'rb') as f: data = f.read(MAX_READ_BYTES + 1)
    if len(data) != before.st_size or not _unchanged(before, sftp.stat(remote)):
        raise ValueError('File changed during reading; retry after processing finishes')
    if encoding == 'utf-8':
        try: content = data.decode('utf-8-sig')
        except UnicodeDecodeError as exc: raise ValueError('File is not UTF-8 text; use base64 or download') from exc
    else: content = base64.b64encode(data).decode('ascii')
    return {'relative_path':relative, 'encoding':encoding, 'content':content,
            'size_bytes':len(data), 'modified_at_unix':before.st_mtime,
            'sha256':hashlib.sha256(data).hexdigest(), 'ready':None}


def _cell(value):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def read_table(sftp, root, relative, sheet_name, start_row, max_rows, max_columns, csv_encoding):
    remote, before = _regular_file(sftp, root, relative, MAX_TABLE_BYTES)
    suffix = posixpath.splitext(remote)[1].lower()
    if suffix not in ('.xlsx', '.xlsm', '.csv'):
        raise ValueError('Table format must be .xlsx, .xlsm, or .csv; legacy .xls is not supported')
    with sftp.open(remote, 'rb') as f:
        data = f.read(MAX_TABLE_BYTES + 1)
    if len(data) != before.st_size or not _unchanged(before, sftp.stat(remote)):
        raise ValueError('File changed during reading; retry after processing finishes')
    book = None
    try:
        if suffix == '.csv':
            if sheet_name is not None: raise ValueError('sheet_name is only valid for Excel files')
            try: decoded = data.decode(csv_encoding)
            except UnicodeDecodeError as exc: raise ValueError('CSV encoding does not match; try another encoding') from exc
            iterator = csv.reader(io.StringIO(decoded, newline=''))
            sheets, selected = [], None
        else:
            from openpyxl import load_workbook
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            sheets = list(book.sheetnames)
            if not sheets: raise ValueError('Excel file has no worksheets')
            selected = sheet_name if sheet_name is not None else sheets[0]
            if selected not in sheets: raise ValueError('Worksheet not found')
            iterator = book[selected].iter_rows(values_only=True)
        rows = []
        has_more = False
        truncated_columns = False
        char_count = 0
        for index, values in enumerate(iterator, start=1):
            if index < start_row: continue
            if len(rows) == max_rows:
                has_more = True
                break
            values = list(values)
            if len(values) > max_columns: truncated_columns = True
            cells = [_cell(v) for v in values[:max_columns]]
            char_count += sum(len(v) for v in cells if isinstance(v, str))
            if char_count > 200000: raise ValueError('Table response too large; reduce max_rows or max_columns')
            rows.append({'row_number':index,'cells':cells})
        return {'relative_path':relative,'format':'csv' if suffix == '.csv' else 'excel',
                'sheet_names':sheets,'sheet_name':selected,'start_row':start_row,'rows':rows,
                'next_start_row':start_row+len(rows) if has_more else None,
                'columns_truncated':truncated_columns,'size_bytes':len(data),
                'modified_at_unix':before.st_mtime,'sha256':hashlib.sha256(data).hexdigest(),
                'ready':None}
    finally:
        if book is not None: book.close()


def download_result(sftp, root, relative):
    remote, before = _regular_file(sftp, root, relative, MAX_DOWNLOAD_BYTES)
    run_dir = Path(get_package_setting('SCP_LAB_RUN_DIR') or '.scp-lab/runs').expanduser().resolve()
    directory = run_dir / 'artifacts' / 'oasis-result-files'
    directory.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[^\w.\-]', '_', posixpath.basename(remote), flags=re.UNICODE).strip('.') or 'result'
    destination = directory / (uuid4().hex + '_' + name)
    digest = hashlib.sha256(); size = 0; temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', dir=directory, prefix='.part-', delete=False) as target:
            temp_path = Path(target.name)
            with sftp.open(remote,'rb') as source:
                while True:
                    block = source.read(1024 * 1024)
                    if not block: break
                    size += len(block)
                    if size > MAX_DOWNLOAD_BYTES: raise ValueError('File grew beyond download limit')
                    digest.update(block); target.write(block)
        if size != before.st_size or not _unchanged(before, sftp.stat(remote)):
            raise ValueError('File changed during download; retry after processing finishes')
        temp_path.replace(destination); temp_path = None
        return {'relative_path':relative, 'local_path':str(destination), 'size_bytes':size,
                'modified_at_unix':before.st_mtime, 'sha256':digest.hexdigest(), 'ready':None}
    finally:
        if temp_path is not None: temp_path.unlink(missing_ok=True)
