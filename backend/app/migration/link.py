"""切换联对等调用：本实例通过 HTTP 向另一个独立运行实例查询/复制台账。

两个实例没有共享进程或共享数据库（预复制只是切换前的一次性文件拷贝），
跨实例“按原号查究竟在哪边受理”依靠这里的短超时对等查询；复制写入是
best-effort 缓存，查询时的实时聚合才是裁决依据，因此对端短暂不可达不会
阻止本实例按协议续接或签发。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from app.migration.config import config


def _request(method: str, url: str, body: dict[str, Any] | None = None,
             timeout: float | None = None) -> dict[str, Any] | None:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout or config.link_timeout) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
        return None


def peer_get(path: str, query: dict[str, str] | None = None) -> dict[str, Any] | None:
    if not config.peer_url:
        return None
    url = f"{config.peer_url}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})}"
    return _request("GET", url)


def peer_post(path: str, body: dict[str, Any]) -> dict[str, Any] | None:
    if not config.peer_url:
        return None
    return _request("POST", f"{config.peer_url}{path}", body=body)


def peer_switch() -> dict[str, Any] | None:
    return peer_get("/api/migration/switch")


def peer_ping() -> dict[str, Any] | None:
    """轻量存活/身份探测：对端 /link/ping 不再发起任何对等调用，
    避免 /switch 互相探测形成递归请求链。"""
    return peer_get("/api/migration/link/ping")


def peer_ledger_lookup(key: str) -> dict[str, Any] | None:
    """对端本地台账原始查询（不做递归聚合）。"""
    return peer_get("/api/migration/ledger/lookup", {"key": key})


def peer_business(key: str) -> dict[str, Any] | None:
    """对端通用模块中的实际收样/检测记录对照。"""
    return peer_get("/api/migration/link/business", {"key": key})


def push_receipt(receipt: dict[str, Any]) -> bool:
    result = peer_post("/api/migration/link/receipts", {"receipt": receipt})
    return result is not None and bool(result.get("ok", True))


def push_opening(opening: dict[str, Any]) -> bool:
    result = peer_post("/api/migration/link/openings", {"opening": opening})
    return result is not None and bool(result.get("ok", True))
