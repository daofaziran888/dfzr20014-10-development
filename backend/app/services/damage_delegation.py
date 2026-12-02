"""货损代办授权：按运单、受损件和办理动作，把核验权限委托给指定质检员。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.context import actor_from, action_remark
from app.services import damage_audit, damage_rules
from app.services.base import BaseModuleService
from app.store import store


class DamageDelegationService(BaseModuleService):
    MODULE = "damage_delegation"
    ENTITY = "货损代办授权"
    OPERATION_TERM = "授权代办"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "授权编号", "关联运单", "委托人", "质检员", "破损件数", "受权件序号",
        "允许动作", "授权状态", "已受理件数", "待核验件数",
        "无效结论件数", "有效结论件数", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联运单", "委托人", "质检员"]
    STATUS_ORDER = ["草稿", "待确认", "生效", "已收回", "已撤回"]
    ACTION_RULES = {
        "授权代办": "生效",
        "收回授权": "已收回",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    ACTOR_REQUIRED_ACTIONS = ["授权代办", "收回授权"]

    ALLOWED_ACTIONS = {"核验受损件", "签收异议"}

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        actor = actor_from(values)
        owner = str(values.get("委托人") or "").strip()
        if actor and owner and actor != owner:
            return "只有委托人本人可以发出代办授权"
        inspector = str(values.get("质检员") or "").strip()
        if inspector and inspector == owner:
            return "委托人不能把核验权限授予自己"
        raw_scope = values.get("受权件序号")
        count = 0
        if values.get("破损件数") not in (None, ""):
            try:
                count = int(values.get("破损件数"))
            except (TypeError, ValueError):
                return "破损件数必须为有效整数"
            if count <= 0:
                return "破损件数必须大于0"
        pieces = damage_rules.normalize_piece_scope(raw_scope, count)
        if not pieces:
            return "必须指定破损件数或受权件序号"
        values["受权件序号"] = "、".join(str(piece) for piece in pieces)
        values["破损件数"] = count or len(pieces)
        allowed = values.get("允许动作")
        if allowed:
            requested = {
                item.strip()
                for item in str(allowed).replace(",", "、").replace("，", "、").split("、")
                if item.strip()
            }
            invalid = requested - self.ALLOWED_ACTIONS
            if invalid:
                return f"允许动作只能为{'、'.join(sorted(self.ALLOWED_ACTIONS))}之一"
            values["允许动作"] = "、".join(sorted(requested))
        return None

    def _on_created(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        actor = actor_from(values) or entry.get("委托人")
        entry["授权编号"] = entry.get("授权编号") or f"DDEL-{int(entry.get('id') or 0):04d}"
        entry["允许动作"] = entry.get("允许动作") or "核验受损件、签收异议"
        entry["授权状态"] = entry["status"]
        entry["已受理件数"] = 0
        entry["待核验件数"] = 0
        entry["无效结论件数"] = 0
        entry["有效结论件数"] = 0
        entry["授权人"] = actor
        if values.get("收回说明"):
            entry["收回说明"] = values.get("收回说明")
        damage_audit.append(
            actor=actor,
            role="委托人" if actor == entry.get("委托人") else "其他",
            action="登记代办授权",
            module=self.MODULE,
            entry_id=entry["id"],
            waybill=entry.get("关联运单"),
            detail=(
                f"委托人{entry.get('委托人')}把运单{entry.get('关联运单')}"
                f"第{entry.get('受权件序号')}件的核验交给{entry.get('质检员')}"
            ),
        )

    def _pre_action_check(self, entry: dict[str, Any], action: str) -> str | None:
        if action == "授权代办" and entry.get("status") not in ("草稿", "待确认"):
            return "只有草稿或待确认的授权可以生效"
        if action == "收回授权" and entry.get("status") != "生效":
            return "只有生效中的授权可以收回"
        return None

    def _actor_pre_check(
        self, entry: dict[str, Any], action: str, actor: str | None
    ) -> str | None:
        if action in ("授权代办", "收回授权"):
            owner = str(entry.get("委托人") or "").strip()
            if actor != owner:
                return f"只有委托人{owner}本人可以{action}"
        return None

    def _on_action_applied(
        self, entry: dict[str, Any], action: str, actor: str | None
    ) -> None:
        entry["授权状态"] = entry["status"]
        if action in ("授权代办", "收回授权", "撤回记录"):
            entry["pending"] = False
        if action == "授权代办":
            pieces = damage_rules.delegation_scope(entry)
            entry["受权件序号"] = "、".join(str(piece) for piece in pieces)
            entry["破损件数"] = int(entry.get("破损件数") or len(pieces))
        if action == "收回授权":
            entry["收回时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry["收回说明"] = action_remark() or "委托人收回代办权限"
        damage_audit.append(
            actor=actor,
            role="委托人" if actor == entry.get("委托人") else damage_audit.role_of(actor),
            action=action,
            module=self.MODULE,
            entry_id=entry.get("id"),
            waybill=entry.get("关联运单"),
            before=None,
            after=entry["status"],
            detail=action_remark() or entry.get("收回说明"),
        )
        if action == "收回授权":
            self._invalid_pending(entry, actor)
        damage_rules.refresh_delegation_counters(entry)

    def _invalid_pending(self, delegation: dict[str, Any], actor: str | None) -> None:
        """收回授权后，未形成结论的核验不再生效，但证据和归属继续保留可查。"""
        ref = str(delegation.get("授权编号") or "")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        affected = []
        for record in store.rows("damage_verification"):
            if str(record.get("委托单号")) != ref:
                continue
            if record.get("status") not in ("草稿", "待确认") or record.get("最终结论"):
                continue
            record["status"] = "已失效"
            record["pending"] = False
            record["最终结论"] = False
            record["无效原因"] = "代办授权已收回，待委托人接回办理；核验与证据保留可查"
            record["失效时间"] = now
            affected.append(record)
        if affected:
            damage_audit.append(
                actor=actor,
                role="委托人",
                action="收回授权并冻结待核验证件",
                module=self.MODULE,
                entry_id=delegation.get("id"),
                waybill=delegation.get("关联运单"),
                detail="；".join(
                    f"{record.get('受理编号')}第{record.get('受损件序号')}件"
                    for record in affected
                ),
            )

    def find_active(
        self, waybill: str, inspector: str | None = None
    ) -> list[dict[str, Any]]:
        rows = [
            row for row in store.rows(self.MODULE)
            if str(row.get("关联运单")) == str(waybill)
            and row.get("status") == "生效"
        ]
        if inspector:
            rows = [row for row in rows if str(row.get("质检员")) == str(inspector)]
        return rows
