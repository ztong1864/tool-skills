"""SCP-Lab device adapter for Oasis workflow and material APIs."""
from .package_config import get_setting as get_package_setting
import asyncio
from copy import deepcopy
import json
import os
from datetime import datetime, timezone
from urllib.parse import urlencode
from uuid import UUID
from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendResult, BackendState, Capability, CompletionEvidence, DeviceDescription, ExecutionError, ProtocolError, StateObservation
from .transport import request as remote_request, TransportError
from .capability_specs import SPECS
from .experiment_process import PROCESS_ID, PROCESS_TEXT, PROCESS_TITLE
from . import skill_reference

TEXT={'type':'string','minLength':1,'maxLength':256}
ID={'type':'string','minLength':1,'maxLength':128,'pattern':r'^[A-Za-z0-9_-]+$'}
IDS={'type':'array','minItems':1,'items':ID}
CONFIRM={'const':True,'description':'该能力会改变平台状态；仅当用户已授权该具体动作时传 true。该字段本身不能证明授权或前置条件已完成。'}
FIELD_GUIDE = '现场核验说明：平台 state 依据可见订单列表，空列表映射 idle，非空映射 busy；列表覆盖范围尚未确认，idle 不证明平台或设备完全空闲。调度 hasTask 曾在订单空时为 true，原值仅供参考，不单独认定有任务。创建前结合现场和原始记录核对，不根据未知字段猜测。启动回执成功只证明平台受理，记录 SCP-Lab run_id、实验编号、订单 ID、样品 ID，用 get_platform_task 查询同一订单和设备的甘特图步骤；它不会自动更新原 run_id 的 unknown 状态，记录后续结果和来源，查询空步骤不等于未执行。保存时完整步骤 JSON 写入 parameters，workflowParameter 可为 null 且含义待核实；parameters 一致不证明界面显示正确，需回读并与界面及已正常创建实验比较，不擅自复制或覆盖字段。临时表单 ID 可重用，不以重复判断失败；实验编号重复错误应按平台响应处理。placeStatus、verifyStatus 和样品 status 为 0 的含义未证实，不推断实物放置或运行状态。'

STATE_SCHEMA = {
    'type': 'object',
    'description': 'Oasis 平台管理器。' + FIELD_GUIDE,
    'properties': {
        'platform_state': {'enum': ['idle', 'busy'], 'description':'可见订单列表为空为 idle，非空为 busy，不证明设备物理状态。'},
        'has_task': {'type': ['boolean', 'null'], 'description':'调度接口原始 hasTask，仅供参考，查询失败时为 null。'},
        'visible_order_count': {'type': 'integer', 'minimum': 0, 'description': '订单列表返回的可见订单数量，列表范围待验证。'},
        'scheduler_status': {'type': ['integer', 'null'], 'description':'平台原始状态码，不以其单独推断设备状态。'},
        'platform_creation_time': {'type': ['string', 'null'], 'description':'平台响应中的时间字段，非设备测量时间。'},
        'observed_at': {'type': 'string', 'description':'本次状态查询时间。'},
        'source': {'const': 'oasis.order-list', 'description':'Oasis 订单列表接口。'},
    },
    'required': ['platform_state', 'has_task', 'visible_order_count', 'scheduler_status', 'platform_creation_time', 'observed_at', 'source'],
    'additionalProperties': False,
}

def cap(name,description,props=None,required=(),side_effect=False):
    props={name: deepcopy(schema) for name, schema in (props or {}).items()}
    spec=SPECS[name]
    for field, help_text in spec.get('fields', {}).items():
        props[field]['description'] = help_text
    if side_effect:
        props['confirm']=CONFIRM; required=tuple(required)+('confirm',)
    return Capability(capability_id='oasis.'+name,version='0.2.0',description=spec['description'],
       input_schema={'type':'object','properties':props,'required':list(required),'additionalProperties':False},
       result_schema={'type':'object','properties':{'http_status':{'type':'integer','description':'远端 API 的 HTTP 状态码'},'response':{'description':spec['result']}},'required':['http_status','response']},
       completion_criteria='HTTP 2xx；响应含 code 时须为 1，写操作须明确 code=1。material_in 还要求 data=true；启动受理仍返回 unknown。API 响应不证明物理完成。',
       limitations=['API results are platform responses, not physical device observations.'] + (['Changes Oasis platform state; explicit user authorization required.'] if side_effect else []))

class OasisBackend(DeviceBackend):
    # Oasis accepts new experiments while existing experiments are queued or running.
    platform_managed_concurrency = True

    def __init__(self,config):
        if not hasattr(DeviceBackend, 'refresh_state') or not hasattr(DeviceBackend, 'read_platform_state'):
            raise RuntimeError('This Oasis adapter requires the bundled SCP-Lab state refresh patch')
        self.connection=config.connection
        self._state_observation = None
        self._state_error = None
        self._state_refresh_lock = asyncio.Lock()
        self.description=DeviceDescription(device_id=config.device_id,model_id='oasis',device_class='autoresearchplatform',display_name='Oasis',backend_id='oasis.api.v1',execution_mode='hardware',physical_execution=True,cancellation_supported=False,state_schema=STATE_SCHEMA)
        self.capabilities=[
          skill_reference.capability(),
          Capability(
              capability_id='oasis.get_create_experiment_guide', version='0.1.0',
              description='本地只读指南：无需调用 Oasis API，说明如何通过 SCP-Lab 创建新实验、逐类入库并启动。完整流程如下：\n'+PROCESS_TEXT,
              input_schema={'type':'object','properties':{},'additionalProperties':False},
              result_schema={'type':'object','properties':{
                  'process_id':{'const':PROCESS_ID}, 'title':{'const':PROCESS_TITLE},
                  'instructions':{'type':'string'}},
                  'required':['process_id','title','instructions'],'additionalProperties':False},
              completion_criteria='返回本地流程说明；不连接平台、不改变实验状态。',
              limitations=['这是调用指南，不自动执行实验、前置检查或用户授权。']),
          cap('list_workflows','List selectable workflows and subworkflows.'),
          cap('get_sub_workflow','Read a subworkflow parameter tree.',{'sub_workflow_id':ID},['sub_workflow_id']),
          cap('get_material_requirements','Read required material types for a subworkflow.',{'sub_workflow_id':ID},['sub_workflow_id']),
          cap('get_empty_locations','Find locations for an existing order and subworkflow.',{'workflow_id':ID,'order_id':ID,'material_type_mode':{'type':'integer','enum':[0,1,2]},'loc_count':{'type':'integer','minimum':1},'material_type_id':{'type':'string','pattern':r'^[A-Za-z0-9_-]*$'}},['workflow_id','order_id','material_type_mode']),
          cap('get_assigned_samples','Read assigned samples for an existing order.',{'associate_id':ID},['associate_id']),
          cap('reset_locations','Reset location state. Run before each new order; write operation.',side_effect=True),
          cap('create_order_code','Obtain a new order code; reset locations first, even though the upstream endpoint uses GET.',side_effect=True),
          cap('save_order_progress','Create or overwrite the full order workflow; parameters and step_material_records are JSON strings.',{'order_code':TEXT,'order_name':TEXT,'workflow_id':ID,'workflow_name':TEXT,'parameters':{'type':'string'},'step_material_records':{'type':'string'},'commonly_order_id':{'type':['string','null']},'current_step':{'type':'integer'},'concurrency_stamp':{'type':'string'}},['order_code','order_name','workflow_id','workflow_name','parameters'],True),
          cap('material_in','Register materials at chosen locations.',{'order_id':ID,'location_ids':IDS,'material_type_id':ID},['order_id','location_ids','material_type_id'],True),
          cap('save_order_step','Update only an order step after placement.',{'order_code':TEXT,'order_name':TEXT,'step':{'type':'integer','enum':[3,4,5]}},['order_code','order_name','step'],True),
          cap('start_experiment','Submit experiment for execution. Requires explicit user authorization; API acceptance is not physical completion.',{'material_ids':IDS},['material_ids'],True),
        ]
        for item in self.capabilities:
            item.description += (' MCP 调用：通过 submit_execution 提交 request（device_id=oasis、capability_id 为本能力 ID、arguments 按 input_schema 填写），'
                '然后在同一服务会话用 get_execution 查询 run_id；submit_execution 受理不表示执行成功。'
                + ('本地资料直接位于执行记录 result 中。' if item.capability_id in ('oasis.get_skill_reference','oasis.get_create_experiment_guide') else '平台返回在执行记录 result.response 中。') +
                '绿洲平台负责实验排队；本地执行记录不会阻挡后续平台请求。')

    def validate(self, request):
        super().validate(request)
        if request.capability_id == 'oasis.save_order_progress':
            for field in ('parameters', 'step_material_records'):
                if field in request.arguments:
                    try: parsed = json.loads(request.arguments[field])
                    except (TypeError, ValueError) as exc:
                        raise ProtocolError('invalid_arguments', f'{field} must be a valid JSON string', path=[field]) from exc
                    if field == 'parameters' and not isinstance(parsed, dict):
                        raise ProtocolError('invalid_arguments', 'parameters must encode the full step-ID-to-steps JSON object', path=[field])

    async def query_platform_task(self, platform_task_id):
        return await asyncio.to_thread(self._query_complete_order, platform_task_id)

    def _query_complete_order(self, platform_task_id):
        try:
            order_id = str(UUID(platform_task_id))
            status, raw = remote_request(self.connection, 'GET', '/api/order/order?input=')
            payload = json.loads(raw)
            if isinstance(payload, dict):
                if payload.get('code') != 1:
                    raise ValueError('Order list returned an error')
                payload = payload.get('data')
            if status != 200 or not isinstance(payload, list):
                raise ValueError('Invalid order list')
            matches = [x for x in payload if isinstance(x, dict) and str(x.get('id', '')).lower() == order_id]
            if len(matches) != 1:
                raise ProtocolError('order_unconfirmed', 'Order was not uniquely found')
            order = matches[0]
            samples = order.get('preintakeIds') or []
            sample_ids = [str(UUID(x['id'])) for x in samples]
            parameters = order.get('parameters')
            if isinstance(parameters, str):
                parameters = json.loads(parameters)
            expected = set(parameters) if isinstance(parameters, dict) else set()
            rows = []
            if sample_ids:
                status, raw = remote_request(self.connection, 'POST', '/api/scheduler/gantt/gantts-by-samples', json.dumps(sample_ids).encode())
                data = json.loads(raw)
                if isinstance(data, dict):
                    if data.get('code') != 1:
                        raise ValueError('Gantt query returned an error')
                    data = data.get('data')
                if status != 200 or not isinstance(data, list):
                    raise ValueError('Invalid Gantt response')
                rows = [x for x in data if isinstance(x, dict) and str(x.get('sampleId', '')).lower() in sample_ids]
            expected = {str(x).lower() for x in expected}
            missing_by_sample = {
                sample_id: sorted(expected - {str(row['stepId']).lower() for row in rows
                                               if str(row.get('sampleId', '')).lower() == sample_id
                                               and row.get('stepId')})
                for sample_id in sample_ids
            }
            missing = sorted({step for values in missing_by_sample.values() for step in values})
            abnormal = [x for x in samples if x.get('status') == -3]
            running = [x for x in rows if x.get('startTime') and not x.get('endTime')]
            unfinished = [x for x in rows if not x.get('endTime')]
            if abnormal:
                phase, reason = 'unknown', '样品存在异常状态'
            elif running:
                phase, reason = 'running', '存在已开始但未结束的步骤'
            elif sample_ids and rows and not unfinished and all(x.get('startTime') for x in rows):
                phase, reason = 'completed', '已查询的甘特图步骤均已开始并结束，且无异常样品'
            else:
                phase, reason = 'unknown', '缺少样品、甘特图或步骤开始及结束记录'
            return {'device_id': self.description.device_id, 'platform_task_id': order_id,
                    'task_phase': phase, 'reason': reason, 'order_status': order.get('status'),
                    'sample_ids': sample_ids, 'expected_step_ids': sorted(expected),
                    'missing_step_ids': missing, 'missing_steps_by_sample': missing_by_sample,
                    'steps': rows, 'abnormal_sample_count': len(abnormal),
                    'observed_at': datetime.now(timezone.utc).isoformat()}
        except ProtocolError:
            raise
        except (ValueError, TypeError, KeyError, OSError, TransportError) as exc:
            raise ProtocolError('task_query_failed', 'Oasis order or Gantt data could not be read') from exc

    def read_state(self):
        missing = []
        if not get_package_setting('OASIS_SSH_PASSWORD'): missing.append('OASIS_SSH_PASSWORD')
        if self.connection.get('via_gateway', False) and not get_package_setting('SCP_LAB_GATEWAY_PASSWORD'): missing.append('SCP_LAB_GATEWAY_PASSWORD')
        if missing:
            return BackendState(available=False, availability_message='Missing environment configuration: '+', '.join(missing))
        if self._state_error:
            return BackendState(available=False, availability_message=self._state_error)
        return BackendState(available=True, observation=self._state_observation,
                            availability_message='Platform status has not been queried' if self._state_observation is None else None)

    def read_platform_state(self):
        return self._state_observation.values['platform_state'] if self._state_observation else None

    async def refresh_state(self):
        async with self._state_refresh_lock:
            try:
                values = await asyncio.to_thread(self._query_scheduler_status)
                self._state_observation = StateObservation(values=values, observed_at=values['observed_at'],
                                                           source=values['source'], kind='device_reported')
                self._state_error = None
            except Exception as exc:
                self._state_observation = None
                self._state_error = f'Platform status unavailable: {type(exc).__name__}: {str(exc)[:250]}'

    def _query_scheduler_status(self):
        status, raw = remote_request(self.connection, 'GET', '/api/order/order?input=')
        if status != 200:
            raise ValueError(f'Oasis order list returned HTTP {status}')
        orders = json.loads(raw)
        if isinstance(orders, dict):
            if orders.get('code') != 1:
                raise ValueError('Oasis order list did not report success')
            orders = orders.get('data')
        if not isinstance(orders, list) or any(not isinstance(order, dict) for order in orders):
            raise ValueError('Oasis order list is invalid')
        scheduler = {}
        try:
            scheduler = self._read_scheduler()
        except Exception:
            pass
        return {'platform_state': 'busy' if orders else 'idle', 'visible_order_count': len(orders),
                'has_task': scheduler.get('hasTask'), 'scheduler_status': scheduler.get('status'),
                'platform_creation_time': scheduler.get('creationTime'),
                'observed_at': datetime.now(timezone.utc).isoformat(), 'source': 'oasis.order-list'}

    def _read_scheduler(self):
        status, raw = remote_request(self.connection, 'GET', '/api/scheduler/scheduler/scheduler-status')
        if not 200 <= status < 300:
            raise ValueError(f'Oasis scheduler status returned HTTP {status}')
        payload = json.loads(raw)
        if not isinstance(payload, dict) or type(payload.get('code')) is not int or payload['code'] != 1:
            raise ValueError('Oasis scheduler status did not report business success')
        data = payload.get('data')
        if not isinstance(data, dict) or type(data.get('hasTask')) is not bool:
            raise ValueError('Oasis scheduler response is missing a boolean hasTask')
        scheduler_status = data.get('status')
        if scheduler_status is not None and type(scheduler_status) is not int:
            raise ValueError('Oasis scheduler status is not an integer')
        creation_time = data.get('creationTime')
        if creation_time is not None and not isinstance(creation_time, str):
            raise ValueError('Oasis creationTime is not a string')
        return data

    async def execute(self,request,context):
        if request.capability_id == 'oasis.get_skill_reference':
            return skill_reference.read(request.arguments)
        if request.capability_id == 'oasis.get_create_experiment_guide':
            return BackendResult(
                result={'process_id':PROCESS_ID, 'title':PROCESS_TITLE, 'instructions':PROCESS_TEXT},
                completion_evidence=CompletionEvidence(kind='local_process_guide', physical_completion_verified=False),
                device_released=True)
        context.report_progress({'stage':'connecting'})
        return await asyncio.to_thread(self._execute,request.capability_id.removeprefix('oasis.'),request.arguments)

    def _execute(self,name,a):
        write=name in {'reset_locations','create_order_code','save_order_progress','material_in','save_order_step','start_experiment'}
        method='GET';body=None
        if name=='list_workflows': path='/api/workflow/workflow-category-label?includeDetails=true&canUse=true'
        elif name=='get_sub_workflow': path='/api/workflow/sub-workflow/'+a['sub_workflow_id']+'/step-parameters'
        elif name=='get_material_requirements': path='/api/storage/location/work-flow-need-material-type-mode/'+a['sub_workflow_id']
        elif name=='get_assigned_samples': path='/api/storage/location/pre-distribute-sample/'+a['associate_id']
        elif name=='get_empty_locations':
            path='/api/storage/location/empty-locations-by-type?'+urlencode({'materialTypeMode':a['material_type_mode'],'locCount':a.get('loc_count',1),'workflowId':a['workflow_id'],'commonlyOrderId':a['order_id'],'materialTypeId':a.get('material_type_id','')})
        elif name=='reset_locations': method='POST';path='/api/storage/location/reset-location'
        elif name=='create_order_code': path='/api/order/order/order-code'
        elif name=='save_order_progress':
            method='PUT';path='/api/order/order/order-progess';body={'commonlyOrderId':a.get('commonly_order_id'),'concurrencyStamp':a.get('concurrency_stamp',''),'currentStep':a.get('current_step',2),'orderCode':a['order_code'],'orderName':a['order_name'],'parameters':a['parameters'],'stepMaterialRecords':a.get('step_material_records','{}'),'workflowId':a['workflow_id'],'workflowName':a['workflow_name']}
        elif name=='material_in': method='POST';path='/api/storage/location/material-and-in-by-locations';body=[{'associateId':a['order_id'],'locationIds':a['location_ids'],'materialTypeId':a['material_type_id'],'verifyLocs':None}]
        elif name=='save_order_step': method='PUT';path='/api/order/order/order-progess-only-step';body={'step':a['step'],'orderCode':a['order_code'],'orderName':a['order_name'],'materialParameter':None}
        elif name=='start_experiment': method='PUT';path='/api/order/order/start';body={'materialIds':a['material_ids']}
        else: return BackendResult(status='failed',error=ExecutionError(code='unknown_capability',message=name),device_released=True)
        try:
            status,raw=remote_request(self.connection,method,path,json.dumps(body,ensure_ascii=False).encode('utf-8') if body is not None else None)
            try: payload=json.loads(raw)
            except (ValueError,UnicodeDecodeError):
                return BackendResult(status='unknown' if write else 'failed',error=ExecutionError(code='invalid_oasis_response',message='Response was not valid JSON',details={'http_status':status}),device_released=not write)
            if not 200<=status<300 or (isinstance(payload,dict) and 'code' in payload and payload['code']!=1) or (write and (not isinstance(payload,dict) or payload.get('code')!=1)):
                return BackendResult(status='unknown' if write else 'failed',error=ExecutionError(code='oasis_api_error',message='Oasis did not report success',details={'http_status':status,'response':payload}),device_released=not write)
            if name == 'material_in' and payload.get('data') is not True:
                return BackendResult(status='unknown',error=ExecutionError(code='oasis_result_unconfirmed',message='Material registration did not return data=true; verify platform before retrying.',details={'http_status':status,'response':payload}),device_released=False)
            result={'http_status':status,'response':payload}
            evidence=CompletionEvidence(kind='oasis_api_response',physical_completion_verified=False,details={'operation':name})
            if name=='start_experiment':
                return BackendResult(status='unknown',result=result,completion_evidence=evidence,error=ExecutionError(code='execution_unconfirmed',message='Start accepted; platform execution and release are not verified.'),device_released=False)
            return BackendResult(result=result,completion_evidence=evidence,device_released=True)
        except TransportError as exc:
            uncertain=write and exc.request_sent
            return BackendResult(status='unknown' if uncertain else 'failed',error=ExecutionError(code='transport_unconfirmed' if uncertain else 'transport_unavailable',message=str(exc)),device_released=not uncertain)

def create_backend(config):
    return OasisBackend(config)
