---
name: fdu-resource-verify
description: 这是化学实验流程的一部分，用于对 fdu-multi-step-json 生成的 step JSON 执行资源快照刷新、资源校验和资源回填；支持直接回填资源信息，也支持先校验再回填工作流，不负责生成协议。
---

# fdu-resource-verify

默认模式是校验工作流。

## 功能

分两种工作流处理 step JSON 的资源相关工作：

1. 校验工作流：先刷新资源快照，再做资源校验；如果发现资源缺失、数量不足或不可用，必须先判断是否是别名问题。检测缺失资源在资源快照 `resource_info.json` 中是否存在同化学品不同名的情况；若存在，则先将输入 step JSON 中需要校验的化学名纠正为资源快照中的名称并重新校验。只有纠正后仍然缺失、数量不足或不可用时，才提醒用户补充资源；等用户明确说明补充完成后，从刷新资源快照这一步重新开始执行，最后再把校验结果回填到 step JSON
2. 直接回填工作流：跳过校验步骤，直接根据资源快照 `resource_info.json` 把资源信息回填到 step JSON

## 强制执行顺序

下面的 `<artifacts 目录>` 在 LabOntology 中是 mission 的 artifacts 目录。三个脚本的文件都写在那里（`--resource-dir`、`--output-path`）；不带这两个参数时会写进本技能的 `KB/`、`output/`，那是所有用户共用的目录，服务器上可能不可写。

**刷新资源快照**（下面两个工作流都从这一步开始）分两小步，设备资源由 `scp-xmartchem` 工具取得，设备的账号和接口地址都在工具那一侧：

- (a) 调用工具取资源（只读，不需要 `confirm`），带 `save=true` 让它把完整回答存成文件：`submit_execution(device_id="xmartchem", capability_id="xmartchem.get_resources", arguments={}, wait_seconds=60, save=true)`。返回里有 `saved_to` 才算取到。资源有几百条，回答超过工具的大小上限时，返回里只有 `truncated`、`saved_to` 和开头一段预览，看不到 `data.status`：运行是否成功由 (b) 的脚本检查，不成功它会报错退出；脚本说运行状态是 `running` 时，用 `get_execution(run_id=<回答文件里的 data.run_id>, save=true)` 再取一次，不要再提交一次。资源不要抄进别处。
- (b) 把那份回答文件变成快照：`python3 scripts/fetch_resource_info.py --from-tool-response <saved_to> --resource-dir <artifacts 目录>`，生成 `<artifacts 目录>/resource_info.json`（和带时间戳的原始快照）。

1. 校验工作流：
   - 刷新资源快照（上面的 (a)(b) 两小步），生成 `<artifacts 目录>/resource_info.json`
   - 使用 `python3 scripts/verify_resources.py <step_json_path> --resource-dir <artifacts 目录> --output-path <artifacts 目录>/verification_result.json` 执行资源校验（快照比 24 小时旧或不存在时它会自己用脚本里旧的方式刷新到同一目录，所以校验前一定先做上面的刷新，让快照是新的）
   - 如果校验结果显示资源缺失、数量不足或不可用，必须先做别名问题判断，不能直接提醒用户补资源，也不能直接进入回填
   - 别名判断以 `<artifacts 目录>/resource_info.json` 为准：检查缺失资源是否能对应到同一化学品的其它名称；如果确认是同化学品不同名，先把输入 step JSON 中对应的 `skill_input.substance` 等化学名字段纠正为资源快照里的名称，再重新执行资源校验
   - 如果名称纠正后校验通过，继续使用新的校验结果进入回填；如果仍然资源缺失、数量不足或不可用，再提醒用户资源缺失/不足，需要补充资源
   - 等用户明确说明补充完成后，从刷新资源快照这一步重新开始执行
   - 使用 `python3 scripts/render_step_json.py <step_json_path> <verification_result_path> --output-path <artifacts 目录>/verified_step_json.json` 回填资源信息
2. 直接回填工作流：
   - 先刷新资源快照（上面的 (a)(b) 两小步），再用 `python3 scripts/render_step_json.py <step_json_path> --direct --resource-dir <artifacts 目录> --output-path <artifacts 目录>/verified_step_json.json` 直接根据快照回填资源信息

工具没有取到资源时（`ok` 为 false，如 `server_only`：这台机器不是 FounDryClaw 服务器，什么都没有发出；或 `data.status` 是 `failed`，`data.error` 里写着设备接口没有配置、连不上或接口报错）：照实告诉用户刷新没有成功、需要管理员处理，不要自己去找或填写设备的配置，也不要换别的办法直接调设备接口。这一步失败后，流程是停下还是用本地备用快照继续，见下面“注意事项”里关于本地备用快照的一条。

## 输入输出

- 输入：
  - 校验工作流：`fdu-multi-step-json` 生成的 step JSON 文件、设备资源快照、`verification_result` 文件
  - 直接回填工作流：`fdu-multi-step-json` 生成的 step JSON 文件、资源快照
- 输出：
  - `resource_info.json`（`--resource-dir` 目录里，默认本技能的 `KB/`）
  - `--output-path` 指定的校验结果（默认 `output/verification_result_<timestamp>.json`）
  - `--output-path` 指定的回填后 step JSON（默认 `output/verified_step_json_<timestamp>.json`）
- 约束：`scripts/` 下只保留三个入口脚本，分别对应刷新、校验、渲染；渲染脚本支持“校验回填”和“直接回填”两种模式。

## 注意事项

- 资源缺失、数量不足、资源不可用或找不到匹配项时，必须先排查别名/同化学品不同名问题；只有排查并纠正后仍失败，才向用户提醒补充资源。
- 化学名纠正必须以资源快照 `resource_info.json` 中的 `substance` 名称为准，不得自行发明别名或规范名。
- 不得编造资源可用性、数量或位置信息。
- 资源数据应以设备快照和本地缓存为准。
- 刷新失败时（工具没有取到资源，且 `verify_resources.py` 自己的旧刷新方式也失败），`verify_resources.py` 退回本技能的 `KB/resource_info.json`：这是**本地备用快照**，T-8 盘上备着 ATA 候选空间的固体试剂（6 种金属盐、4A 分子筛、第 4 种手性胺），液体和手性胺在 N1/T-9/W2 盘。它不是实时库存，用它出的校验结果要在回复里说明是本地快照，不能当成设备现状。
- 名称比对按 NFKC 折叠：`CuBr₂` 和 `CuBr2`、`（MeCN）` 和 `(MeCN)` 视为同一个名字，下标写法不算缺失资源；折叠后仍对不上的，才按上面的别名流程处理。
- 普通过滤步骤按 `source_layout_code` 校验来源位点，高滤步骤按 `substance` 校验稀释剂。
- 校验脚本只负责生成验证结果；当验证结果显示资源缺失、数量不足或资源不可用时，流程层面必须先判断并处理别名问题。
- 校验工作流中，资源缺失提醒应发生在别名纠正和重新校验之后；用户明确说明补充完成前不能直接进入回填。
- 渲染脚本在校验回填模式下只负责把验证结果回填到 step JSON；在直接回填模式下只负责从资源快照取资源信息，不再重新校验资源。
