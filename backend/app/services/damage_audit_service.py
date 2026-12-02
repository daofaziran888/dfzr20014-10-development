"""货损代办审计查询服务：只读，供历史中区分委托人与质检员的动作。"""
from __future__ import annotations

from typing import Any

from app.services import damage_audit
from app.services.base import BaseModuleService


class DamageAuditService(BaseModuleService):
    MODULE = "damage_audit"
    ENTITY = "货损代办审计"
    OPERATION_TERM = "查看审计"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "时间", "经办人", "角色", "动作", "业务模块", "记录编号",
        "关联运单", "受损件序号", "变更前", "变更后", "说明",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已记录"]
    ACTION_RULES = {}
    NEGATIVE_ACTIONS = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        # 审计记录按时间正序呈现，方便核对同一件上先后办理人。
        items, total = super().list_entries(
            filters=filters, keyword=keyword, status=status, page=1, size=1_000_000
        )
        return items[(page - 1) * size: (page - 1) * size + size], total

    def for_waybill(self, waybill: str) -> list[dict[str, Any]]:
        return damage_audit.history(waybill)
