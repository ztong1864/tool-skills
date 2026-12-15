"""Transport requests to a fixed server-side worker over SSH."""
import base64,json,os,paramiko,time
GATEWAY_KEY='AAAAC3NzaC1lZDI1NTE5AAAAIIL2bZbPLO8IbUarVFPorMVm8WJF+hSOejlaY9e615GQ'
class TransportError(Exception):
 def __init__(self,message,sent=False): super().__init__(message);self.sent=sent


def connect_gateway(host, port, username, password, timeout=15):
 for attempt in range(3):
  client=paramiko.SSHClient()
  client.get_host_keys().add(f'[{host}]:{port}' if port!=22 else host,'ssh-ed25519',paramiko.Ed25519Key(data=base64.b64decode(GATEWAY_KEY)))
  client.set_missing_host_key_policy(paramiko.RejectPolicy())
  try:
   client.connect(host,port=port,username=username,password=password,timeout=timeout,banner_timeout=timeout,auth_timeout=timeout,allow_agent=False,look_for_keys=False)
   return client
  except (paramiko.AuthenticationException,paramiko.BadHostKeyException):
   client.close();raise
  except (paramiko.SSHException,OSError,EOFError):
   client.close()
   if attempt==2:raise
   time.sleep(attempt+1)
  except Exception:
   client.close();raise

def request(config,payload):
 password=os.environ.get('SCP_LAB_GATEWAY_PASSWORD')
 if not password:raise TransportError('SCP_LAB_GATEWAY_PASSWORD is not configured')
 client=None;host=config['gateway_host'];port=config.get('gateway_port',22);sent=False
 try:
  client=connect_gateway(host,port,config['gateway_username'],password)
  # Fixed trusted command. All caller-controlled fields go through stdin, not the shell.
  _,stdout,stderr=client.exec_command('/home/vipuser/scp-xmartchem/run-api.sh',timeout=config.get('timeout_seconds',45))
  channel=stdout.channel; data=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf-8')
  sent=True;channel.sendall(data);channel.shutdown_write()
  out=stdout.read();err=stderr.read();code=channel.recv_exit_status()
  if code:raise TransportError('Server worker exited unsuccessfully',sent)
  try:return json.loads(out)
  except ValueError as exc:raise TransportError('Server worker returned invalid JSON',sent) from exc
 except TransportError:raise
 except Exception as exc:raise TransportError(type(exc).__name__+': '+str(exc)[:250],sent) from exc
 finally:
  if client is not None:client.close()
