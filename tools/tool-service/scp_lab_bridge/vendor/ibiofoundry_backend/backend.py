"""SCP-Lab bridge to the Momentum desktop import queue."""
import asyncio
import json
import os
import re
import time
import uuid
from copy import deepcopy
from pathlib import Path
from . import transport
from .credentials import get_setting
from . import skill_reference, result_files
from scp_lab.backend import DeviceBackend
from scp_lab.execution_models import BackendResult, BackendState, Capability, CompletionEvidence, DeviceDescription, ExecutionError, StateObservation

class MomentumBackend(DeviceBackend):
    # Momentum decides whether a requested platform operation can proceed.
    platform_managed_concurrency = True

    def __init__(self, config):
        from .status_backend import MomentumStatusBackend
        if not hasattr(DeviceBackend, 'refresh_state') or not hasattr(DeviceBackend, 'read_platform_state'):
            raise RuntimeError('This IB adapter requires the bundled SCP-Lab state refresh patch')
        self.connection = config.connection
        self._status_backend = MomentumStatusBackend(config)
        self._state_observation = None
        self._state_error = None
        self._state_refresh_lock = asyncio.Lock()
        self.description = DeviceDescription(device_id=config.device_id, model_id='ibiofoundry', device_class='autoresearchplatform', display_name='ibiofoundry', backend_id='ib.momentum.import.v1', execution_mode='hardware', physical_execution=True, cancellation_supported=False, state_schema=self._status_backend.capabilities[0].result_schema)
        self.capabilities = [Capability(capability_id='momentum.import_process', version='0.1.0', description='Upload a Momentum process text and import it through the desktop agent. Does not start an experiment.', input_schema={'type':'object','properties':{'script_text':{'type':'string','minLength':1,'maxLength':2000000}},'required':['script_text'],'additionalProperties':False}, result_schema={'type':'object','properties':{'job_id':{'type':'string'},'script_name':{'type':'string'},'status':{'const':'completed'},'exit_code':{'const':0}},'required':['job_id','script_name','status','exit_code'],'additionalProperties':False}, completion_criteria='Desktop import queue reports completed and exitCode 0; no physical experiment execution is asserted.', limitations=['Requires unlocked desktop, Momentum and desktop agent.','Imports only; does not start or monitor experiments.','hardware mode is used for conservative unknown-state handling; import itself is not physical execution.'])]


        self.capabilities.append(Capability(
            capability_id='momentum.start_process', version='0.1.0',
            description='Submit a process to Momentum work queue; monitor its work unit. A submitted task is not a completed experiment.',
            input_schema={'type':'object','properties':{'process_name':{'type':'string','minLength':1,'maxLength':180,'pattern':'^[^"<>\\r\\n]+$'}},'required':['process_name'],'additionalProperties':False},
            result_schema={'type':'object'},
            completion_criteria='启动请求被受理后监控约 90 秒；当前实现不会将工作单元成功状态判定为 succeeded，未检测到明确失败时返回 unknown。',
            limitations=['Uses the test server self-signed HTTPS certificate without verification.', 'Unknown work-unit states or monitoring timeout do not establish the experiment outcome.', 'Title=api_test is sent as in the supplied Momentum skill.']
        ))
        state_schema = deepcopy(self.description.state_schema)
        state_schema['description'] = 'IB 平台管理实例；get_device_state 只读查询 Momentum workqueue，空队列为 idle，非空为 busy；不代表单台仪器已就绪。先审查完整 Momentum 脚本并导入，再确认界面中的实际流程名，取得明确启动授权后再启动。'
        for field, help_text in {'platform_state':'队列空映射 idle，非空映射 busy。','queue_state':'平台原始队列状态。','work_unit_count':'工作单元数量。','work_units':'平台返回的工作单元记录。','observed_at':'本次查询时间。','source':'状态来源 momentum.workqueue。'}.items():
            state_schema['properties'][field]['description'] = help_text
        self.description = self.description.model_copy(update={'state_schema':state_schema})
        imported, started = self.capabilities
        imported.description = ('将完整 Momentum DSL 文本通过 SSH/SFTP 上传并提交桌面导入队列，轮询导入结果；仅导入，不启动实验。'
            '流程：根据 IB 容器、设备动作与跨设备规则生成和审查完整 profile/runtime/devices/pools/variables/process 脚本 → 导入 → 在 Momentum 界面核实实际流程名 → 用户明确授权后调用 momentum.start_process。'
            '测试机需登录、桌面解锁，Momentum 与桌面代理已启动。本包未包含完整设备模板与耗材目录，不要臆造；返回 script_name 是上传文件名，并不一定是 Momentum 中的最终流程名称，重名可能显示 Copy of。')
        imported.version = '0.2.0'
        imported.input_schema['properties']['script_text']['description'] = '完整 Momentum .txt 脚本内容，不是文件路径；应包含 profile、runtime、devices、pools、variables 和 process，遵循设备和容器规范。'
        imported.result_schema['properties']['job_id']['description'] = '远程桌面导入任务 ID。'
        imported.result_schema['properties']['script_name']['description'] = '测试机上的临时文本文件名，不保证是 Momentum 中最终流程名称。'
        started.description = ('仅在用户明确授权启动后调用：按 Momentum 中实际存在的流程名请求 /api/token/accesstoken 获取令牌，向 /api/momentum/worklist 提交，随后读取 /api/momentum/workqueue/{id}。'
            '先导入并确认实际名称和资源；get_device_state 可查看队列占用。当前使用 Title=api_test 并监测约 90 秒，未确认最终结果返回 unknown；平台受理不等于物理完成。')
        started.version = '0.2.0'
        started.input_schema['properties']['process_name']['description'] = 'Momentum 中已存在的实际流程名称，不是上传的临时脚本路径；重名导入后先核实 Copy of 等名称。'
        imported.description += ' 设备模板、脚本结构和规则可通过 momentum.get_skill_reference 查询。'
        self.capabilities.append(Capability(
            capability_id='momentum.import_process_file', version='0.1.0',
            description='读取运行 SCP-Lab MCP 服务的电脑上的本地 UTF-8 Momentum 脚本文件，上传并提交桌面导入队列；仅导入，不启动实验。路径必须可由 MCP 服务访问。目标机需运行 Momentum 和桌面代理，桌面保持解锁。导入后在 Momentum 界面确认实际流程名称。',
            input_schema={'type':'object','properties':{'file_path':{'type':'string','minLength':1,'maxLength':4096,'description':'MCP 服务所在电脑可访问的本地脚本文件绝对路径；文件内容应为 UTF-8 Momentum 脚本。'}},'required':['file_path'],'additionalProperties':False},
            result_schema=deepcopy(imported.result_schema), completion_criteria=imported.completion_criteria,
            limitations=deepcopy(imported.limitations)))
        self.capabilities.append(skill_reference.capability())
        path_field={'type':'string','minLength':1,'maxLength':1000,'description':'相对于配置的远程结果根目录的路径，使用 / 分隔；禁止绝对路径、.. 和符号链接。'}
        self.capabilities.extend([
            Capability(capability_id='momentum.list_result_files',version='0.1.0',
                description='通过 SSH/SFTP 只读浏览 IB 目标机器上配置的结果根目录；先配置 IB_RESULTS_ROOT 或 connection.result_root。文件出现不证明写入或实验分析已完成。',
                input_schema={'type':'object','properties':{'relative_path':{**path_field,'description':path_field['description']+' 省略时列出根目录。'},
                    'offset':{'type':'integer','minimum':0,'description':'分页起始偏移，默认 0。'},'limit':{'type':'integer','minimum':1,'maximum':200,'description':'每页数量，默认 100。'}},'additionalProperties':False},
                result_schema={'type':'object','properties':{'relative_path':{'type':'string'},'entries':{'type':'array'},'total':{'type':'integer'},'next_offset':{'type':['integer','null']},'ready':{'type':'null'}},'required':['relative_path','entries','total','next_offset','ready']},
                completion_criteria='目标目录查询成功；不代表设备任务或结果处理完成。',limitations=['不会修改远程文件；ready=null 表示文件就绪情况未知。']),
            Capability(capability_id='momentum.download_result_file',version='0.1.0',
                description='通过 SSH/SFTP 将结果目录内的单个文件下载到本机 SCP_LAB_RUN_DIR/artifacts/ibiofoundry-result-files，最大 2 GiB；返回本机路径、文件大小和 SHA-256。先配置远程结果根目录，并用 momentum.list_result_files 确认路径。',
                input_schema={'type':'object','properties':{'relative_path':path_field},'required':['relative_path'],'additionalProperties':False},
                result_schema={'type':'object','properties':{'relative_path':{'type':'string'},'local_path':{'type':'string'},'size_bytes':{'type':'integer'},'modified_at_unix':{'type':['integer','null']},'sha256':{'type':'string'},'ready':{'type':'null'}},'required':['relative_path','local_path','size_bytes','modified_at_unix','sha256','ready']},
                completion_criteria='下载期间文件大小和修改时间未变，完成本地复制；不证明后台写入已结束。',limitations=['下载只读远程文件；ready=null 表示源文件最终完成状态未知。']),
        ])
        for item in self.capabilities:
            item.description += (' MCP 调用：通过 submit_execution 提交 request（device_id=ibiofoundry、capability_id 为本能力 ID、arguments 按 input_schema 填写），'
                '然后在同一服务会话用 get_execution 查询 run_id；submit_execution 受理不表示执行成功。'
                'IB 后续请求是否可执行由平台处理；运行记录的 unknown 状态不表示实验完成。')

    async def refresh_state(self):
        # Every explicit state query obtains a new read-only platform observation.
        async with self._state_refresh_lock:
            outcome = await asyncio.to_thread(self._status_backend._query)
            if outcome.status == 'succeeded':
                self._state_observation = StateObservation(
                    values=outcome.result,
                    observed_at=outcome.result['observed_at'],
                    source=outcome.result['source'],
                    kind='device_reported',
                )
                self._state_error = None
            else:
                self._state_observation = None
                self._state_error = outcome.error.message if outcome.error else 'Platform state query failed'

    def read_state(self):
        if self._state_error:
            return BackendState(available=False, availability_message=self._state_error)
        return BackendState(available=True, observation=self._state_observation,
                            availability_message='Platform queue has not been queried' if self._state_observation is None else None)

    def read_platform_state(self):
        return self._state_observation.values['platform_state'] if self._state_observation else None

    async def execute(self, request, context):
        if request.capability_id == 'momentum.get_skill_reference':
            return skill_reference.read(request.arguments)
        if request.capability_id == 'momentum.import_process_file':
            try:
                path = Path(request.arguments['file_path'])
                if not path.is_absolute() or not path.is_file():
                    raise ValueError('file_path must be an existing absolute file path on the MCP host')
                with path.open('rb') as file:
                    data = file.read(8000001)
                if len(data) > 8000000:
                    raise ValueError('script file exceeds maximum size')
                script = data.decode('utf-8-sig')
                if not 1 <= len(script) <= 2000000:
                    raise ValueError('script must contain between 1 and 2000000 characters')
            except (OSError, ValueError, UnicodeError) as exc:
                return BackendResult(status='failed', error=ExecutionError(code='local_script_unavailable', message=f'{type(exc).__name__}: {str(exc)[:250]}'), device_released=True)
            request = request.model_copy(update={'arguments': {'script_text': script}})
        if request.capability_id in ('momentum.list_result_files','momentum.download_result_file'):
            return await asyncio.to_thread(self._result_file, request)
        loop = asyncio.get_running_loop()
        def report(stage, **extra):
            loop.call_soon_threadsafe(context.report_progress, {'stage':stage, **extra})
        return await asyncio.to_thread(self._execute_through_gateway, request, report)

    def _result_file(self, request):
        target = None
        try:
            root = result_files.root_path(self.connection)
            password = get_setting('IB_MOMENTUM_PASSWORD')
            if not password:
                raise ValueError('IB_MOMENTUM_PASSWORD is not configured')
            with transport.gateway(self.connection) as gateway:
                target = transport.target_ssh(gateway, self.connection, password)
                with target.open_sftp() as sftp:
                    sftp.get_channel().settimeout(self.connection.get('timeout_seconds',120))
                    args = request.arguments
                    if request.capability_id == 'momentum.list_result_files':
                        result = result_files.list_results(sftp, root, args.get('relative_path','.'),args.get('offset',0),args.get('limit',100))
                    else:
                        result = result_files.download_result(sftp, root, args['relative_path'])
            return BackendResult(result=result,completion_evidence=CompletionEvidence(kind='sftp_read',physical_completion_verified=False),device_released=True)
        except Exception as exc:
            return BackendResult(status='failed',error=ExecutionError(code='result_file_unavailable',message=f'{type(exc).__name__}: {str(exc)[:250]}'),device_released=True)
        finally:
            if target is not None: target.close()

    def _execute_through_gateway(self, request, report):
        try:
            with transport.gateway(self.connection, acquire_lock=request.capability_id != 'momentum.start_process') as gateway:
                if request.capability_id == 'momentum.start_process':
                    opener = transport.GatewayOpener(gateway, self.connection['host'])
                    return self._start_process(request.arguments['process_name'], report, 'https://' + self.connection['host'], opener)
                return self._run(request.arguments['script_text'], report, gateway)
        except Exception as exc:
            return BackendResult(status='failed', error=ExecutionError(code='gateway_unavailable', message=str(exc)), device_released=True)

    def _start_process(self, process_name, report, base, opener=None):
        from . import momentum_api as api
        password = get_setting('MOMENTUM_API_PASSWORD')
        username = get_setting('MOMENTUM_API_USERNAME')
        if not password or not username:
            return BackendResult(status='failed', error=ExecutionError(code='missing_api_credentials', message='MOMENTUM_API_USERNAME or MOMENTUM_API_PASSWORD is not configured'), device_released=True)
        opener = opener or api.build_opener('https')
        submitted = False
        workunit_id = None
        try:
            report('authenticating')
            status, body, token = api.get_token(opener, base, username, password)
            if status != 200 or not token:
                return BackendResult(status='failed', error=ExecutionError(code='authentication_failed', message=f'Momentum authentication returned HTTP {status}'), device_released=True)
            report('submitting')
            submitted = True
            status, body = api.run_worklist(opener, base, token, process_name, 'Title', 'api_test')
            if status in (400, 401, 403):
                return BackendResult(status='failed', error=ExecutionError(code='momentum_rejected', message=f'Momentum returned HTTP {status}', details={'response':body[:4000]}), device_released=True)
            if status != 200:
                raise RuntimeError(f'Momentum submission returned HTTP {status}')
            data = json.loads(body)
            items = data.get('workUnitsSubmitted', [])
            if len(items) != 1 or not items[0].get('id'):
                raise ValueError('Submission response does not contain one work unit ID')
            workunit_id = items[0]['id']
            report('submitted',workunit_id=workunit_id)
            deadline = time.monotonic() + 90
            last = {}
            while time.monotonic() < deadline:
                status, body = api.run_workqueue_by_id(opener, base, token, workunit_id)
                if status != 200: raise RuntimeError(f'Work unit query returned HTTP {status}')
                last = json.loads(body)
                state = str(last.get('state', 'unknown'))
                report('monitoring',workunit_id=workunit_id,platform_state=state)
                if state.lower() in ('failed', 'error', 'aborted') or last.get('isAborted') is True:
                    return BackendResult(status='failed',error=ExecutionError(code='momentum_workunit_failed',message=f'Momentum work unit state: {state}',details={'workunit_id':workunit_id,'platform_record':last}),device_released=False)
                time.sleep(3)
            return BackendResult(status='unknown',error=ExecutionError(code='workunit_unconfirmed',message='Work unit submitted; final outcome requires confirmation from Momentum.',details={'workunit_id':workunit_id,'platform_record':last}),device_released=False)
        except Exception as exc:
            return BackendResult(status='unknown' if submitted else 'failed',error=ExecutionError(code='momentum_unconfirmed' if submitted else 'momentum_unavailable',message=str(exc),details={'workunit_id':workunit_id}),device_released=not submitted)

    def _run(self, script_text, report, gateway):
        ssh = None
        queued = False
        job_id = None
        name = 'scp_' + uuid.uuid4().hex + '.txt'
        root = self.connection.get('remote_root', r'D:\IB').rstrip('\\')
        password = get_setting('IB_MOMENTUM_PASSWORD')
        if not password:
            return BackendResult(status='failed', error=ExecutionError(code='missing_credentials',message='IB_MOMENTUM_PASSWORD is not configured'),device_released=True)
        try:
            ssh = transport.target_ssh(gateway, self.connection, password)
            report('uploading')
            with ssh.open_sftp() as sftp:
                with sftp.file(root.replace('\\','/') + '/process_scripts/' + name, 'wb') as f:
                    f.write(script_text.encode('utf-8'))
            def run(command):
                _, out, err = ssh.exec_command(command, timeout=30)
                raw = out.read().decode('utf-8-sig',errors='replace').strip()
                code = out.channel.recv_exit_status()
                if code: raise RuntimeError('remote command failed')
                start, end = raw.find('{'), raw.rfind('}')
                if start < 0 or end < start: raise ValueError('remote response is not JSON')
                return json.loads(raw[start:end+1])
            # Unique generated name contains only ASCII and cannot inject a command.
            importer = root + r'\import-process.ps1'
            query = root + r'\get-import-process-job.ps1'
            queued = True  # A timeout after sending may still have created a job.
            response = run(f'powershell -NoProfile -ExecutionPolicy Bypass -File "{importer}" -ScriptName "{name}"')
            job_id = response.get('jobId')
            if response.get('status') != 'queued' or not isinstance(job_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',job_id):
                raise ValueError('queue response did not contain a valid queued job ID')
            report('queued',job_id=job_id)
            deadline = time.monotonic() + self.connection.get('timeout_seconds',120)
            while time.monotonic() < deadline:
                data = run(f'powershell -NoProfile -ExecutionPolicy Bypass -File "{query}" -JobId "{job_id}"')
                status = data.get('status')
                report(str(status),job_id=job_id)
                if status == 'completed' and data.get('exitCode') == 0:
                    return BackendResult(result={'job_id':job_id,'script_name':name,'status':'completed','exit_code':0}, completion_evidence=CompletionEvidence(kind='desktop_import_job',physical_completion_verified=False,details={'job_id':job_id,'scope':'script_import_only'}),device_released=True)
                if status == 'failed' or (status == 'completed' and data.get('exitCode') != 0):
                    return BackendResult(status='failed',error=ExecutionError(code='import_failed',message='Desktop import job failed',details={'job_id':job_id,'exit_code':data.get('exitCode')}),device_released=True)
                if status not in ('queued','processing'): raise ValueError('unexpected remote job state')
                time.sleep(2.5)
            raise TimeoutError('Import job did not finish before timeout')
        except Exception as exc:
            return BackendResult(status='unknown' if queued else 'failed',error=ExecutionError(code='import_unconfirmed' if queued else 'connection_or_upload_failed',message=str(exc),details={'job_id':job_id,'script_name':name}),device_released=not queued)
        finally:
            if ssh is not None: ssh.close()

def create_backend(config):
    return MomentumBackend(config)
