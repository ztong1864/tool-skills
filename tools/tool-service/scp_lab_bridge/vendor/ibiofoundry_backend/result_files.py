"""Read-only SFTP access to a configured IB result directory."""
from .package_config import get_setting as get_package_setting
import hashlib
import os
import posixpath
import re
import stat
import tempfile
from pathlib import Path
from uuid import uuid4

MAX_BYTES = 2 * 1024 * 1024 * 1024


def root_path(connection):
    value = get_package_setting('IB_RESULTS_ROOT') or connection.get('result_root')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('IB_RESULTS_ROOT or connection.result_root must identify the remote results directory')
    value = value.strip().replace('\\', '/')
    if re.match(r'^[A-Za-z]:/', value):
        value = '/' + value
    if not value.startswith('/') or '\x00' in value or any(part == '..' for part in value.split('/')):
        raise ValueError('IB results root must be an absolute Windows or SFTP path without parent traversal')
    return value


def resolve(sftp, root, relative):
    if not isinstance(relative, str) or not relative or relative.startswith('/') or any(c in relative for c in ('\\', ':', '\x00')):
        raise ValueError('Use a path relative to the results root, with forward slashes')
    parts = relative.split('/')
    if any(p in ('', '..') for p in parts):
        raise ValueError('Empty and parent path segments are not allowed')
    base = posixpath.normpath(sftp.normalize(root))
    path = base
    for part in parts:
        if part == '.':
            continue
        path = posixpath.join(path, part)
        if stat.S_ISLNK(sftp.lstat(path).st_mode):
            raise ValueError('Symbolic links are not supported')
    actual = posixpath.normpath(sftp.normalize(path))
    if actual.casefold() != base.casefold() and not actual.casefold().startswith(base.casefold().rstrip('/') + '/'):
        raise ValueError('Result path resolves outside the configured root')
    return actual


def list_results(sftp, root, relative='.', offset=0, limit=100):
    path = resolve(sftp, root, relative)
    entries = []
    for a in sftp.listdir_attr(path):
        kind = 'directory' if stat.S_ISDIR(a.st_mode) else 'file' if stat.S_ISREG(a.st_mode) else 'other'
        entries.append({'name':a.filename, 'type':kind, 'size_bytes':a.st_size, 'modified_at_unix':a.st_mtime})
    entries.sort(key=lambda a: a['name'].casefold())
    page = entries[offset:offset+limit]
    return {'relative_path':relative, 'entries':page, 'total':len(entries),
            'next_offset':offset+len(page) if offset+len(page)<len(entries) else None, 'ready':None}


def download_result(sftp, root, relative):
    remote = resolve(sftp, root, relative)
    before = sftp.stat(remote)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('Result path is not a regular file')
    if before.st_size is None or before.st_size > MAX_BYTES:
        raise ValueError('Result file exceeds the 2 GiB download limit')
    run_dir = Path(get_package_setting('SCP_LAB_RUN_DIR') or '.scp-lab/runs').expanduser().resolve()
    directory = run_dir / 'artifacts' / 'ibiofoundry-result-files'
    directory.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[^\w.\-]', '_', posixpath.basename(remote), flags=re.UNICODE).strip('.') or 'result'
    destination = directory / (uuid4().hex + '_' + name)
    digest = hashlib.sha256(); size = 0; temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', dir=directory, prefix='.part-', delete=False) as target:
            temp_path = Path(target.name)
            with sftp.open(remote, 'rb') as source:
                while True:
                    block = source.read(1024 * 1024)
                    if not block: break
                    size += len(block)
                    if size > MAX_BYTES: raise ValueError('File grew beyond the download limit')
                    digest.update(block); target.write(block)
        after = sftp.stat(remote)
        if size != before.st_size or before.st_size != after.st_size or before.st_mtime != after.st_mtime:
            raise ValueError('File changed during download; retry after writing is finished')
        temp_path.replace(destination); temp_path = None
        return {'relative_path':relative,'local_path':str(destination),'size_bytes':size,
                'modified_at_unix':before.st_mtime,'sha256':digest.hexdigest(),'ready':None}
    finally:
        if temp_path is not None: temp_path.unlink(missing_ok=True)
