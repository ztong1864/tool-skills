"""Private SSH gateway transport for IB; pinned host keys and shared server lock."""
import base64
import contextlib
import json
import os
import select
import socketserver
import threading
import time
import paramiko
from .credentials import get_setting

GATEWAY_KEY = 'AAAAC3NzaC1lZDI1NTE5AAAAIIL2bZbPLO8IbUarVFPorMVm8WJF+hSOejlaY9e615GQ'

def _key(value):
    return paramiko.Ed25519Key(data=base64.b64decode(value))


def connect_gateway(host, port, username, password, timeout=15):
    for attempt in range(3):
        client = paramiko.SSHClient()
        host_id = f'[{host}]:{port}' if port != 22 else host
        client.get_host_keys().add(host_id, 'ssh-ed25519', _key(GATEWAY_KEY))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            client.connect(host, port=port, username=username, password=password, timeout=timeout,
                           banner_timeout=timeout, auth_timeout=timeout, look_for_keys=False, allow_agent=False)
            return client
        except (paramiko.AuthenticationException, paramiko.BadHostKeyException):
            client.close()
            raise
        except (paramiko.SSHException, OSError, EOFError):
            client.close()
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
        except Exception:
            client.close()
            raise


class GatewayOpener:
    def __init__(self, client, host):
        self.client = client
        self.host = host

    def request(self, url, method, body, headers, timeout):
        from urllib.parse import urlsplit
        parsed = urlsplit(url)
        path = parsed.path + ('?' + parsed.query if parsed.query else '')
        message = {'host': self.host, 'method': method, 'path': path,
                   'body': base64.b64encode(body).decode('ascii') if body is not None else None,
                   'headers': headers, 'timeout': timeout}
        stdin, stdout, stderr = self.client.exec_command('/home/vipuser/scp-ib/run-retry-api.sh', timeout=3 * timeout + 10)
        stdin.write(json.dumps(message))
        stdin.flush()
        stdin.channel.shutdown_write()
        output = stdout.read()
        error = stderr.read()
        if stdout.channel.recv_exit_status() != 0:
            raise RuntimeError('Momentum gateway worker failed: ' + error.decode('utf-8', errors='replace')[:300])
        response = json.loads(output)
        if 'error' in response:
            raise RuntimeError('Momentum request failed: ' + response['error'])
        return response['status'], base64.b64decode(response['body']).decode('utf-8', errors='replace')

@contextlib.contextmanager
def gateway(connection, *, acquire_lock=True):
    password = get_setting('SCP_LAB_GATEWAY_PASSWORD')
    if not password:
        raise ValueError('SCP_LAB_GATEWAY_PASSWORD is not configured')
    host = connection['gateway_host']; port = connection['gateway_port']
    client = None
    lock = None
    try:
        client = connect_gateway(host, port, get_setting('IB_GATEWAY_USERNAME', connection['gateway_username']), password)
        if acquire_lock:
            lock = client.get_transport().open_session(timeout=15)
            lock.settimeout(15)
            lock.exec_command("flock -n /home/vipuser/scp-ib/private/mcp.lock sh -c 'printf LOCKED; cat >/dev/null'")
            response = lock.recv(6)
            if response != b'LOCKED':
                raise RuntimeError('IB gateway is already in use or lock unavailable')
        yield client
    finally:
        if lock is not None: lock.close()
        if client is not None: client.close()

def target_ssh(gateway_client, connection, password):
    client = paramiko.SSHClient()
    host = connection['host']
    target_key = connection.get('target_host_key')
    if not target_key:
        raise ValueError('A verified target_host_key must be configured for IB SSH')
    username = get_setting('IB_MOMENTUM_USERNAME', connection.get('username'))
    if not username:
        raise ValueError('IB_MOMENTUM_USERNAME is not configured')
    client.get_host_keys().add(host, 'ssh-ed25519', _key(target_key))
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    channel = gateway_client.get_transport().open_channel('direct-tcpip',(host,22),('127.0.0.1',0),timeout=15)
    try:
        client.connect(host,username=username,password=password,sock=channel,timeout=15,banner_timeout=15,auth_timeout=15,look_for_keys=False,allow_agent=False)
        return client
    except Exception:
        client.close(); channel.close(); raise

@contextlib.contextmanager
def https_forward(gateway_client, connection):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            channel = gateway_client.get_transport().open_channel('direct-tcpip',(connection['host'],443),('127.0.0.1',0),timeout=15)
            try:
                while True:
                    ready,_,_=select.select([self.request,channel],[],[],30)
                    if not ready: break
                    for source in ready:
                        data=source.recv(65536)
                        if not data: return
                        (channel if source is self.request else self.request).sendall(data)
            finally: channel.close()
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
    server = Server(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try: yield f'https://127.0.0.1:{server.server_address[1]}'
    finally: server.shutdown();server.server_close();thread.join()
