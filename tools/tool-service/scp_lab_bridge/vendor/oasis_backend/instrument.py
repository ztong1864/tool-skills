"""Read an instrument's observed use in the Oasis experiment timeline."""

import asyncio
import json
from datetime import datetime, timezone
from uuid import UUID

from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendResult, BackendState, Capability, CompletionEvidence, DeviceDescription, ExecutionError, ProtocolError, StateObservation

from .transport import TransportError, request

DEVICE_PURPOSES = {
    'oasis-liquid-handler-a':'液体处理与移液', 'oasis-desktop-robot':'桌面物料搬运',
    'oasis-mobile-robot':'设备间移动搬运', 'oasis-component-library-robot':'组件库物料搬运',
    'oasis-desktop-fixed-stack-a':'桌面样品或耗材暂存',
    'oasis-component-library-fixed-stack-a':'组件库物料暂存',
    'oasis-component-library-stack-a':'组件库物料暂存',
    'oasis-incubator-a':'样品培养与暂存',
    'oasis-high-content-imager-a':'高内涵细胞成像',
}


class OasisInstrument(DeviceBackend):
    capabilities = []
    state_independent_capabilities = frozenset({
        'oasis.list_result_files', 'oasis.read_result_file',
        'oasis.read_result_table', 'oasis.download_result_file',
    })

    def __init__(self, config):
        self.connection = config.connection
        self.options = config.options
        self.capabilities = []
        self.instrument_id = str(UUID(config.options["platform_device_id"]))
        result_note = (
            " 高内涵仪工作结束不代表结果文件立即可读；后台软件可能仍在处理，"
            "应等待并以结果接口或目录的实际查询为准，也可读取用户指定的文件；不能把设备状态当作文件已生成的证明。"
            if config.device_id == 'oasis-high-content-imager-a' else ''
        )
        self.description = DeviceDescription(
            device_id=config.device_id, display_name=config.display_name or config.device_id,
            model_id="oasis-instrument", device_class=config.options["device_class"],
            backend_id="oasis.instrument.gantt", execution_mode="hardware", physical_execution=True,
            state_schema={
                "type": "object",
                "description": f"{config.display_name or config.device_id} 是 Oasis 平台内的状态实例，用途：{DEVICE_PURPOSES.get(config.device_id, '以平台设备说明为准')}。get_device_state 根据可见订单的甘特图匹配该设备：观察到未结束步骤为 busy，异常步骤为 needs_attention，未观察到占用时按约定为 idle。观测范围有限，不保证设备实际就绪。任务阶段使用 get_platform_task 查询。{result_note}",
                "properties": {
                    "has_platform_task": {"type": "boolean", "description": "可见订单列表非空；不是此设备已受理具体任务的直接证据。"},
                    "platform_device_id": {"type": "string", "description": "用于匹配甘特图的 Oasis 设备 ID。"},
                    "has_active_steps": {"type": "boolean", "description": "是否发现运行中样品的未结束步骤；不包含 attention_steps。"},
                    "active_sample_codes": {
                        "type": "array", "items": {"type": "string"}, "uniqueItems": True, "description": "运行中未结束步骤的样品编号。",
                    },
                    "active_steps": {"type": "array", "items": {"type": "object"}, "description": "样品状态 10 且此设备步骤有开始时间但没有结束时间的记录。"},
                    "attention_steps": {"type": "array", "items": {"type": "object"}, "description": "样品状态 -3 且此设备步骤未结束的记录；-3 的官方含义尚待确认，可能是历史记录。"},
                    "finished_steps": {"type": "array", "items": {"type": "object"}, "description": "在纳入查询的样品中，该设备具有结束时间的步骤；按平台业务规则判定步骤已完成。"},
                    "samples_checked": {"type": "integer", "minimum": 0, "description": "查询的状态 10 或 -3 样品数；为 0 时 idle 不证明设备就绪。"},
                },
                "required": ["has_platform_task", "platform_device_id", "has_active_steps", "active_sample_codes",
                             "active_steps", "attention_steps", "finished_steps", "samples_checked"],
            },
        )
        self._state = BackendState(available=False, availability_message="Instrument has not been queried")
        self._lock = asyncio.Lock()
        if config.device_id == 'oasis-high-content-imager-a':
            note = ('高内涵成像结束不代表结果文件立即可读；后台软件可能仍在处理。'
                    '根据实际目录和读取结果等待重查；文件出现或下载成功也不能单独证明处理完成。')
            path_field = {'type':'string','minLength':1,'maxLength':1000,
                          'description':'相对于结果根目录的路径，使用 / 分隔；禁止绝对路径、.. 和符号链接。'}
            self.capabilities = [
                Capability(capability_id='oasis.list_result_files', version='0.1.0',
                    description='只读列出高内涵结果根目录或其子目录中的文件和文件夹；按名称分页。'+note,
                    input_schema={'type':'object','properties':{
                        'relative_path':{**path_field,'description':path_field['description']+' 省略为根目录。'},
                        'offset':{'type':'integer','minimum':0,'description':'分页起始偏移，省略为 0。'},
                        'limit':{'type':'integer','minimum':1,'maximum':200,'description':'每页数量，省略为 100。'}},'additionalProperties':False},
                    result_schema={'type':'object','properties':{'relative_path':{'type':'string'},'entries':{'type':'array'},'total':{'type':'integer'},'next_offset':{'type':['integer','null']},'ready':{'type':'null'}},'required':['relative_path','entries','total','next_offset','ready']},
                    completion_criteria='只证明目录查询成功，不证明实验结果处理完毕。',limitations=[note]),
                Capability(capability_id='oasis.read_result_file', version='0.1.0',
                    description='只读返回指定小文件的内容（最大 1 MiB）；可选 UTF-8 文本或 base64，二进制如 Excel 可用 base64 或下载。'+note,
                    input_schema={'type':'object','properties':{'relative_path':path_field,'encoding':{'enum':['utf-8','base64'],'description':'utf-8 返回文本，base64 返回二进制编码；省略为 utf-8。'}},'required':['relative_path'],'additionalProperties':False},
                    result_schema={'type':'object','properties':{'relative_path':{'type':'string'},'encoding':{'type':'string'},'content':{'type':'string'},'size_bytes':{'type':'integer'},'modified_at_unix':{'type':['integer','null']},'sha256':{'type':'string'},'ready':{'type':'null'}},'required':['relative_path','encoding','content','size_bytes','modified_at_unix','sha256','ready']},
                    completion_criteria='读取时文件大小和修改时间保持一致；不能证明后台处理已结束。',limitations=[note]),
                Capability(capability_id='oasis.read_result_table', version='0.1.0',
                    description='读取高内涵结果 Excel（.xlsx/.xlsm）或 CSV，返回工作表和结构化行列；最大 20 MiB，分页读取。Excel 使用保存时缓存的公式值，不会重新计算；CSV 按指定编码解析。'+note,
                    input_schema={'type':'object','properties':{
                        'relative_path':path_field,
                        'sheet_name':{'type':'string','minLength':1,'maxLength':200,'description':'Excel 工作表名；省略时读取第一个，CSV 不支持此参数。'},
                        'start_row':{'type':'integer','minimum':1,'description':'从 1 开始的表格行号；省略为 1，标题行不会自动排除。'},
                        'max_rows':{'type':'integer','minimum':1,'maximum':100,'description':'每次最多行数，省略为 50。'},
                        'max_columns':{'type':'integer','minimum':1,'maximum':100,'description':'每行最多列数，省略为 50；超出会在结果中标记。'},
                        'csv_encoding':{'enum':['utf-8-sig','gb18030'],'description':'CSV 字符编码，省略为 utf-8-sig；Excel 不使用此参数。'}},
                        'required':['relative_path'],'additionalProperties':False},
                    result_schema={'type':'object','properties':{
                        'relative_path':{'type':'string'},'format':{'enum':['excel','csv']},
                        'sheet_names':{'type':'array','items':{'type':'string'}},'sheet_name':{'type':['string','null']},
                        'start_row':{'type':'integer'},'rows':{'type':'array','items':{'type':'object','properties':{'row_number':{'type':'integer'},'cells':{'type':'array'}},'required':['row_number','cells']}},
                        'next_start_row':{'type':['integer','null']},'columns_truncated':{'type':'boolean'},
                        'size_bytes':{'type':'integer'},'modified_at_unix':{'type':['integer','null']},'sha256':{'type':'string'},'ready':{'type':'null'}},
                        'required':['relative_path','format','sheet_names','sheet_name','start_row','rows','next_start_row','columns_truncated','size_bytes','modified_at_unix','sha256','ready']},
                    completion_criteria='已解析指定表格片段，读取时文件大小和修改时间未变；不证明后台处理结束。',limitations=[note,'Excel 仅返回保存时的公式缓存值；不计算公式。不支持旧版 .xls。']),
                Capability(capability_id='oasis.download_result_file', version='0.1.0',
                    description='通过只读 SFTP 下载指定结果文件到 SCP_LAB_RUN_DIR/artifacts/oasis-result-files，最大 2 GiB；返回本机路径和 SHA-256。'+note,
                    input_schema={'type':'object','properties':{'relative_path':path_field},'required':['relative_path'],'additionalProperties':False},
                    result_schema={'type':'object','properties':{'relative_path':{'type':'string'},'local_path':{'type':'string'},'size_bytes':{'type':'integer'},'modified_at_unix':{'type':['integer','null']},'sha256':{'type':'string'},'ready':{'type':'null'}},'required':['relative_path','local_path','size_bytes','modified_at_unix','sha256','ready']},
                    completion_criteria='文件复制期间大小和修改时间未变化；哈希为本地复制内容摘要，不证明后台处理完成。',limitations=[note]),
            ]
            for item in self.capabilities:
                item.description += (' 使用 submit_execution 的 request 提交：device_id=oasis-high-content-imager-a、capability_id 为本能力 ID、arguments 按 input_schema 填写；'
                    '在同一服务会话用 get_execution 查询 run_id。执行记录 result 才是文件结果，提交受理不表示读取成功。'
                    '文件读取不依赖设备状态查询，具体结果由文件服务返回。')

    def _query(self, method, path, body=None):
        status, raw = request(self.connection, method, path, body)
        if status != 200:
            raise ValueError(f"Oasis returned HTTP {status}")
        payload = json.loads(raw)
        if isinstance(payload, dict) and payload.get("code") == 1:
            payload = payload.get("data")
        if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
            raise ValueError("Oasis returned an invalid list")
        return payload

    async def query_platform_task(self, platform_task_id: str) -> dict:
        return await asyncio.to_thread(self._query_order_steps, platform_task_id)

    def _query_order_steps(self, platform_task_id: str) -> dict:
        try:
            order_id = str(UUID(platform_task_id))
        except ValueError as exc:
            raise ProtocolError("invalid_arguments", "Use the UUID from the Oasis order list") from exc
        try:
            orders = self._query("GET", "/api/order/order?input=")
            matches = [order for order in orders if str(order.get("id", "")).lower() == order_id]
            if len(matches) != 1:
                raise ProtocolError("order_unconfirmed", "The order list did not identify exactly one matching order")
            order = matches[0]
            samples = {str(UUID(sample["id"])): sample.get("status")
                       for sample in order.get("preintakeIds") or []}
            rows = self._query("POST", "/api/scheduler/gantt/gantts-by-samples",
                               json.dumps(sorted(samples)).encode()) if samples else []
        except (ValueError, KeyError, TypeError, OSError, TransportError) as exc:
            raise ProtocolError("task_query_failed", "Oasis order or Gantt data could not be read") from exc
        steps = []
        for row in rows:
            sample_id = str(row.get("sampleId", "")).lower()
            if str(row.get("deviceId", "")).lower() != self.instrument_id.lower() or sample_id not in samples:
                continue
            phase = "unknown"
            if row.get("endTime"):
                phase = "completed"
            elif row.get("startTime") and samples[sample_id] == 10:
                phase = "running"
            steps.append({**row, "task_phase": phase, "sample_status": samples[sample_id]})
        return {"device_id": self.description.device_id, "platform_task_id": order_id,
                "platform_device_id": self.instrument_id, "order_status": order.get("status"),
                "samples_checked": len(samples), "steps": steps,
                "observed_at": datetime.now(timezone.utc).isoformat()}

    def _observe(self):
        orders = self._query("GET", "/api/order/order?input=")
        if not orders:
            return StateObservation(values={"has_platform_task":False,"platform_device_id":self.instrument_id,
                "active_steps":[],"attention_steps":[],"finished_steps":[],"has_active_steps":False,
                "active_sample_codes":[],"samples_checked":0}, observed_at=datetime.now(timezone.utc).isoformat(),
                source="oasis.order-list+gantt",kind="device_reported")
        sample_statuses = {
            str(UUID(sample["id"])): sample["status"]
            for order in orders for sample in (order.get("preintakeIds") or [])
            if sample.get("status") in (10, -3)
        }
        sample_ids = sorted(sample_statuses)
        rows = self._query(
            "POST", "/api/scheduler/gantt/gantts-by-samples", json.dumps(sample_ids).encode()
        ) if sample_ids else []
        active_steps = [
            {key: row.get(key) for key in ("deviceName", "sampleCode", "routineName", "startTime")}
            for row in rows
            if str(row.get("deviceId", "")).lower() == self.instrument_id
            and sample_statuses.get(str(row.get("sampleId", "")).lower()) == 10
            and row.get("startTime") and "endTime" in row and row["endTime"] is None
        ]
        attention_steps = [
            {key: row.get(key) for key in ("deviceName", "sampleCode", "routineName", "startTime")}
            for row in rows
            if str(row.get("deviceId", "")).lower() == self.instrument_id
            and sample_statuses.get(str(row.get("sampleId", "")).lower()) == -3
            and row.get("startTime") and "endTime" in row and row["endTime"] is None
        ]
        finished_steps = [
            {**{key: row.get(key) for key in ("deviceName", "sampleCode", "routineName", "startTime", "endTime")},
             "sample_status":sample_statuses.get(str(row.get("sampleId", "")).lower())}
            for row in rows
            if str(row.get("deviceId", "")).lower() == self.instrument_id
            and row.get("endTime")
        ]
        active_sample_codes = sorted({
            step["sampleCode"] for step in active_steps
            if isinstance(step["sampleCode"], str) and step["sampleCode"].strip()
        })
        return StateObservation(
            values={"has_platform_task":True,"platform_device_id": self.instrument_id, "active_steps": active_steps,
                    "attention_steps": attention_steps, "finished_steps":finished_steps,
                    "has_active_steps": bool(active_steps),
                    "active_sample_codes": active_sample_codes,
                    "samples_checked": len(sample_ids)},
            observed_at=datetime.now(timezone.utc).isoformat(),
            source="oasis.order-list+gantt", kind="device_reported",
        )

    async def refresh_state(self):
        async with self._lock:
            try:
                observation = await asyncio.to_thread(self._observe)
                self._state = BackendState(
                    available=True, observation=observation,
                )
            except Exception as exc:
                self._state = BackendState(
                    available=False, availability_message=f"Oasis timeline query failed: {type(exc).__name__}: {exc}"[:300],
                )

    def read_state(self):
        return self._state

    def read_platform_state(self):
        observation = self._state.observation
        if observation is None:
            return None
        if observation.values["attention_steps"]:
            return "needs_attention"
        return "busy" if observation.values["has_active_steps"] else "idle"

    async def execute(self, request, context):
        if request.capability_id not in {cap.capability_id for cap in self.capabilities}:
            raise ProtocolError("unknown_capability", "Capability is not exposed by this instrument")
        context.report_progress({'stage':'reading_result_files'})
        return await asyncio.to_thread(self._execute_file, request)

    def _execute_file(self, request):
        from . import result_files
        try:
            with result_files.file_session(self.connection, self.options) as sftp:
                args = request.arguments
                root = self.options['file_root']
                if request.capability_id == 'oasis.list_result_files':
                    result = result_files.list_results(sftp, root, args.get('relative_path','.'), args.get('offset',0), args.get('limit',100))
                elif request.capability_id == 'oasis.read_result_file':
                    result = result_files.read_result(sftp, root, args['relative_path'], args.get('encoding','utf-8'))
                elif request.capability_id == 'oasis.read_result_table':
                    result = result_files.read_table(sftp, root, args['relative_path'], args.get('sheet_name'),
                        args.get('start_row',1), args.get('max_rows',50), args.get('max_columns',50), args.get('csv_encoding','utf-8-sig'))
                else:
                    result = result_files.download_result(sftp, root, args['relative_path'])
            return BackendResult(result=result, completion_evidence=CompletionEvidence(kind='sftp_read',physical_completion_verified=False),device_released=True)
        except Exception as exc:
            return BackendResult(status='failed',error=ExecutionError(code='result_file_unavailable',message=f'{type(exc).__name__}: {str(exc)[:250]}'),device_released=True)


def create_backend(config):
    return OasisInstrument(config)
