"""Run Oasis API requests on the gateway using the existing SSH transport."""
import base64
import json
import sys
import time

import paramiko

from . import transport

READ_PATHS = (
    '/api/order/order?',
    '/api/scheduler/scheduler/scheduler-status',
    '/api/workflow/workflow-category-label',
    '/api/workflow/sub-workflow/',
    '/api/storage/location/work-flow-need-material-type-mode/',
    '/api/storage/location/pre-distribute-sample/',
    '/api/storage/location/empty-locations-by-type?',
)


def read_only(method, path):
    return (method == 'GET' and any(path.startswith(p) for p in READ_PATHS)) or (
        method == 'POST' and path == '/api/scheduler/gantt/gantts-by-samples'
    )


def main():
    message = json.load(sys.stdin)
    config = message['config']
    method = message['method']
    path = message['path']
    password = message['password']
    body = base64.b64decode(message['body']) if message['body'] is not None else None
    config['via_gateway'] = False
    transport.get_package_setting = lambda name: password if name == 'OASIS_SSH_PASSWORD' else None
    retryable = read_only(method, path)
    for attempt in range(3 if retryable else 1):
        try:
            status, data = transport.request(config, method, path, body)
            if not retryable or status not in (429, 502, 503, 504) or attempt == 2:
                print(json.dumps({'status': status, 'body': base64.b64encode(data).decode('ascii')}))
                return
        except transport.TransportError as exc:
            if not retryable or attempt == 2 or isinstance(exc.__cause__, paramiko.AuthenticationException):
                print(json.dumps({'error': str(exc), 'request_sent': exc.request_sent}))
                return
        time.sleep(attempt + 1)


if __name__ == '__main__':
    main()
