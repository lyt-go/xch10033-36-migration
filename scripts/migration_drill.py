#!/usr/bin/env python3
"""实验室切换联 · 双实例迁移演练（验收脚本，仅用 Python 标准库）。

它在本机拉起两个相互独立的后端实例（各自一份 SQLite），完整复现任务场景：

  1. 旧实例(old)持有迁移前收样存量；新实例(new)启动前由旧库在线预复制。
  2. 迁移前已完成的签收（SP-2026-0001/0002/0004）保留样品编号、接收单位、
     历史处理时间与回执，旧实例通用查询刷新后仍可查到。
  3. SP-2026-0003：旧页原申请首次访问落到旧实例；旧实例受理并落库，但
     “暂扣应答”导致客户端超时（等价回包丢失）。新实例用预复制数据，
     按同一原号重复提交 —— 全局只产生一张回执 RCV-SP-2026-0003。
  4. 对称方向：新入口签发 SP-2026-0006，旧入口回滚查询仍见签发方为 new 的
     同一回执，并可在旧端凭它开检、新端重复开检返回同一开检号。
  5. 检测员凭 SP-2026-0003 唯一有效回执在新入口开检；切回旧入口后再查原号、
     再次开检，两端得到同一个开检号 OPN-RCV-SP-2026-0003（只认可一次有效签收）。
  6. 模拟切回旧入口：另一条尚未受理的 SP-2026-0005 在当前有效入口（旧）
     以原号继续受理，重试与另一端重试均不生成第二条。
  7. 注入跨实例冲突回执，验证开检裁决对“两处不同签收”返回 409。
  8. 校验新实例同源入口同时提供前端页面与 /api。

用法：
    python3 scripts/migration_drill.py            # 自动选端口
    DRILL_OLD_PORT=18011 DRILL_NEW_PORT=18012 python3 scripts/migration_drill.py

退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
BACKEND_DIR = WORKSPACE / "backend"
FRONTEND_DIST = WORKSPACE / "frontend" / "dist"
DRILL_DIR = Path(os.environ.get("DRILL_DIR", str(BACKEND_DIR / "runtime" / "drill")))
OLD_DB = DRILL_DIR / "old.sqlite3"
NEW_DB = DRILL_DIR / "new.sqlite3"

OLD_PORT = int(os.environ.get("DRILL_OLD_PORT") or 0)
NEW_PORT = int(os.environ.get("DRILL_NEW_PORT") or 0)
HTTP_TIMEOUT = 12
HEALTH_TIMEOUT = 60


# ---------------- 基础工具 ----------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class CheckBoard:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.passed = 0
        self.failed = 0

    def check(self, cid: str, name: str, ok: bool, detail: str = "") -> bool:
        record = {"id": cid, "name": name, "ok": bool(ok), "detail": detail}
        self.checks.append(record)
        if ok:
            self.passed += 1
            print(f"  [PASS] {cid} {name}" + (f" — {detail}" if detail else ""))
        else:
            self.failed += 1
            print(f"  [FAIL] {cid} {name}" + (f" — {detail}" if detail else ""))
        return bool(ok)

    def require(self, cid: str, name: str, condition: bool, detail: str = "") -> bool:
        return self.check(cid, name, condition, detail)


def http_call(method: str, base: str, path: str, body: dict[str, Any] | None = None,
              timeout: float = HTTP_TIMEOUT, query: dict[str, str] | None = None
              ) -> tuple[int, Any]:
    url = f"{base}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw:
                return resp.status, None
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw  # 同源入口返回的 HTML 页面
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"detail": raw[:300]}


def wait_health(base: str, label: str, board: CheckBoard) -> bool:
    deadline = time.monotonic() + HEALTH_TIMEOUT
    last = ""
    while time.monotonic() < deadline:
        try:
            status, data = http_call("GET", base, "/api/health", timeout=3)
            if status == 200 and isinstance(data, dict) and data.get("ok"):
                print(f"  · {label} 健康检查通过（{base}）")
                return True
            last = f"status={status}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(0.5)
    board.check(f"BOOT-{label}", f"{label} 启动并通过健康检查", False, last)
    return False


def wait_peer_link(base: str, peer_id: str, label: str) -> bool:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            _, data = http_call("GET", base, "/api/migration/switch", timeout=8)
            peer = (data or {}).get("peer") or {}
            if peer.get("reachable") and (peer.get("instance") or {}).get("instance_id") == peer_id:
                print(f"  · {label} 切换联已连通对端 {peer_id}")
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    return False


def sqlite_query(db_path: Path, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with sqlite3.connect(str(db_path), timeout=10) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(sql, args).fetchall()
    return [dict(row) for row in rows]


def sqlite_execute(db_path: Path, sql: str, args: tuple[Any, ...] = ()) -> None:
    with sqlite3.connect(str(db_path), timeout=10) as db:
        db.execute(sql, args)
        db.commit()


# ---------------- 实例编排 ----------------

class Instance:
    def __init__(self, name: str, port: int, db_path: Path, role: str,
                 peer_port: int, peer_id: str, log_path: Path):
        self.name = name
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.db_path = db_path
        self.log_path = log_path
        self.env = os.environ.copy()
        self.env.update({
            "WORKBENCH_DB": str(db_path),
            "MIGRATION_INSTANCE_ID": name,
            "MIGRATION_INSTANCE_ROLE": role,
            "MIGRATION_BASE_URL": self.base,
            "MIGRATION_PEER_URL": f"http://127.0.0.1:{peer_port}",
            "MIGRATION_PEER_ID": peer_id,
            "MIGRATION_SIM": "1",
            "MIGRATION_LINK_TIMEOUT": "3",
            "PYTHONUNBUFFERED": "1",
            "FRONTEND_DIST": str(FRONTEND_DIST),
        })
        py = BACKEND_DIR / ".venv" / "bin" / "python"
        self.python = str(py) if py.exists() else sys.executable
        self.proc: subprocess.Popen[bytes] | None = None
        self.log_fp = None

    def start(self) -> None:
        self.log_fp = self.log_path.open("wb")
        self.proc = subprocess.Popen(
            [self.python, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(BACKEND_DIR), env=self.env,
            stdout=self.log_fp, stderr=subprocess.STDOUT,
            preexec_fn=os.setsid if os.name == "posix" else None,
        )
        print(f"  · 启动 {self.name} 实例 pid={self.proc.pid} :{self.port} 日志 {self.log_path}")

    def stop(self) -> None:
        if self.proc is None:
            return
        try:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            self.proc.terminate()
        try:
            self.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                self.proc.kill()
            self.proc.wait(timeout=5)
        if self.log_fp:
            self.log_fp.close()


def backup_database(source: Path, target: Path) -> None:
    """在线 SQLite 备份：新实例的预复制快照。"""
    with sqlite3.connect(str(source), timeout=10) as src, sqlite3.connect(str(target)) as dst:
        src.backup(dst)
    print(f"  · 预复制 {source.name} -> {target.name}（旧实例收样存量快照）")


# ---------------- 场景步骤 ----------------

def step_stock(board: CheckBoard, old: Instance, new: Instance) -> None:
    print("\n[步骤 1] 迁移前已完成签收的存量事实（旧页面刷新等价查询）")
    status, data = http_call("GET", old.base, "/api/sample_dispatch",
                             query={"size": "200"})
    rows = (data or {}).get("items", []) if isinstance(data, dict) else []
    by_sample = {row.get("样品编号"): row for row in rows}
    for sample, unit, receipt_no, signed in [
        ("SP-2026-0001", "省环境监测中心站", "RCV-SP-2026-0001", "2026-04-03 14:05:00"),
        ("SP-2026-0002", "省环境监测中心站", "RCV-SP-2026-0002", "2026-04-04 15:20:00"),
        ("SP-2026-0004", "省环境监测中心站", "RCV-SP-2026-0004", "2026-06-17 10:30:00"),
    ]:
        row = by_sample.get(sample) or {}
        board.require(
            f"STOCK-OLD-{sample}", f"旧实例刷新后可查 {sample} 签收事实",
            status == 200 and row.get("status") == "已接收"
            and row.get("接收实验室") == unit
            and row.get("回执编号") == receipt_no
            and row.get("签收时间") == signed
            and bool(str(row.get("处理历史") or "")),
            f"row={ {k: row.get(k) for k in ('status','接收实验室','回执编号','签收时间')} }",
        )

    status, data = http_call("GET", old.base, "/api/migration/receipts",
                             query={"key": "SP-2026-0001"})
    receipts = (data or {}).get("items", [])
    r1 = receipts[0] if receipts else {}
    board.require(
        "STOCK-LEDGER-0001", "切换联台账保留回执/接收单位/历史时间/处理时间线",
        status == 200 and r1.get("receipt_no") == "RCV-SP-2026-0001"
        and r1.get("receive_unit") == "省环境监测中心站"
        and r1.get("signed_at") == "2026-04-03 14:05:00"
        and len(r1.get("history") or []) == 3,
        f"history={len(r1.get('history') or [])}",
    )

    # 新实例预复制后持有同一份存量
    status, data = http_call("GET", new.base, "/api/migration/receipts",
                             query={"key": "SP-2026-0002"})
    receipts = (data or {}).get("items", [])
    board.require(
        "STOCK-COPY-0002", "新实例预复制数据包含迁移前签收",
        status == 200 and bool(receipts) and receipts[0].get("receipt_no") == "RCV-SP-2026-0002",
    )

    # 旧版跨模块链路查询（旧页面“按样品编号查链路”使用的接口）
    status, data = http_call("GET", old.base, "/api/cross-link/by-sample-number",
                             query={"sample_number": "SP-2026-0001"})
    dispatches = ((data or {}).get("chains") or {}).get("sample_dispatch") or []
    board.require(
        "STOCK-CROSSLINK", "旧入口跨模块链路仍返回带回执的签收事实",
        status == 200 and any(d.get("回执编号") == "RCV-SP-2026-0001" for d in dispatches),
    )


def fire_held_submission(old: Instance, payload: dict[str, Any], result_q: "queue.Queue[tuple[str, Any]]") -> None:
    try:
        status, data = http_call("POST", old.base, "/api/migration/receipts",
                                 body=payload, timeout=4)
        result_q.put(("response", (status, data)))
    except Exception as exc:  # noqa: BLE001  预期超时/连接中断都算“回包丢失”
        result_q.put(("lost", f"{type(exc).__name__}: {exc}"))


def step_sp0003(board: CheckBoard, old: Instance, new: Instance) -> dict[str, Any]:
    print("\n[步骤 2] SP-2026-0003 横跨切换：旧实例受理但暂扣应答，新入口按原号重试")
    key = "SP-2026-0003"
    payload = {
        "key": key,
        "request_no": "SND-ORIG-SP-2026-0003",
        "sample_number": key,
        "sample_point": "SAMP-002-A",
        "sample_type": "表层土壤",
        "receive_unit": "中科院土壤研究所",
        "submitted_at": "2026-12-06 10:00:00",
        "operator": "采样员-李芳华（旧版页面）",
    }

    status, data = http_call("GET", old.base, "/api/migration/link/resolve", query={"key": key})
    board.require("SP0003-PRE-PENDING", "切换前 SP-2026-0003 尚无有效签收（运输中）",
                  status == 200 and data.get("verdict") == "pending",
                  f"verdict={data.get('verdict') if isinstance(data, dict) else data}")

    status, data = http_call("POST", old.base, "/api/migration/sim/hold",
                             body={"key": key, "wait_seconds": 25})
    board.require("SP0003-ARM", "旧实例演练暂扣已武装", status == 200 and bool(data.get("ok")))

    result_q: queue.Queue[tuple[str, Any]] = queue.Queue()
    thread = threading.Thread(target=fire_held_submission, args=(old, payload, result_q), daemon=True)
    thread.start()

    # 不等回包，直接轮询旧实例台账：受理必须在回包丢失前已经落库
    accepted = None
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        _, resolved = http_call("GET", old.base, "/api/migration/link/resolve", query={"key": key}, timeout=3)
        eff = (resolved or {}).get("effective")
        if eff and eff.get("receipt_no") == "RCV-SP-2026-0003":
            accepted = resolved
            break
        time.sleep(0.3)
    board.require(
        "SP0003-OLD-ACCEPTED", "旧实例在回包丢失前已正式受理并落库唯一回执",
        accepted is not None and accepted.get("effective", {}).get("issued_instance") == "old"
        and accepted.get("conflict") is False,
        f"effective={ (accepted or {}).get('effective') }",
    )

    thread.join(timeout=8)
    kind, outcome = result_q.get_nowait() if not result_q.empty() else ("none", None)
    board.require(
        "SP0003-REPLY-LOST", "旧页首次访问未拿到成功应答（客户端超时=回包丢失）",
        kind == "lost", f"outcome={outcome if kind == 'lost' else outcome}",
    )

    # 解除暂扣，让旧实例里挂起的请求收尾
    http_call("POST", old.base, "/api/migration/sim/release", query={"key": key}, timeout=5)
    time.sleep(0.5)

    # 新实例收到原申请的重试（同一个原编号、同一份载荷）
    status, data = http_call("POST", new.base, "/api/migration/receipts", body=payload, timeout=10)
    retry_receipt = (data or {}).get("receipt") or {}
    retry_issued = (data or {}).get("issued")
    retry_dedup = (data or {}).get("deduplicated")
    retry_continued = (data or {}).get("continued")
    board.require(
        "SP0003-NEW-RETRY-NO-DUP", "新入口按原号重试不签发第二条收样，返回同一回执",
        status == 200 and bool((data or {}).get("ok"))
        and retry_receipt.get("receipt_no") == "RCV-SP-2026-0003"
        and retry_issued is False
        and (retry_dedup is True or retry_continued is True)
        and (data or {}).get("effective_instance") == "old",
        f"status={status} issued={retry_issued} dedup={retry_dedup} continued={retry_continued}",
    )

    for label, inst in [("旧实例", old), ("新入口", new)]:
        _, resolved = http_call("GET", inst.base, "/api/migration/link/resolve", query={"key": key})
        board.require(
            f"SP0003-RESOLVE-{inst.name}", f"{label}按原号查询裁决为同一张有效回执",
            resolved.get("verdict") == "accepted"
            and resolved.get("distinct_receipt_numbers") == ["RCV-SP-2026-0003"]
            and resolved.get("conflict") is False,
            f"numbers={resolved.get('distinct_receipt_numbers')}",
        )

    # 存储层交叉核对：两个库各只有一条该原号回执，回执号一致
    old_rows = sqlite_query(OLD_DB,
                           "SELECT receipt_no, canonical_key, origin FROM migration_receipts WHERE canonical_key=?", (key,))
    new_rows = sqlite_query(NEW_DB,
                            "SELECT receipt_no, canonical_key, origin FROM migration_receipts WHERE canonical_key=?", (key,))
    board.require("SP0003-DB-OLD-ONE", "旧库 SP-2026-0003 仅一条回执",
                  len(old_rows) == 1 and old_rows[0]["receipt_no"] == "RCV-SP-2026-0003",
                  json.dumps(old_rows, ensure_ascii=False))
    board.require("SP0003-DB-NEW-ONE", "新库 SP-2026-0003 仅一条回执（复制/接续）",
                  len(new_rows) == 1 and new_rows[0]["receipt_no"] == "RCV-SP-2026-0003",
                  json.dumps(new_rows, ensure_ascii=False))

    # 切换联对照：新入口的 cross-check 能同时看到两端实际收样记录
    _, cross = http_call("GET", new.base, "/api/migration/cross-check", query={"key": key})
    local_dispatch = ((cross or {}).get("local_business") or {}).get("sample_dispatch") or []
    peer_dispatch = ((cross or {}).get("peer_business") or {}).get("sample_dispatch") or []
    board.require(
        "SP0003-CROSSCHECK", "检测结果侧经切换联对照到旧实例与新入口的实际收样记录",
        any(d.get("回执编号") == "RCV-SP-2026-0003" for d in local_dispatch)
        and any(d.get("回执编号") == "RCV-SP-2026-0003" for d in peer_dispatch),
        f"local={len(local_dispatch)} peer={len(peer_dispatch)}",
    )
    return payload


def step_new_issued_rollback_visibility(board: CheckBoard, old: Instance, new: Instance) -> None:
    print("\n[步骤 2b] 对称方向：新入口签发的受理，切回旧入口后仍查得到、可接续开检")
    key = "SP-2026-0006"
    payload = {
        "key": key,
        "sample_number": key,
        "sample_point": "SAMP-006-A",
        "sample_type": "表层土壤",
        "receive_unit": "华东检测实验室（新入口切换联）",
        "operator": "采样员-新页面",
    }
    _, pre_old = http_call("GET", old.base, "/api/migration/link/resolve", query={"key": key})
    board.require("NEWISSUE-PRE-PENDING", f"{key} 迁移期开始前两端均无回执",
                  (pre_old or {}).get("verdict") == "pending")

    status, data = http_call("POST", new.base, "/api/migration/receipts", body=payload, timeout=10)
    board.require(
        "NEWISSUE-BY-NEW", "迁移期由新入口正式签发该原号的唯一回执",
        status == 200 and (data or {}).get("issued") is True
        and (data or {}).get("receipt_no") == "RCV-SP-2026-0006"
        and (data or {}).get("effective_instance") == "new",
        f"status={status} data={json.dumps(data, ensure_ascii=False)[:200]}",
    )

    # 回滚目标是旧入口：旧实例经切换联（复制台账 + 实时聚合）必须查得到新版那次受理
    _, old_resolved = http_call("GET", old.base, "/api/migration/link/resolve", query={"key": key})
    board.require(
        "NEWISSUE-VISIBLE-OLD", "旧入口回滚后仍查得到新版已生效的那次受理",
        (old_resolved or {}).get("verdict") == "accepted"
        and old_resolved.get("distinct_receipt_numbers") == ["RCV-SP-2026-0006"]
        and (old_resolved.get("effective") or {}).get("issued_instance") == "new"
        and old_resolved.get("conflict") is False,
        f"numbers={old_resolved.get('distinct_receipt_numbers')} issuer="
        f"{(old_resolved.get('effective') or {}).get('issued_instance')}",
    )

    # 检测员切回旧入口后，凭这张“新版签发的原回执”开检
    status, open_old = http_call(
        "POST", old.base, "/api/migration/detect/start",
        body={"sample_number": key, "detect_item": "镉", "operator": "检测员-切回后"}, timeout=10)
    board.require(
        "NEWISSUE-OPEN-AT-OLD", "旧入口凭新版回执开检，得到唯一开检号",
        status == 200 and ((open_old or {}).get("opening") or {}).get("opening_no") == "OPN-RCV-SP-2026-0006",
        f"status={status} detail={(open_old or {}).get('detail')}",
    )

    # 再回到新入口开检：必须命中同一开检号，不能因两个实例的应答分别开检
    status, open_new = http_call(
        "POST", new.base, "/api/migration/detect/start",
        body={"sample_number": key, "detect_item": "镉"}, timeout=10)
    board.require(
        "NEWISSUE-OPEN-DEDUPE-NEW", "新入口对同一回执重复开检返回同一开检号",
        status == 200 and ((open_new or {}).get("opening") or {}).get("opening_no") == "OPN-RCV-SP-2026-0006"
        and (open_new or {}).get("replayed") is True,
        f"status={status}",
    )

    old_r = sqlite_query(OLD_DB, "SELECT COUNT(*) AS n FROM migration_receipts WHERE canonical_key=?", (key,))
    new_r = sqlite_query(NEW_DB, "SELECT COUNT(*) AS n FROM migration_receipts WHERE canonical_key=?", (key,))
    old_o = sqlite_query(OLD_DB, "SELECT COUNT(*) AS n FROM migration_openings WHERE receipt_no=?",
                         ("RCV-SP-2026-0006",))
    new_o = sqlite_query(NEW_DB, "SELECT COUNT(*) AS n FROM migration_openings WHERE receipt_no=?",
                         ("RCV-SP-2026-0006",))
    board.require(
        "NEWISSUE-COUNTS", "该对称场景两端各一份回执/开检复制，全局唯一",
        old_r[0]["n"] == 1 and new_r[0]["n"] == 1 and old_o[0]["n"] == 1 and new_o[0]["n"] == 1,
        f"receipts old/new={old_r[0]['n']}/{new_r[0]['n']} openings={old_o[0]['n']}/{new_o[0]['n']}",
    )


def step_open_detect(board: CheckBoard, old: Instance, new: Instance) -> None:
    print("\n[步骤 3] 实际开检只认可一次有效签收（新入口开检 → 切回旧入口再开检）")
    key = "SP-2026-0003"

    status, data = http_call("POST", new.base, "/api/migration/detect/start",
                             body={"sample_number": key, "detect_item": "总镍", "operator": "检测员-周工"},
                             timeout=10)
    opening = (data or {}).get("opening") or {}
    board.require(
        "OPEN-NEW-FIRST", "检测员从原回执在新入口开检成功",
        status == 200 and (data or {}).get("ok") is True
        and opening.get("opening_no") == "OPN-RCV-SP-2026-0003"
        and opening.get("receipt_no") == "RCV-SP-2026-0003",
        f"opening={opening.get('opening_no')}",
    )

    status, data2 = http_call("POST", new.base, "/api/migration/detect/start",
                              body={"sample_number": key, "detect_item": "总镍"}, timeout=10)
    board.require(
        "OPEN-NEW-REPEAT", "新入口重复开检返回同一开检号（幂等）",
        status == 200 and (data2 or {}).get("replayed") is True
        and ((data2 or {}).get("opening") or {}).get("opening_no") == "OPN-RCV-SP-2026-0003",
    )

    # —— 模拟一次切回：当前有效入口变回旧实例 ——
    print("  · 模拟切回旧入口：后续查询/开检均指向旧实例")
    _, resolved_old = http_call("GET", old.base, "/api/migration/link/resolve", query={"key": key})
    board.require(
        "ROLLBACK-RESOLVE", "旧入口回滚后仍查得到那次生效受理（含新端开检复制）",
        resolved_old.get("verdict") == "accepted"
        and resolved_old.get("effective", {}).get("receipt_no") == "RCV-SP-2026-0003"
        and "OPN-RCV-SP-2026-0003" in resolved_old.get("distinct_opening_numbers", []),
        f"openings={resolved_old.get('distinct_opening_numbers')}",
    )

    status, data_old = http_call("POST", old.base, "/api/migration/detect/start",
                                 body={"sample_number": key, "detect_item": "总镍", "operator": "检测员-周工"},
                                 timeout=10)
    board.require(
        "OPEN-OLD-AFTER-ROLLBACK", "切回旧入口后凭同一原回执开检不产生第二条",
        status == 200 and ((data_old or {}).get("opening") or {}).get("opening_no") == "OPN-RCV-SP-2026-0003",
        f"flags=replayed={ (data_old or {}).get('replayed') } continued={ (data_old or {}).get('continued') }",
    )

    old_open = sqlite_query(OLD_DB, "SELECT opening_no FROM migration_openings WHERE receipt_no=?",
                            ("RCV-SP-2026-0003",))
    new_open = sqlite_query(NEW_DB, "SELECT opening_no FROM migration_openings WHERE receipt_no=?",
                            ("RCV-SP-2026-0003",))
    board.require("OPEN-DB-OLD", "旧库该回执仅一条开检记录",
                  len(old_open) == 1 and old_open[0]["opening_no"] == "OPN-RCV-SP-2026-0003",
                  json.dumps(old_open, ensure_ascii=False))
    board.require("OPEN-DB-NEW", "新库该回执仅一条开检记录",
                  len(new_open) == 1 and new_open[0]["opening_no"] == "OPN-RCV-SP-2026-0003",
                  json.dumps(new_open, ensure_ascii=False))

    _, detects = http_call("GET", old.base, "/api/detect_result", query={"size": "200"})
    nickel = [d for d in detects.get("items", []) if d.get("样品编号") == key and d.get("检测项目") == "总镍"]
    board.require("OPEN-PROJECT-DETECT", "检测结果模块中 SP-2026-0003/总镍 已处于检测中并挂接回执",
                  bool(nickel) and nickel[0].get("status") == "检测中"
                  and nickel[0].get("开检回执编号") == "RCV-SP-2026-0003",
                  json.dumps([{k: d.get(k) for k in ('status', '开检回执编号')} for d in nickel], ensure_ascii=False))


def step_second_pending(board: CheckBoard, old: Instance, new: Instance) -> None:
    print("\n[步骤 4] 切回后另一条尚未受理的申请 SP-2026-0005 在当前有效入口（旧）继续")
    key = "SP-2026-0005"
    payload = {
        "key": key,
        "sample_number": key,
        "sample_point": "SAMP-003-A",
        "sample_type": "表层土壤",
        "receive_unit": "市环境监测站",
        "operator": "采样员-王建国",
    }
    _, resolved_old = http_call("GET", old.base, "/api/migration/link/resolve", query={"key": key})
    _, resolved_new = http_call("GET", new.base, "/api/migration/link/resolve", query={"key": key})
    board.require("SP0005-PENDING-BOTH", "SP-2026-0005 在两端均无有效签收",
                  resolved_old.get("verdict") == "pending" and resolved_new.get("verdict") == "pending")

    status, data = http_call("POST", old.base, "/api/migration/receipts", body=payload, timeout=10)
    board.require("SP0005-OLD-ACCEPT", "当前有效入口（旧）受理 SP-2026-0005 并签发唯一回执",
                  status == 200 and (data or {}).get("issued") is True
                  and (data or {}).get("receipt_no") == "RCV-SP-2026-0005"
                  and (data or {}).get("effective_instance") == "old",
                  (data or {}).get("message", ""))

    status, data_retry_old = http_call("POST", old.base, "/api/migration/receipts", body=payload, timeout=10)
    board.require("SP0005-OLD-RETRY", "旧入口原号重试幂等",
                  status == 200 and (data_retry_old or {}).get("deduplicated") is True
                  and (data_retry_old or {}).get("receipt_no") == "RCV-SP-2026-0005")

    status, data_new = http_call("POST", new.base, "/api/migration/receipts", body=payload, timeout=10)
    board.require("SP0005-NEW-STALE-RETRY", "新版入口（非当前有效入口）重试只接续不新开",
                  status == 200 and (data_new or {}).get("issued") is False
                  and (data_new or {}).get("receipt_no") == "RCV-SP-2026-0005")

    status, data_open = http_call("POST", old.base, "/api/migration/detect/start",
                                  body={"sample_number": key, "detect_item": "pH", "operator": "检测员"},
                                  timeout=10)
    board.require("SP0005-OPEN", "SP-2026-0005 凭新回执在旧入口开检（无报告行则补建）",
                  status == 200 and (data_open or {}).get("opening", {}).get("opening_no") == "OPN-RCV-SP-2026-0005"
                  and (data_open or {}).get("detect_projection", {}).get("created_row") is True)

    old_rows = sqlite_query(OLD_DB, "SELECT COUNT(*) AS n FROM migration_receipts WHERE canonical_key=?", (key,))
    new_rows = sqlite_query(NEW_DB, "SELECT COUNT(*) AS n FROM migration_receipts WHERE canonical_key=?", (key,))
    old_op = sqlite_query(OLD_DB, "SELECT COUNT(*) AS n FROM migration_openings WHERE receipt_no=?",
                          ("RCV-SP-2026-0005",))
    new_op = sqlite_query(NEW_DB, "SELECT COUNT(*) AS n FROM migration_openings WHERE receipt_no=?",
                          ("RCV-SP-2026-0005",))
    board.require("SP0005-COUNTS", "SP-2026-0005 两端各一条回执/开检复制，全局唯一",
                  old_rows[0]["n"] == 1 and new_rows[0]["n"] == 1
                  and old_op[0]["n"] == 1 and new_op[0]["n"] == 1)


def step_conflict_guard(board: CheckBoard, old: Instance, new: Instance) -> None:
    print("\n[步骤 5] 注入跨实例重复签收冲突，验证开检裁决拒绝两处应答")
    key = "SP-2026-0099"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rogue_old = {
        "receipt_no": "RCV-CONFLICT-OLD", "canonical_key": key, "request_no": None,
        "sample_number": key, "receive_unit": "冲突实验室A", "signed_at": now,
        "issued_instance": "old-rogue", "history": [],
    }
    rogue_new = dict(rogue_old, receipt_no="RCV-CONFLICT-NEW", receive_unit="冲突实验室B",
                     issued_instance="new-rogue")
    for db, receipt, origin in [(OLD_DB, rogue_old, "issued"), (NEW_DB, rogue_new, "issued")]:
        sqlite_execute(
            db,
            "INSERT INTO migration_receipts "
            "(receipt_no, canonical_key, request_no, sample_number, receive_unit, signed_at, "
            " issued_instance, origin, payload, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (receipt["receipt_no"], key, None, key, receipt["receive_unit"], now,
             receipt["issued_instance"], origin, json.dumps(receipt, ensure_ascii=False), now, now),
        )

    _, resolved = http_call("GET", new.base, "/api/migration/link/resolve", query={"key": key})
    board.require("CONFLICT-RESOLVE", "切换联识别出两个不同回执并标记 conflict",
                  resolved.get("conflict") is True
                  and set(resolved.get("distinct_receipt_numbers", [])) == {"RCV-CONFLICT-OLD", "RCV-CONFLICT-NEW"},
                  json.dumps(resolved.get("distinct_receipt_numbers"), ensure_ascii=False))

    status, data = http_call("POST", new.base, "/api/migration/detect/start",
                             body={"sample_number": key}, timeout=10)
    detail_new = str((data or {}).get("detail", ""))
    board.require("CONFLICT-DETECT-NEW-409", "新入口对冲突签收拒绝开检（409）",
                  status == 409 and "不唯一" in detail_new and "禁止开检" in detail_new,
                  f"status={status} detail={detail_new}")

    status, data = http_call("POST", old.base, "/api/migration/detect/start",
                             body={"sample_number": key}, timeout=10)
    detail_old = str((data or {}).get("detail", ""))
    board.require("CONFLICT-DETECT-OLD-409", "旧入口同样拒绝凭冲突应答开检（409）",
                  status == 409 and "不唯一" in detail_old and "禁止开检" in detail_old,
                  f"status={status} detail={detail_old}")


def step_same_origin(board: CheckBoard, new: Instance) -> None:
    print("\n[步骤 6] 新入口同源性：一个 origin 同时提供页面与 /api")
    if not FRONTEND_DIST.is_dir():
        board.check("ORIGIN-DIST", f"前端构建产物存在（{FRONTEND_DIST}）", False,
                    "请先执行 npm run build 或 make drill")
        return
    status, html = http_call("GET", new.base, "/", timeout=10)
    html_text = html if isinstance(html, str) else ""
    board.require("ORIGIN-INDEX", "同源入口 GET / 返回前端 index.html",
                  status == 200 and 'id="app"' in html_text and "/assets/" in html_text,
                  f"status={status}")

    status, spa = http_call("GET", new.base, "/migration", timeout=10)
    spa_text = spa if isinstance(spa, str) else ""
    board.require("ORIGIN-SPA", "history 路由 /migration 同源回退到 index.html",
                  status == 200 and 'id="app"' in spa_text)

    asset = None
    for token in html_text.split('"'):
        if token.startswith("/assets/") and token.endswith(".js"):
            asset = token
            break
    if asset:
        status, _ = http_call("GET", new.base, asset, timeout=10)
        board.require("ORIGIN-ASSET", f"同源静态资源 {asset} 可访问", status == 200)
    else:
        board.check("ORIGIN-ASSET", "index.html 中找到 /assets/*.js", False, "未找到资源引用")

    status, health = http_call("GET", new.base, "/api/health", timeout=5)
    board.require("ORIGIN-API", "同一 origin 下 /api/health 正常",
                  status == 200 and bool((health or {}).get("ok")))


# ---------------- 主流程 ----------------

def main() -> int:
    DRILL_DIR.mkdir(parents=True, exist_ok=True)
    # 干净复现：删除上一次演练的库与日志
    for pattern in ("old.sqlite3*", "new.sqlite3*", "old.log", "new.log"):
        for path in DRILL_DIR.glob(pattern):
            try:
                path.unlink()
            except IsADirectoryError:
                shutil.rmtree(path)

    old_port = OLD_PORT or free_port()
    new_port = NEW_PORT or free_port()
    board = CheckBoard()
    old = Instance("old", old_port, OLD_DB, "old", new_port, "new", DRILL_DIR / "old.log")
    new = Instance("new", new_port, NEW_DB, "new", old_port, "old", DRILL_DIR / "new.log")
    started: list[Instance] = []
    report: dict[str, Any] = {"started_at": datetime.now().isoformat(timespec="seconds"),
                              "ports": {"old": old_port, "new": new_port}, "checks": []}
    try:
        print("=" * 78)
        print("实验室切换联双实例迁移演练")
        print(f"  旧实例: {old.base}  db={OLD_DB}")
        print(f"  新入口: {new.base}  db={NEW_DB}（预复制自旧库）")
        print("=" * 78)

        old.start()
        started.append(old)
        if not wait_health(old.base, "旧实例", board):
            return _finish(board, report, fatal="旧实例启动失败，见 old.log")
        backup_database(OLD_DB, NEW_DB)

        new.start()
        started.append(new)
        if not wait_health(new.base, "新入口", board):
            return _finish(board, report, fatal="新实例启动失败，见 new.log")

        board.require("LINK-OLD-PEER", "旧实例切换联发现新入口",
                      wait_peer_link(old.base, "new", "旧实例"))
        board.require("LINK-NEW-PEER", "新入口切换联发现旧实例",
                      wait_peer_link(new.base, "old", "新入口"))

        step_stock(board, old, new)
        step_sp0003(board, old, new)
        step_new_issued_rollback_visibility(board, old, new)
        step_open_detect(board, old, new)
        step_second_pending(board, old, new)
        step_conflict_guard(board, old, new)
        step_same_origin(board, new)

    except Exception as exc:  # noqa: BLE001
        board.check("DRILL-EXCEPTION", "演练过程未抛出未处理异常", False, repr(exc))
        import traceback
        traceback.print_exc()
    finally:
        for inst in reversed(started):
            inst.stop()
        report["checks"] = board.checks
        report["passed"] = board.passed
        report["failed"] = board.failed
        report["finished_at"] = datetime.now().isoformat(timespec="seconds")
        (DRILL_DIR / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return _finish(board, report)


def _finish(board: CheckBoard, report: dict[str, Any], fatal: str | None = None) -> int:
    print("\n" + "=" * 78)
    if fatal:
        print(f"演练中止：{fatal}")
    print(f"结果：{board.passed} 通过 / {board.failed} 失败")
    print(f"报告：{DRILL_DIR / 'report.json'}")
    print("=" * 78)
    return 1 if board.failed or fatal else 0


if __name__ == "__main__":
    sys.exit(main())
