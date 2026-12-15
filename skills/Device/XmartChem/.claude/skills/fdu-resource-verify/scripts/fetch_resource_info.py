#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

# 优先从.env文件加载配置，其次从环境变量加载

env_path = Path(__file__).resolve().parents[2] / ".env"
if env_path.exists():
    load_dotenv(env_path)

ROOT = Path(__file__).resolve().parents[1]
KB_DIR = ROOT / "KB"


def device_settings() -> tuple[str, str, str, int]:
    """FDU_DEVICE_* from the server environment (or the .env above). Missing ones are named, never their values."""
    missing = [name for name in ("FDU_DEVICE_BASE_URL", "FDU_DEVICE_USERNAME", "FDU_DEVICE_PASSWORD")
               if not os.getenv(name)]
    if missing:
        raise SystemExit(f"设备接口没有配置：缺少 {'、'.join(missing)}（服务器环境变量或技能目录的 .env，由管理员配置）。"
                         "配置之前不能刷新资源快照，也不能创建设备任务。")
    timeout = os.getenv("FDU_DEVICE_TIMEOUT") or "20"
    if not timeout.isdigit():
        raise SystemExit(f"FDU_DEVICE_TIMEOUT 必须是秒数（整数），现在是 {timeout!r}。")
    return os.environ["FDU_DEVICE_BASE_URL"], os.environ["FDU_DEVICE_USERNAME"], os.environ["FDU_DEVICE_PASSWORD"], int(timeout)


class DeviceAPIClient:
    def __init__(self, base_url: str, username: str, password: str, timeout: int = 20):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session = requests.Session()

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def login(self) -> str:
        resp = self.session.post(
            self._url("/api/Token"),
            json={"username": self.username, "password": self.password},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise RuntimeError(f"登录失败，返回中没有 access_token: {data}")
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        return token

    def post(self, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        resp = self.session.post(self._url(path), json=payload or {}, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def get_resource_info(self, layout_code: Optional[str] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {}
        if layout_code:
            payload["layout_code"] = layout_code
        return self.post("/api/GetResourceInfo", payload)


def find_resource_list(value: Any, depth: int = 0) -> Any:
    """工具把平台的回答包在执行记录里（data.result.response.response…）：往里找第一个 resource_list。"""
    if depth > 8 or not isinstance(value, dict):
        return None
    if isinstance(value.get("resource_list"), list):
        return value["resource_list"]
    for child in value.values():
        found = find_resource_list(child, depth + 1)
        if found is not None:
            return found
    return None


def raw_from_tool_response(path: Path) -> Dict[str, Any]:
    """读 scp-xmartchem 的 xmartchem.get_resources（submit_execution 带 save=true）存下的回答文件，还原成设备原始返回的形状。
    工具报错、运行没有成功或里面没有资源列表时直接退出，不退回别的来源。"""
    try:
        answer = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise SystemExit(f"读不了工具回答文件：{path}（应是 submit_execution 带 save=true 存下的 JSON）。")
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        error = (answer.get("error") if isinstance(answer, dict) else None) or {}
        raise SystemExit(f"刷新资源快照失败：工具没有取到资源（{error.get('code', '未知错误')}）。")
    record = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    if record.get("status") != "succeeded":
        raise SystemExit(f"刷新资源快照失败：工具的运行状态是 {record.get('status')!r}，不是 succeeded。")
    found = find_resource_list(record)
    if found is None:
        raise SystemExit("返回里没有资源列表（resource_list）。")
    return {"code": 200, "resource_list": found, "via": "scp-xmartchem", "run_id": record.get("run_id")}


def extract_resource_list(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    if isinstance(raw, dict) and isinstance(raw.get("resources"), list):
        return list(raw["resources"])

    candidates = []
    if isinstance(raw, dict) and isinstance(raw.get("resource_list"), list):
        candidates = raw["resource_list"]
    elif isinstance(raw, dict) and isinstance(raw.get("result"), dict) and isinstance(raw["result"].get("resource_list"), list):
        candidates = raw["result"]["resource_list"]
    elif isinstance(raw, list):
        candidates = raw

    simplified: List[Dict[str, Any]] = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        simplified.append(
            {
                "layout_code": item.get("layout_code", ""),
                "working_code": item.get("working_code", ""),
                "source_layout_code": item.get("source_layout_code", []),
                "resource_type": item.get("resource_type", ""),
                "substance": item.get("substance", ""),
                "unit": item.get("unit", ""),
                "initial_volume": item.get("initial_volume"),
                "available_volume": item.get("available_volume", 0.0),
                "initial_weight": item.get("initial_weight"),
                "available_weight": item.get("available_weight", 0.0),
                "tray_QR_code": item.get("tray_QR_code", ""),
                "QR_code": item.get("QR_code", ""),
                "chemical_id": item.get("chemical_id"),
                "status": item.get("status"),
            }
        )
    return simplified


def normalize_snapshot_timestamp(raw: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return raw

    normalized = dict(raw)
    normalized["timestamp"] = datetime.now().strftime("%Y-%m-%d-%H-%M-%S")
    return normalized


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="刷新设备资源快照。")
    parser.add_argument("--resource-dir", default=str(KB_DIR),
                        help="资源快照写到这个目录（resource_info.json 和带时间戳的原始快照）；在 LabOntology 中用 "
                             "mission 的 artifacts 目录。默认是本技能的 KB/")
    parser.add_argument("--from-tool-response", default=None,
                        help="用 scp-xmartchem 的 xmartchem.get_resources（submit_execution 带 save=true）存下的回答文件（它的 saved_to）"
                             "生成快照，不再自己登录设备")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.from_tool_response:
        response_path = Path(args.from_tool_response).expanduser().resolve()
        if not response_path.is_file():
            raise SystemExit(f"找不到工具回答文件：{response_path}")
        raw = normalize_snapshot_timestamp(raw_from_tool_response(response_path))
    else:
        client = DeviceAPIClient(*device_settings())
        client.login()
        raw = normalize_snapshot_timestamp(client.get_resource_info())

    resource_dir = Path(args.resource_dir)
    resource_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_path = resource_dir / f"resource_info_{ts}.json"
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    simplified = extract_resource_list(raw)
    latest_path = resource_dir / "resource_info.json"
    latest_path.write_text(json.dumps(simplified, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"raw saved to: {raw_path}")
    print(f"resource list saved to: {latest_path}")
    print(f"resources: {len(simplified)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
