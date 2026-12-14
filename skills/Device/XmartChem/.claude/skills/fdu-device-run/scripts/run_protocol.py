#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict

import requests
from dotenv import load_dotenv

from device_api import DeviceAPIClient, DeviceRunError
from protocol_utils import (
    build_add_task_payload,
    load_protocol_from_sources,
    make_output_prefix,
    rewrite_unit_ids,
    summarize_layout,
    uniquify_task_name,
    write_json,
)

def load_device_env() -> None:
    """设备接口的配置放在设备目录的 .env（`skills/Device/<设备>/.env`），技能目录和 `.claude/skills` 下的
    .env 也认，先找到的那份优先（和 fdu-execution-monitoring 的 load_env 一致）。

    load_dotenv 不覆盖已有的环境变量，所以服务器环境变量仍然优先于这些文件：同一台工作站的地址和口令
    只写在设备目录里一份，run、monitor 和资源快照刷新都从这里取。"""
    here = Path(__file__).resolve()
    # parents: [0] scripts, [1] 技能, [2] .claude/skills, [3] .claude, [4] 设备目录
    for root in (here.parents[1], here.parents[2], here.parents[4]):
        env_path = root / ".env"
        if env_path.is_file():
            load_dotenv(env_path)


load_device_env()

BASE_URL = os.getenv("FDU_DEVICE_BASE_URL")
USERNAME = os.getenv("FDU_DEVICE_USERNAME")
PASSWORD = os.getenv("FDU_DEVICE_PASSWORD")


def check_device_settings(args: argparse.Namespace) -> None:
    """Refuse with the names of the missing FDU_DEVICE_* settings (never their values) before touching the device."""
    missing = [name for name, value in (("FDU_DEVICE_BASE_URL", args.base_url), ("FDU_DEVICE_USERNAME", args.username),
                                        ("FDU_DEVICE_PASSWORD", args.password)) if not value]
    if missing:
        raise SystemExit(f"设备接口没有配置：缺少 {'、'.join(missing)}（服务器环境变量或 skills/Device/<设备>/.env，由管理员配置）。"
                         "配置之前不能创建设备任务。")
    if args.timeout is None:
        timeout = os.getenv("FDU_DEVICE_TIMEOUT") or "20"
        if not timeout.isdigit():
            raise SystemExit(f"FDU_DEVICE_TIMEOUT 必须是秒数（整数），现在是 {timeout!r}。")
        args.timeout = int(timeout)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create the device task from protocol JSON via AddTask. The task is not started: the process "
                    "ends once the task is on the device."
    )
    parser.add_argument("--protocol-file", help="Path to protocol JSON file")
    parser.add_argument("--protocol-json", help="Inline protocol JSON string")
    parser.add_argument("--task-name", default="auto_generated_task", help="Base task name; a unique suffix is appended automatically")
    parser.add_argument("--base-url", default=BASE_URL, help="Device API base URL")
    parser.add_argument("--username", default=USERNAME, help="API username")
    parser.add_argument("--password", default=PASSWORD, help="API password")
    parser.add_argument("--timeout", type=int, default=None,
                        help="HTTP timeout in seconds (default: FDU_DEVICE_TIMEOUT, else 20)")
    parser.add_argument("--output", default="",
                        help="Path of the submission record (the device task receipt); in LabOntology a file in the "
                             "mission's artifacts folder. Default: output/submit_<timestamp>.json")
    parser.add_argument(
        "--keep-unit-ids",
        action="store_true",
        help="Keep original unit_id values. By default the script rewrites unit_id values to avoid duplication conflicts.",
    )
    return parser.parse_args()


def execute(args: argparse.Namespace) -> Dict[str, Any]:
    layout_list, protocol_source, structure_note = load_protocol_from_sources(
        protocol_json=args.protocol_json,
        protocol_file=args.protocol_file,
        allow_stdin=True,
    )

    final_task_name = uniquify_task_name(args.task_name)
    final_layout_list = layout_list if args.keep_unit_ids else rewrite_unit_ids(layout_list)

    client = DeviceAPIClient(
        base_url=args.base_url,
        username=args.username,
        password=args.password,
        timeout=args.timeout,
    )
    client.login()

    add_task_payload = build_add_task_payload(final_task_name, final_layout_list)
    add_task_result = client.add_task(add_task_payload)
    task_id = add_task_result.get("task_id")
    if task_id is None:
        raise DeviceRunError(f"AddTask succeeded but task_id is missing: {add_task_result}")

    result: Dict[str, Any] = {
        "protocol_source": protocol_source,
        "protocol_structure": structure_note,
        "protocol_structure_note": (
            "Detected single-step JSON object; auto-wrapped into protocol list with 1 step."
            if structure_note == "single_step_wrapped"
            else "Detected protocol JSON array."
        ),
        "task_name": final_task_name,
        "task_id": task_id,
        "layout_summary": summarize_layout(final_layout_list),
        "add_task_payload_preview": {
            "task_id": add_task_payload.get("task_id"),
            "task_name": add_task_payload.get("task_name"),
            "layout_count": len(add_task_payload.get("layout_list", [])),
        },
        "add_task_result": add_task_result,
        "note": "The device task was created and not started; starting it is not part of this process.",
    }
    return result


def main() -> int:
    args = parse_args()
    check_device_settings(args)
    try:
        result = execute(args)
        output_file = Path(args.output) if args.output else make_output_prefix("submit").with_suffix(".json")
        write_json(result, output_file)

        print("Connected to device and AddTask finished successfully.")
        print(f"Protocol source: {result['protocol_source']}")
        print(result["protocol_structure_note"])
        print(f"Task name: {result['task_name']}")
        print(f"Task ID: {result['task_id']}")
        print(f"Step count: {result['layout_summary']['step_count']}")
        print(f"Execution record saved to: {output_file}")
        print("The task is on the device and was not started; the process ends here.")
        return 0

    except requests.HTTPError as e:
        print(f"HTTP request failed: {e}", file=sys.stderr)
        if e.response is not None:
            print("Response body:", file=sys.stderr)
            print(e.response.text, file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Execution failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
