"""Read-only Momentum work queue observation through a separate SCP-Lab instance."""

import asyncio
import json
import os
from datetime import datetime, timezone

from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendResult, BackendState, Capability, CompletionEvidence, DeviceDescription, ExecutionError

from . import momentum_api, transport
from .credentials import get_setting


class MomentumStatusBackend(DeviceBackend):
    def __init__(self, config):
        self.connection = config.connection
        self.description = DeviceDescription(
            device_id=config.device_id, model_id='ibiofoundry',
            device_class='autoresearchplatform', display_name='iBioFoundry queue status',
            backend_id='ib.momentum.status.v1', execution_mode='hardware', physical_execution=True,
        )
        self.capabilities = [Capability(
            capability_id='momentum.get_workqueue', version='0.2.0',
            description='Read the Momentum work queue and map empty to idle, nonempty to busy.',
            input_schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
            result_schema={
                'type': 'object',
                'properties': {
                    'platform_state': {'enum': ['idle', 'busy']},
                    'queue_state': {'type': ['string', 'null']},
                    'work_unit_count': {'type': 'integer', 'minimum': 0},
                    'work_units': {'type': 'array'},
                    'observed_at': {'type': 'string'},
                    'source': {'const': 'momentum.workqueue'},
                },
                'required': ['platform_state', 'queue_state', 'work_unit_count', 'work_units', 'observed_at', 'source'],
            },
            completion_criteria='Read a valid workUnits array from the Momentum work queue.',
            limitations=[
                'Queue nonempty means busy even if work units are historical or completed; confirm platform queue semantics.',
                'Queue state is not proof of automation system readiness or individual instrument status.',
                'A failed query returns an error; it must not be interpreted as idle.',
                'Uses the test server self-signed HTTPS certificate without verification.',
            ],
        )]

    def read_state(self):
        required = ('SCP_LAB_GATEWAY_PASSWORD', 'MOMENTUM_API_USERNAME', 'MOMENTUM_API_PASSWORD')
        missing = [key for key in required if not get_setting(key)]
        return BackendState(available=not missing, availability_message=(
            'Missing environment configuration: ' + ', '.join(missing)
            if missing else 'Configuration present; platform connectivity is not verified'
        ))

    async def execute(self, request, context):
        context.report_progress({'stage': 'querying_momentum_workqueue'})
        return await asyncio.to_thread(self._query)

    def _query(self):
        try:
            # This is read-only and intentionally does not acquire the control lock.
            with transport.gateway(self.connection, acquire_lock=False) as gateway:
                base = 'https://' + self.connection['host']
                opener = transport.GatewayOpener(gateway, self.connection['host'])
                username = get_setting('MOMENTUM_API_USERNAME')
                password = get_setting('MOMENTUM_API_PASSWORD')
                if not username or not password:
                    raise ValueError('MOMENTUM_API_USERNAME or MOMENTUM_API_PASSWORD is not configured')
                status, _, token = momentum_api.get_token(opener, base, username, password)
                if status != 200 or not token:
                    raise ValueError(f'Momentum authentication failed (HTTP {status})')
                status, body = momentum_api.run_workqueue(opener, base, token)
                if status != 200:
                    raise ValueError(f'Momentum work queue query failed (HTTP {status})')
                data = json.loads(body)
                if not isinstance(data, dict) or not isinstance(data.get('workUnits'), list):
                    raise ValueError('Momentum response is missing a valid workUnits array')
                queue_state = data.get('state')
                if queue_state is not None and not isinstance(queue_state, str):
                    raise ValueError('Momentum queue state must be a string or null')
                units = data['workUnits']
                result = {
                    'platform_state': 'busy' if units else 'idle',
                    'queue_state': queue_state,
                    'work_unit_count': len(units),
                    'work_units': units,
                    'observed_at': datetime.now(timezone.utc).isoformat(),
                    'source': 'momentum.workqueue',
                }
                return BackendResult(
                    result=result, device_released=True,
                    completion_evidence=CompletionEvidence(kind='momentum_workqueue_response', physical_completion_verified=False),
                )
        except Exception as exc:
            return BackendResult(
                status='failed', device_released=True,
                error=ExecutionError(code='platform_state_unknown', message=f'{type(exc).__name__}: {str(exc)[:300]}'),
            )


def create_backend(config):
    return MomentumStatusBackend(config)
