"""Agent-facing Oasis API contract derived from the Oasis skill documentation."""

WORKFLOW_GUIDE = (
    '用户要求新建实验流程，默认是基于已有子工作流创建实验实例并按需求推进物料入库、步骤同步和样品查询至可启动状态，不自动启动；'
    '仅保存实验单是用户明确要求停在该阶段时的较小范围。正式新建顺序：reset_locations → create_order_code → list_workflows → get_sub_workflow '
    '→ get_material_requirements → save_order_progress → get_empty_locations → material_in '
    '→ save_order_step → get_assigned_samples → start_experiment。具体物料步骤按需求决定；'
    '仅为选择可先独立只读预览工作流，但正式新建仍须从重置位置开始。每个新实验需先重置位置。步骤失败、结果不足或库位不足时停止；写操作必须在用户授权范围内，'
    '启动前须有明确启动授权。当前适配器不自动执行前置步骤或验证物理完成。'
)

PARAMETERS_GUIDE = (
    '完整步骤配置必须来自 get_sub_workflow 返回 response.data；顶层为以 stepId 为键、步骤数组为值的 JSON 对象，'
    '步骤包含 m、n、parameterList。m 是并行组，n 是组内顺序。仅可修改 type/Type 为 Editable 的参数值，'
    '保留 Hidden、stepId、步骤数组、parameterList 和其他原字段；保留实际字段大小写。不要将结构化说明文档拼进参数。'
    '将完整对象 JSON 序列化为字符串传入，不能直接传对象。此接口覆盖完整流程，不是局部补丁。'
)

# The values are documentation only; schemas and transport remain the enforcement boundary.
SPECS = {
 'list_workflows': {
  'description':'只读列出可选工作流。GET /api/workflow/workflow-category-label?includeDetails=true&canUse=true。'
   '从 response.data.items[].workflows[] 的 id/name 获取父工作流；从 subWorkflows[].id/name 获取子工作流 ID 和名称。'
   '后续子流程、物料需求及实验保存使用子工作流 ID，不要误用父 ID。新建实验的完整操作步骤见能力 oasis.get_create_experiment_guide 的描述或返回值。',
  'result':'response 是 Oasis 原始 JSON；code=1 表示业务成功。工作流路径为 data.items[].workflows[]。'},
 'get_sub_workflow': {
  'description':'只读查询子工作流的步骤和参数。GET /api/workflow/sub-workflow/{subWorkflowId}/step-parameters。'+PARAMETERS_GUIDE,
  'fields':{'sub_workflow_id':'工作流列表 subWorkflows[].id，即子工作流 ID，不是父 workflowId。'},
  'result':'response.data 为步骤配置对象，可作为 save_order_progress 的 parameters 来源。'},
 'get_material_requirements': {
  'description':'只读查询子工作流所需物料类型。GET /api/storage/location/work-flow-need-material-type-mode/{subWorkflowId}。'
   'response.data 通常为三位字符串，例如 101；从左到右是样品、试剂、耗材，1 表示需要、0 表示不需要。',
  'fields':{'sub_workflow_id':'从 list_workflows 的 subWorkflows[].id 获取的子工作流 ID。'},
  'result':'response.data 为样品、试剂、耗材三位需求标识；不得把它与库位查询中的 material_type_mode 枚举混淆。'},
 'get_empty_locations': {
  'description':'只读查询指定实验与子工作流可用库位。GET /api/storage/location/empty-locations-by-type。'
   '返回空、数量不足或缺少 materialTypeId / locations[].id 时停止；向用户报告可用库位并得到继续确认后再入库。',
  'fields':{'workflow_id':'子工作流 ID（subWorkflowId）；虽然参数名叫 workflow_id，不是父工作流 ID。',
   'order_id':'临时实验 ID commonlyOrderId，即 save_order_progress 成功后 response.data.id。',
   'material_type_mode':'整数枚举：0 耗材、1 样品、2 试剂；与需求结果三位字符串的顺序不同。',
   'loc_count':'请求的库位数，正整数；省略时 API 请求中使用 1。',
   'material_type_id':'可选物料类型 ID；省略时发送空字符串。'},
  'result':'response.data[].materialTypeId 为入库物料类型；response.data[].locations[].id 为 location_ids，code 为库位编码。'},
 'get_assigned_samples': {
  'description':'只读查看实验已分配样品与库位，不执行入库。GET /api/storage/location/pre-distribute-sample/{associateId}。'
   '从结果的 holdMId 获取样品/物料主 ID；holdMName 是名称，启动时对应 material_ids。',
  'fields':{'associate_id':'临时实验 ID commonlyOrderId，即 save_order_progress 返回的 response.data.id。'},
  'result':'response.data 包含已分配样品/库位；holdMId 可用于 start_experiment.material_ids，holdMName 用于核对名称。'},
 'reset_locations': {
  'description':'写操作：POST /api/storage/location/reset-location，重置位置。每次创建新实验、获取新编号前都应执行一次；'
   '不能用于只读库位检查。'+WORKFLOW_GUIDE,
  'result':'response 为平台原始响应；确认业务成功后再继续新建实验。'},
 'create_order_code': {
  'description':'创建新实验编号。GET /api/order/order/order-code 虽为 GET，仍会产生业务状态，属于写操作。'
   '每个新实验前先完成一次 reset_locations；记录 response.data（orderCode），不可将它与 commonlyOrderId 混淆。',
  'result':'response.data 是实验编号 orderCode（如 BSO 开头），并不是临时实验 ID。'},
 'save_order_progress': {
  'description':'写操作：PUT /api/order/order/order-progess，首次保存或完整覆盖更新实验流程。workflowParameter 可为 null，含义待核实；parameters 回读一致不证明界面显示正确。不要擅自覆盖字段。'+PARAMETERS_GUIDE+' '+WORKFLOW_GUIDE,
  'fields':{'order_code':'create_order_code 返回的实验编号 orderCode。', 'order_name':'实验名称 orderName。',
   'workflow_id':'填写 list_workflows 返回的 subWorkflows[].id，即子工作流 ID；API 字段名 workflowId 具有误导性。',
   'workflow_name':'所选子工作流名称，而不是父工作流名称。',
   'parameters':'JSON 字符串：由 get_sub_workflow 的 response.data 完整对象序列化；只能修改 Editable 值，不可删除/改变原始结构。',
   'step_material_records':'物料记录的 JSON 字符串；新建且无物料时可省略，适配器发送 "{}"；更新已有实验应保留真实记录。',
   'commonly_order_id':'临时实验 ID；新建时省略或 null，覆盖已有实验时提供已存在的 ID。',
   'current_step':'当前步骤；新建时通常省略，适配器发送 2。',
   'concurrency_stamp':'并发标记；新建时通常省略，适配器发送空字符串；更新时使用平台返回的值。'},
  'result':'response.data.id 是 commonlyOrderId，后续等同 order_id 或 associate_id；保存该 ID。'},
 'material_in': {
  'description':'写操作：POST /api/storage/location/material-and-in-by-locations。将用户确认的物料类型和库位登记入库；'
   '[{"associateId":"<commonlyOrderId>","locationIds":["<locationId>"],"materialTypeId":"<materialTypeId>","verifyLocs":null}]。',
  'fields':{'order_id':'临时实验 ID commonlyOrderId，适配器写入 associateId。',
   'location_ids':'库位 ID 字符串数组，从 get_empty_locations 返回的 locations[].id 获取。',
   'material_type_id':'物料类型 ID，从 get_empty_locations 返回的 materialTypeId 获取。'},
  'result':'response.data=true 表示平台报告登记成功；不证明物料已实际放置。'},
 'save_order_step': {
  'description':'写操作：PUT /api/order/order/order-progess-only-step，只同步入库完成后的步骤号，不覆盖完整流程。',
  'fields':{'order_code':'实验编号 orderCode；不是 commonlyOrderId。', 'order_name':'实验名称 orderName。',
   'step':'整数：3 样品放置完成，4 试剂放置完成，5 耗材放置完成；API 的 materialParameter 固定 null。'},
  'result':'response.data.currentStep 为平台返回的当前步骤。'},
 'start_experiment': {
  'description':'写操作：PUT /api/order/order/start，向平台提交实验启动，会触发设备操作。仅在用户明确授权启动后使用；'
   '确认配置与物料条件，确认参数不等于确认实验已物理完成。记录 run_id、实验编号、订单 ID 和样品 ID；按订单和设备查询 get_platform_task，结果不会自动更新原 run_id。启动接受后本适配器返回 unknown，'
   '请通过平台核实，断线或结果不确定时不要盲目重试。',
  'fields':{'material_ids':'样品/物料主 ID 数组，通常取 get_assigned_samples 返回的 holdMId；不是库位 ID 或物料类型 ID。'},
  'result':'response 为平台启动受理响应；不证明真实实验已完成。'},
}
