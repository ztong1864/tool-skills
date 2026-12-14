# 智能体中心：十个智能体的实现与提示词设计

智能体 = **配置好的聊天**。**哪些智能体对谁开放，按装置类型定**（见“谁能用哪些智能体”）。同一条 Claude 会话管线，每一轮根据对话记录里的 `agentId` 套上：智能体提示词、技能清单、工具清单、默认开启的大型工具。智能体**不授予任何权限**：技能和工具始终只来自该用户已有的授权范围，智能体只是在范围内挑选。

## 一轮对话怎么走

```
前端 AgentConsole ── POST /api/chat/completions {agentId} ──► routers/chat.py
                                                              │ agentId 不存在 → 400（什么都不保存）
                                                              │ 首条消息：agentId 写进对话记录（之后不能换）
GET /api/agents ◄── agent_service（本目录的定义）              ▼
 卡片、使用说明、示例提问、本用户的模式          chat_service._run_claude_background
                                                    │ spec = 对话记录里的 agentId → agent_service.resolve(spec, user)
                                                    ├─ skills  = 智能体清单 ∩ 用户已有 ＋ 基础公共技能（＋ labontology）
                                                    ├─ 工具    = 智能体清单 ∩ 用户已注册，默认开启的大型工具自动打开
                                                    └─ 系统提示词末尾追加 通用契约 ＋ 专属段 ＋（咨询模式说明）
```

- 对话里的智能体以**记录**为准，请求里再传别的 `agentId` 不会换人（`chat_repo.set_conversation_agent`）。
- 定义被删掉后，记录里还留着旧 id 的对话按普通聊天继续。
- 智能体对话仍存在默认项目下，但不出现在主聊天的历史列表里：`/api/chat/history`（`list_conversations`）默认不列带 `agentId` 的对话。每个智能体的页面有自己的“历史”：聊天区右上角的“历史”按钮列出用户和这个智能体的全部对话（`GET /api/agents/<id>/conversations`，新的在前，带标题、时间、消息数），点一条接着聊，铅笔重命名（原地编辑，回车保存、Esc 取消，`POST /api/chat/conversations/<对话 id>/rename`；用户起的标题标成 `title_source=user`，自动标题不会再覆盖），垃圾桶删除（`DELETE /api/chat/conversations/<对话 id>`）。生成回复期间不能切换对话，也不能删除正在生成的那条。进入智能体页面（包括刷新）总是一个空的新对话，不会自动接上次的；上一次的对话是历史里最新的一条，点它接着聊。对话记录在发出第一条消息时才建立，进来看一眼不发消息不会留下空对话。点“重新开始”会弹出一个选择框：“保留对话到历史”（新开一个空对话，当前对话留在历史里，正在生成的回复会停止）、“重置当前对话”（删除当前对话，不留在历史里，再新开一个空对话；回复生成中不能选，要先停止）、“取消”（什么都不做，Esc 或点框外同取消）。

## 定义文件

**智能体库**是项目根目录的 `agents/`，和 `skills/`、`tools/` 一样：FounDryClaw_Web 的 `.gitignore` 忽略它（不随 `git pull` 走），版本放在 tool-skills 仓库的 `agents/`，服务器上从那里同步。服务器没有这个文件夹时没有任何智能体：`GET /api/agents` 返回空列表，页面写“这台服务器上还没有可用的智能体”，普通聊天不受影响。每个智能体一个目录 `agents/<id>/`（目录名 = `id`）：

| 文件 | 内容 |
|---|---|
| `agent.json` | `name`、`description`（卡片）；`order`（页面顺序）；`devices`（**哪些装置类型的用户可以打开这个智能体**，如 `["XmartChem"]`；空 = 只有管理员；不能写 `ALL`）；`homeDevices`（专属装置，库目录名，如 `XmartChem`，空 = 研究型）；`skills`（偏好技能，不是承诺：用户没有的自动略过）；`tools`（常开的工具，目录名）；`defaultLargeTools`（默认打开的大型工具）；`starters`（示例提问）；`guide`（使用说明：`title`、`steps[{title,body}]`、`tips[]`） |
| `prompt.md` | 提示词，固定六节：`角色与边界`、`工作流`、`需要的输入`、`工具与技能`、`确认与安全`、`输出格式` |
| `_contract.md`（本目录） | 所有智能体共用的通用契约，加载时拼在每个提示词前面 |

加载时（`agent_service.load_agents`）校验：id 与目录名一致、必填字段、`homeDevices` 是已知装置、`guide` 结构；提示词含 `< > & | ^ %` 也算错误（不静默改写）。有问题的智能体被跳过，原因写进启动日志（`[Agents] Skipping agent …`）和 `agent_service.LOAD_ERRORS`，其他智能体照常；库是服务器上直接改的，一个写错的定义不应该让所有智能体对话都失败。改了定义要重启后端（加载结果按进程缓存），启动日志的 `[Agents] Loaded N agent(s)` 可以确认。

**提示词的格式限制**：系统提示词追加段必须是一行、不含 `< > & | ^ %`（Windows 上经 cmd.exe 的老问题，规则保留）。所以 `prompt.md` 可以分行分节写：`## 标题` 行折成 `【标题】`，换行折成空格，英文双引号换成中文引号。

## 提示词分层

1. **平台通用段**（`chat_runtime_service.py`，不动）：长文写文件、技能处理（实验任务先走 labontology）、技能文件位置、卡住即停、中文回复、工作区边界、zip。
2. **智能体通用契约**（`_contract.md`）：不编造并标明依据层级；改变真实世界的动作先说明、等明确确认、一轮只推进一个阶段；一次最多问 3 个问题；超范围简短回答；提示词里提到而技能或工具列表里没有的，就是账号不可用，如实说明；失败最多重试两次，重试要换办法并只转述原始报错；运行技能脚本一律写 python 加脚本路径、不自己写解释器路径；用中文，表格呈现，长方案写文件，结尾给下一步建议。
3. **智能体专属段**（`prompt.md`）。
4. **模式说明**（代码拼，不写在 `prompt.md`）：见下。

追加位置在工作区边界之后、zip 规则之前（越靠后的细则越优先）。

## 谁能用哪些智能体

按用户的装置类型（`agent.json` 的 `devices`）决定，**不是**所有人都能看到全部：

| 用户 | 能打开的智能体 |
|---|---|
| XmartChem | allene-reaction、metal-catalysis、metal-complex |
| XtalPi | allene-reaction |
| Oasis | nucleic-acid |
| iBioFoundry | enzyme-evolution |
| iChemFoundry | porous-materials、immunotherapy |
| JAKA | 没有 |
| 没有装置类型 | 没有 |
| 管理员（`ALL`） | 全部十个 |

biosynthesis、tcm-design、immune-network 目前没有分给任何装置，只有管理员看得到；要开放给某个装置，在它们的 `devices` 里加上装置名，重启后端。

没有可用智能体的用户（装置没有智能体，或没有装置类型）：侧边栏**不显示**“智能体中心”（`Sidebar.tsx` 请求 `GET /api/agents`，列表为空就隐藏，结果按用户记在 sessionStorage 里）；直接打开 `/sci/agents` 只看到“你的账号没有可用的智能体”。后端各处都检查，不只是藏入口：

- `GET /api/agents` 只列这个用户能开的；
- `GET /api/agents/<id>/conversations` 对不能开的智能体返回 404；
- `GET /api/agents/<id>/capabilities` 给智能体页面用（对话框里输入 `/` 时只提示这里的技能）：这个账号在这个智能体里实际有的技能（每个标明是智能体自己的、基础的还是平台的）、清单里有但账号没有而被略过的技能、各个工具及账号有没有它；同样的 404 规则，不带提示词；
- `POST /api/chat/completions` 带不能开的 `agentId` 返回 403（智能体存在但没对这个账号开放），不存在的返回 400，都不保存任何东西；
- 对话记录里已有的 `agentId`，如果用户后来不再能开它（装置换了），这一轮按普通聊天走：不套智能体的提示词和技能名单，用户拿到的只是他们普通聊天本来就有的。

`homeDevices`（智能体操作哪个装置）和 `devices`（谁能打开）是两回事：能打开且装置在 `homeDevices` 里是 `full`，能打开但装置不在 `homeDevices` 里才是下面的 `advisory`。

## 三种模式（`mode`）

| 模式 | 条件 | 行为 |
|---|---|---|
| `full` | 智能体有专属装置，且用户是管理员（`ALL`）或装置在 `homeDevices` 里 | 用户已有的技能全部可用，装置操作要经用户确认 |
| `advisory` | 智能体有专属装置，用户能打开它（在 `devices` 里），但账号的装置不在 `homeDevices` 里（现在的配置里没有这种组合，配置成这样才会出现） | 只有公共技能；提示词追加【咨询模式】：不能操作装置、不能声称创建或提交过设备任务，只做方案、检索、计算和可交给有装置账号的同事执行的文档 |
| `research` | 智能体没有专属装置 | 数据库、文献、计算分析；偏好技能里用户没有的，追加【技能缺失】说明 |

## 十个智能体

| id | 名称 | 专属装置 | 要点 |
|---|---|---|---|
| allene-reaction | 联烯反应条件优化 | XmartChem、XtalPi | 约束解析 → 文献推荐条件 → 投料换算 → 步骤 → 危险性审查 → 设备协议 → 确认后提交并监控 → 结果反馈；23 个偏好技能 |
| nucleic-acid | 小分子药物发现 | Oasis | 计算侧（药物排序、类药性、ADMET、联用）＋ Oasis 实验侧（流程、库位、入库、启动）＋ 高内涵图像分析；启动、覆盖保存、重置库位都要明确确认 |
| enzyme-evolution | 工业酶定向进化 | iBioFoundry | 突变位点推荐 → ESM 打分 → 构建与检测流程 → Momentum 脚本 → 校验 → 导入 → 启动；导入和启动各自确认 |
| metal-catalysis | 丰产金属催化氧化 | 无（用 TRACE） | 建 TRACE 项目、从论文起草证据卡（一条消息最多 20 篇，每篇都要有发现或说明）、推荐、提交结果；没有 TRACE 工具时只做文献和方案 |
| metal-complex | 金属络合物发现 | 无 | 目标性质 → 金属与配体候选 → 数据库核对 → 可及性与风险 → 验证方案；没有接入 CCDC，不声称查过 |
| porous-materials | 多孔吸附材料发现 | 无（偏好 iChemFoundry 技能） | MOF 候选 → 溶剂交换条件与任务计划 → 实验反馈再推荐；没有这些技能时用数据库和文献 |
| biosynthesis | 生物合成途径优化 | 无 | 途径梳理 → 关键酶与结构 → 瓶颈与改造排序 → 湿实验协议草案；没有接入通量建模软件，不声称做过 |
| tcm-design | 复方中药配伍优化设计 | 无 | 先看图谱覆盖，再成分、靶点、网络分析、配伍与禁忌；没有中药专用图谱；不构成处方 |
| immunotherapy | 免疫治疗靶标分子发现 | iChemFoundry（沿用旧映射） | 组学与免疫学数据库证据 → 结构与风险 → 验证思路；iChemFoundry 目前没有对口技能，药物排序类技能只在 Oasis 账号里 |
| immune-network | 自适应免疫网络 | 无 | 网络与通路检索、用户数据的通用生信分析、假设；没有免疫语法大模型，不声称生成过免疫指纹 |

名单里的技能和工具名都核对过磁盘（`validate_agents.py` 每次检查）；名单只是偏好，缺的会自动略过。

## 没有装置类型的用户

自己注册的账号 `device_type` 是空，原来所有聊天都会报 500。现在 `normalize_device_type` 把空值归为 `GENERAL`：工作区 `workspace/General/<用户名>/`，技能和工具只有公共的和个人的（`GENERAL` 不在 `DEVICE_LIBRARY_DIRS`，所以没有任何装置技能），数据库里仍存 `NULL`。登录时前端把它记成 `current_device_type = GENERAL`，技能页不再显示六个装置标签。

智能体中心对这样的用户不开放：没有可用智能体，侧边栏不显示这个页面（见“谁能用哪些智能体”）。

## 技能隔离

智能体对话只能用自己的技能，四层各管一件事：

| 层 | 做法 | 效果 |
|---|---|---|
| Skill 工具 | SDK 的 `skills=[…]` 白名单（CLI 初始化时收到） | 只向模型介绍这些技能；调别的技能返回 `not in this session's skills allowlist` |
| 工作目录 | 智能体在 `<用户工作区>/agents/<技能集>/` 里运行（见下），那里的 `.claude/skills` 只链接它的技能（`sync_authorized_skill_links_for_user(only=…)`） | 别的技能没有链接可读 |
| 路径守卫 | `PathGuard` 的读取范围从“用户的全部技能库”换成“这个智能体的每个技能文件夹”（`_guard_read_roots(skill_dirs)`） | 用技能库路径读别的技能（Read、Glob、Grep、命令行里的绝对路径）被拒；工作区链接指向的也是技能库路径，同样被拒 |
| LabOntology | `LABONTOLOGY_SKILL_ROOTS` 换成智能体的每个装置技能文件夹（一个技能一个根），缓存 `labontology_workspace_cache` 在智能体自己的文件夹里 | 只会发现和选择智能体的技能，不会碰用户普通聊天的缓存；装置的实验流程仍然可用 |

其他配套：
- 工作目录按**技能集**命名，不按智能体 id：技能完全相同的智能体共用一个文件夹（只有公共技能的，不管哪个智能体，都是 `agents/public/`；其余是 `agents/skills-<8 位哈希>/`，哈希取自排序后的技能名，`agent_service.skill_set_folder`）。文件夹里只有那些技能的链接和一份由它们建的 LabOntology 缓存，所以共用不会有两套技能抢同一个缓存，十个智能体也不是十个文件夹：实测（2026-12-11）：用户 bbb（XmartChem）能打开 3 个智能体，用 3 个文件夹（`allene-reaction`、`metal-catalysis` 各一个，`metal-complex` 用 `public`）；管理员（ALL）能打开十个，用 7 个文件夹，`metal-complex`、`biosynthesis`、`tcm-design`、`immune-network` 四个共用 `public`，其余各自一个。每个文件夹只在这个用户第一次用到它时才创建；链接几乎不占空间，一份 LabOntology 缓存约 0.8 MB、首次建立约 4 秒。智能体的技能名单或用户的装置权限变了，技能集和文件夹名就变了，旧对话的 CLI 会话找不到，系统会清掉失效的会话关联并提示用户再发一次（对话内容由保存的历史恢复）。
- 智能体生成的文件，下载路径相对于用户工作区（`agents/<技能集>/报告.md`），所以工作区文件面板和下载链接照常。普通聊天的路径不变。
- 路径守卫的写入范围是智能体自己的文件夹，写不到用户的主工作区；CLI 的拒绝规则（`deny_rules`）按“用户的工作区”而不是智能体的文件夹排除，避免把智能体自己的文件夹也拒了。
- 同一个用户的普通聊天和各个智能体互不影响：链接、LabOntology 缓存、会话都分开。

## 已知边界

- 智能体只能碰自己的技能（真实 CLI 验证，2.1.210 和 2.1.300，假模型，`test_kit/dev_checks/validate_agent_skill_limit.py`）：见上面“技能隔离”。
- 不在名单里的技能的文件，智能体看不到也读不到；但一个技能的脚本自己读文件不经过路径守卫，守卫只检查模型发出的工具调用里的路径（命令行里的路径检查是启发式的，见 `agent_path_guard.py` 开头）。
- 智能体只拿到自己列的工具：知识图谱面板的图谱功能需要智能体把 `scigraph` 列进 `tools`（不在的智能体里，面板选了也不会生效）。
- `routers/files.py` 在装置类型解析失败时回退到管理员范围，是已有行为，这次没动；没有装置类型的用户不再走到它（`normalize` 不再抛错），装置类型是未知字符串的用户仍会。
- 没有真实模型的端到端验证：自检脚本只覆盖到 `build_options` 和 HTTP 层，真实的一轮对话要用不同类型的账号各开一个智能体对话，按 `data/sessions/` 和 CLI transcript 检查。

## 怎么加一个智能体

1. 新建 `agents/<id>/`，写 `agent.json` 和 `prompt.md`（照现有的抄格式）。
2. 在 `web/src/app/sci/agents/_lib/agentCatalog.ts` 的 `AGENT_STYLES` 里给它选图标和颜色（不加也能用，用兜底图标）。
3. 跑 `test_kit/dev_checks/validate_agents.py`（301 仓库）：它会检查技能和工具名是否存在、提示词是否合规。
4. 重启后端，看启动日志里的 `[Agents]` 行。
5. 同步到 tool-skills 仓库的 `agents/`（它是这个库的版本库）。
