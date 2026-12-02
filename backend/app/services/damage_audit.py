"""货损代办审计：按经办人、角色和动作留痕，历史中可区分委托人与质检员。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.store import store


def _entries() -> list[dict[str, Any]]:
    return store.rows("damage_audit")


def append(
    *,
    actor: str | None,
    role: str,
    action: str,
    module: str,
    entry_id: int | None = None,
    waybill: str | None = None,
    piece: Any = None,
    before: str | None = None,
    after: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    """在当前事务内追加一条审计记录；调用方必须已经处于 store.edit 中。"""
    rows = _entries()
    row = {
        "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1,
        "status": "已记录",
        "pending": False,
        "abnormal": False,
        "时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "经办人": actor or "未提供",
        "角色": role,
        "动作": action,
        "业务模块": module,
        "记录编号": entry_id,
        "关联运单": str(waybill) if waybill is not None else "",
        "受损件序号": piece,
        "变更前": before,
        "变更后": after,
        "说明": detail,
        "登记编号": f"DAUD-{len(rows) + 1:04d}",
        "负责人": actor or "未提供",
        "生效版本": "v1",
        "备注说明": detail,
    }
    rows.append(row)
    return row


def role_of(actor: str | None, delegation: dict[str, Any] | None = None) -> str:
    actor = str(actor or "").strip()
    if not actor:
        return "未提供"
    if delegation is None:
        for candidate in store.rows("damage_delegation"):
            if str(candidate.get("委托人") or "").strip() == actor:
                return "委托人"
            if str(candidate.get("质检员") or "").strip() == actor:
                return "质检员"
        return "其他"
    if str(delegation.get("委托人") or "").strip() == actor:
        return "委托人"
    if str(delegation.get("质检员") or "").strip() == actor:
        return "质检员"
    return "其他"


def history(waybill: str | None = None) -> list[dict[str, Any]]:
    rows = sorted(_entries(), key=lambda r: int(r.get("id", 0)))
    if waybill is not None:
        rows = [r for r in rows if str(r.get("关联运单")) == str(waybill)]
    return rows
