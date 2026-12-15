"""Agent-facing descriptions for XmartChem's implemented capabilities."""

PREP = ('任务准备：先依据实验目标和 FDU 相关规范形成方案与协议；查看资源快照并完成资源、数量和风险校验、资源回填，'
        '再编排完整协议并经用户确认后创建任务。使用 xmartchem.get_skill_reference 查询随包技能资料：'
        'fdu-experiment-plan、fdu-step-json、fdu-resource-verify、fdu-unit-orchestration-json、fdu-risk-review 和 fdu-device-run。'
        '资料为说明，原技能脚本及其依赖未随包提供；本接入包只执行 API 和基本协议字段检查，不自动进行风险审查或资源校验。'
        '创建任务不会启动；要启动必须取得明确授权。创建返回 task_id 后，用 get_task / get_notices 查看状态和告警。')
UNITS_GUIDE = ('用户确认：设备 API 的体积参数按 mL，持续时间按秒 s。add_volume、reaction_duration 等按此解释；'
               'add_weight/reality_weight 按 mg；temperature/still_tem 数值按 ℃，rt 表示室温／不控温；rotation_speed 按 rpm。'
               'custom.unit/unitOptions 是展示元数据，不自动换算数值。时间戳字段与持续时间分别保留，不将日期时间当作时长。'
               '本适配器不自动换算参数；旧示例若使用 μL 或分钟，提交前先核实并换算为 mL 或秒。')
PROTOCOL = (UNITS_GUIDE + '设备可执行协议为单个步骤对象、步骤数组或含 layout_list 的任务对象；任务对象支持 task_template_id_list、is_audit_log、is_copy 并保留其值。其他顶层字段会明确拒绝，added_slots 尚无 AddTask 文档依据。每步应有 layout_code、resource_type、unit_column、unit_row、unit_type、process_json，'
            '可含 unit_id、substance、QR_code。每类动作的 process_json 字段、单位和约束由对应 FDU 单步技能决定；'
            '可通过 xmartchem.get_skill_reference 查询 fdu-add-liquid-json、fdu-add-solid-json、fdu-filter-json、fdu-high-filter-json、fdu-reaction-control-json 的 action_schema 和技能说明；'
            '不要用上游 step JSON 或猜测的字段替代设备协议。create_task 会重写 unit_id，update_task 保留输入。')
SPECS = {
'get_resources':('只读 POST /api/GetResourceInfo，取得资源快照，用于位置、物料和可用性检查；它不会自动校验或回填协议。'+PREP, {'layout_code':'可选布局编码；不提供则请求所有资源。'}),
'list_devices':('只读 POST /api/ListDeviceInfo，按页读取设备 ID、编码、名称和状态；状态 0 可用、1 运行、2 不可用、3 打开、4 关闭、5 外部、6 归位。分页和 sums 均为平台返回；要获取全部页可调用 MCP get_platform_inventory(device_id=xmartchem)。单台设备状态使用 get_device_state。', {}),
'list_tasks':('只读 POST /api/GetTaskList，查询任务列表；status 可筛选任务状态，返回 task_id 可供 get_task 查询。tube_sums 是反应总管数，tube_finish 是完成的反应管数，用于平台进度计算；experimental_tube 是实验管数，文档注明不同项目计算方式不同。unit_list 单元数及唯一管位数另行统计，不用它们覆盖平台管数。', {'status':'可选状态码数组：0 未开始、1 运行、2 完成、3 暂停、4 失败、5 用户终止、6 正在暂停、7 正在终止、8 急停。'}),
'get_task':('只读 POST /api/GetTaskInfo，查询指定任务完整详情和 unit_list，每个单元含试管位置、动作、原始 status 和 process_json 实测字段。使用 MCP get_platform_task(device_id=xmartchem, platform_task_id=任务ID字符串) 可在设备忙碌时查询，返回按单元原始状态及管位置分组的完整明细。用户确认单元状态 0 未开始、1 进行中、2 已完成、4 失败；其他值为 unknown。一管可能多个步骤，单步失败不直接代表整管所有步骤失败。', {'task_id':'平台返回的数值任务 ID，非 SCP-Lab run_id。'}),
'get_notices':('只读 POST /api/Notice 获取通知、故障、告警；与 get_task 配合观察运行状态；运行期间可直接调用只读 MCP 工具 get_platform_notices(device_id=xmartchem)，避免设备占用阻止查询。', {'types':'通知类型数组：0 通知、1 故障、2 告警；省略查询全部。'}),
'list_chemicals':('只读 GET /api/v1/knowledge/getChemicalList，查询化学品库；返回值可辅助核对名称，不等于实时可用资源。', {'query_key':'可选查询关键词。'}),
'init_devices':('写操作 POST /api/DeviceInit：初始化或复位指定设备，或明确选择整站；会改变设备状态，不是状态查询。', {'device_ids':'要初始化的设备 ID 字符串数组，须与 all_devices 二选一。','all_devices':'仅明确要求初始化全部设备时设 true，与 device_ids 二选一。'}),
'in_tray':('写操作 POST /api/InTray：单托盘或单次物料上料；先核对资源、位置和用户授权。', {'payload':'上料对象，包含 resource_list 数组，项至少含 layout_code、resource_type；可含 tray_QR_code。'}),
'batch_in_tray':('写操作 POST /api/BatchInTray：批量上料；先核对每个托盘及资源。', {'payload':'批量对象，resource_req_list 非空数组，每项包括 tray_QR_code 和 resource_list。'}),
'out_tray':('写操作 POST /api/OutTray：按位置下料；核对影响范围，All 可能影响整站。', {'payload':'对象包含非空 layout_list，每项包含 layout_code，可含 resource_type。'}),
'batch_out_tray':('写操作 POST /api/BatchOutTray：批量下料；核对每个位置和实际影响范围。', {'payload':'对象包含非空 layout_list，每项包含 layout_code，可含 resource_type。'}),
'create_task':('写操作 POST /api/AddTask，新建任务但不启动。保存返回的 task_id；新增协议会重写 unit_id、任务名可能加唯一后缀。'+PREP+PROTOCOL, {'task_name':'任务名称；服务可能添加唯一后缀。','protocol':PROTOCOL}),
'update_task':('写操作 POST /api/AddTask，整体更新指定未启动任务，不是追加步骤；须核对现有任务和完整协议。'+PROTOCOL, {'task_id':'已有未启动任务的正整数 ID。','task_name':'更新后的任务名称。','protocol':PROTOCOL}),
'start_task':('写操作 POST /api/StartTask：启动或恢复已有任务，须先核对任务、物料和设备条件并取得明确启动授权。受理不代表完成，返回 unknown 时核实平台，勿盲目重试。'+PREP, {'task_id':'已有平台任务的数值 ID。','skip_curr_taskunit':'API 手册：暂停或异常修复后使用；0 原地恢复，1 重跑当前操作，2 跳过当前操作，3 重跑当前任务单元，4 跳过当前任务单元。省略时发送 1。','run_by_single_tube':'可选 0 或 1；默认 0，1 表示按单管顺序执行。','quick_cap':'可选 0 或 1；默认 1，0 表示批量开关盖。','use_tip_type':'可选 tip 类型字符串；省略为空。'}),
'stop_task':('写操作 POST /api/StopTask 请求暂停，当前动作可能先继续；使用 get_task 和 get_notices 核实后续状态。', {'task_id':'要暂停的任务 ID。'}),
'cancel_task':('写操作 POST /api/CancelTask 请求终止并可能复位资源；通过 get_task 和 get_notices 确认结果。', {'task_id':'要终止的任务 ID。'}),
'delete_task':('写操作 POST /api/DeleteTask 删除未运行任务，提交前确认任务 ID 和范围。', {'task_id':'要删除的任务 ID。'}),
'recover_fault':('写操作：故障恢复路径在厂商文档中有冲突，必须由管理员先配置经确认的 FDU_FAULT_RECOVERY_PATH；不自动恢复任务。', {'ids':'需要处理的通知 ID 数组，与 all_notices 二选一。','all_notices':'仅在明确指定所有通知时设 true，与 ids 二选一。','recovery_type':'手册恢复类型：0 恢复并放回中转台，1 跳过并令步骤失败，2 跳过并令步骤成功，3 跳过当前样品所有步骤，4 重试，5 跳过并终止任务。接口路径及参数类型冲突仍需核实。','resume_task':'0 仅清除告警不恢复运行；1 清除告警并恢复运行。必须明确填写。'}),
'add_chemical':('写操作 POST /api/v1/knowledge/addChemical，新增化学品定义；字段和单位以厂商文档为准。', {'payload':'化学品对象，字段和单位需依厂商规范填写。'}),
'update_chemical':('写操作 POST /api/v1/knowledge/updateChemical，更新已有化学品定义。', {'payload':'化学品对象，必须包含 fid；其他字段依厂商规范。'}),
'delete_chemical':('写操作 POST /api/v1/knowledge/deleteChemical，删除指定化学品定义。', {'chemical_id':'要删除的化学品数值 ID。'}),
}
COMMON_FIELDS={'sort':'排序 asc 或 desc；省略时 desc。','offset':'分页起始偏移；省略时 0。','limit':'每页数量 1–1000；省略时 20。','confirm':'仅用户已授权该写操作时填 true；字段本身不能证明授权。'}
