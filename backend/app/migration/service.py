"""实验室切换联领域服务：跨旧实例 / 新入口的唯一签收与唯一开检裁决。

协议要点（对应迁移场景的不变量）：

1. 送样重试以“原编号”（优先 request_no，缺省用样品编号 SP-xxxx）为幂等键。
2. 受理顺序：先查本实例台账 → 再实时查对端切换联 → 都没有才在本实例正式签发。
   已受理的原请求无论换哪个入口、重试多少次，都只返回同一回执，不生成第二条收样。
3. 签发后把回执复制给对端（best-effort），并把回执事实投影到通用流转档案，
   使旧版通用页面刷新后仍能查到样品编号、接收单位、历史时间与回执。
4. 开检前聚合两端回执：没有有效签收拒绝开检；两端出现不同回执判定冲突并拒绝；
   一笔回执只有一个开检号，跨实例重复开检返回同一记录。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from app.migration import link
from app.migration.config import config
from app.migration.ledger import MigrationError, ledger
from app.store import store


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


class MigrationSwitchService:
    # ---------- 拓扑与状态 ----------

    def instance_info(self) -> dict[str, Any]:
        return {
            "instance_id": config.instance_id,
            "role": config.role,
            "base_url": config.base_url,
            "db": str(ledger.path),
            "sim_enabled": config.sim_enabled,
        }

    def switch_status(self, peer_status: dict[str, Any] | None) -> dict[str, Any]:
        receipts = ledger.list_receipts()
        openings = ledger.list_openings()
        if config.peer_url:
            if peer_status is None:
                peer_view: dict[str, Any] = {"url": config.peer_url, "reachable": False}
            else:
                peer_view = {
                    "url": config.peer_url,
                    "reachable": True,
                    "instance": peer_status.get("instance"),
                    "receipt_count": peer_status.get("counts", {}).get("receipts"),
                    "opening_count": peer_status.get("counts", {}).get("openings"),
                }
        else:
            peer_view = {"configured": False, "reachable": False}
        return {
            "mode": "same-origin",
            "migration": "sample_dispatch + detect_result",
            "retired_config": ["VITE_API_BASE 浏览器直连", "浏览器侧多地址切换"],
            "entry": "浏览器只访问同源 /api；旧页面经旧实例保留切换联",
            "instance": self.instance_info(),
            "peer": peer_view,
            "sim": {"enabled": config.sim_enabled, "armed": ledger.hold_state()},
            "counts": {"receipts": len(receipts), "openings": len(openings)},
        }

    # ---------- 按原号聚合裁决 ----------

    def resolve(self, key: str) -> dict[str, Any]:
        needle = (key or "").strip()
        if not needle:
            raise MigrationError(400, "必须提供原编号 / 样品编号")

        local_receipt = ledger.find_receipt(needle)
        local_receipts = [local_receipt] if local_receipt else []
        local_openings = ledger.list_openings(needle)

        peer_lookup = link.peer_ledger_lookup(needle) if config.peer_url else None
        peer_receipts = list((peer_lookup or {}).get("receipts") or [])
        peer_openings = list((peer_lookup or {}).get("openings") or [])

        all_receipts = local_receipts + peer_receipts
        receipt_numbers: list[str] = []
        for receipt in all_receipts:
            no = receipt.get("receipt_no")
            if no and no not in receipt_numbers:
                receipt_numbers.append(no)
        conflict = len(receipt_numbers) > 1
        effective = None if conflict else (all_receipts[0] if all_receipts else None)

        all_openings = local_openings + peer_openings
        opening_numbers: list[str] = []
        for opening in all_openings:
            no = opening.get("opening_no")
            if no and no not in opening_numbers:
                opening_numbers.append(no)

        return {
            "key": needle,
            "local": {
                "instance": self.instance_info(),
                "receipts": local_receipts,
                "openings": local_openings,
            },
            "peer": (
                None
                if peer_lookup is None
                else {
                    "reachable": True,
                    "instance": peer_lookup.get("instance"),
                    "receipts": peer_receipts,
                    "openings": peer_openings,
                }
            ),
            "effective": effective,
            "conflict": conflict,
            "distinct_receipt_numbers": receipt_numbers,
            "distinct_opening_numbers": opening_numbers,
            "verdict": (
                "conflict"
                if conflict
                else "accepted" if effective else "pending"
            ),
        }

    def ledger_lookup(self, key: str) -> dict[str, Any]:
        """供对端调用的本实例原始台账查询（不触发对端递归）。"""
        needle = (key or "").strip()
        return {
            "instance": self.instance_info(),
            "key": needle,
            "receipts": ledger.list_receipts(needle),
            "openings": ledger.list_openings(needle),
        }

    def business_lookup(self, key: str) -> dict[str, Any]:
        needle = (key or "").strip()
        dispatch_rows = [
            row for row in store.rows("sample_dispatch")
            if needle.casefold() in str(row.get("样品编号", "")).casefold()
            or needle.casefold() in str(row.get("回执编号", "")).casefold()
        ]
        detect_rows = [
            row for row in store.rows("detect_result")
            if needle.casefold() in str(row.get("样品编号", "")).casefold()
            or needle.casefold() in str(row.get("开检回执编号", "")).casefold()
        ]
        return {
            "instance": self.instance_info(),
            "key": needle,
            "sample_dispatch": dispatch_rows,
            "detect_result": detect_rows,
        }

    def cross_check(self, key: str) -> dict[str, Any]:
        resolved = self.resolve(key)
        local_business = self.business_lookup(key)
        peer_business = link.peer_business(key) if config.peer_url else None
        return {
            "key": key,
            "resolved": resolved,
            "local_business": local_business,
            "peer_business": peer_business,
        }

    # ---------- 原号幂等送样 / 正式签收 ----------

    def submit_receipt(self, body: dict[str, Any]) -> dict[str, Any]:
        key = str(body.get("key") or body.get("request_no") or body.get("sample_number") or "").strip()
        sample_number = str(body.get("sample_number") or key).strip()
        receive_unit = str(body.get("receive_unit") or "").strip()
        if not key:
            raise MigrationError(400, "缺少原编号（key / request_no / sample_number 至少一个）")
        if not sample_number:
            raise MigrationError(400, "缺少样品编号")
        if not receive_unit:
            raise MigrationError(400, "缺少接收单位，无法正式签收")

        request_no = str(body.get("request_no") or "").strip() or None

        # 1) 本实例已受理：同一原号重试，直接返回原回执。
        existing = ledger.find_receipt(key)
        if existing is not None:
            self._project_dispatch(existing)
            return self._submit_result(
                existing, issued=False, deduplicated=True, continued=False,
                message=f"原编号 {key} 已在本实例受理，返回原回执 {existing['receipt_no']}，未重复收样",
            )

        # 2) 对端切换联已有受理：本实例接续，不另发回执。
        peer_lookup = link.peer_ledger_lookup(key) if config.peer_url else None
        peer_receipts = list((peer_lookup or {}).get("receipts") or [])
        if peer_receipts:
            peer_receipt = peer_receipts[0]
            stored = ledger.ingest_peer_receipt(peer_receipt)
            self._project_dispatch(stored)
            return self._submit_result(
                stored, issued=False, deduplicated=False, continued=True,
                message=(
                    f"原编号 {key} 已由实例 {stored.get('issued_instance')} 受理，"
                    f"本入口经切换联接续回执 {stored['receipt_no']}，不生成第二条收样"
                ),
                peer_reachable=True,
            )

        # 3) 两端都没有：只有当前实例可以正式签发这一笔收样的有效签收。
        receipt = self._build_receipt(
            key=key, sample_number=sample_number, request_no=request_no,
            receive_unit=receive_unit, body=body,
        )
        ledger.insert_receipt(receipt, origin="issued")
        self._project_dispatch(receipt)
        replicated = link.push_receipt(receipt) if config.peer_url else False

        # 4) 演练故障注入：事务已提交、回执已落库，这里暂扣 HTTP 应答，
        #    模拟“旧实例可能在回包丢失前受理”。
        self._maybe_hold_response(key)

        return self._submit_result(
            receipt, issued=True, deduplicated=False, continued=False,
            message=(
                f"收样签收已生效：回执 {receipt['receipt_no']}，"
                f"接收单位 {receive_unit}，签发实例 {config.instance_id}"
            ),
            peer_reachable=bool(peer_lookup is not None), replicated=replicated,
        )

    def ingest_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        if not receipt or not receipt.get("receipt_no"):
            raise MigrationError(400, "复制回执缺少 receipt_no")
        stored = ledger.ingest_peer_receipt(receipt)
        self._project_dispatch(stored)
        return {"ok": True, "message": f"回执 {stored['receipt_no']} 已在本实例切换联建档", "receipt": stored}

    def _build_receipt(self, *, key: str, sample_number: str, request_no: str | None,
                       receive_unit: str, body: dict[str, Any]) -> dict[str, Any]:
        signed_at = now_text()
        submitted_at = str(body.get("submitted_at") or signed_at).strip()
        operator = str(body.get("operator") or "送样端").strip()
        receipt_no = f"RCV-{sample_number}"
        return {
            "receipt_no": receipt_no,
            "canonical_key": key,
            "request_no": request_no,
            "sample_number": sample_number,
            "sample_point": str(body.get("sample_point") or "").strip(),
            "sample_type": str(body.get("sample_type") or "").strip(),
            "receive_unit": receive_unit,
            "submitted_at": submitted_at,
            "signed_at": signed_at,
            "issued_instance": config.instance_id,
            "history": [
                {
                    "time": submitted_at,
                    "event": "送样申请提交",
                    "detail": f"原编号 {key}；样品 {sample_number}；提交方 {operator}",
                },
                {
                    "time": signed_at,
                    "event": "收样签收",
                    "detail": (
                        f"接收单位 {receive_unit} 正式签收；签发实例 {config.instance_id}；"
                        f"回执号 {receipt_no}"
                    ),
                },
            ],
            "note": str(body.get("note") or "迁移切换期间按原编号幂等受理").strip(),
        }

    def _submit_result(self, receipt: dict[str, Any], *, issued: bool,
                       deduplicated: bool, continued: bool, message: str,
                       peer_reachable: bool | None = None,
                       replicated: bool | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": True,
            "message": message,
            "receipt": receipt,
            "receipt_no": receipt["receipt_no"],
            "issued": issued,
            "deduplicated": deduplicated,
            "continued": continued,
            "effective_instance": receipt.get("issued_instance"),
            "canonical_key": receipt.get("canonical_key"),
        }
        if peer_reachable is not None:
            result["link"] = {"peer_reachable": peer_reachable, "replicated": replicated}
        return result

    def _maybe_hold_response(self, key: str) -> None:
        hold = ledger.get_hold(key)
        if hold is None:
            return
        deadline = time.monotonic() + min(float(hold.get("wait_seconds") or config.hold_seconds), 120.0)
        while time.monotonic() < deadline:
            if ledger.get_hold(key) is None:
                break  # 演练控制已释放
            time.sleep(0.2)

    # ---------- 从原回执开检（全局唯一开检） ----------

    def start_detect(self, body: dict[str, Any]) -> dict[str, Any]:
        key = str(body.get("key") or body.get("sample_number") or "").strip()
        sample_number = str(body.get("sample_number") or key).strip()
        if not key:
            raise MigrationError(400, "缺少样品编号 / 原编号")

        resolved = self.resolve(key)
        # 冲突优先裁决：两端存在不同回执时 effective 为 None，
        # 必须先报“签收不唯一”，而不是误报“查不到签收”。
        if resolved.get("conflict"):
            raise MigrationError(
                409,
                f"原号 {key} 在两个实例存在不同回执 {resolved['distinct_receipt_numbers']}，"
                "有效签收不唯一，禁止开检；请先按切换联裁决",
            )
        receipt = resolved.get("effective")
        if receipt is None:
            raise MigrationError(
                409,
                f"按原号 {key} 未查到旧实例或新入口的有效收样签收，检测员不能开检",
            )

        receipt_no = receipt["receipt_no"]
        detect_item = str(body.get("detect_item") or "").strip() or None
        operator = str(body.get("operator") or "").strip() or None

        existing = ledger.find_opening(receipt_no)
        if existing is not None:
            self._open_detect_rows(receipt, detect_item, operator)
            return {
                "ok": True,
                "message": f"回执 {receipt_no} 已开过检，返回原开检记录 {existing['opening_no']}",
                "receipt": receipt,
                "opening": existing,
                "replayed": True,
                "issued": False,
            }

        peer_lookup = link.peer_ledger_lookup(key) if config.peer_url else None
        peer_openings = list((peer_lookup or {}).get("openings") or [])
        peer_opening = next((op for op in peer_openings if op.get("receipt_no") == receipt_no), None)
        if peer_opening is not None:
            stored = ledger.ingest_peer_opening(peer_opening)
            self._open_detect_rows(receipt, detect_item, operator)
            return {
                "ok": True,
                "message": f"回执 {receipt_no} 的开检已在实例 {stored.get('opened_by_instance')} 生效，本入口接续同一开检",
                "receipt": receipt,
                "opening": stored,
                "replayed": True,
                "continued": True,
                "issued": False,
            }

        opened_at = now_text()
        opening = {
            "opening_no": f"OPN-{receipt_no}",
            "receipt_no": receipt_no,
            "canonical_key": receipt.get("canonical_key") or key,
            "sample_number": receipt["sample_number"],
            "detect_item": detect_item,
            "operator": operator,
            "opened_by_instance": config.instance_id,
            "opened_at": opened_at,
            "history": [
                {"time": opened_at, "event": "从原回执开检",
                 "detail": f"凭有效签收 {receipt_no}（{receipt['receive_unit']}）启动检测"}
            ],
        }
        ledger.insert_opening(opening)
        projection = self._open_detect_rows(receipt, detect_item, operator)
        replicated = link.push_opening(opening) if config.peer_url else False
        return {
            "ok": True,
            "message": f"已凭唯一有效回执 {receipt_no} 开检，开检号 {opening['opening_no']}",
            "receipt": receipt,
            "opening": opening,
            "replayed": False,
            "issued": True,
            "detect_projection": projection,
            "link": {"peer_reachable": peer_lookup is not None, "replicated": replicated},
        }

    def ingest_opening(self, opening: dict[str, Any]) -> dict[str, Any]:
        if not opening or not opening.get("opening_no"):
            raise MigrationError(400, "复制开检记录缺少 opening_no")
        stored = ledger.ingest_peer_opening(opening)
        return {"ok": True, "message": f"开检记录 {stored['opening_no']} 已建档", "opening": stored}

    # ---------- 台账事实投影到通用业务模块 ----------

    def _project_dispatch(self, receipt: dict[str, Any]) -> None:
        """把签收事实写回 sample_dispatch 行，旧版通用页面/接口刷新即可见。"""
        with store.edit("sample_dispatch"):
            for row in store.rows("sample_dispatch"):
                if str(row.get("样品编号", "")).casefold() != str(receipt["sample_number"]).casefold():
                    continue
                row["status"] = "已接收"
                row["pending"] = False
                row["abnormal"] = bool(row.get("abnormal", False))
                row["流转状态"] = "已完成"
                if receipt.get("receive_unit"):
                    row["接收实验室"] = receipt["receive_unit"]
                row["回执编号"] = receipt["receipt_no"]
                row["签收时间"] = receipt["signed_at"]
                history_line = (
                    f"{receipt['signed_at']} 实验室签收：{receipt['receive_unit']}，"
                    f"回执 {receipt['receipt_no']}（签发实例 {receipt.get('issued_instance')}）"
                )
                old_history = str(row.get("处理历史") or "").strip()
                if receipt["receipt_no"] not in old_history:
                    row["处理历史"] = f"{old_history}；{history_line}" if old_history else history_line

    def _open_detect_rows(self, receipt: dict[str, Any], detect_item: str | None,
                          operator: str | None) -> dict[str, Any]:
        """把“从回执开检”落到 detect_result：待检测转检测中；无报告行则补建。"""
        with store.edit("detect_result"):
            rows = store.rows("detect_result")
            sample = str(receipt["sample_number"])
            matches = [
                row for row in rows
                if str(row.get("样品编号", "")).casefold() == sample.casefold()
            ]
            stamped = 0
            for row in matches:
                if detect_item and row.get("检测项目") and detect_item.casefold() not in str(row["检测项目"]).casefold():
                    continue
                if row.get("status") == "待检测":
                    row["status"] = "检测中"
                    row["pending"] = True
                row["开检回执编号"] = receipt["receipt_no"]
                row["开检时间"] = now_text()
                if operator:
                    row["开检检测员"] = operator
                stamped += 1
            created = False
            if not matches:
                next_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
                rows.append({
                    "id": next_id,
                    "status": "检测中",
                    "pending": True,
                    "abnormal": False,
                    "样品编号": sample,
                    "检测项目": detect_item or "待分配检测项目",
                    "分析方法": "待分配",
                    "检出值": "",
                    "标准限值": "",
                    "判定结论": "待测",
                    "检测日期": today_text(),
                    "备注说明": f"凭回执 {receipt['receipt_no']} 从原回执开检",
                    "开检回执编号": receipt["receipt_no"],
                    "开检时间": now_text(),
                    "开检检测员": operator or "",
                })
                created = True
        return {"matched_rows": stamped, "created_row": created}


migration_service = MigrationSwitchService()
