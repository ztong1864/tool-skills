# 从论文起草证据卡（对话版）

证据卡（evidence card）是给 TRACE 决策智能体看的、带出处的文献线索。起草由你完成，检查由 TRACE 的代码完成，是否采用由化学研究者决定。**你只负责“逐字引用 + 如实概括”，不负责判断这篇论文和项目是否“同一个反应”。**

## 流程

```text
evidence_add_papers     PDF -> 每篇论文的编号（P1、P2……）、摘要、context.json  （TRACE，文件写进工作区）
起草                    读 context.json 和摘要文件，写草稿 .jsonl               （你，按本指南）
evidence_check_drafts   逐条核对引文、数字、变量名，列出这一轮漏写的论文        （TRACE）
evidence_review_sheet   生成审阅表 CSV，作为下载文件给研究者                    （TRACE）
—— 本轮结束；研究者在表里填 accept / reject，可改状态和措辞 ——
evidence_accept         只导入 accept 的行（重新核对，旧证据卡自动备份）        （TRACE）
evidence_preview        看智能体实际会读到哪几张卡                              （TRACE）
```

一条消息最多起草 20 篇论文。超过 20 篇时其余的列在 `waiting` 里，用户说“继续”时调用 `evidence_digests` 拿下一批的摘要，再从“起草”做起。

你用到的文件都在工作区的 `trace_evidence/<项目>/` 下：`context.json`、`digests/digests_<时间>_NN.txt`（这一轮的摘要，每个文件 4 篇左右）、`drafts/*.jsonl`、`review_sheet_*.csv`。只有 `evidence_accept` 会改项目自己的证据卡。

## 起草前先读

1. `context.json`：项目的反应范围（`reaction_scope`）、目标、每个设计变量的**准确名称**和选项、已有证据卡。`variable_scope` 只能用这里的变量名（区分大小写，注意 `·` 等符号）。
2. 返回的 `digest_files` 里的每个文件读**一次**。文件开头是引用规则的简要版，然后每篇论文一份摘要（约 9000 字符），由 TRACE 用代码从 PDF 文字层生成：

   ```text
   === PAPER P3 | source_id fe_no3_3_tempo_kcl_rt_8c3580f9 ===
   file: ... | 7 pages (References from p6; later pages left out) | DOI ...
   title (guessed from page 1): ...            （第 1 页猜的标题，可能不准）
   -- abstract --
   [p1] ...
   -- tables (rows rebuilt from the PDF layout; check the paper if a row looks shifted) --
   [p2 table] Table 1 Optimization of the reaction conditionsa
   [p2 row] Entry | Fe (mol%) | Solvent | Yieldb (%)
   [p2 row] 7 | 10 | Toluene | 87 (81c)
   [p2 note] a Reaction conditions: 1a (1.0 mmol), ... 25 °C, 24 h. b NMR yield. c Isolated yield.
   [p4 table] Table 2 ... -- rows not rebuilt reliably; see: evidence_page P3 4
   -- condition / yield sentences (★ = optimized or standard conditions) --
   [p2 ★] Under the optimized conditions, ... gave 2a in 87% yield ...
   [p3] ...
   ```

   - 方括号前缀只是标记，**不属于引文**；引文照抄前缀后面的文字。`[pN row]` 是表格的一行（单元格之间是 ` | `），`[pN note]` 是表注（反应条件、产率说明），`[pN]` 是正文句子，`★` 表示句子里提到了优化/标准条件。
   - 单元格是按 PDF 版面切开的，两格挨得太近时会连在一起（如 `7 | 10 | 10 Toluene | 87 (81b)`）：照摘要原样抄，不要自己补 ` | `。
   - 表注里写着反应条件，表格行里写着变量和产率：一条表格发现通常引用几行再加表注（`7 | 10 | Toluene | 87 (81c) ... a Reaction conditions: 1a (1.0 mmol), ...`）。
   - 摘要只收了和条件、产率有关的句子；`see: evidence_page P3 4` 指出没放进摘要的内容（见规则 12）。
3. `evidence_add_papers` 报告某篇 `needs_ocr`：它是扫描件，没有文字层，不能起草，告诉用户这篇暂时做不了（不支持 OCR）。

## 每个发现写成一行 JSON

写进 `evidence_add_papers`（或 `evidence_digests`）返回的 `drafts_file`（`trace_evidence/<项目>/drafts/` 下），一行一个发现：

```json
{"source_id": "P3",
 "finding_id": "solvent_screen",
 "page": 2,
 "locator": "Table 1, entries 1-7",
 "quote": "1 | 10 | 10 | DCE | 59 ... 3 | 10 | 10 | CH3CN | 65 ... 7 | 10 | 10 Toluene | 87 (81b) ... a Reaction conditions: 1a (1 mmol), unless otherwise noted. b Isolated yield.",
 "summary": "Solvent screen for Fe(NO3)3·9H2O/TEMPO/KCl (10 mol% each) aerobic oxidation of butane-1,4-diol (1 mmol) with an O2 balloon at 25 °C. NMR yields: DCE 59%, CH3CN 65%, toluene 87% (81% isolated).",
 "variable_scope": ["Solvent"],
 "proposed_mapping_status": "same_reaction_family",
 "confidence": 0.95,
 "transferability_note": "Simple diol at 25 °C with KCl; this project runs substrate 1b at 60 °C with a varied additive, so use as a starting anchor for solvent choice only.",
 "target_nodes": ["design_init_experiments", "hypothesis_action"]}
```

这一轮里没有可用发现的论文写一行 `{"source_id": "P5", "no_findings": "原因，一句话"}`（见规则 7）。

| 字段 | 要求 |
| --- | --- |
| `source_id` | 论文编号（摘要头 `=== PAPER P3 \| source_id … ===` 里的 `P3`），或那一行写的 source_id |
| `finding_id` | 同一篇论文内唯一，如 `solvent_screen`；卡片编号 = `<source_id>_<finding_id>`（写编号时也用论文真正的 source_id） |
| `page` | 引文所在页：摘要里前缀的页码（`[p3 row]` → 3）；写错会被自动改正并提示 |
| `quote` | **逐字**照抄摘要里前缀后面的文字（表格行连同 ` \| ` 一起抄），不超过 900 字符；空白、连字符、上下标差异不影响匹配。要跳过中间内容用 ` ... `，每一段都必须在同一页、同一类（见规则 11） |
| `summary` | 做了什么、测到什么：底物、催化体系、溶剂、温度、产率，按论文原样写。至少 40 字符，**最好不超过约 300 字符，结论写在最前面**（原因见下面“智能体实际读到什么”） |
| `variable_scope` | 这条发现里**真正比较过**的设计变量（只是条件里出现、没有变化的变量不写），名称必须与 `context.json` 一致 |
| `proposed_mapping_status` | 只能是 `same_reaction_family`、`variable_level`、`background`、`out_of_scope` |
| `confidence` | 0–1 的数，或 `high` / `medium` / `low` |
| `transferability_note` | **必填**。这篇论文的底物、规模、温度、条件与本项目有何不同，为什么不能直接照搬 |
| `target_nodes` | 可省略；默认 `design_init_experiments`、`hypothesis_action` |
| `reaction_scope` | 可省略。论文自己研究的反应，如 `iron/nitroxyl aerobic oxidative lactonization of 1,4-diols`（不要照抄项目的 `reaction_scope`） |
| `source` | 可省略。完整引用（作者、期刊、年份、DOI）；省略时用文件名和 DOI |

## 规则

1. **一条发现一张卡。** 溶剂筛选、对照实验、催化剂用量、放大实验分开写，每条 3–8 个数字为宜。
2. **summary 里的每个百分数必须出现在同一条的 quote 里。** 这是最常见的被拒原因：例如 summary 写了“对照 80%（对比标准条件 87%）”，但 quote 里没有 87，就会被拒。要么把含 87 的那行用 ` ... ` 加进 quote，要么不写 87。其他数量（mol%、°C、h、mmol）要求出现在同一页，否则给警告。
3. **不推断。** 不写论文没说的结论（“最佳溶剂”“普遍适用”），除非引文里原话就是这样。
4. **说清差异。** `transferability_note` 用 `context.json` 里的项目条件对比论文条件。
5. **不要自己声明“直接匹配”。** `direct`、`same_start_end` 需要化学研究者判断论文底物是否就是本项目底物，起草时写了也会被降为 `same_reaction_family` 并提示。
6. **变量不在优化范围内（`optimized: false`）的发现用 `background`。** 否则智能体永远看不到这张卡（会给警告 `not_retrievable`）。
7. **和项目无关、或没有可用条件/结果的论文，写一行 `no_findings`**：`{"source_id": "P3", "no_findings": "综述，只列文献，没有自己的实验条件"}`（原因一句话），回复里转告用户。不要为了凑数强写；也不要漏掉论文，这一轮的每篇论文都要有行。
8. **不要把论文里的结果表逐行抄成查表。** 一条引文里同时给出本项目多个选项的产率时会出现警告 `lookup_like`：可以保留，但 summary 应说明趋势，而不是让智能体按表挑候选。
9. **不重复。** 项目里已有卡引用同一篇论文时会提示 `paper_already_cited`，只保留确实补充了新信息的发现。
10. **表格的数字对不上行时，不要按位置推断。** 表格行是 TRACE 按 PDF 版面重建的，有的表格在文字层里就错位（例如某一列的数值整体下移半行，摘要里出现只有一个数字的行，或一行的格数和表头对不上）。代码只能证明数字在引文里，不能证明它属于哪一行。这种表格改用正文里明写的句子起草，或在 summary 里注明“具体数值见原文 Table 1，此处未引用”，并让研究者对着 PDF 原图核对。
11. **表格行和正文句子不能拼在一条引文里。** TRACE 把表格行（`[pN row]`、`[pN note]`）和正文句子（`[pN]`）放在不同的文字层里核对，用 ` ... ` 拼在一起一定找不到（报错会带 `Why:` 说明）。行可以和同一张表的其他行、和它的 `[pN note]` 拼；句子可以和同一页的其他句子拼；表格行加正文结论要写成两条发现。
12. **摘要没有的内容用 `evidence_page`。** 摘要里 `see: evidence_page P2 3` 指出没放进摘要的表格或句子；需要时调用 `evidence_page(project_id, paper="P2", page=3)` 读那一页（同样带前缀，照样引用）。只在确实需要时调用，不要逐页读全文。

## 核对结果怎么读

`evidence_check_drafts` 返回：

| 内容 | 含义 |
| --- | --- |
| `ok` | 引文和数字都核对过，会进入审阅表（`passed_with_warnings` 里的警告会写进表的 `checks` 列） |
| `rejected_drafts` | 有错误，不会进入审阅表；`where` 是草稿文件的第几行，`errors` 是原因 |
| `duplicates` | 项目里已有同一 card_id 或同一段引文 |
| `no_findings_papers` | 写了 `no_findings` 的论文和原因 |
| `left_out_this_round` | 这一轮的摘要里有、草稿里却没有任何一行的论文：补上（发现或 `no_findings`）后再核对同一个文件 |
| `not_drafted_later` | 不在这一轮、还没起草的论文，留给下一条消息（用户说“继续”时调用 `evidence_digests`） |

常见错误：`quote_not_found`（引文与论文不符或改过数字；带 `Why:` 时说明了原因，例如各段不在同一页，或把表格行和正文句子拼在了一起）、`number_not_in_quote`、`unknown_variable`（提示最接近的变量名）、`no_transferability_note`、`summary_too_short`。

被拒的条目**最多修正一次**：按 `errors` 改草稿文件里那一行（引文逐字照抄摘要、删掉引文里没有的百分数、换成准确的变量名），用同一个文件再调用一次 `evidence_check_drafts`（默认 `mode: replace`，整份文件重新核对）。仍不通过的就从文件里删掉，在回复里说明。

**核对通过不等于内容正确。** 代码能证明“这句话在论文里、这些数字在引文里”，不能证明“这个产率属于 summary 说的那个条件”。这一步由化学研究者对着引文判断，所以审阅表把引文和 summary 并排放。

## 卡片会不会真被智能体读到？

智能体每次 ask 只取得分最高的前几张卡（默认 5 张），而且每张只读前 400 个字符左右，顺序是 `summary`、映射状态、`transferability_note`、引文。所以**只有 summary 一定会被读到**：结论放在 summary 最前面，控制在约 300 字符内（超长会给 `summary_long` 警告）；不要把重要限制条件只写在 `transferability_note` 里。只涉及 1–2 个变量的精确卡片在已有宽泛卡片的项目里很难排进前 5，但不要为了排名把 `variable_scope` 写宽。导入后用 `evidence_preview` 看实际结果，把它的 `warnings` 转告用户。
