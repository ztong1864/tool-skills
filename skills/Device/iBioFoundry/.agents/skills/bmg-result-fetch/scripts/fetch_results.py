#!/usr/bin/env python3
"""把读板机那台机器上的 BMG 导出结果取回来并解析成按孔一行的表。

只读：列目录、下载文件。不在那台机器上写、改、删任何东西，也不触发读板。
连接信息来自设备目录的 .env：IB_MOMENTUM_SSH_HOST / IB_MOMENTUM_SSH_USERNAME / IB_MOMENTUM_SSH_PASSWORD，
和 momentum-import-process 用的是同一组键。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import posixpath
import re
import statistics
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv 可选；直接用环境变量时不需要它
    load_dotenv = None


def load_device_env() -> None:
    """口令放在设备目录的 .env（`skills/Device/iBioFoundry/.env`），技能目录和 skills 目录下的
    .env 也认，先找到的那份优先（和同套技能的 load_device_env 一致）。load_dotenv 不覆盖已有
    的环境变量，所以服务器环境变量仍然优先。"""
    if load_dotenv is None:
        return
    here = Path(__file__).resolve()
    # parents: [0] scripts, [1] 本技能, [2] skills, [3] .claude/.agents, [4] 设备目录
    for candidate in (here.parents[1], here.parents[2], here.parents[4]):
        env_path = candidate / ".env"
        if env_path.is_file():
            load_dotenv(env_path)


load_device_env()

DEFAULT_REMOTE_DIR = r"D:\BMG_Output_Data\ZFL"
ROW_LETTERS = "ABCDEFGHIJKLMNOP"


def fail(message: str, code: int = 2, **extra):
    payload = {"status": "failed", "message": message}
    payload.update(extra)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    raise SystemExit(code)


def require_paramiko():
    try:
        import paramiko  # type: ignore
    except ImportError:
        fail("缺少依赖 paramiko：请在带 paramiko 的 Python 环境里运行本脚本。")
    return paramiko


def connection_settings():
    """B 机的 SSH/SFTP：和 momentum-import-process 用的是同一组键，站点只有这一个账号。

    `IB_MOMENTUM_SSH_HOST`（可带 `:port`）、`IB_MOMENTUM_SSH_USERNAME`（不填按 admin）、
    `IB_MOMENTUM_SSH_PASSWORD`。缺了只报键名，不报值。"""
    host = os.environ.get("IB_MOMENTUM_SSH_HOST")
    username = os.environ.get("IB_MOMENTUM_SSH_USERNAME") or "admin"
    password = os.environ.get("IB_MOMENTUM_SSH_PASSWORD")
    absent = [
        name
        for name, value in (("IB_MOMENTUM_SSH_HOST", host), ("IB_MOMENTUM_SSH_PASSWORD", password))
        if not value
    ]
    if absent:
        fail(
            "B 机没有配置：缺少 " + "、".join(absent)
            + "（服务器环境变量或 skills/Device/iBioFoundry/.env，由管理员配置）。"
        )
    port = 22
    if ":" in host:
        host, _, raw_port = host.partition(":")
        if not raw_port.isdigit():
            fail("IB_MOMENTUM_SSH_HOST 的端口必须是数字。")
        port = int(raw_port)
    return username, host, port, password


def open_sftp(connect_timeout: int):
    paramiko = require_paramiko()
    username, host, port, password = connection_settings()
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=host,
            port=port,
            username=username,
            password=password,
            timeout=connect_timeout,
            banner_timeout=connect_timeout,
            auth_timeout=connect_timeout,
        )
    except Exception as exc:  # 连不上是服务或网络的问题，照实报
        fail(f"连不上 B 机 {host}:{port}：{exc.__class__.__name__}: {exc}", host=host)
    return client, client.open_sftp(), host


def sftp_dir(remote_dir: str) -> str:
    """Windows 路径转成 SFTP 认的形式：D:\\BMG_Output_Data -> D:/BMG_Output_Data。"""
    return remote_dir.replace("\\", "/").rstrip("/")


def list_remote(sftp, remote_dir: str, prefix: str | None, newest: int | None):
    directory = sftp_dir(remote_dir)
    try:
        entries = sftp.listdir_attr(directory)
    except OSError as exc:
        fail(
            f"列不出结果目录 {remote_dir}：{exc}。"
            "目录不存在时最常见的原因是负责读板的同事还没把这一轮的结果文件放上来，"
            "或者放到了别的目录——照实说这一点，等文件上来再取，不要改用别的目录或旧文件凑数。",
            remoteDir=remote_dir,
        )
    files = [
        {
            "name": entry.filename,
            "size": entry.st_size,
            "modified": entry.st_mtime,
        }
        for entry in entries
        if not (entry.st_mode or 0) & 0o040000
    ]
    if prefix:
        lowered = prefix.lower()
        files = [f for f in files if f["name"].lower().startswith(lowered)]
    files.sort(key=lambda f: f["modified"] or 0, reverse=True)
    if newest:
        files = files[:newest]
    return directory, files


def parse_bmg_csv(text: str):
    """解析 BMG 导出的 CSV：先是几行表头，然后是 Chromatic/Cycle 分块的 8x12 网格。

    返回 (meta, wells)。wells 里每项是一个孔：chromatic、cycle、well、row、col、value。
    读不出数的孔（空白、Over、字母）value 为 None，并把原文放在 raw 里。"""
    meta = {}
    wells = []
    chromatic = cycle = None
    columns: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("Testname:"):
            meta["testname"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Date:"):
            # "Date: 11/11/2026  Time: 10:29:51 AM (UTC+8)" -> "11/11/2026 10:29:51 AM (UTC+8)"
            rest = stripped[len("Date:"):].replace("Time:", " ")
            meta["read_time"] = " ".join(rest.split())
            continue
        if stripped.startswith("ID1:"):
            meta["id1"] = stripped[len("ID1:"):].split("ID2:")[0].strip()
            continue
        if stripped.startswith("No. of Channels"):
            meta["channels"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("No. of Cycles"):
            meta["cycles"] = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Chromatic:"):
            chromatic = stripped.split(":", 1)[1].strip()
            continue
        if stripped.startswith("Cycle:"):
            cycle = stripped.split(":", 1)[1].strip()
            continue
        cells = [c.strip() for c in line.split(",")]
        if cells and cells[0] == "":
            columns = cells[1:]
            continue
        if cells and len(cells[0]) == 1 and cells[0].upper() in ROW_LETTERS and columns:
            row = cells[0].upper()
            for index, cell in enumerate(cells[1:]):
                if index >= len(columns):
                    break
                column = columns[index]
                try:
                    value = float(cell)
                except ValueError:
                    value = None
                wells.append(
                    {
                        "chromatic": chromatic,
                        "cycle": cycle,
                        "well": f"{row}{column}",
                        "row": row,
                        "col": column,
                        "value": value,
                        "raw": cell,
                    }
                )
    return meta, wells


BMG_MARKERS = ("Testname", "Chromatic:", "Cycle:", "Raw Data")
VARIANT_COLUMNS = ("variant", "mutant", "mutation")
VALUE_COLUMNS = ("activity", "activities", "value", "signal", "ratio",
                 "relative_activity", "relative activity", "fold", "readout")
WELL_COLUMNS = ("pcr_well", "well")


def looks_like_bmg(text: str) -> bool:
    """读板机导出的文件带这些表头；别人手写的结果表没有。"""
    head = text[:4000]
    return any(marker in head for marker in BMG_MARKERS)


def _numeric(raw):
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None


def parse_reported_table(text: str):
    """读"已汇报结果表"：按突变体一行，自带活性值，不是读板机导出的格子。

    2026-11-17 B 机 `ZFL` 里的 `SagA.csv` 就是这种：拿孔位图原样放着，把第四列 `compartment`
    换成了活性值。所以列名不能信，得看值——但列名也要照原样报出来，让人知道这份文件的表头有问题。

    返回 (meta, entries)；entries 每项 {well, mutant, spreading_plate, value, raw}。
    值一律原样带出，不扣空白、不再归一：这是别人已经算好的数，脚本无权改。
    """
    import io

    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        return None, []
    fields = [f for f in (rows[0].keys()) if f]
    lowered = {f.lower().strip(): f for f in fields}

    variant_col = next((lowered[n] for n in VARIANT_COLUMNS if n in lowered), None)
    if not variant_col:
        return None, []

    value_col = next((lowered[n] for n in VALUE_COLUMNS if n in lowered), None)
    value_note = f"按列名 `{value_col}` 取的活性值" if value_col else None
    if not value_col:
        # 列名里没有活性/数值这种词：从右往左找第一列"像测量值"的——能当浮点数解析，
        # 而且不是 1-12 这种整数（那更像孔位号或分区号）。
        for candidate in reversed(fields):
            if candidate == variant_col or candidate.lower().strip() in WELL_COLUMNS:
                continue
            values = [_numeric(r.get(candidate)) for r in rows]
            parsed = [v for v in values if v is not None]
            if len(parsed) < max(1, int(0.8 * len(rows))):
                continue
            if all(float(v).is_integer() and 1 <= v <= 12 for v in parsed):
                continue  # 整数 1-12：当成分区号/列号，不是测量值
            value_col = candidate
            value_note = (f"列名 `{candidate}` 不是“活性”这类词，但这一列的值看着是测量值"
                          f"（{min(parsed)}-{max(parsed)}，不是 1-12 的整数），就按它取了；"
                          "请让出结果的人把列名改成 activity，别让下一个人靠猜。")
            break
    if not value_col:
        return None, []

    well_col = next((lowered[n] for n in WELL_COLUMNS if n in lowered), None)
    plate_col = lowered.get("spreading_plate")

    entries = []
    skipped = []
    for row in rows:
        name = (row.get(variant_col) or "").strip()
        value = _numeric(row.get(value_col))
        if not name:
            continue
        if value is None:
            skipped.append({"variant": name, "raw": row.get(value_col)})
            continue
        entries.append({
            "well": (row.get(well_col) or "").strip().upper() if well_col else "",
            "mutant": name,
            "spreading_plate": (row.get(plate_col) or "").strip() if plate_col else "",
            "value": value,
            "raw": str(row.get(value_col)).strip(),
        })
    meta = {
        "format": "reported-table",
        "columns": fields,
        "variantColumn": variant_col,
        "valueColumn": value_col,
        "valueColumnNote": value_note,
        "wellColumn": well_col,
        "rowsInFile": len(rows),
        "rowsSkippedNoNumber": skipped,
        "note": ("这是别人汇报的结果表，不是读板机导出的原始读数：没有读板时间、没有通道、没有 96 孔格子。"
                 "值原样带出，脚本不扣空白也不再归一。汇报时要说清数字来自这份文件，不是本技能解析的读板原文。"),
    }
    return meta, entries


def compare_reported_to_platemap(entries, platemap):
    """汇报表里带着孔位和突变体时，和那一轮的孔位图核一遍，对不上要点名。"""
    if not platemap:
        return None
    report = {"rowsCompared": 0, "mismatches": [], "wellsNotInPlatemap": [],
              "platemapWellsMissing": []}
    seen = set()
    for item in entries:
        well = item.get("well")
        if not well:
            continue
        seen.add(well)
        mapped = platemap.get(well)
        if not mapped:
            report["wellsNotInPlatemap"].append(well)
            continue
        report["rowsCompared"] += 1
        if mapped["mutant"] and mapped["mutant"] != item["mutant"]:
            report["mismatches"].append(
                {"well": well, "inPlatemap": mapped["mutant"], "inReport": item["mutant"]})
    report["platemapWellsMissing"] = sorted(set(platemap) - seen)
    report["verdict"] = (
        "孔位和突变体与孔位图完全一致" if (report["rowsCompared"] and not report["mismatches"]
                                            and not report["wellsNotInPlatemap"]
                                            and not report["platemapWellsMissing"])
        else "和孔位图有出入，按上面几项照实说，不要自己挑一种解释")
    return report


def write_reported_activity_table(entries, out_path: Path, sequence, sequence_length,
                                  short_names: bool, allow_unverified: bool, drop_unverified: bool):
    """把汇报表写成 EvolvePro 要的 Variant,activity。值照抄，只核突变名。"""
    rows = [(item["mutant"], item["value"]) for item in entries]
    renamed = []
    if short_names:
        shortened = []
        for variant, activity in rows:
            match = VARIANT_RE.match(str(variant).strip())
            if match and match.group("wt"):
                short = match.group("pos") + match.group("mut").upper()
                renamed.append({"from": variant, "to": short})
                shortened.append((short, activity))
            else:
                shortened.append((variant, activity))
        rows = shortened

    variant_check = check_variants(rows, sequence, sequence_length)
    blocking = variant_check["outOfRange"] + variant_check["residueMismatch"]
    dropped = []
    if blocking and drop_unverified:
        bad = {d["variant"] for d in blocking}
        dropped = [{"variant": v, "activity": a} for v, a in rows if v in bad]
        rows = [(v, a) for v, a in rows if v not in bad]
        variant_check["dropped"] = dropped
        blocking = []
    if blocking and not allow_unverified:
        fail(
            "活性表没写出来：汇报表里的突变名和目标蛋白序列对不上。EvolvePro 一行不过整份数据都导不进去，"
            "所以这里先停下。先确认这些编号用的是哪条序列，再决定是换序列、还是 --drop-unverified-variants。",
            variantCheck=variant_check, outPath=str(out_path),
        )

    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Variant", "activity"])
        for variant, activity in rows:
            writer.writerow([variant, activity])

    return {
        "path": str(out_path),
        "rows": len(rows),
        "wtRow": any(str(v).upper() == "WT" for v, _ in rows),
        "valuesFrom": "汇报表原值，没有扣空白、没有再归一",
        "variantCheck": variant_check,
        "variantsRenamed": renamed,
        "variantsDropped": dropped,
    }


def read_platemap(path: Path):
    """构建那一轮生成的孔位图：pcr_well,mutant,spreading_plate,compartment。"""
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError as exc:
        fail(f"读不了孔位图 {path}：{exc}")
    mapping = {}
    for row in rows:
        well = (row.get("pcr_well") or row.get("well") or "").strip().upper()
        if not well:
            continue
        mapping[well] = {
            "mutant": (row.get("mutant") or "").strip(),
            "spreading_plate": (row.get("spreading_plate") or "").strip(),
            "compartment": (row.get("compartment") or "").strip(),
        }
    if not mapping:
        fail(f"孔位图 {path} 里没有 pcr_well 列，解析不出任何孔。")
    return mapping


AA_LETTERS = set("ACDEFGHIKLMNPQRSTVWY")
VARIANT_RE = re.compile(r"^(?P<wt>[A-Za-z])?(?P<pos>\d+)(?P<mut>[A-Za-z])$")


def read_sequence(path: Path) -> str:
    """读目标蛋白序列：FASTA 或纯序列都认，只留氨基酸字母。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        fail(f"读不了序列文件 {path}：{exc}")
    letters = "".join(
        ch
        for line in text.splitlines()
        if not line.startswith(">")
        for ch in line.strip().upper()
        if ch.isalpha()
    )
    if not letters:
        fail(f"序列文件 {path} 里没有序列。")
    return letters


def check_variants(rows, sequence, sequence_length):
    """拿目标蛋白序列核对突变名。

    EvolvePro 导入时自己会核两件事，**任何一行不过，整份数据都导不进去**
    （2026-11-16 实测）：
    一是位点越界——`529R` 对 524 aa 的序列，服务端直接拒收整个表；
    二是原残基对不上——`D437T、V94E、N225E` 这种带原残基的写法，序列第 437 位不是 D
    就不给设置表单。所以这里先在本地查出来，别等上传之后才发现。

    认两种写法：`94E`（只给位点和突变后残基，服务端只核范围）和 `V94E`（带原残基，
    还会核原残基）。`WT` 跳过。只报告，不改名、不丢行——是编号体系不同还是名字写错了，
    要人来定。"""
    length = len(sequence) if sequence else sequence_length
    if sequence:
        checked = f"{length} aa 的目标蛋白序列（位点范围 + 原残基）"
    elif length:
        checked = f"用户给的序列长度 {length} aa（只核位点范围）"
    else:
        checked = "没给序列，位点没核对"
    report = {
        "checkedAgainst": checked,
        "variantRows": 0,
        "unparsable": [],
        "outOfRange": [],
        "residueMismatch": [],
        "maxPosition": None,
    }
    positions = []
    for variant, _activity in rows:
        name = str(variant).strip()
        if not name or name.upper() == "WT":
            continue
        report["variantRows"] += 1
        match = VARIANT_RE.match(name)
        if not match or match.group("mut").upper() not in AA_LETTERS:
            report["unparsable"].append(name)
            continue
        position = int(match.group("pos"))
        positions.append(position)
        if length and not 1 <= position <= length:
            report["outOfRange"].append(
                {"variant": name, "position": position, "sequenceLength": length}
            )
            continue
        if sequence and match.group("wt"):
            expected = sequence[position - 1]
            given = match.group("wt").upper()
            if given != expected:
                report["residueMismatch"].append(
                    {"variant": name, "position": position, "inName": given, "inSequence": expected}
                )
    if positions:
        report["maxPosition"] = max(positions)
    return report


def build_activity_table(wells, out_path: Path, wt_well: str | None,
                         blank_wells: list[str], normalize: str,
                         sequence=None, sequence_length=None,
                         short_names: bool = False, allow_unverified: bool = False,
                         drop_unverified: bool = False):
    """把对上孔位图的那些孔写成 EvolvePro 要的两列：Variant,activity。

    扣空白、按基准归一都按调用方给的孔来算，脚本自己不挑孔、不猜哪个是野生型。
    返回一份说明，调用方照原样报给用户。"""
    values = {w["well"]: w["value"] for w in wells if w["value"] is not None}
    mapped = [w for w in wells if w.get("mutant") and w["value"] is not None]
    if not mapped:
        fail("没有一个孔既对上孔位图又有读数，生成不了活性表：先确认孔位图和这份读数是不是同一轮。")

    blank_value = 0.0
    missing_blanks = [w for w in blank_wells if w not in values]
    if missing_blanks:
        fail("这份读数里没有这些空白孔：" + "、".join(missing_blanks))
    if blank_wells:
        blank_value = statistics.fmean(values[w] for w in blank_wells)

    def corrected(well: str) -> float:
        return values[well] - blank_value

    if wt_well:
        if wt_well not in values:
            fail(f"这份读数里没有 {wt_well} 这个孔，拿不到野生型基准。")
        baseline = corrected(wt_well)
        baseline_from = f"野生型孔 {wt_well}"
    elif normalize == "median":
        baseline = statistics.median([corrected(w["well"]) for w in mapped])
        baseline_from = f"{len(mapped)} 个突变体孔扣空白后的中位数"
    elif normalize == "none":
        baseline = 1.0
        baseline_from = "不归一，直接用扣空白后的读数"
    else:
        fail("没给 --wt-well 时，--normalize 只能是 median 或 none。")

    if baseline == 0:
        fail("归一基准是 0，除不动：换一个基准孔或改 --normalize。")

    rows = []
    if wt_well:
        rows.append(("WT", 1.0))
    for well in sorted(mapped, key=lambda w: (w["col"], w["row"])):
        rows.append((well["mutant"], corrected(well["well"]) / baseline))

    renamed = []
    if short_names:
        shortened = []
        for variant, activity in rows:
            match = VARIANT_RE.match(str(variant).strip())
            if match and match.group("wt"):
                short = match.group("pos") + match.group("mut").upper()
                renamed.append({"from": variant, "to": short})
                shortened.append((short, activity))
            else:
                shortened.append((variant, activity))
        rows = shortened

    variant_check = check_variants(rows, sequence, sequence_length)
    blocking = variant_check["outOfRange"] + variant_check["residueMismatch"]
    dropped = []
    if blocking and drop_unverified:
        bad = {d["variant"] for d in blocking}
        dropped = [{"variant": v, "activity": round(a, 4)} for v, a in rows if v in bad]
        rows = [(v, a) for v, a in rows if v not in bad]
        variant_check["dropped"] = dropped
        variant_check["droppedNote"] = (
            "这几行没有写进活性表（--drop-unverified-variants）："
            "它们和目标蛋白序列对不上，EvolvePro 会因为这几行拒收整份数据。"
            "这是漏掉的实测点，不是测失败的点，汇报时要把它们和原因一并说清楚。"
        )
        if not rows or all(str(v).upper() == "WT" for v, _ in rows):
            fail(
                "按序列核完之后一个突变体都不剩了，活性表没意义："
                "这通常说明编号用的不是这条序列，先问清楚再跑。",
                variantCheck=variant_check,
            )
        blocking = []
    if blocking and not allow_unverified:
        fail(
            "活性表没写出来：有突变名和目标蛋白序列对不上。"
            "EvolvePro 导入时一行不过整份数据都导不进去，所以这里先停下。"
            "请确认孔位图里的编号用的是哪条序列（带不带信号肽/标签会差几十个位点），"
            "或者这些名字是不是写错了；确认过要照原样写出来就加 --allow-unverified-variants。",
            variantCheck=variant_check,
            outPath=str(out_path),
        )

    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Variant", "activity"])
        for variant, activity in rows:
            writer.writerow([variant, f"{activity:.4f}"])

    return {
        "path": str(out_path),
        "rows": len(rows),
        "wtRow": bool(wt_well),
        "baselineFrom": baseline_from,
        "blankWells": blank_wells,
        "blankValue": blank_value,
        "variantCheck": variant_check,
        "variantsRenamed": renamed,
        "variantsDropped": dropped,
        "note": (
            "活性值 =（该孔读数 − 空白均值）÷ 基准。孔与突变体的对应来自调用方给的孔位图，"
            "不是脚本推断的；没有野生型孔时表里就没有 WT 行，要照实说明。突变名是孔位图里原样的名字（除非加了 --short-variant-names），能不能过 EvolvePro 的校验看 variantCheck。"
        ),
    }


def summarize(values):
    numbers = [v for v in values if v is not None]
    if not numbers:
        return {"wells_with_a_number": 0}
    return {
        "wells_with_a_number": len(numbers),
        "min": min(numbers),
        "max": max(numbers),
        "median": statistics.median(numbers),
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--remote-dir", default=DEFAULT_REMOTE_DIR, help=f"结果目录，默认 {DEFAULT_REMOTE_DIR}")
    parser.add_argument("--prefix", help="只要文件名以这个开头的（如 BCA）。不给就是整个目录。")
    parser.add_argument("--name", action="append", default=[], help="直接指定文件名，可重复。给了就忽略 --prefix/--newest。")
    parser.add_argument("--newest", type=int, help="只取最新的 N 个。")
    parser.add_argument("--list", action="store_true", help="只列文件，不下载也不解析。")
    parser.add_argument("--out-dir", help="下载和解析结果写到哪里（本轮任务的 artifacts 目录）。默认当前目录。")
    parser.add_argument("--platemap", help="那一轮生成的孔位图 CSV，用来把孔对到突变体。")
    parser.add_argument(
        "--activity-table",
        action="store_true",
        help="再写一份 EvolvePro 要的 Variant,activity 两列表（需要 --platemap）。",
    )
    parser.add_argument("--wt-well", help="野生型对照在哪个孔（如 H12）。给了才会有 WT,1.0 这一行。")
    parser.add_argument("--blank-wells", help="空白孔，逗号分隔（如 C8,C10）。给了就先扣空白均值。")
    parser.add_argument(
        "--normalize",
        choices=["median", "none"],
        default="median",
        help="没有 --wt-well 时拿什么当基准：median（默认，突变体孔的中位数）或 none（不归一）。",
    )
    parser.add_argument(
        "--sequence",
        help="目标蛋白序列文件（FASTA 或纯序列）。给了就拿它核对活性表里的突变名："
             "位点越不越界、带原残基的写法对不对得上。",
    )
    parser.add_argument(
        "--sequence-length",
        type=int,
        help="只知道序列长度、拿不到序列时用这个，只核位点范围。",
    )
    parser.add_argument(
        "--short-variant-names",
        action="store_true",
        help="把 `V94E` 写成 `94E`（去掉原残基）。EvolvePro 对短写法只核位点范围，"
             "但也就没人帮你核原残基了，编号体系错了也看不出来——用了要在回复里说明。",
    )
    parser.add_argument(
        "--drop-unverified-variants",
        action="store_true",
        help="核不上的行不写进活性表，其余的照写，并在 variantCheck.dropped 里列出来。"
             "EvolvePro 一行不过就拒收整份数据，所以宁可少几个点也别整表进不去——"
             "但丢了哪几个点、为什么丢，必须在回复里说清楚。",
    )
    parser.add_argument(
        "--allow-unverified-variants",
        action="store_true",
        help="核不上也照写。只在用户确认过编号体系之后用，并把 variantCheck 原样报给用户。",
    )
    parser.add_argument("--connect-timeout", type=int, default=25)
    args = parser.parse_args(argv)

    client, sftp, host = open_sftp(args.connect_timeout)
    try:
        directory, files = list_remote(sftp, args.remote_dir, args.prefix, args.newest)
        if args.name:
            wanted = {n.lower() for n in args.name}
            directory, every = list_remote(sftp, args.remote_dir, None, None)
            files = [f for f in every if f["name"].lower() in wanted]
            unseen = wanted - {f["name"].lower() for f in files}
            if unseen:
                fail("结果目录里没有这些文件：" + "、".join(sorted(unseen)), host=host, remoteDir=args.remote_dir)

        if args.list:
            print(
                json.dumps(
                    {
                        "status": "listed",
                        "host": host,
                        "remoteDir": args.remote_dir,
                        "prefix": args.prefix,
                        "count": len(files),
                        "files": files,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if not files:
            fail(
                "结果目录里没有匹配的文件：" + (f"前缀 {args.prefix}" if args.prefix else "整个目录都是空的"),
                host=host,
                remoteDir=args.remote_dir,
            )

        out_dir = Path(args.out_dir or ".").resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        platemap = read_platemap(Path(args.platemap)) if args.platemap else None
        sequence = read_sequence(Path(args.sequence)) if args.sequence else None

        results = []
        for entry in files:
            remote_path = posixpath.join(directory, entry["name"])
            local_path = out_dir / entry["name"]
            try:
                sftp.get(remote_path, str(local_path))
            except OSError as exc:
                fail(f"下载不了 {entry['name']}：{exc}", host=host)
            raw = local_path.read_bytes()
            for encoding in ("utf-8-sig", "gbk"):
                try:
                    text = raw.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                text = raw.decode("utf-8", errors="replace")
            if looks_like_bmg(text):
                meta, wells = parse_bmg_csv(text)
                if not wells:
                    fail(f"{entry['name']} 看着是读板机导出的文件，但没解析出孔位数据，"
                         "格式和预期不一样，请先人工看一眼这个文件。")
            else:
                # 不是读板机导出的格子，就按"别人汇报的结果表"读（按突变体一行、自带活性值）。
                meta, reported = parse_reported_table(text)
                if not reported:
                    fail(f"{entry['name']} 既不是读板机导出的格式，也读不成按突变体一行的结果表："
                         "需要至少一列突变名（variant/mutant）和一列数值。请先人工看一眼这个文件。",
                         localPath=str(local_path))
                result = {
                    "file": entry["name"],
                    "localPath": str(local_path),
                    "meta": meta,
                    "rowCount": len(reported),
                    "readings": summarize([item["value"] for item in reported]),
                    "rows": [{"well": i["well"], "mutant": i["mutant"], "value": i["value"]}
                             for i in reported],
                }
                tidy_path = out_dir / (local_path.stem + "_reported.csv")
                with tidy_path.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=["well", "mutant", "spreading_plate", "value", "raw"])
                    writer.writeheader()
                    for item in reported:
                        writer.writerow(item)
                result["tidyCsv"] = str(tidy_path)
                if platemap:
                    result["platemapCheck"] = compare_reported_to_platemap(reported, platemap)
                if args.activity_table:
                    if args.wt_well or args.blank_wells:
                        fail("汇报表里没有孔位读数，--wt-well / --blank-wells 这两个选项用不上："
                             "值已经是别人算好的，脚本不会再扣空白或换基准。去掉这两个参数再跑。")
                    result["activityTable"] = write_reported_activity_table(
                        reported,
                        out_dir / (local_path.stem + "_activity.csv"),
                        sequence,
                        args.sequence_length,
                        args.short_variant_names,
                        args.allow_unverified_variants,
                        args.drop_unverified_variants,
                    )
                results.append(result)
                continue

            if platemap:
                for well in wells:
                    mapped = platemap.get(well["well"])
                    well["mutant"] = mapped["mutant"] if mapped else ""
                    well["spreading_plate"] = mapped["spreading_plate"] if mapped else ""
                    well["compartment"] = mapped["compartment"] if mapped else ""

            tidy_path = out_dir / (local_path.stem + "_wells.csv")
            fields = ["chromatic", "cycle", "well", "row", "col", "value", "raw"]
            if platemap:
                fields += ["mutant", "spreading_plate", "compartment"]
            with tidy_path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                for well in wells:
                    writer.writerow({k: well.get(k) for k in fields})

            result = {
                "file": entry["name"],
                "localPath": str(local_path),
                "tidyCsv": str(tidy_path),
                "meta": meta,
                "wellCount": len(wells),
                "readings": summarize([w["value"] for w in wells]),
            }
            if args.activity_table:
                if not platemap:
                    fail("--activity-table 需要 --platemap：没有孔位图就不知道哪个孔是哪个突变体。")
                blanks = [w.strip().upper() for w in (args.blank_wells or "").split(",") if w.strip()]
                result["activityTable"] = build_activity_table(
                    wells,
                    out_dir / (local_path.stem + "_activity.csv"),
                    args.wt_well.strip().upper() if args.wt_well else None,
                    blanks,
                    args.normalize,
                    sequence=sequence,
                    sequence_length=args.sequence_length,
                    short_names=args.short_variant_names,
                    allow_unverified=args.allow_unverified_variants,
                    drop_unverified=args.drop_unverified_variants,
                )

            if platemap:
                mapped = [w for w in wells if w.get("mutant")]
                result["mappedWellCount"] = len(mapped)
                result["mapped"] = [
                    {"well": w["well"], "mutant": w["mutant"], "value": w["value"]} for w in mapped
                ]
                result["platemapWellsMissingFromFile"] = sorted(
                    set(platemap) - {w["well"] for w in wells}
                )
            results.append(result)

        print(
            json.dumps(
                {
                    "status": "completed",
                    "host": host,
                    "remoteDir": args.remote_dir,
                    "outDir": str(out_dir),
                    "platemap": args.platemap,
                    "files": results,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        sftp.close()
        client.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
