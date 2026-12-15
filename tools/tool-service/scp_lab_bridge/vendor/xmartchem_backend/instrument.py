"""Read a single XmartChem device from the platform's device list."""
import asyncio
import weakref
from datetime import datetime, timezone

from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendState, DeviceDescription, ProtocolError, StateObservation
from .backend import XmartchemBackend


STATUS_NAMES = {0: 'available', 1: 'running', 2: 'unavailable', 3: 'open',
                4: 'closed', 5: 'outside', 6: 'home'}
DEVICE_PURPOSES = {'141':'废料收集','116':'振荡处理','001':'平台物料或容器搬运',
                   '002':'固体加料','004':'容器开关盖','005':'平台视觉识别',
                   '017':'状态信号显示','108':'过渡仓内仓门开合','109':'过渡仓外仓门开合',
                   '110':'过渡仓转运','111':'W1 排资源位置','112':'中转货架存放','113':'主货架存放'}
_loop_locks = weakref.WeakKeyDictionary()


def _shared_query_lock():
    loop = asyncio.get_running_loop()
    if loop not in _loop_locks:
        _loop_locks[loop] = asyncio.Lock()
    return _loop_locks[loop]


class XmartchemInstrument(DeviceBackend):
    capabilities = []

    def __init__(self, config):
        self.device_code = str(config.options['device_code'])
        self._platform = XmartchemBackend(config)
        self._state = BackendState(available=False, availability_message='Device status has not been queried')
        self._platform_state = None
        self._lock = asyncio.Lock()
        self.description = DeviceDescription(
            device_id=config.device_id, model_id='xmartchem-instrument',
            device_class=config.options.get('device_class', 'laboratory_device'),
            display_name=config.display_name or config.device_id,
            backend_id='xmartchem.instrument.device_info', execution_mode='hardware',
            physical_execution=True, cancellation_supported=False,
            state_schema={'type':'object', 'description':f'{config.display_name or config.device_id} 是 XmartChem 平台内独立状态实例（设备编码 {self.device_code}，用途：{DEVICE_PURPOSES.get(self.device_code, "以平台设备说明为准")}）。get_device_state 按设备列表原始状态查询本设备：0 映射 idle，1 映射 busy，2 映射 unavailable；3–6 是位置状态，暂映射 idle，不能证明设备就绪。任务阶段请使用平台任务查询。本实例不提供独立控制。', 'properties':{
                'device_id':{'type':['integer','string'],'description':'平台内部设备 ID。'}, 'device_code':{'type':'string','description':'平台设备编码，用于匹配本实例。'},
                'device_name':{'type':'string','description':'平台返回的设备名称。'}, 'status_code':{'type':'integer','description':'原始状态：0 可用、1 运行、2 不可用、3 打开、4 关闭、5 外部、6 归位。3–6 为位置状态，不代表设备已就绪。'},
                'status_name':{'type':'string','description':'原始状态的英文名称。'}, 'device_info':{'type':'object','description':'平台设备原始记录，含操作设备名称。'},
                'observed_at':{'type':'string','description':'查询时间。'}, 'source':{'const':'xmartchem.list_devices','description':'设备列表接口。'}},
                'required':['device_id','device_code','device_name','status_code','status_name',
                            'device_info','observed_at','source']})

    def _query(self):
        rows = self._platform._read_pages('list_devices', 'sums', 'list', {})
        matches = [row for row in rows if str(row.get('device_code')) == self.device_code]
        if len(matches) != 1:
            raise ValueError('Device code is missing or duplicated in the platform response')
        row = matches[0]
        status = row.get('status')
        if type(status) is not int or status not in STATUS_NAMES:
            raise ValueError('Unknown device status')
        if type(row.get('device_id')) not in (int, str) or not isinstance(row.get('device_name'), str):
            raise ValueError('Invalid device identity')
        now = datetime.now(timezone.utc).isoformat()
        values = {'device_id':row['device_id'], 'device_code':self.device_code,
                  'device_name':row['device_name'], 'status_code':status,
                  'status_name':STATUS_NAMES[status], 'device_info':row,
                  'observed_at':now, 'source':'xmartchem.list_devices'}
        return status, StateObservation(values=values, observed_at=now,
                                        source='xmartchem.list_devices', kind='device_reported')

    async def refresh_state(self):
        async with self._lock:
            try:
                async with _shared_query_lock():
                    status, observation = await asyncio.to_thread(self._query)
                self._platform_state = 'busy' if status == 1 else 'idle'
                self._state = BackendState(available=status != 2, observation=observation,
                    availability_message='Platform reports device unavailable' if status == 2 else None)
            except Exception as exc:
                self._platform_state = None
                self._state = BackendState(available=False,
                    availability_message=f'Device status unavailable: {type(exc).__name__}: {str(exc)[:250]}')

    def read_state(self):
        return self._state

    def read_platform_state(self):
        return self._platform_state

    async def execute(self, request, context):
        raise ProtocolError('unknown_capability', 'This instrument only supports get_device_state')


def create_backend(config):
    return XmartchemInstrument(config)
