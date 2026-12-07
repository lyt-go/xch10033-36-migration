"""切换联台账：收样回执、开检记录与演练暂扣状态的持久化。

台账与通用模块仓库共用 ``WORKBENCH_DB`` 指向的 SQLite 文件（不同表），
因此“新实例切换前预复制”只需复制整个数据库文件，存量签收事实随之复制。

核心唯一性约束把迁移不变量落在存储层：

* ``migration_receipts.canonical_key`` 唯一 —— 同一个原送样编号在本实例
  只能有一条有效回执；跨实例的重复回执由服务层 + 切换联解析识别为冲突。
* ``migration_openings.receipt_no`` 唯一 —— 一笔有效回执只能开检一次。
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from app.migration.config import config


class MigrationError(Exception):
    """业务不变量被破坏时抛出，路由层映射为对应 HTTP 状态。"""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


# ========== 迁移前已完成的签收存量（旧实例已有，预复制后新实例同样持有） ==========

PRE_MIGRATION_RECEIPTS: list[dict[str, Any]] = [
    {
        "receipt_no": "RCV-SP-2026-0001",
        "canonical_key": "SP-2026-0001",
        "request_no": "SND-2026-0403-0001",
        "sample_number": "SP-2026-0001",
        "sample_point": "SAMP-001-A",
        "sample_type": "表层土壤",
        "receive_unit": "省环境监测中心站",
        "submitted_at": "2026-04-03 08:40:00",
        "signed_at": "2026-04-03 14:05:00",
        "issued_instance": "pre-migration",
        "history": [
            {"time": "2026-04-01 09:20:00", "event": "采样完成", "detail": "点位 SAMP-001-A，采样人张明远"},
            {"time": "2026-04-03 08:40:00", "event": "送样交接", "detail": "冷链运输，样品编号 SP-2026-0001"},
            {"time": "2026-04-03 14:05:00", "event": "实验室签收", "detail": "省环境监测中心站正式签收，回执 RCV-SP-2026-0001"},
        ],
        "note": "迁移前已完成签收，旧页面刷新后仍可按原号查验",
    },
    {
        "receipt_no": "RCV-SP-2026-0002",
        "canonical_key": "SP-2026-0002",
        "request_no": "SND-2026-0404-0002",
        "sample_number": "SP-2026-0002",
        "sample_point": "SAMP-001-B",
        "sample_type": "中层土壤",
        "receive_unit": "省环境监测中心站",
        "submitted_at": "2026-04-04 09:00:00",
        "signed_at": "2026-04-04 15:20:00",
        "issued_instance": "pre-migration",
        "history": [
            {"time": "2026-04-02 10:10:00", "event": "采样完成", "detail": "点位 SAMP-001-B，采样人张明远"},
            {"time": "2026-04-04 09:00:00", "event": "送样交接", "detail": "深土层样品专项冷链"},
            {"time": "2026-04-04 15:20:00", "event": "实验室签收", "detail": "省环境监测中心站正式签收，回执 RCV-SP-2026-0002"},
        ],
        "note": "迁移前已完成签收",
    },
    {
        "receipt_no": "RCV-SP-2026-0004",
        "canonical_key": "SP-2026-0004",
        "request_no": "SND-2026-0617-0004",
        "sample_number": "SP-2026-0004",
        "sample_point": "SAMP-004-A",
        "sample_type": "土壤+底泥混合样",
        "receive_unit": "省环境监测中心站",
        "submitted_at": "2026-06-17 08:20:00",
        "signed_at": "2026-06-17 10:30:00",
        "issued_instance": "pre-migration",
        "history": [
            {"time": "2026-06-15 11:00:00", "event": "采样完成", "detail": "点位 SAMP-004-A，采样人陈志强"},
            {"time": "2026-06-17 08:20:00", "event": "送样交接", "detail": "包装破损已记录，样品仍可检测"},
            {"time": "2026-06-17 10:30:00", "event": "实验室签收", "detail": "省环境监测中心站正式签收，回执 RCV-SP-2026-0004"},
        ],
        "note": "包装破损异常流转，但签收事实完整保留",
    },
]


class MigrationLedger:
    def __init__(self) -> None:
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS migration_receipts (
                    receipt_no      TEXT PRIMARY KEY,
                    canonical_key   TEXT NOT NULL UNIQUE,
                    request_no      TEXT,
                    sample_number   TEXT NOT NULL,
                    receive_unit    TEXT NOT NULL,
                    signed_at       TEXT NOT NULL,
                    issued_instance TEXT NOT NULL,
                    origin          TEXT NOT NULL,
                    payload         TEXT NOT NULL,
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_migration_receipt_sample
                    ON migration_receipts(sample_number);
                CREATE TABLE IF NOT EXISTS migration_openings (
                    opening_no      TEXT PRIMARY KEY,
                    receipt_no      TEXT NOT NULL UNIQUE,
                    canonical_key   TEXT NOT NULL,
                    sample_number   TEXT NOT NULL,
                    detect_item     TEXT,
                    operator        TEXT,
                    opened_by_instance TEXT NOT NULL,
                    origin          TEXT NOT NULL,
                    opened_at       TEXT NOT NULL,
                    payload         TEXT NOT NULL,
                    created_at      TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_migration_opening_key
                    ON migration_openings(canonical_key);
                CREATE TABLE IF NOT EXISTS migration_sim_hold (
                    canonical_key TEXT PRIMARY KEY,
                    wait_seconds  REAL NOT NULL,
                    armed_at      TEXT NOT NULL
                );
                """
            )
            now = datetime.now().isoformat(timespec="seconds")
            for receipt in PRE_MIGRATION_RECEIPTS:
                db.execute(
                    "INSERT OR IGNORE INTO migration_receipts "
                    "(receipt_no, canonical_key, request_no, sample_number, receive_unit, "
                    " signed_at, issued_instance, origin, payload, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        receipt["receipt_no"], receipt["canonical_key"], receipt.get("request_no"),
                        receipt["sample_number"], receipt["receive_unit"], receipt["signed_at"],
                        receipt["issued_instance"], "seed",
                        json.dumps(receipt, ensure_ascii=False), now, now,
                    ),
                )
        self._backfill_dispatch_facts()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # ---------- 回执 ----------

    @staticmethod
    def _row_to_receipt(row: sqlite3.Row) -> dict[str, Any]:
        receipt = json.loads(row["payload"])
        receipt["row_origin"] = row["origin"]
        return receipt

    def find_receipt(self, key: str) -> dict[str, Any] | None:
        needle = key.strip()
        with self.connect() as db:
            row = db.execute(
                """
                SELECT * FROM migration_receipts
                WHERE LOWER(canonical_key) = LOWER(?)
                   OR LOWER(sample_number) = LOWER(?)
                   OR LOWER(COALESCE(request_no, '')) = LOWER(?)
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (needle, needle, needle),
            ).fetchone()
        return self._row_to_receipt(row) if row else None

    def list_receipts(self, key: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as db:
            if key:
                needle = key.strip()
                rows = db.execute(
                    """
                    SELECT * FROM migration_receipts
                    WHERE LOWER(canonical_key) = LOWER(?)
                       OR LOWER(sample_number) = LOWER(?)
                       OR LOWER(COALESCE(request_no, '')) = LOWER(?)
                    ORDER BY created_at ASC
                    """,
                    (needle, needle, needle),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM migration_receipts ORDER BY created_at ASC"
                ).fetchall()
        return [self._row_to_receipt(row) for row in rows]

    def insert_receipt(self, receipt: dict[str, Any], origin: str = "issued") -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as db:
            try:
                db.execute(
                    "INSERT INTO migration_receipts "
                    "(receipt_no, canonical_key, request_no, sample_number, receive_unit, "
                    " signed_at, issued_instance, origin, payload, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        receipt["receipt_no"], receipt["canonical_key"], receipt.get("request_no"),
                        receipt["sample_number"], receipt["receive_unit"], receipt["signed_at"],
                        receipt["issued_instance"], origin,
                        json.dumps(receipt, ensure_ascii=False), now, now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                existing = self.find_receipt(receipt["canonical_key"])
                if existing and existing["receipt_no"] != receipt["receipt_no"]:
                    raise MigrationError(
                        409,
                        f"原编号 {receipt['canonical_key']} 已存在另一回执 "
                        f"{existing['receipt_no']}，禁止重复收样",
                    ) from exc
                raise

    def ingest_peer_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        """接收对端切换联复制的回执；同号幂等，同原号异号视为冲突。"""
        canonical = receipt.get("canonical_key") or receipt.get("sample_number") or ""
        existing = self.find_receipt(canonical)
        if existing:
            if existing["receipt_no"] != receipt.get("receipt_no"):
                raise MigrationError(
                    409,
                    f"切换联冲突：原编号 {canonical} 在本实例为 {existing['receipt_no']}，"
                    f"对端为 {receipt.get('receipt_no')}，不能分别签收",
                )
            return existing
        self.insert_receipt(receipt, origin="replicated")
        return self.find_receipt(canonical) or receipt

    # ---------- 开检记录 ----------

    @staticmethod
    def _row_to_opening(row: sqlite3.Row) -> dict[str, Any]:
        opening = json.loads(row["payload"])
        opening["row_origin"] = row["origin"]
        return opening

    def find_opening(self, receipt_no: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM migration_openings WHERE receipt_no = ? LIMIT 1",
                (receipt_no,),
            ).fetchone()
        return self._row_to_opening(row) if row else None

    def list_openings(self, key: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as db:
            if key:
                needle = key.strip()
                rows = db.execute(
                    """
                    SELECT * FROM migration_openings
                    WHERE LOWER(canonical_key) = LOWER(?)
                       OR LOWER(sample_number) = LOWER(?)
                       OR receipt_no IN (
                           SELECT receipt_no FROM migration_receipts
                           WHERE LOWER(canonical_key) = LOWER(?)
                              OR LOWER(sample_number) = LOWER(?)
                       )
                    ORDER BY opened_at ASC
                    """,
                    (needle, needle, needle, needle),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM migration_openings ORDER BY opened_at ASC"
                ).fetchall()
        return [self._row_to_opening(row) for row in rows]

    def insert_opening(self, opening: dict[str, Any]) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.connect() as db:
            try:
                db.execute(
                    "INSERT INTO migration_openings "
                    "(opening_no, receipt_no, canonical_key, sample_number, detect_item, "
                    " operator, opened_by_instance, origin, opened_at, payload, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        opening["opening_no"], opening["receipt_no"], opening["canonical_key"],
                        opening["sample_number"], opening.get("detect_item"), opening.get("operator"),
                        opening["opened_by_instance"], "issued", opening["opened_at"],
                        json.dumps(opening, ensure_ascii=False), now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                existing = self.find_opening(opening["receipt_no"])
                if existing:
                    return
                raise MigrationError(409, f"回执 {opening['receipt_no']} 已存在开检记录") from exc

    def ingest_peer_opening(self, opening: dict[str, Any]) -> dict[str, Any]:
        existing = self.find_opening(opening["receipt_no"])
        if existing:
            return existing
        self.insert_opening(opening)
        return self.find_opening(opening["receipt_no"]) or opening

    # ---------- 演练暂扣 ----------

    def arm_hold(self, key: str, wait_seconds: float) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO migration_sim_hold (canonical_key, wait_seconds, armed_at) "
                "VALUES (?,?,?) ON CONFLICT(canonical_key) DO UPDATE SET "
                "wait_seconds=excluded.wait_seconds, armed_at=excluded.armed_at",
                (key.strip(), max(0.1, wait_seconds), datetime.now().isoformat(timespec="seconds")),
            )

    def get_hold(self, key: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM migration_sim_hold WHERE canonical_key = ?", (key.strip(),)
            ).fetchone()
        return dict(row) if row else None

    def clear_hold(self, key: str | None = None) -> int:
        with self.connect() as db:
            if key:
                cur = db.execute("DELETE FROM migration_sim_hold WHERE canonical_key = ?", (key.strip(),))
            else:
                cur = db.execute("DELETE FROM migration_sim_hold")
            return cur.rowcount

    def hold_state(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM migration_sim_hold ORDER BY armed_at").fetchall()
        return [dict(row) for row in rows]

    # ---------- 存量事实回填到通用流转档案（旧页面通用接口也能查到回执事实） ----------

    def _backfill_dispatch_facts(self) -> None:
        try:
            from app.store import store

            with store.edit("sample_dispatch"):
                rows = store.rows("sample_dispatch")
                changed = False
                for row in rows:
                    sample = str(row.get("样品编号", ""))
                    seeded = next(
                        (item for item in PRE_MIGRATION_RECEIPTS if item["sample_number"] == sample),
                        None,
                    )
                    if seeded and not row.get("回执编号"):
                        row["回执编号"] = seeded["receipt_no"]
                        row["签收时间"] = seeded["signed_at"]
                        row["处理历史"] = "；".join(
                            f"{event['time']} {event['event']}：{event['detail']}"
                            for event in seeded["history"]
                        )
                        changed = True
                _ = changed
        except Exception:
            # 回填只是让旧版通用页面附带回执事实；台账本身已是事实来源。
            pass


ledger = MigrationLedger()
