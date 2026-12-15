"""Read-only report transfer; files stream to the local MCP host, never through JSON."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shlex
import tempfile
from .report_fetch import connect, fetch_report, validate_config, ReportError
from .transport import connect_gateway


def download_report(connection, arguments):
    config_path = Path(os.environ.get('FDU_REPORT_CONFIG') or Path(__file__).parent / 'config' / 'report-source.json').expanduser().resolve()
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    if 'patterns' in arguments:
        config['patterns'] = arguments['patterns']
    if os.environ.get('FDU_REPORT_SSH_PASSWORD'):
        config['password_env'] = 'FDU_REPORT_SSH_PASSWORD'
        config['password_file'] = None
    if os.environ.get('FDU_REPORT_KNOWN_HOSTS'):
        config['known_hosts_file'] = os.environ['FDU_REPORT_KNOWN_HOSTS']
    if config.get("known_hosts_file") and not Path(config["known_hosts_file"]).expanduser().is_absolute():
        config["known_hosts_file"] = str(config_path.parent / config["known_hosts_file"])
    validate_config(config)
    output = Path(os.environ.get('SCP_LAB_RUN_DIR', '.scp-lab/runs')).expanduser() / 'xmartchem-reports'
    with ExitStack() as stack:
        sock = None
        if connection.get('via_gateway', True):
            password = os.environ.get('SCP_LAB_GATEWAY_PASSWORD')
            if not password:
                raise ReportError('AUTH: SCP_LAB_GATEWAY_PASSWORD is not configured')
            host = connection['gateway_host']
            port = connection.get('gateway_port', 22)
            timeout = config.get('timeout', 30)
            gateway = stack.enter_context(connect_gateway(host, port, connection['gateway_username'], password, timeout))
            # Reuse the already trusted host key stored for this target on the gateway.
            report_host = config['host'] if config.get('port', 22) == 22 else f"[{config['host']}]:{config['port']}"
            command = 'ssh-keygen -F ' + shlex.quote(report_host)
            _, key_stdout, _ = gateway.exec_command(command, timeout=timeout)
            known_hosts_text = key_stdout.read().decode('utf-8', errors='strict')
            key_lines = [line for line in known_hosts_text.splitlines() if line and not line.startswith('#')]
            if not key_lines:
                raise ReportError('HOST_KEY: target host key was not found in the gateway user known_hosts')
            # ssh-keygen output may include a marker line; Paramiko needs only host-key records.
            known_hosts_text = '\n'.join(line for line in key_lines if len(line.split()) >= 3) + '\n'
            if not known_hosts_text.strip():
                raise ReportError('HOST_KEY: gateway known_hosts entry could not be parsed')
            fd, temp_name = tempfile.mkstemp(prefix='xmartchem-known-hosts-')
            os.close(fd)
            temp_hosts = Path(temp_name)
            stack.callback(lambda: temp_hosts.unlink(missing_ok=True))
            temp_hosts.write_text(known_hosts_text, encoding='utf-8')
            config['known_hosts_file'] = str(temp_hosts)
            sock = stack.enter_context(gateway.get_transport().open_channel('direct-tcpip', (config['host'], config.get('port', 22)), ('127.0.0.1', 0), timeout=timeout))
        client = stack.enter_context(connect(config, config_dir=config_path.parent, sock=sock))
        sftp = stack.enter_context(client.open_sftp())
        sftp.get_channel().settimeout(config.get('timeout', 30))
        return fetch_report(sftp, config, output)
