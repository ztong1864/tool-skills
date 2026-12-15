"""Self-contained Oasis new-experiment process published through SCP-Lab."""

PROCESS_ID = 'oasis.create_experiment.v1'
PROCESS_TITLE = 'Oasis 新建实验与物料入库流程'
PROCESS_TEXT = '''
本流程根据 Oasis ontology 的 CreateNewExperimentWorkflow 和对应 API 技能整理，供 Agent 使用 SCP-Lab 能力逐步操作。用户说“新建实验”或“新建实验流程”时，默认指基于已有子工作流创建一个新的实验实例，并按需求完成样品、试剂、耗材的库位分配、入库登记、步骤同步及已分配样品查询，推进到可启动状态；不自动启动。除非用户明确只要求保存实验单或停在某一阶段，不应把必要物料入库描述成可省略的后续操作。新增或发布工作流模板不是此流程，本接入包未提供该能力，也不能仅凭此断定平台界面具有模板创建功能。

现场核验说明：平台 state 依据可见订单列表，空列表映射 idle，非空映射 busy；列表覆盖范围尚未确认，idle 不证明平台或设备完全空闲。调度 hasTask 曾在订单空时为 true，原值仅供参考，不单独认定有任务。创建前结合现场和原始记录核对，不根据未知字段猜测。启动回执成功只证明平台受理，记录 SCP-Lab run_id、实验编号、订单 ID、样品 ID，用 get_platform_task 查询同一订单和设备的甘特图步骤；它不会自动更新原 run_id 的 unknown 状态，记录后续结果和来源，查询空步骤不等于未执行。保存时完整步骤 JSON 写入 parameters，workflowParameter 可为 null 且含义待核实；parameters 一致不证明界面显示正确，需回读并与界面及已正常创建实验比较，不擅自复制或覆盖字段。临时表单 ID 可重用，不以重复判断失败；实验编号重复错误应按平台响应处理。placeStatus、verifyStatus 和样品 status 为 0 的含义未证实，不推断实物放置或运行状态。

它不是平台执行引擎；本接入包不自动检查流程前置条件或实验物料是否已在实物上放置。用户不需要提供内部 ID：Agent 从平台响应逐步获取；只在需要选择工作流、实验名称、物料数量或核对结果等用户才知道的信息时询问。没有要求修改的可编辑参数保留平台原值；接口未要求的对照组、浓度等实验设计细节不应擅自列为新建流程必填项。只查询工作流时无需创建实验或重置位置；如为帮助用户选择，可在正式创建前单独做只读预览，但不可把预览当作正式流程的初始化步骤。

调用约定：先 describe_device(oasis) 查看能力及参数；每一步调用 submit_execution，request 中填写 device_id=oasis、capability_id=oasis.<能力名>、arguments，并在同一服务会话调用 get_execution(run_id) 直至终态。API 返回位于执行记录 result.response；result.http_status 是 HTTP 状态。多数业务成功为 response.code=1，但 material_in 还要求 response.data=true。记录每一步返回的 ID。任何失败、unknown、响应缺字段或不确定时停止，先核实，不要盲目重试。所有改变平台状态的能力带 confirm=true；只能在用户已授权相关具体动作的范围内填写。真正启动实验需用户明确授权。

ID 对应关系：工作流列表 response.data.items[].workflows[].id 是父工作流 ID，workflows[].subWorkflows[].id 和 name 是子工作流 ID/名称。get_sub_workflow、get_material_requirements 使用 sub_workflow_id；save_order_progress 的 workflow_id、workflow_name 及 get_empty_locations 的 workflow_id 实际都填子工作流 ID/名称。create_order_code 的 response.data 是 orderCode（实验编号）；save_order_progress 的 response.data.id 是 commonlyOrderId（临时实验 ID），后续等同 order_id 或 associate_id。空库位 response.data[].locations[].id 是 location ID，response.data[].materialTypeId 是物料类型 ID。已分配样品 holdMId 是物料主 ID，用于 start_experiment.material_ids；不是库位 ID。

正式新建的标准步骤（先从重置和新编号开始；如用户只要求完成其中一阶段，停在该阶段；具体前置步骤依平台规则执行）：
1. 为每一个新实验调用 oasis.reset_locations（confirm=true）：重置位置。不是查询。每个新实验均需重新执行，不复用前一次重置。
2. 调用 oasis.create_order_code（confirm=true），保存 response.data 作为 order_code。虽然底层为 GET，这会创建编号，属于写操作。
3. 调用 oasis.list_workflows，选择用户需要的子工作流，保存子工作流 ID 和名称；不要让用户填写可以从接口获得的内部 ID。若目标流程不明确，向用户展示候选项，由用户选择。
4. 调用 oasis.get_sub_workflow，sub_workflow_id 填所选子工作流 ID，取得完整 response.data。对象形如 {"<stepId>":[{"m":0,"n":0,"parameterList":[...]}]}；m 是并行组、n 是组内顺序。仅允许修改 type/Type 为 Editable 的参数值，保留 Hidden 和全部原结构、字段大小写。整体 JSON 序列化为字符串后传给 parameters；不能把解释性文档或自造参数当作原始数据。
5. 调用 oasis.get_material_requirements，sub_workflow_id 填子工作流 ID。response.data 为三位需求标识，如 101；从左到右依次表示样品、试剂、耗材，1 需要、0 不需要。
6. 调用 oasis.save_order_progress，传 order_code、order_name、workflow_id（子工作流 ID）、workflow_name（子工作流名称）、parameters（完整 JSON 字符串）、confirm=true。新建可省略 commonly_order_id、concurrency_stamp、current_step、step_material_records，适配器分别发送 null、空字符串、2、"{}"。这是整体保存/覆盖接口，不是局部追加；更新已有实验必须提供正确 commonly_order_id 并保留并发标记及已有完整数据。成功后保存 response.data.id 作为 commonlyOrderId。
7. 按第 5 步的需求，依次处理样品、试剂、耗材；不需要的类别跳过。每个类别先调用 oasis.get_empty_locations：workflow_id=子工作流 ID，order_id=commonlyOrderId，material_type_mode 分别为样品 1、试剂 2、耗材 0，loc_count 为所需数量。注意该数字枚举与三位需求字符串的顺序不同。
8. 核对返回的库位数量、locations[].id 和 materialTypeId；为空、数量不足或缺字段时停止并告知用户。向用户展示分配结果，并在用户确认继续后调用 oasis.material_in：order_id=commonlyOrderId，location_ids=[locationId,...]，material_type_id=materialTypeId，confirm=true。请求体由适配器构造为 [{"associateId":"<commonlyOrderId>","locationIds":["<locationId>"],"materialTypeId":"<materialTypeId>","verifyLocs":null}]。response.data=true 表示系统登记成功，不等于实体物料已由设备自动放置。
9. 对实际已完成的每类物料，调用 oasis.save_order_step：order_code=实验编号，order_name=实验名称，step 分别为样品 3、试剂 4、耗材 5，confirm=true。该接口只同步步骤号，不替代完整流程保存。按样品→试剂→耗材顺序处理需要的类别。
10. 标准新建流程中调用 oasis.get_assigned_samples，associate_id=commonlyOrderId；从返回中核对每个样品的 holdMId / holdMName，向用户展示分配结果。若后续需要启动而缺失 holdMId 则停止，不要用 orderCode、locationId 或 materialTypeId 代替。
11. 用户明确授权启动后，调用 oasis.start_experiment，material_ids=[holdMId,...]、confirm=true。平台受理不证明物理实验完成；当前后端即使收到受理也返回 unknown，不阻挡后续提交。通过平台人工核实运行结果；不要重复提交。

绿洲平台负责实验排队；本地执行记录不阻挡后续平台请求。需要超出此流程的知识图谱、流程专业语义、实验设计或报告下载时，仍须获得对应 Oasis 资料。
'''.strip()
