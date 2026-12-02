"""货损代办接口：回执、审计历史和未结件数，供收货方与货主核对。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services import damage_audit, damage_rules
from app.services.damage_audit_service import DamageAuditService
from app.services.receipt import ReceiptService

router = APIRouter(prefix="/api/damage", tags=["货损代办"])


@router.get("/receipts/{receipt_id}")
def damage_receipt(receipt_id: int) -> dict[str, Any]:
    """货损代办回执：可交给收货方核对，说明哪些件已形成有效结论。"""
    summary = ReceiptService().damage_receipt(receipt_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"签收单 {receipt_id} 不存在或已归档")
    return summary


@router.get("/receipts/{receipt_id}/history")
def damage_history(receipt_id: int) -> dict[str, Any]:
    """按签收单对应运单返回代办历史，动作按经办人和角色区分。"""
    receipt = ReceiptService().get_entry(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"签收单 {receipt_id} 不存在或已归档")
    waybill = str(receipt.get("运单号") or "")
    rows = DamageAuditService().for_waybill(waybill)
    return {"运单号": waybill, "total": len(rows), "items": rows}


@router.get("/history")
def damage_history_by_waybill(waybill: str = Query(min_length=1)) -> dict[str, Any]:
    rows = damage_audit.history(waybill)
    return {"运单号": waybill, "total": len(rows), "items": rows}


@router.get("/pending")
def pending_pieces() -> dict[str, Any]:
    """尚未形成有效结论的货损件数，结算审批前必须为零。"""
    receipts = []
    for receipt in ReceiptService().list_entries(page=1, size=1_000_000)[0]:
        summary = damage_rules.damage_summary(receipt)
        if summary["需要核验件"]:
            receipts.append({
                "签收单": receipt.get("id"),
                "运单号": summary["运单号"],
                "未形成有效结论件数": summary["未形成有效结论件数"],
                "未形成有效结论件": summary["未形成有效结论件"],
                "判定说明": summary["判定说明"],
            })
    return {
        "未形成有效结论件数": sum(item["未形成有效结论件数"] for item in receipts),
        "签收单": receipts,
    }
