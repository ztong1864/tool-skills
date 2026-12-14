#!/usr/bin/env python3
"""用 ProEngAgent 的 General Agent 会话跑一轮 EvolvePro，分两步走。

EvolvePro 不在 `/api/general/tools` 的工具目录里（那里的 multievolve_api 是 ESM 零样本扫描，
不是 EvolvePro），只能按 General Agent 的会话流程走。这条流程拆成两步，因为**算这一轮要很久，
一次请求等不住**：

  --stage submit  开会话 → 上传轮次数据 → 说清目标蛋白 → 回答 evolvepro_setup 表单 → 拿到任务 ID，
                  把会话号和任务号写进 artifacts 目录的 submission JSON，然后就结束。
  --stage check   拿着那份 submission JSON（或 --session-id）去问结果：有结果就下载，没有就报它现在
                  在哪个阶段。可以隔一段时间再跑一次，跑多少次都不影响任务本身。

`--stage both` 是老行为：提交完就地轮询到超时，只适合很快能算完的任务。

服务地址取 PROENGAGENT_BASE_URL（管理员在服务器环境里配置），也可以 --base-url 覆盖。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

try:
    import requests
except ImportError:  # 没有 requests 就直接说，别自己装
    print(json.dumps({"status": "failed", "message": "缺少依赖 requests：请在带 requests 的 Python 环境里运行。"},
                     ensure_ascii=False, indent=2))
    raise SystemExit(2)

STATE_PREFIX = "evolvepro_submission_"


def emit(payload: dict, code: int = 0):
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    raise SystemExit(code)


def fail(message: str, **extra):
    payload = {"status": "failed", "message": message}
    payload.update(extra)
    emit(payload, 1)


def read_sequence(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return "".join(line.strip() for line in text.splitlines() if line.strip() and not line.startswith(">"))


class Agent:
    """一个 General Agent 会话。只走服务端已核实的那几个接口。"""

    def __init__(self, base: str, session_id: str, verbose: bool):
        self.base = base.rstrip("/")
        self.session_id = session_id
        self.verbose = verbose
        self.session = requests.Session()
        self.session.trust_env = False
        self.trace: list[dict] = []

    def _note(self, stage: str, detail):
        entry = {"stage": stage, "detail": detail}
        self.trace.append(entry)
        if self.verbose:
            print(f"[{stage}] {json.dumps(detail, ensure_ascii=False)[:600]}", file=sys.stderr)

    def init(self):
        r = self.session.post(f"{self.base}/api/general/chat/init",
                              params={"session_id": self.session_id}, timeout=60)
        if r.status_code != 200:
            fail(f"开会话失败：HTTP {r.status_code}", body=r.text[:300])
        self._note("init", {"http": r.status_code})

    def upload(self, path: Path, data_type: str):
        with path.open("rb") as fh:
            r = self.session.post(
                f"{self.base}/api/upload/excel",
                files={"file": (path.name, fh, "text/csv")},
                data={"session_id": self.session_id, "data_type": data_type},
                timeout=180,
            )
        if r.status_code != 200:
            fail(f"上传 {data_type} 失败：HTTP {r.status_code}", body=r.text[:300])
        body = r.json()
        if not body.get("success"):
            fail(f"上传 {data_type} 被拒：{body.get('message')}")
        self._note("upload", {"data_type": data_type, "file": body.get("file_name"),
                              "serverPath": body.get("file_path")})
        return body

    def say(self, message: str, timeout: int = 900):
        try:
            r = self.session.post(f"{self.base}/api/general/chat",
                                  json={"session_id": self.session_id, "message": message}, timeout=timeout)
        except requests.RequestException as exc:
            fail(f"连不上打分服务 {self.base}：{exc.__class__.__name__}: {exc}。"
                 "这是服务或网络的问题，照实报，不要换别的服务或拿旧结果顶上。")
        if r.status_code != 200:
            fail(f"会话请求失败：HTTP {r.status_code}", body=r.text[:300])
        body = r.json()
        self._note("chat", {"sent": message[:120], "text": (body.get("text") or "")[:300],
                            "message_type": body.get("message_type")})
        return body

    def job_state(self, job_id):
        """问会话本身要进度。

        不要去 `GET /api/jobs/{session_id}`：那个注册表只认在它那里登记过异步任务的会话，
        General Agent 起的 EvolvePro 任务不在里面——连刚 `POST /api/chat/init` 出来的会话也一样
        返回 404 `Session not found`（2026-11-16 实测）。`GET /api/general/chat/progress` 对
        EvolvePro 任务则一直是空列表。能答出阶段的只有会话自己。"""
        question = "查询 EvolvePro 任务" + (f" {job_id}" if job_id else "") + " 现在的状态和阶段，结果 CSV 生成了吗？"
        body = self.say(question, timeout=240)
        return (body.get("text") or "").strip()

    def results(self):
        try:
            return self.session.get(
                f"{self.base}/api/chat/download/{self.session_id}/evolvepro_results.csv", timeout=180)
        except requests.RequestException as exc:
            fail(f"连不上打分服务 {self.base}：{exc.__class__.__name__}: {exc}")


def state_path(out_dir: Path, session_id: str) -> Path:
    return out_dir / f"{STATE_PREFIX}{session_id}.json"


def load_state(args) -> dict:
    """check 阶段要知道查哪个会话：--session-id 优先，其次 --state，最后在 --out-dir 里找最新的一份。"""
    if args.state:
        path = Path(args.state)
        if not path.is_file():
            fail(f"找不到提交记录 {path}。")
        return json.loads(path.read_text(encoding="utf-8"))
    out_dir = Path(args.out_dir).resolve()
    candidates = sorted(out_dir.glob(f"{STATE_PREFIX}*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        fail(f"{out_dir} 里没有 {STATE_PREFIX}*.json：先用 --stage submit 提交，或者用 --session-id 指定会话。")
    return json.loads(candidates[0].read_text(encoding="utf-8"))


def describe_error(text: str) -> dict | None:
    """服务端把工作流内部错误当成普通回复发出来，别把它当成"还在跑"。"""
    lowered = text.lower()
    if "internal error" in lowered or "badrequesterror" in lowered or "error code" in lowered:
        request_id = None
        marker = "request id: "
        if marker in text:
            request_id = text.split(marker, 1)[1].split(")", 1)[0].strip()
        return {"serverText": text[:600], "requestId": request_id}
    return None


def do_submit(agent: Agent, args, round_csv: Path, out_dir: Path) -> dict:
    agent.init()
    uploaded = [agent.upload(round_csv, "round_data")]
    if args.dictionary_csv:
        uploaded.append(agent.upload(Path(args.dictionary_csv), "n_mutant_dict"))

    # 目标蛋白 + 明确说 EvolvePro：少了后半句，这条消息会被路由到别的技能（比如序列查询），
    # 工作流不会起来（2026-11-16 实测）。也不要在这条消息里提 UniProt 编号，那会触发序列查询工具。
    message = f"目标蛋白是 {args.protein}。"
    if args.fasta:
        message += f"氨基酸序列如下，位点按这条序列 1 起始编号：\n{read_sequence(Path(args.fasta))}\n"
    message += (f"我已上传第一轮实测数据 {round_csv.name}（两列 variant,activity），"
                "请按 EvolvePro 流程处理，用这一轮数据预测下一轮要测的位点。")
    body = agent.say(message)

    form = (body.get("data") or {}).get("fields")
    for _ in range(3):
        if form:
            break
        body = agent.say("继续")
        form = (body.get("data") or {}).get("fields")
    if not form:
        fail("工作流没有给出 evolvepro_setup 表单，没法提交；服务端最后一句话见 serverText。"
             "常见原因是数据没过校验（位点越界、带原残基的写法和序列对不上），服务端会直接说是哪几个变体。",
             serverText=(body.get("text") or "")[:600], trace=agent.trace)

    data = body.get("data") or {}
    answer = {}
    for field in form:
        if field.get("when"):  # 只有另一种模式才用到的字段
            continue
        answer[field["name"]] = field.get("value")
    answer["mode"] = args.mode
    if "num_variants" in answer:
        answer["num_variants"] = args.num_variants
    if args.round:
        answer["round"] = args.round
    payload = {"form_id": data.get("form_id") or "evolvepro_setup", **answer}
    body = agent.say(json.dumps(payload, ensure_ascii=False))

    job = body.get("data") or {}
    job_id = ((job.get("counters") or {}).get("Job ID")) if isinstance(job, dict) else None
    if (job.get("status") if isinstance(job, dict) else None) not in ("running", "queued", "completed"):
        fail("提交后服务端没有报告任务在跑，不能当成已提交。",
             serverText=(body.get("text") or "")[:600], data=job, trace=agent.trace)

    state = {
        "status": "submitted",
        "service": args.base_url,
        "sessionId": agent.session_id,
        "jobId": job_id,
        "protein": args.protein,
        "mode": args.mode,
        "numVariants": args.num_variants,
        "round": answer.get("round"),
        "roundCsv": str(round_csv),
        "uploaded": uploaded,
        "parsedByService": (body.get("text") or "")[:400],
        "submittedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "outDir": str(out_dir),
    }
    written = state_path(out_dir, agent.session_id)
    written.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    state["submissionRecord"] = str(written)
    state["note"] = ("任务已提交，**还没有结果**。隔一段时间用 --stage check 查（带上这份 submissionRecord "
                     "或 --session-id）。只上传成功、或者只拿到“任务已启动”都不算完成。")
    return state


def do_check(agent: Agent, job_id, out_dir: Path, submitted_at=None) -> dict:
    response = agent.results()
    if response.status_code == 200 and response.content.strip():
        saved = out_dir / f"evolvepro_results_{agent.session_id}.csv"
        saved.write_bytes(response.content)
        rows = saved.read_text(encoding="utf-8", errors="replace").splitlines()
        return {
            "status": "completed",
            "sessionId": agent.session_id,
            "jobId": job_id,
            "resultsCsv": str(saved),
            "resultRowCount": max(0, len(rows) - 1),
            "resultHeader": rows[0] if rows else "",
            "resultPreview": rows[1:11],
            "note": "结果来自服务端返回的 evolvepro_results.csv；分数是 EvolvePro 的预测值，不是实测活性。",
        }
    stage = agent.job_state(job_id)
    broken = describe_error(stage)
    if broken:
        return {
            "status": "failed",
            "sessionId": agent.session_id,
            "jobId": job_id,
            "message": "工作流自己报了内部错误，任务不会再往下走了。把下面这段原文和 requestId 交给维护"
                       "打分服务的人去查日志；这不是我们这边的输入问题，也不要当成“还在算”继续等。",
            **broken,
        }
    return {
        "status": "pending",
        "sessionId": agent.session_id,
        "jobId": job_id,
        "submittedAt": submitted_at,
        "resultsHttpStatus": response.status_code,
        "stageFromSession": stage,
        "note": "结果文件还没出来。把阶段原文和任务 ID 报给用户，别说已完成；过一会儿再跑一次 --stage check。",
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", choices=["submit", "check", "both"], default="submit",
                        help="submit 只提交并记下会话号；check 只查结果；both 是提交完就地轮询（老行为）。")
    parser.add_argument("--round-csv", help="第 1 轮实测数据，两列 Variant,activity（submit/both 要）。")
    parser.add_argument("--protein", help='目标蛋白，如 "SagA (Enterococcus faecium)"（submit/both 要）。')
    parser.add_argument("--fasta", help="目标蛋白序列文件；给了就把序列一起发过去，位点按它编号。")
    parser.add_argument("--dictionary-csv", help="多点突变模式要的单点突变字典（两列，同样表头）。")
    parser.add_argument("--mode", choices=["single", "multiple"], default="single")
    parser.add_argument("--num-variants", type=int, default=24, help="要推荐多少个变体（服务端范围 5-200）。")
    parser.add_argument("--round", default=None, help="预测第几轮；默认用表单给的值。")
    parser.add_argument("--session-id", default=None, help="submit 时指定会话号；check 时查这个会话。")
    parser.add_argument("--state", default=None, help="check 阶段用哪份 submission JSON；不给就找 --out-dir 里最新的。")
    parser.add_argument("--out-dir", default=".", help="结果文件和提交记录写到哪里（本轮任务的 artifacts 目录）。")
    parser.add_argument("--base-url", default=os.environ.get("PROENGAGENT_BASE_URL"))
    parser.add_argument("--poll-seconds", type=int, default=30, help="--stage both 的轮询间隔。")
    parser.add_argument("--timeout-seconds", type=int, default=1800, help="--stage both 等多久就放弃。")
    parser.add_argument("--quiet", action="store_true", help="不往 stderr 打每一步的原文。")
    args = parser.parse_args(argv)

    if not args.base_url:
        fail("没有服务地址：请配置 PROENGAGENT_BASE_URL（管理员的服务器设置），或传 --base-url。")
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.stage == "check":
        session_id = args.session_id
        job_id = None
        submitted_at = None
        if not session_id:
            state = load_state(args)
            session_id = state.get("sessionId")
            job_id = state.get("jobId")
            submitted_at = state.get("submittedAt")
            if not session_id:
                fail("提交记录里没有 sessionId，查不了。")
        agent = Agent(args.base_url, session_id, verbose=not args.quiet)
        result = do_check(agent, job_id, out_dir, submitted_at)
        emit(result, 0 if result["status"] in ("completed", "pending") else 1)

    if not args.round_csv or not args.protein:
        fail("--stage submit/both 要 --round-csv 和 --protein。")
    round_csv = Path(args.round_csv)
    if not round_csv.is_file():
        fail(f"找不到轮次数据文件：{round_csv}")
    if args.mode == "multiple" and not args.dictionary_csv:
        fail("多点突变模式要配一份单点突变字典：--dictionary-csv。")

    session_id = args.session_id or ("labontology-" + uuid.uuid4().hex[:8])
    agent = Agent(args.base_url, session_id, verbose=not args.quiet)
    state = do_submit(agent, args, round_csv, out_dir)

    if args.stage == "submit":
        emit(state, 0)

    deadline = time.time() + args.timeout_seconds
    result = None
    while time.time() < deadline:
        result = do_check(agent, state.get("jobId"), out_dir, state.get("submittedAt"))
        if result["status"] != "pending":
            break
        time.sleep(args.poll_seconds)
    result = result or {"status": "pending"}
    result["submissionRecord"] = state.get("submissionRecord")
    if result["status"] == "pending":
        result["note"] = (f"等了 {args.timeout_seconds} 秒还没拿到结果文件，任务可能还在跑也可能已经失败："
                          "把 jobId 和服务端说的阶段报给用户，别说已完成；之后用 --stage check 继续查。")
    emit(result, 0 if result["status"] in ("completed", "pending") else 1)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
