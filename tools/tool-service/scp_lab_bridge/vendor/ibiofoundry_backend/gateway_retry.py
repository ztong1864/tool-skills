"""Execute Momentum HTTP requests on the gateway, retrying read operations."""
import base64
import ipaddress
import json
import ssl
import sys
import time
import urllib.error
import urllib.request


def main():
    message = json.load(sys.stdin)
    host = str(ipaddress.ip_address(message['host']))
    method = message['method']
    path = message['path']
    if not path.startswith('/api/') or '\n' in path or '\r' in path:
        raise ValueError('Invalid Momentum path')
    retryable = (method == 'GET' and path.startswith('/api/momentum/workqueue')) or (
        method == 'POST' and path == '/api/token/accesstoken'
    )
    body = base64.b64decode(message['body']) if message['body'] is not None else None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    for attempt in range(3 if retryable else 1):
        try:
            request = urllib.request.Request('https://' + host + ':443' + path, data=body,
                                             headers=message['headers'], method=method)
            try:
                with opener.open(request, timeout=message['timeout']) as response:
                    status, data = response.status, response.read()
            except urllib.error.HTTPError as exc:
                status, data = exc.code, exc.read()
            if not retryable or status not in (429, 502, 503, 504) or attempt == 2:
                print(json.dumps({'status': status, 'body': base64.b64encode(data).decode('ascii')}))
                return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if not retryable or attempt == 2:
                print(json.dumps({'error': str(exc)}))
                return
        time.sleep(attempt + 1)


if __name__ == '__main__':
    main()
