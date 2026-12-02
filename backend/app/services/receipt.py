"""签收回执领域服务：结合货损代办回执判定异常备注能否结案，签收后更新运单。"""
from __future__ import annotations

from typing import Any

from app.services import damage_audit, damage_rules
from app.services.base import BaseModuleService
from app.store import store


class ReceiptService(BaseModuleService):
    MODULE = "receipt"
    ENTITY = "签收单"
    OPERATION_TERM = "确认签收"
    ACTION_HOLD = None
    LIST_FIELDS = ["运单号", "收货人", "签收时间", "异常备注", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["运单号", "收货人", "签收时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认签收": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _pre_action_check(self, entry: dict[str, Any], action: str) -> str | None:
        if action != "确认签收":
            return None
        summary = damage_rules.damage_summary(entry)
        if not summary["允许结案"]:
            return (
                f"运单{entry.get('运单号')}的货损代办回执仍有"
                f"{summary['未形成有效结论件数']}件未形成有效结论，"
                f"暂不能由收货方结案（{summary['判定说明']}）"
            )
        return None

    def _actor_pre_check(
        self, entry: dict[str, Any], action: str, actor: str | None
    ) -> str | None:
        """质检员的代办授权只覆盖受损件核验，不能替收货方结案或改写异常备注。"""
        if action == "确认签收" and actor and damage_rules.is_delegate(actor):
            return (
                f"经办人{actor}仅有货损核验代办权限，"
                "不能替收货方确认签收或结案"
            )
        return None

    def _on_action_applied(
        self, entry: dict[str, Any], action: str, actor: str | None
    ) -> None:
        if action == "确认签收":
            summary = damage_rules.damage_summary(entry)
            entry["货损代办回执"] = {
                key: summary[key]
                for key in (
                    "回执编号", "需要核验件", "已核验件",
                    "未形成有效结论件数", "结论采纳", "未采用结论", "判定说明",
                )
            }
            damage_audit.append(
                actor=actor,
                role=damage_audit.role_of(actor),
                action="确认签收",
                module=self.MODULE,
                entry_id=entry.get("id"),
                waybill=entry.get("运单号"),
                after="已确认",
                detail=summary["判定说明"],
            )

    def damage_receipt(self, entry_id: int) -> dict[str, Any] | None:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None
        return damage_rules.damage_summary(entry)

    def _cross_module_side_effect(self, entry: dict[str, Any], action: str) -> None:
        """确认签收后更新运单签收状态。"""
        if action == "确认签收" and entry.get("status") == "已确认":
            waybill_id = str(entry.get("运单号", ""))
            with store.edit("waybill"):
                waybill_rows = store.rows("waybill")
                for wb in waybill_rows:
                    if str(wb.get("id", "")) == waybill_id:
                        wb["签收状态"] = "已签收"
                        if entry.get("异常备注"):
                            wb["异常备注"] = entry.get("异常备注", "")
                            wb["abnormal"] = True
                        break