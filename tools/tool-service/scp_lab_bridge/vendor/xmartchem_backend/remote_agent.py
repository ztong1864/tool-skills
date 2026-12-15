"""Server-side FDU API bridge; device credentials stay in the server environment."""
import json
import os
import re
import sys
from .device_api import DeviceAPIClient
from .protocol_utils import normalize_protocol_structure, validate_protocol_json, rewrite_unit_ids, uniquify_task_name, build_add_task_payload

READ_POST={'get_resources':'/api/GetResourceInfo','list_devices':'/api/ListDeviceInfo','list_tasks':'/api/GetTaskList','get_task':'/api/GetTaskInfo','get_notices':'/api/Notice'}
READ_GET={'list_chemicals':'/api/v1/knowledge/getChemicalList'}
WRITE_POST={'init_devices':'/api/DeviceInit','in_tray':'/api/InTray','batch_in_tray':'/api/BatchInTray','out_tray':'/api/OutTray','batch_out_tray':'/api/BatchOutTray','stop_task':'/api/StopTask','cancel_task':'/api/CancelTask','delete_task':'/api/DeleteTask','add_chemical':'/api/v1/knowledge/addChemical','update_chemical':'/api/v1/knowledge/updateChemical','delete_chemical':'/api/v1/knowledge/deleteChemical'}
WRITES=set(WRITE_POST)|{'create_task','update_task','start_task','recover_fault'}

def run(message):
    action=message.get('action'); args=message.get('arguments',{})
    if action not in set(READ_POST)|set(READ_GET)|WRITES:
        return {'ok':False,'phase':'validation','error':'Unknown action'}
    try:
        from scp_lab.device_config import DeviceConfig
        from scp_lab.execution_models import ExecutionRequest
        from .backend import XmartchemBackend
        backend=XmartchemBackend(DeviceConfig(device_id='xmartchem',backend='xmartchem_backend.backend:create_backend'))
        backend.validate(ExecutionRequest(device_id='xmartchem',capability_id='xmartchem.'+action,arguments=args))
    except Exception as exc:
        return {'ok':False,'phase':'validation','error':str(exc)[:500]}
    mode=os.environ.get('FDU_DEVICE_AUTH_MODE','none').lower()
    if mode not in ('none','token','bearer'):
        return {'ok':False,'phase':'configuration','error':'FDU_DEVICE_AUTH_MODE must be none, token, or bearer'}
    required={'none':('FDU_DEVICE_BASE_URL',),'token':('FDU_DEVICE_BASE_URL','FDU_DEVICE_USERNAME','FDU_DEVICE_PASSWORD'),'bearer':('FDU_DEVICE_BASE_URL','FDU_DEVICE_TOKEN')}[mode]
    missing=[key for key in required if not os.environ.get(key)]
    if missing: return {'ok':False,'phase':'configuration','error':'Device API configuration missing: '+', '.join(missing)}
    if action=='recover_fault':
        path=os.environ.get('FDU_FAULT_RECOVERY_PATH','')
        if not re.fullmatch(r'/api/[A-Za-z0-9_/-]+',path):
            return {'ok':False,'phase':'configuration','error':'FDU_FAULT_RECOVERY_PATH missing or invalid; obtain and configure the manufacturer-verified path.'}
    try:
        client=DeviceAPIClient(os.environ['FDU_DEVICE_BASE_URL'],os.environ.get('FDU_DEVICE_USERNAME',''),os.environ.get('FDU_DEVICE_PASSWORD',''),timeout=int(os.environ.get('FDU_DEVICE_TIMEOUT','20')))
        if mode=='token': client.login()
        if mode=='bearer': client.session.headers.update({'Authorization':'Bearer '+os.environ['FDU_DEVICE_TOKEN']})
    except Exception:
        return {'ok':False,'phase':'authentication','error':'Device authentication failed; check server configuration and connectivity.'}
    phase='validation'
    try:
        if action in ('create_task','update_task'):
            layout,_=normalize_protocol_structure(args['protocol']);validate_protocol_json(layout)
            if action=='create_task':
                layout=rewrite_unit_ids(layout);task_name=uniquify_task_name(args['task_name'])
            else: task_name=args['task_name']
            payload=build_add_task_payload(task_name,layout)
            if isinstance(args['protocol'], dict) and 'layout_list' in args['protocol']:
                for field in ('task_template_id_list', 'is_audit_log', 'is_copy'):
                    if field in args['protocol']:
                        payload[field] = args['protocol'][field]
            if action=='update_task': payload['task_id']=args['task_id']
            phase='mutation';response=client.add_task(payload)
            if response.get('code') != 200: return {'ok':False,'phase':'mutation','error':'AddTask did not report code 200; outcome unconfirmed'}
            if action=='create_task' and response.get('task_id') is None: return {'ok':False,'phase':'mutation','error':'AddTask returned no task_id; outcome unconfirmed'}
            return {'ok':True,'action':action,'response':response,'task_id':response.get('task_id',args.get('task_id')),'task_name':task_name,'submitted_layout_list':layout,'started':False}
        if action=='start_task':
            phase='mutation';response=client.start_task(int(args['task_id']),skip_curr_taskunit=args.get('skip_curr_taskunit',1),run_by_single_tube=args.get('run_by_single_tube',0),quick_cap=args.get('quick_cap',1),use_tip_type=args.get('use_tip_type',''))
            if response.get('code') != 200: return {'ok':False,'phase':'mutation','error':'StartTask did not report code 200; outcome unconfirmed'}
            return {'ok':True,'action':action,'response':response,'task_id':args['task_id']}
        if action in READ_GET:
            phase='read';return {'ok':True,'action':action,'response':client.get(READ_GET[action],args)}
        if action in READ_POST:
            payload={}
            if action=='get_resources' and args.get('layout_code'): payload['layout_code']=args['layout_code']
            if action in ('list_tasks','list_devices'):
                payload={'sort':args.get('sort','desc'),'offset':args.get('offset',0),'limit':args.get('limit',20)}
                if action=='list_tasks' and 'status' in args: payload['status']=args['status']
            if action=='get_task': payload={'task_id':args['task_id']}
            if action=='get_notices' and 'types' in args: payload['type']=args['types']
            phase='read';return {'ok':True,'action':action,'response':client.post(READ_POST[action],payload)}
        if action != 'recover_fault': path=WRITE_POST[action]
        if action=='recover_fault':
            payload={'type':args['recovery_type'],'resume_task':args['resume_task']}
            if 'ids' in args: payload['id']=args['ids']
        elif action=='init_devices': payload={'device_id':args['device_ids']} if 'device_ids' in args else {}
        elif action in ('in_tray','batch_in_tray','out_tray','batch_out_tray','add_chemical','update_chemical'): payload=args['payload']
        elif action in ('stop_task','cancel_task','delete_task'): payload={'task_id':args['task_id']}
        elif action=='delete_chemical': payload={'chemical_id':args['chemical_id']}
        else: raise ValueError('Unexpected operation')
        phase='mutation';response=client.post(path,payload)
        if not isinstance(response,dict) or response.get('code') != 200:
            return {'ok':False,'phase':'mutation','error':'API did not report code 200; outcome unconfirmed'}
        return {'ok':True,'action':action,'response':response}
    except Exception as exc:
        return {'ok':False,'phase':phase,'error':type(exc).__name__+': '+str(exc)[:300]}

def main():
    try: result=run(json.load(sys.stdin))
    except Exception as exc: result={'ok':False,'phase':'validation','error':type(exc).__name__+': '+str(exc)[:300]}
    print(json.dumps(result,ensure_ascii=False,allow_nan=False),flush=True)
if __name__=='__main__': main()
