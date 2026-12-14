---
name: evolvepro-directed-evolution
description: Recommend second-round protein mutation sites and variants using first-round measured activity through ProEngAgent EvolvePro. Use when a user wants the next directed-evolution library after experimental screening, a comparison with ESM zero-shot first-round recommendations, EvolvePro round data preparation, a single-mutant dictionary, or later-round predictions. Distinguish measured-data-driven EvolvePro from zero-shot ESM scoring.
---

# EvolvePro directed evolution

The primary use is to recommend second-round mutation sites and variants from first-round experimental activity measurements. The usual sequence is: ESM zero-shot suggests first-round candidates; experiments measure their activity; EvolvePro uses the measured round to propose the next library. First-round candidates need not have come from ESM. Later measured rounds can also inform subsequent recommendations.

`esm-directed-evolution` provides zero-shot ESM-2 sequence scores without measured activities; EvolvePro uses measured outcomes. Do not treat the two scores as interchangeable, present ESM scores as experimental measurements, or describe predicted activity as experimentally verified. If comparing them, show the sequence, candidate set, assay and round for each, and explain that their scores have different meanings and scales.

## Workflow

1. Establish the wild-type protein sequence and the intended assay, activity units and normalization. Ask for missing experimental data; do not invent measurements. Positions are 1-based in that exact sequence. Identify whether the user needs single-mutant predictions or multiple-mutant predictions.
2. Collect each measured round as a separate CSV or Excel file with `Variant` and `activity` columns. Follow the input contract below. Review the data before upload; preserve originals and report discarded or corrected rows to the user.
3. For multiple-mutant mode, also prepare a **separate** dictionary of measured single substitutions, with the same two columns. It may include WT, but cannot contain combined variants. A measured round may itself contain combined variants.
4. Prepare the protein in the ProEngAgent General Agent workflow before uploading round data or the dictionary. The inspected workflow tools require the prepared sequence in session state. Use the General Agent interface or an integration whose session management, schemas, authentication and execution semantics have been verified for the deployed instance. Retain round numbers, input files and assay provenance.
5. Configure and submit the appropriate prediction through that verified workflow, then monitor its actual job state and retrieve its reported result artifacts. Build the second-round recommendation from the actual returned candidates: show ranked mutations or combinations, their 1-based sites, reported scores and their meaning, and whether each was measured previously. Identify recommended sites from the returned variants and explain the selection and any aggregation used; do not fabricate a native site score or impose an undocumented output schema. Distinguish measured activity from predicted scores and note assay limitations, library size and diversity constraints. Include the source round, settings, result paths and prediction status. Register outputs through the workspace's usual LabOntology process when required. Never claim a run or result succeeded solely because a file uploaded.

## Input contract

The inspected `api/tabs/general_agent/workflow_tools/evolvepro.py` parser accepts `.xlsx`, `.xls`, CSV files, and pasted CSV content. Header names are matched after trimming whitespace and ignoring case; it selects `Variant` and `activity` and drops rows missing either. After dropping them at least two rows must remain, and activity must convert to numeric. Extra columns are not retained. Use the exact headers shown below for portability.

Variants are `WT` (case-insensitive), a position and new amino acid such as `1A`, or the wild-type letter, position and new letter such as `M1A`. Multiple substitutions are joined with underscores, e.g. `M1A_A2V` or `1A_2V`, with no spaces around underscores. The parser uppercases letters and canonicalizes explicit forms to positional forms (`M1A` → `1A`). When a sequence is supplied, positions must be within it and explicit wild-type letters must match. Examples containing `M1A` and `A2V` are valid only if positions 1 and 2 in the supplied sequence are M and A respectively.

```csv
Variant,activity
WT,1.0
M1A,1.2
A2V,0.8
M1A_A2V,1.5
```

Use a WT reference and normalize its activity to 1.0 where appropriate: the workflow describes WT=1.0 as expected, but the inspected parser does not enforce a WT row or that value. It also does not explicitly enforce unique variants, finite values, or the 20 standard amino acids; flag dubious data instead of claiming the parser checks them. For the single-mutant dictionary, remove the final combined-variant row from the example. At least two rows are still required. Dictionary validation rejects non-WT variants containing an underscore, but does not itself require a WT row despite its error text.

Round uploads accept an explicit round number, described in the tool schema as 1–20, or infer it from the filename if omitted. Prefer explicit round numbers and avoid silently replacing existing rounds: inspected tests show identical rounds are reused and differing data for an existing round are rejected. The multiple-mutant workflow has options for combination orders 2, 3 and 4 and an activity threshold described as a minimum measured activity, with a default of 1.0; confirm the actual deployed schema and units before setting them.

## How to actually run it on this deployment (verified 2026-11-16)

EvolvePro is **not** in the tool catalog. `GET /api/general/tools` lists 110 tools and the only
evolve-named ones are `multievolve_api` / `multi_evolve_api`, which are ESM-2 zero-shot scanning —
not EvolvePro. So `POST /api/general/tool/{name}` cannot submit a round, and looking for an
EvolvePro tool name there is a dead end.

A round runs through the General Agent **session**, in this order. Every step below was executed
against the deployed instance on 2026-11-16 and returned what is described:

1. `POST /api/general/chat/init?session_id=<id>` — opens the session.
2. `POST /api/upload/excel` — multipart `file`, `session_id`, `data_type=round_data` (the route's own
   description is "Upload an Excel file for EvolvePro round data or n_mutant_dict"; CSV is accepted).
   It returns `success`, `file_path` (a path on the server), `file_name`. A server-side path is not a
   local artifact. For multiple-mutant mode upload the dictionary the same way with
   `data_type=n_mutant_dict`.
3. `POST /api/general/chat` with the target protein — **the workflow will not proceed without it**.
   Send the name and species, and the sequence when you have it ("位点按这条序列 1 起始编号"). The reply
   carries `data.workflow = {name: evolvepro, status: active, design_session_id: ...}` and, once the
   protein is recognized, it parses the uploaded round and states what it saw, e.g.
   *"Parsed SagA__Enterococcus_faecium_Round1.xlsx: 24 variants, 0 WT reference row(s), activity range
   0.002–4.756"*. Read that line back to the user: it is the service's own view of your table,
   including whether a WT row was found.
4. The same reply then carries the **`evolvepro_setup` form** in `data.fields`: `round`,
   `mode` (`single` / `multiple`), `num_variants` (5–200), plus `combination_orders` and
   `activity_threshold` which only apply when `mode=multiple`. Answer it by posting a JSON object as
   the chat `message`: `{"form_id": "evolvepro_setup", "round": "2", "mode": "single", "num_variants": 24}`.
   There is no form endpoint; the message *is* the submission.
5. The reply to that confirms the job: `data.status = running`, `data.counters["Job ID"]`,
   `data.parameters` with protein/mode/variants/stage. Only this counts as submitted — an upload that
   returned `success` does not.
6. 算得久，所以查结果是单独一步：`GET /api/chat/download/{session_id}/evolvepro_results.csv`
   在算完之前一直 404。**不要**去 `GET /api/jobs/{session_id}`：那个注册表不认 General Agent
   起的任务，一律返回 404 `Session not found`（2026-11-16 实测）。`GET /api/general/chat/progress`
   对 EvolvePro 任务也一直是空列表，空不等于失败。能答出阶段的只有会话自己。
   `GET /api/chat/plot/{session_id}/{round_name}` 有图时给图。

## 分两步跑：先提交，再查

一轮 EvolvePro 算得比一次对话能等的时间长得多，所以 `scripts/run_evolvepro.py` 分两个阶段，
默认就是 `--stage submit`。

第一步，提交（开会话 → 上传 → 说清蛋白 → 答表单 → 拿到任务 ID 就结束）：

```bash
python3 .agents/skills/evolvepro-directed-evolution/scripts/run_evolvepro.py --stage submit \
  --round-csv <artifacts 目录>/<第 1 轮>_activity.csv \
  --protein "SagA (Enterococcus faecium)" \
  --fasta <序列文件> \
  --num-variants 24 \
  --out-dir <artifacts 目录>
```

它把会话号和任务号写成 `evolvepro_submission_<会话号>.json` 放在 `--out-dir`，并把服务端
对这张表的原话（解析出多少个变体、有没有 WT 参考行、活性范围）一并记下来。
**这一步完成不等于有结果**，回复里要说"已提交，任务 ID 是 X，结果还没出来"。

第二步，过一段时间再查（想查几次查几次，不影响任务）：

```bash
python3 .agents/skills/evolvepro-directed-evolution/scripts/run_evolvepro.py --stage check \
  --out-dir <artifacts 目录>
```

不给 `--session-id` 就拿 `--out-dir` 里最新的那份 submission JSON；也可以用 `--state <文件>`
或 `--session-id <会话号>` 指定。三种结果：

| `status` | 意思 | 怎么报 |
|---|---|---|
| `completed` | 结果 CSV 已下载，路径在 `resultsCsv` | 报推荐列表，并说清分数是**预测值**不是实测活性 |
| `pending` | 还没算完，`stageFromSession` 是会话说的阶段原文 | 把阶段原文和任务 ID 报出来，别说完成，过一会儿再查 |
| `failed` | 工作流自己报了内部错误，带 `requestId` | 任务不会再往下走了，把原文和 `requestId` 交给维护打分服务的人查日志 |

那个 `failed` 不是假设：2026-11-16 两个任务（`evolvepro-1794816284-4328`、`evolvepro-1794819977-0313`）
停在 `process` 阶段一个多小时，最后会话自己说
`BadRequestError: Error code: 400 ... Model service rejected the request parameters`，并退出了工作流。
那一次同时开的普通会话对话正常，所以不是整个服务挂了，是 EvolvePro 工作流自己的模型调用被
上游拒了。遇到这个就停，不要重提一遍碍运气。

`--stage both` 是老行为：提交完就地轮询到 `--timeout-seconds`，只适合很快能算完的任务；
超时了它还会把会话号给出来，用 `--stage check` 接着查。

两个阶段都要 `PROENGAGENT_BASE_URL`（管理员的服务器设置，`--base-url` 可覆盖）。提交那一步在
表单始终不出现、或者服务端没说任务在跑时停下并把原话报出来；表单不出现最常见的原因是
数据没过校验（位点越界、带原残基的写法和序列对不上），服务端会直接点名是哪几个变体。
`--mode multiple` 要配 `--dictionary-csv`。

提交那条消息里必须同时有目标蛋白和"EvolvePro"这个词，否则会被路由到别的技能，工作流起不来；
也**不要**在里面写 UniProt 编号，那会触发序列查询工具，返回的回复里就没有 EvolvePro 工作流了
（两种情况 2026-11-16 都碰到过）。脚本已经按这个写法拼消息，自己手发时注意。

On the input side, `bmg-result-fetch --activity-table` already writes a conforming
`Variant,activity` file from a plate read, so the usual chain is: fetch the read → activity table →
this script.

Register the outputs explicitly with `--provide-artifact` (this skill declares no output contract, so
`resume --register-all` would guess by file type and could label the results CSV as something else).

Two things to keep straight in the report: the scores in `evolvepro_results.csv` are **predictions**,
not measurements; and the round data you fed in is whatever the upstream assay actually measured —
say which assay and which file it came from, and if the table carried no WT row, say that too rather
than implying a normalized baseline that was not measured.

## Service and verification boundary

`PROENGAGENT_BASE_URL` is used by the neighboring ESM skill to reach ProEngAgent, but its configuration and EvolvePro capability must be checked in the current environment. The preview source exposed `GET /api/general/tools`, `POST /api/general/tool/{name}`, General Agent chat and upload routes, plus `GET /api/chat/download/{session_id}/evolvepro_results.csv` and EvolvePro template routes. Route existence does **not** establish their auth, parameters, supported tool names, session state, or compatibility with the current deployment. Inspect the deployed OpenAPI/catalog and implementation before invoking them; do not invent a payload or template identifier. A catalog entry alone does not establish a stateful end-to-end workflow.

The separately observed `POST /api/upload/excel` accepts multipart `file`, `session_id`, and `data_type`, and returns a server-side `file_path` for `.xlsx`, `.xls` or `.csv`. This endpoint only stores a file; it does not validate data or submit an EvolvePro job. It belongs to the older Protein Design upload path. Its dictionary `data_type`, relationship to General Agent uploads, and session interoperability were not established; do not assume them. A server-side path is not a local output artifact.

If the usable EvolvePro submission interface or session state cannot be verified, prepare and explain the inputs, identify the missing integration, and stop before submitting. Report the actual error or evidence needed. Do not run the ESM tool as a substitute, access unrelated server paths, install a model, or claim an end-to-end run occurred.
