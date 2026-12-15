"""Inventory descriptors with explicitly platform-scoped queue observations."""
import asyncio
from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendState, DeviceDescription, ProtocolError, StateObservation
from .status_backend import MomentumStatusBackend


class IBInstrument(DeviceBackend):
    capabilities = []

    def __init__(self, config):
        opts = config.options
        purpose = opts['purpose']
        self._platform = MomentumStatusBackend(config)
        self._state = BackendState(available=False, availability_message='尚未查询 IB 平台工作队列。')
        self._platform_state = None
        self._lock = asyncio.Lock()
        self.description = DeviceDescription(
            device_id=config.device_id, model_id=opts['model_id'], device_class=opts['device_class'],
            display_name=config.display_name or config.device_id, backend_id='ib.momentum.instrument.inventory.v1',
            execution_mode='hardware', physical_execution=True, cancellation_supported=False,
            state_schema={'type':'object',
                'description':f"{config.display_name}；厂商 {opts['manufacturer']}，型号 {opts['model_id']}。用途：{purpose}。"
                '设备状态跟随 Momentum 平台工作队列：队列为空为 idle，非空为 busy；查询失败为 unavailable。'
                '平台工作队列不代表单台仪器的实际运行或就绪状态；本实例未接通独立控制。'
                '涉及该设备的实验操作通过 ibiofoundry 平台的 Momentum 流程完成；先查询平台实例的能力和技能资料。',
                'properties': {}},
        )

    async def refresh_state(self):
        async with self._lock:
            outcome = await asyncio.to_thread(self._platform._query)
            if outcome.status == 'succeeded':
                self._platform_state = outcome.result['platform_state']
                self._state = BackendState(available=True, observation=StateObservation(
                    values=outcome.result, observed_at=outcome.result['observed_at'],
                    source=outcome.result['source'], kind='device_reported'))
            else:
                self._platform_state = None
                reason = outcome.error.message if outcome.error else 'Platform state query failed'
                self._state = BackendState(available=False,availability_message=f'平台工作队列查询失败：{reason}')

    def read_state(self):
        return self._state

    def read_platform_state(self):
        return self._platform_state

    async def execute(self, request, context):
        raise ProtocolError('unknown_capability', 'This inventory instance has no independent control capability; use the ibiofoundry platform.')


def create_backend(config):
    return IBInstrument(config)
