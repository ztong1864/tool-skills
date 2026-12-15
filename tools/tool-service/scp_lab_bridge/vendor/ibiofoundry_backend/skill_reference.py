"""Local, read-only skill documentation bundled with the adapter."""
import json
from pathlib import Path

from scp_lab.execution_models import BackendResult, Capability, CompletionEvidence, ExecutionError


def capability():
    return Capability(
        capability_id='momentum.get_skill_reference', version='0.1.0',
        description='查询已按 SCP-Lab 调用方式整理的 IB 技能资料，包括脚本结构、动作模板、容器及设备协作规则。先查文档索引，再按 document_id 分页读取；入口为 SCP-Lab/调用指南.md。通过 MCP 导入或启动，原脚本不执行；资料不能证明设备就绪或实验完成。',
        input_schema={'type':'object','properties':{
            'document_id':{'type':'string','description':'索引中的文档标识，省略返回目录。'},
            'offset':{'type':'integer','minimum':0,'description':'从 0 开始的字符偏移。'},
            'limit':{'type':'integer','minimum':1,'maximum':12000,'description':'每次返回字符数，默认 8000。'}},'additionalProperties':False},
        result_schema={'type':'object','properties':{'documents':{'type':'array'},'document_id':{'type':'string'},'content':{'type':'string'},'next_offset':{'type':['integer','null']}},'additionalProperties':False},
        completion_criteria='返回本地参考资料；不请求设备、不执行脚本。',
        limitations=['只提供参考文档，原技能脚本和外部依赖未随本能力运行。'])


def read(args):
    refs=json.loads((Path(__file__).parent/'skill_references.json').read_text(encoding='utf-8'))
    doc=args.get('document_id')
    if doc is None:
        result={'documents':[{'document_id':key,'characters':len(value)} for key,value in refs.items()]}
    elif doc not in refs:
        return BackendResult(status='failed',error=ExecutionError(code='unknown_skill_document',message='Document not found in the bundled reference index.'),device_released=True)
    else:
        content=refs[doc]; offset=args.get('offset',0); end=offset+args.get('limit',8000)
        result={'document_id':doc,'content':content[offset:end],'next_offset':end if end < len(content) else None}
    return BackendResult(result=result,completion_evidence=CompletionEvidence(kind='local_reference',physical_completion_verified=False),device_released=True)
