"""实验室切换联 HTTP 接口：同源入口下的跨实例签收协调与开检裁决。

所有路径都在 ``/api/migration`` 之下，并在路由汇总中先于通用资源路由注册，
避免 ``/api/{module}/{entry_id}`` 把多段切换联路径吞掉。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.migration.config import config
from app.migration.ledger import MigrationError, ledger
from app.migration import link
from app.migration.service import migration_service

router = APIRouter(prefix="/api/migration", tags=["实验室切换联"])


def _raise_domain(error: MigrationError) -> None:
    raise HTTPException(status_code=error.status_code, detail=error.message)


class ReceiptSubmitIn(BaseModel):
    key: str | None = Field(default=None, description="原送样编号（重试幂等键，缺省取样品编号）")
    request_no: str | None = None
    sample_number: str | None = None
    sample_point: str = ""
    sample_type: str = ""
    receive_unit: str = ""
    submitted_at: str | None = None
    operator: str | None = None
    note: str | None = None


class DetectStartIn(BaseModel):
    key: str | None = None
    sample_number: str | None = None
    detect_item: str | None = None
    operator: str | None = None


class HoldArmIn(BaseModel):
    key: str
    wait_seconds: float | None = None


class ReceiptIngestIn(BaseModel):
    receipt: dict[str, Any]


class OpeningIngestIn(BaseModel):
    opening: dict[str, Any]


@router.get("/switch", summary="切换联拓扑与两端可达性")
def switch_status() -> dict[str, Any]:
    # 用不递归的 ping 探测对端身份，避免两端 /switch 互相回查。
    peer_ping = link.peer_ping() if config.peer_url else None
    return migration_service.switch_status(peer_ping)


@router.get("/link/ping", summary="切换联轻量存活与身份探测（不触发对等调用）")
def link_ping() -> dict[str, Any]:
    return {"ok": True, "instance": migration_service.instance_info()}


@router.get("/ledger/lookup", summary="本实例台账原始查询（供对端切换联调用）")
def ledger_lookup(key: str = Query(..., description="原编号 / 样品编号")) -> dict[str, Any]:
    return migration_service.ledger_lookup(key)


@router.get("/link/business", summary="本实例样品流转与检测结果实际记录（供对端对照）")
def link_business(key: str = Query(...)) -> dict[str, Any]:
    return migration_service.business_lookup(key)


@router.get("/link/resolve", summary="按原号聚合裁决旧实例与新入口的受理情况")
def link_resolve(key: str = Query(..., description="原编号，如 SP-2026-0003")) -> dict[str, Any]:
    try:
        return migration_service.resolve(key)
    except MigrationError as error:
        _raise_domain(error)


@router.get("/cross-check", summary="对照旧实例和新入口的实际收样与检测记录")
def cross_check(key: str = Query(...)) -> dict[str, Any]:
    try:
        return migration_service.cross_check(key)
    except MigrationError as error:
        _raise_domain(error)


@router.get("/receipts", summary="切换联回执台账列表")
def list_receipts(key: str | None = Query(default=None)) -> dict[str, Any]:
    items = ledger.list_receipts(key)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/receipts/{receipt_no}", summary="按回执号查询有效签收")
def get_receipt(receipt_no: str) -> dict[str, Any]:
    receipt = next((r for r in ledger.list_receipts() if r["receipt_no"] == receipt_no), None)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"回执 {receipt_no} 不存在")
    return {"ok": True, "receipt": receipt}


@router.post("/receipts", summary="按原编号提交送样并正式签收（幂等重试入口）")
def submit_receipt(payload: ReceiptSubmitIn) -> dict[str, Any]:
    try:
        return migration_service.submit_receipt(payload.model_dump())
    except MigrationError as error:
        _raise_domain(error)


@router.post("/link/receipts", summary="接收对端复制的回执（切换联内部）")
def ingest_receipt(payload: ReceiptIngestIn) -> dict[str, Any]:
    try:
        return migration_service.ingest_receipt(payload.receipt)
    except MigrationError as error:
        _raise_domain(error)


@router.get("/detect/openings", summary="查询回执对应的唯一开检记录")
def list_openings(key: str | None = Query(default=None)) -> dict[str, Any]:
    items = ledger.list_openings(key)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/detect/start", summary="凭唯一有效原回执开检（跨实例幂等）")
def detect_start(payload: DetectStartIn) -> dict[str, Any]:
    try:
        return migration_service.start_detect(payload.model_dump())
    except MigrationError as error:
        _raise_domain(error)


@router.post("/link/openings", summary="接收对端复制的开检记录（切换联内部）")
def ingest_opening(payload: OpeningIngestIn) -> dict[str, Any]:
    try:
        return migration_service.ingest_opening(payload.opening)
    except MigrationError as error:
        _raise_domain(error)


# ========== 演练控制：模拟“旧实例受理但暂扣应答” ==========

@router.post("/sim/hold", summary="【演练】武装原号应答暂扣")
def sim_arm_hold(payload: HoldArmIn) -> dict[str, Any]:
    if not config.sim_enabled:
        raise HTTPException(status_code=403, detail="演练控制未启用：需设置 MIGRATION_SIM=1")
    wait = payload.wait_seconds if payload.wait_seconds is not None else config.hold_seconds
    ledger.arm_hold(payload.key, wait)
    return {"ok": True, "message": f"已武装：原号 {payload.key} 的下一次签收应答将暂扣 {wait}s",
            "armed": ledger.hold_state()}


@router.post("/sim/release", summary="【演练】解除应答暂扣")
def sim_release(key: str | None = Query(default=None)) -> dict[str, Any]:
    if not config.sim_enabled:
        raise HTTPException(status_code=403, detail="演练控制未启用：需设置 MIGRATION_SIM=1")
    removed = ledger.clear_hold(key)
    return {"ok": True, "released": removed, "armed": ledger.hold_state()}


@router.get("/sim/state", summary="【演练】查看暂扣状态")
def sim_state() -> dict[str, Any]:
    if not config.sim_enabled:
        raise HTTPException(status_code=403, detail="演练控制未启用：需设置 MIGRATION_SIM=1")
    return {"ok": True, "armed": ledger.hold_state()}
