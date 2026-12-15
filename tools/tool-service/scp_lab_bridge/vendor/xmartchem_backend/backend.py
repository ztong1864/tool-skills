"""SCP-Lab adapter for XmartChem FDU API; no autonomous experiment planning."""
import asyncio
import os
import json
from pathlib import Path
from copy import deepcopy
from datetime import datetime, timezone
from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendResult, BackendState, Capability, CompletionEvidence, DeviceDescription, ExecutionError, ProtocolError, StateObservation
from . import transport
from .protocol_utils import normalize_protocol_structure, validate_protocol_json
from .capability_specs import SPECS, COMMON_FIELDS

S = {'type': 'string', 'minLength': 1, 'maxLength': 256}
TASK = {'type': 'integer', 'minimum': 0}
CONFIRM = {'const': True, 'description': 'Only after explicit user approval for this specific operation.'}
PAGINATION = {'sort': {'enum': ['asc', 'desc']}, 'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 1000}}
RESOURCE = {'type': 'object', 'required': ['layout_code', 'resource_type'], 'properties': {'layout_code': S, 'resource_type': S}, 'additionalProperties': True}
TRAY_REQUEST = {'type': 'object', 'properties': {'tray_QR_code': {'type': 'string'}, 'resource_list': {'type': 'array', 'minItems': 1, 'items': RESOURCE}}, 'required': ['resource_list'], 'additionalProperties': False}
BATCH_TRAY = {'type': 'object', 'properties': {'resource_req_list': {'type': 'array', 'minItems': 1, 'items': {'type': 'object', 'properties': {'tray_QR_code': S, 'resource_list': {'type': 'array', 'minItems': 1, 'items': {'type': 'object'}}}, 'required': ['tray_QR_code', 'resource_list'], 'additionalProperties': True}}}, 'required': ['resource_req_list'], 'additionalProperties': False}
OUT_REQUEST = {'type': 'object', 'properties': {'layout_list': {'type': 'array', 'minItems': 1, 'items': {'type': 'object', 'properties': {'layout_code': S, 'resource_type': {'type': 'string'}}, 'required': ['layout_code'], 'additionalProperties': False}}}, 'required': ['layout_list'], 'additionalProperties': False}
CHEMICAL_REQUEST = {'type': 'object', 'minProperties': 1, 'description': 'FDU API chemical object; consult manufacturer documentation for fields and units.'}

def capability(name, description, props, required=(), write=False, limitations=()):
    props = deepcopy(props); required = list(required)
    if write: props['confirm'] = CONFIRM; required.append('confirm')
    guidance, fields = SPECS[name]
    for field, schema in props.items():
        if field in fields or field in COMMON_FIELDS:
            schema['description'] = fields.get(field, COMMON_FIELDS.get(field))
    return Capability(capability_id='xmartchem.' + name, version='0.3.0', description=guidance,
        input_schema={'type': 'object', 'properties': props, 'required': required, 'additionalProperties': False},
        result_schema={'type': 'object', 'properties': {'response': {'type': 'object', 'description':'服务器 worker 的返回对象；response.response 是平台原始响应，任务创建成功时 response.task_id 是平台任务 ID。'}}, 'required': ['response']},
        completion_criteria='以执行记录和平台原始业务响应为准；只读调用成功不保证响应中的业务 code 成功，写操作须平台返回 code=200，设备动作受理仍可能为 unknown。',
        limitations=['Not every API or physical operation has been verified end to end on the target platform.', 'API response does not establish physical readiness or completion.'] + (['Requires explicit user approval for this specific operation; confirm is not proof of authorization.'] if write else []) + list(limitations))

class XmartchemBackend(DeviceBackend):
    # XmartChem handles task scheduling and concurrent platform requests.
    platform_managed_concurrency = True

    def __init__(self, config):
        self.connection = config.connection
        self._state_observation = None
        self._state_error = None
        self._state_lock = asyncio.Lock()
        state_schema = {'type':'object','description':'XmartChem 化学自动化平台管理器，支持加液、加固、过滤、高滤与反应控制协议任务，相关接口由本设备能力提供；技能和动作规范可通过 xmartchem.get_skill_reference 查询。平台状态来自设备列表、活动任务及故障告警；状态是平台报告的观测，非物理就绪证明。','properties':{
            'platform_state':{'enum':['idle','busy','needs_attention'],'description':'基于设备、任务及告警综合映射；异常或暂停优先。'},
            'devices':{'type':'array','items':{'type':'object'},'description':'设备列表原始记录，含 device_code、device_name、status。'},
            'active_tasks':{'type':'array','items':{'type':'object'},'description':'筛选出的运行、暂停、正在暂停、正在终止或急停任务；排除可能长期保留的未开始任务。'},
            'active_notices':{'type':'array','items':{'type':'object'},'description':'未标为修复完成的故障和告警。'},
            'observed_at':{'type':'string','description':'查询时间。'},'source':{'const':'xmartchem.platform_status','description':'平台设备、任务和告警接口汇总。'}},
            'required':['platform_state','devices','active_tasks','active_notices','observed_at','source']}
        self.description = DeviceDescription(device_id=config.device_id, model_id='xmartchem', device_class='chemical_synthesis_platform', display_name='XmartChem FDU', backend_id='xmartchem.fdu.api.v1', execution_mode='hardware', physical_execution=True, cancellation_supported=False, state_schema=state_schema)
        self.capabilities = [
            Capability(capability_id='xmartchem.get_skill_reference', version='0.1.0',
                description='只读查询按 SCP-Lab 调用方式整理的 XmartChem 技能资料：实验步骤、单元 JSON、资源、任务和风险参考。先取索引，再按 document_id 分页读取；入口为 SCP-Lab/调用指南.md，完整厂商 API 映射见 SCP-Lab/厂商API覆盖清单.md，逐管查询见 SCP-Lab/设备清单和逐管任务查询.md，报告文件下载见 SCP-Lab/检测报告下载.md。资料不执行原技能脚本，不自动完成资源校验、风险审查或协议生成；使用已注册 MCP 能力并核对用户授权。',
                input_schema={'type':'object','properties':{'document_id':{'type':'string','description':'索引返回的文档标识；省略时返回目录。'},'offset':{'type':'integer','minimum':0,'description':'从 0 开始的字符偏移。'},'limit':{'type':'integer','minimum':1,'maximum':12000,'description':'每次返回字符数，默认 8000。'}},'additionalProperties':False},
                result_schema={'type':'object','properties':{'documents':{'type':'array'},'document_id':{'type':'string'},'content':{'type':'string'},'next_offset':{'type':['integer','null']}},'additionalProperties':False},
                completion_criteria='返回本地技能参考资料，不请求平台或执行技能脚本。', limitations=['仅为资料，不自动生成协议、核验资源或执行实验；原脚本及外部依赖未随包提供。']),
            Capability(capability_id='xmartchem.fetch_report', version='0.1.0',
                description='只读通过 SSH/SFTP 下载检测报告。默认经本包 SSH 中转连接独立报告主机，不使用化学平台 HTTP API。扫描固定报告目录的一层，按文件名 patterns 筛选并下载修改时间最新的一份；样品命名规则未确认时不能将全目录最新报告当作指定实验结果。默认 PDF，可配置 CSV/Excel 等格式。本能力返回本地文件和校验清单，不解析内容。文件稳定不代表检测完成或合格；无文件、同时间多份、仍在写入均明确报错。MCP：submit_execution 的 device_id=xmartchem，capability_id=xmartchem.fetch_report，arguments={"patterns":["样品编号_*.pdf"]}；用 get_execution 查询，结果直接位于 result。',
                input_schema={'type':'object','properties':{'patterns':{'type':'array','minItems':1,'maxItems':20,'items':{'type':'string','minLength':1,'maxLength':256,'pattern':r'^[^/\\\r\n\u0000]+$'},'description':'覆盖默认文件名通配符；仅文件名，不允许路径。省略则使用配置 patterns。'}},'additionalProperties':False},
                result_schema={'type':'object','required':['status','local_path','sha256','remote_path','size_bytes'],'additionalProperties':True},
                completion_criteria='成功下载、远端大小和修改时间在观察窗口及传输前后不变、字节数吻合；返回本地 SHA-256 和清单。仅证明获取文件成功，不证明实验完成。',
                limitations=['密码和已核验的报告主机密钥默认从接入包 xmartchem_backend/config 读取。', '默认最大文件 512 MiB；只扫描一层，不自动解析报告。']),
            capability('get_resources','Read device resource snapshot.',{'layout_code': S}),
            capability('list_devices','Read device list.',PAGINATION),
            capability('list_tasks','Read FDU task list.',{**PAGINATION,'status':{'type':'array','items':{'type':'integer'}}}),
            capability('get_task','Read one FDU task.',{'task_id':TASK},['task_id']),
            capability('get_notices','Read FDU notices, faults or alarms.',{'types':{'type':'array','items':{'type':'integer','enum':[0,1,2]}}}),
            capability('list_chemicals','Query the chemical library using GET query parameters.',{'query_key':{'type':'string'},**PAGINATION}, limitations=['GET parameter placement requires verification against the actual server.']),
            capability('init_devices','Initialize selected devices or explicitly select the whole station.',{'device_ids':{'type':'array','minItems':1,'items':S},'all_devices':{'const':True}},[],True, ['Specify exactly one of device_ids or all_devices=true; whole-station initialization affects every device.']),
            capability('in_tray','Perform material loading.',{'payload':TRAY_REQUEST},['payload'],True),
            capability('batch_in_tray','Perform batch material loading.',{'payload':BATCH_TRAY},['payload'],True),
            capability('out_tray','Perform tray unloading.',{'payload':OUT_REQUEST},['payload'],True, ['The upstream API allows layout_code All; inspect the payload before approval.']),
            capability('batch_out_tray','Perform batch tray unloading.',{'payload':OUT_REQUEST},['payload'],True, ['The upstream API allows layout_code All; inspect the payload before approval.']),
            capability('create_task','Create a reviewed device protocol task without starting it.',{'task_name':S,'protocol':{'oneOf':[{'type':'object'},{'type':'array','minItems':1,'items':{'type':'object'}}]}},['task_name','protocol'],True, ['Resource/risk/ontology workflow and approval must be completed by the caller.']),
            capability('update_task','Replace the configuration of an existing unstarted task via AddTask.',{'task_id':{'type':'integer','minimum':1},'task_name':S,'protocol':{'oneOf':[{'type':'object'},{'type':'array','minItems':1,'items':{'type':'object'}}]}},['task_id','task_name','protocol'],True, ['Updates an existing task; caller must complete resource/risk checks and explicitly approve the change.']),
            capability('start_task','Start or resume an existing task.',{'task_id':TASK,'skip_curr_taskunit':{'type':'integer','enum':[0,1,2,3,4]},'run_by_single_tube':{'type':'integer','enum':[0,1]},'quick_cap':{'type':'integer','enum':[0,1]},'use_tip_type':{'type':'string','maxLength':100}},['task_id'],True, ['Default skip_curr_taskunit is 1; inspect options and get separate start approval.']),
            capability('stop_task','Request task pause; a running action may continue before pause.',{'task_id':TASK},['task_id'],True),
            capability('cancel_task','Request task termination and resource reset.',{'task_id':TASK},['task_id'],True),
            capability('delete_task','Delete an unstarted task.',{'task_id':TASK},['task_id'],True),
            capability('recover_fault','Request fault recovery for explicitly listed notices.',{'ids':{'type':'array','minItems':1,'items':TASK},'all_notices':{'const':True},'recovery_type':{'type':'integer','enum':[0,1,2,3,4,5]},'resume_task':{'type':'integer','enum':[0,1]}},['recovery_type','resume_task'],True, ['Disabled until administrator configures FDU_FAULT_RECOVERY_PATH to a verified endpoint; PDF conflicts with Notice.', 'Specify exactly one of ids or all_notices=true; no implicit task resumption.']),
            capability('add_chemical','Add a chemical definition.',{'payload':CHEMICAL_REQUEST},['payload'],True),
            capability('update_chemical','Update an existing chemical definition.',{'payload':{'type':'object','required':['fid'],'properties':{'fid':TASK},'additionalProperties':True}},['payload'],True),
            capability('delete_chemical','Delete an existing chemical definition.',{'chemical_id':TASK},['chemical_id'],True),
        ]
        for item in self.capabilities:
            item.description += (' MCP 调用：通过 submit_execution 提交 request（device_id=xmartchem、capability_id 为本能力 ID、arguments 按 input_schema 填写），'
                '然后在同一服务会话用 get_execution 查询 run_id；submit_execution 受理不表示执行成功。'
                + ('本地资料或下载清单直接位于执行记录 result 中。' if item.capability_id in ('xmartchem.get_skill_reference', 'xmartchem.fetch_report') else '平台原始响应位于执行记录 result.response.response；创建任务的平台 task_id 位于 result.response.task_id。') +
                '平台负责处理后续请求；可通过 get_platform_task、get_platform_inventory、get_platform_notices 或 get_device_state 只读核实。')
    def read_state(self):
        if self.connection.get('via_gateway',True):
            missing=[] if os.environ.get('SCP_LAB_GATEWAY_PASSWORD') else ['SCP_LAB_GATEWAY_PASSWORD']
        else:
            mode=os.environ.get('FDU_DEVICE_AUTH_MODE','none').lower()
            required={'none':('FDU_DEVICE_BASE_URL',),'token':('FDU_DEVICE_BASE_URL','FDU_DEVICE_USERNAME','FDU_DEVICE_PASSWORD'),'bearer':('FDU_DEVICE_BASE_URL','FDU_DEVICE_TOKEN')}.get(mode,('FDU_DEVICE_BASE_URL',))
            missing=[k for k in required if not os.environ.get(k)]
            if mode not in ('none','token','bearer'): missing.append('valid FDU_DEVICE_AUTH_MODE')
        if missing: return BackendState(available=False, availability_message='Missing environment configuration: '+', '.join(missing))
        if self._state_error: return BackendState(available=False, availability_message=self._state_error)
        return BackendState(available=True, observation=self._state_observation, availability_message='Platform status has not been queried' if self._state_observation is None else None)

    def read_platform_state(self):
        return self._state_observation.values['platform_state'] if self._state_observation else None

    async def refresh_state(self):
        async with self._state_lock:
            try:
                values = await asyncio.to_thread(self._query_platform_state)
                self._state_observation = StateObservation(values=values, observed_at=values['observed_at'], source=values['source'], kind='device_reported')
                self._state_error = None
            except Exception as exc:
                self._state_observation = None
                self._state_error = f'Platform status unavailable: {type(exc).__name__}: {str(exc)[:250]}'

    async def query_platform_task(self, platform_task_id: str) -> dict:
        if not platform_task_id.isascii() or not platform_task_id.isdecimal() or int(platform_task_id) <= 0:
            raise ProtocolError("invalid_arguments", "Provide the positive numeric XmartChem task ID")
        task_id = int(platform_task_id)
        try:
            response = await asyncio.to_thread(self._read_platform, "get_task", {"task_id": task_id})
        except (ValueError, OSError, RuntimeError, transport.TransportError) as exc:
            raise ProtocolError("task_query_failed", "XmartChem task feedback could not be read") from exc
        # Preserve the raw vendor reply. Map only an explicit status tied to this task.
        task = response
        if isinstance(response.get("data"), dict):
            task = response["data"]
        if str(task.get("task_id")) != str(task_id):
            raise ProtocolError("task_query_failed", "Platform response does not identify the requested task")
        status = task.get("status")
        phase = {0: "not_started", 1: "running", 2: "completed", 3: "paused",
                 4: "failed", 5: "cancelled", 6: "pausing", 7: "terminating",
                 8: "emergency_stop"}.get(
            status, "unknown"
        ) if type(status) is int else "unknown"
        units = task.get("unit_list")
        groups = {}
        tubes = {}
        missing_tube = []
        status_names = {0: "not_started", 1: "running", 2: "completed", 4: "failed"}
        if isinstance(units, list):
            for index, unit in enumerate(units):
                if not isinstance(unit, dict):
                    raise ProtocolError("task_query_failed", "Task unit list contains an invalid record")
                raw_status = unit.get("status")
                key = str(raw_status) if type(raw_status) is int else "unknown"
                summary = {field: unit.get(field) for field in
                           ("unit_id", "unit_type", "status", "layout_code", "layout_code_ref",
                            "unit_row", "unit_column", "unit_begin_time", "unit_end_time", "process_json")
                           if field in unit}
                summary["unit_index"] = index
                summary["unit_phase"] = status_names.get(raw_status, "unknown") if type(raw_status) is int else "unknown"
                groups.setdefault(key, []).append(summary)
                tube = unit.get("layout_code_ref") or unit.get("layout_code")
                if isinstance(tube, str) and tube:
                    tubes.setdefault(tube, []).append(summary)
                else:
                    missing_tube.append(summary)
        return {"device_id": self.description.device_id, "platform_task_id": task_id,
                "task_phase": phase, "status_code": status, "response": response,
                "units_by_raw_status": groups, "units_by_tube": tubes,
                "unit_count": len(units) if isinstance(units, list) else None,
                "unit_counts_by_raw_status": {key: len(items) for key, items in groups.items()},
                "tube_count": len(tubes) if isinstance(units, list) else None,
                "units_without_tube": missing_tube,
                "unit_index_note": "unit_index 从 0 开始，对应 response.unit_list（或 response.data.unit_list）；单元状态 0 未开始、1 进行中、2 已完成、4 失败由用户确认，其余为 unknown。同一管可有多个步骤，不可由单步状态推断整管终态；未返回 unit_list 时分组为空，不代表没有步骤。",
                "observed_at": datetime.now(timezone.utc).isoformat()}

    async def query_platform_inventory(self) -> dict:
        try:
            devices = await asyncio.to_thread(self._read_pages, 'list_devices', 'sums', 'list', {})
        except (ValueError, OSError, RuntimeError, transport.TransportError) as exc:
            raise ProtocolError("inventory_query_failed", "XmartChem device list could not be read completely") from exc
        return {"device_id": self.description.device_id, "total": len(devices), "devices": devices,
                "source": "/api/ListDeviceInfo", "observed_at": datetime.now(timezone.utc).isoformat()}

    async def query_platform_notices(self) -> dict:
        try:
            response = await asyncio.to_thread(self._read_platform, 'get_notices', {})
        except (ValueError, OSError, RuntimeError, transport.TransportError) as exc:
            raise ProtocolError("notice_query_failed", "XmartChem notices could not be read") from exc
        return {"device_id": self.description.device_id, "response": response,
                "source": "/api/Notice", "observed_at": datetime.now(timezone.utc).isoformat()}

    def _read_platform(self, action, arguments):
        if self.connection.get('via_gateway', True):
            result = transport.request(self.connection, {'action': action, 'arguments': arguments})
        else:
            from .remote_agent import run
            result = run({'action': action, 'arguments': arguments})
        if not isinstance(result, dict) or result.get('ok') is not True or not isinstance(result.get('response'), dict):
            raise ValueError(f'{action} query failed')
        response = result['response']
        if 'code' in response and response['code'] != 200:
            raise ValueError(f'{action} returned an error')
        return response

    def _read_pages(self, action, total_key, list_key, arguments):
        entries = []
        for _ in range(10000):
            offset = len(entries)
            response = self._read_platform(action, {**arguments, 'offset':offset, 'limit':100})
            if action == 'list_devices': response = response.get('result')
            if not isinstance(response, dict): raise ValueError(f'{action} returned invalid data')
            total, rows = response.get(total_key), response.get(list_key)
            if type(total) is not int or total < 0 or not isinstance(rows, list) or any(not isinstance(row,dict) for row in rows):
                raise ValueError(f'{action} returned invalid pagination')
            entries.extend(rows)
            if len(entries) > total: raise ValueError(f'{action} pagination inconsistent')
            if len(entries) == total: return entries
            if not rows: raise ValueError(f'{action} pagination incomplete')
        raise ValueError(f'{action} exceeded status query limit')

    def _query_platform_state(self):
        devices = self._read_pages('list_devices', 'sums', 'list', {})
        if not devices: raise ValueError('No platform devices returned')
        if any(type(d.get('status')) is not int or d['status'] not in range(7) for d in devices):
            raise ValueError('Unknown device status')
        tasks = self._read_pages('list_tasks', 'task_sums', 'task_list', {'status':[1,3,6,7,8]})
        if any(type(t.get('status')) is not int or t['status'] not in (1,3,6,7,8) for t in tasks):
            raise ValueError('Task status filter returned unexpected results')
        notices = self._read_platform('get_notices', {'types':[1,2]})
        total, rows = notices.get('sums'), notices.get('list')
        if type(total) is not int or not isinstance(rows,list) or len(rows) != total or any(not isinstance(n,dict) for n in rows):
            raise ValueError('Notice list is incomplete or invalid')
        if any(type(n.get('type')) is not int or n['type'] not in (1,2) or type(n.get('status')) is not int or n['status'] not in (0,1,2,3) for n in rows):
            raise ValueError('Notice returned unknown type or status')
        active_notices = [n for n in rows if n['status'] != 3]
        attention = any(d['status'] == 2 for d in devices) or any(t['status'] in (3,8) for t in tasks) or bool(active_notices)
        busy = any(d['status'] == 1 for d in devices) or any(t['status'] in (1,6,7) for t in tasks)
        return {'platform_state':'needs_attention' if attention else 'busy' if busy else 'idle',
                'devices':devices,'active_tasks':tasks,'active_notices':active_notices,
                'observed_at':datetime.now(timezone.utc).isoformat(),'source':'xmartchem.platform_status'}
    def validate(self, request):
        super().validate(request)
        if request.capability_id in ('xmartchem.create_task', 'xmartchem.update_task'):
            try:
                protocol = request.arguments['protocol']
                if isinstance(protocol, dict) and 'layout_list' in protocol:
                    allowed = {'layout_list', 'task_template_id_list', 'is_audit_log', 'is_copy'}
                    unknown = set(protocol) - allowed
                    if unknown:
                        raise ValueError('Task envelope fields not yet verified for AddTask: ' + ', '.join(sorted(unknown)))
                    if 'task_template_id_list' in protocol and (not isinstance(protocol['task_template_id_list'], list) or any(type(item) is not int for item in protocol['task_template_id_list'])):
                        raise ValueError('task_template_id_list must be an array of integers')
                    for field in ('is_audit_log', 'is_copy'):
                        if field in protocol and type(protocol[field]) is not bool:
                            raise ValueError(field + ' must be a boolean')
                layout,_=normalize_protocol_structure(request.arguments['protocol']);validate_protocol_json(layout)
            except Exception as exc: raise ProtocolError('invalid_arguments',str(exc)) from exc
        if request.capability_id == 'xmartchem.init_devices' and (('device_ids' in request.arguments) == ('all_devices' in request.arguments)):
            raise ProtocolError('invalid_arguments','Specify exactly one of device_ids or all_devices')
        if request.capability_id == 'xmartchem.recover_fault' and (('ids' in request.arguments) == ('all_notices' in request.arguments)):
            raise ProtocolError('invalid_arguments','Specify exactly one of ids or all_notices')
    async def execute(self, request, context):
        if request.capability_id == 'xmartchem.fetch_report':
            from .result_files import download_report
            context.report_progress({'stage':'downloading_report'})
            try:
                result = await asyncio.to_thread(download_report, self.connection, request.arguments)
                return BackendResult(result=result, completion_evidence=CompletionEvidence(kind='sftp_file_download', physical_completion_verified=False, details={'sha256':result['sha256'], 'remote_path':result['remote_path']}), device_released=True)
            except Exception as exc:
                return BackendResult(status='failed', error=ExecutionError(code='report_download_failed', message=f'{type(exc).__name__}: {str(exc)[:500]}'), device_released=True)
        if request.capability_id == 'xmartchem.get_skill_reference':
            references = json.loads((Path(__file__).parent / 'skill_references.json').read_text(encoding='utf-8'))
            args = request.arguments
            doc = args.get('document_id')
            if doc is None:
                result = {'documents': [{'document_id': key, 'characters': len(value)} for key, value in references.items()]}
            elif doc not in references:
                return BackendResult(status='failed', error=ExecutionError(code='unknown_skill_document',message='Document not found in the bundled reference index.'),device_released=True)
            else:
                content = references[doc]; offset = args.get('offset', 0); end = offset + args.get('limit', 8000)
                result = {'document_id':doc,'content':content[offset:end],'next_offset':end if end < len(content) else None}
            return BackendResult(result=result,completion_evidence=CompletionEvidence(kind='local_reference',physical_completion_verified=False),device_released=True)
        context.report_progress({'stage':'requesting_fdu_api'})
        return await asyncio.to_thread(self._execute, request.capability_id.split('.',1)[1], request.arguments)
    def _execute(self, action, args):
        write=action in {'init_devices','in_tray','batch_in_tray','out_tray','batch_out_tray','create_task','update_task','start_task','stop_task','cancel_task','delete_task','recover_fault','add_chemical','update_chemical','delete_chemical'}
        try:
            if self.connection.get('via_gateway',True): data=transport.request(self.connection,{'action':action,'arguments':args})
            else:
                from .remote_agent import run
                data=run({'action':action,'arguments':args})
            if not isinstance(data,dict) or not isinstance(data.get('ok'),bool):
                return BackendResult(status='unknown' if write else 'failed',error=ExecutionError(code='invalid_bridge_response',message='Worker response is invalid'),device_released=not write)
            if not data['ok']:
                uncertain=write and data.get('phase')=='mutation'
                return BackendResult(status='unknown' if uncertain else 'failed',error=ExecutionError(code='fdu_result_unconfirmed' if uncertain else 'fdu_request_failed',message=str(data.get('error','FDU request failed'))[:1000],details={'phase':data.get('phase')}),device_released=not uncertain)
            evidence=CompletionEvidence(kind='fdu_api_response',physical_completion_verified=False,details={'action':action})
            if action in {'start_task','stop_task','cancel_task','init_devices','in_tray','batch_in_tray','out_tray','batch_out_tray','recover_fault'}:
                return BackendResult(status='unknown',result={'response':data},completion_evidence=evidence,error=ExecutionError(code='operation_unconfirmed',message='API accepted the command; physical outcome and device release require confirmation.'),device_released=False)
            return BackendResult(result={'response':data},completion_evidence=evidence,device_released=True)
        except transport.TransportError as exc:
            uncertain=write and exc.sent
            return BackendResult(status='unknown' if uncertain else 'failed',error=ExecutionError(code='transport_unconfirmed' if uncertain else 'transport_unavailable',message=str(exc)),device_released=not uncertain)

def create_backend(config): return XmartchemBackend(config)
