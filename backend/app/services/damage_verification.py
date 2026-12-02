"""货损核验：质检员按授权范围核验受损件与签收异议，同一件只认一份最终结论。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.context import action_remark, actor_from
from app.services import damage_audit, damage_rules
from app.services.base import BaseModuleService
from app.store import store


class DamageVerificationService(BaseModuleService):
    MODULE = "damage_verification"
    ENTITY = "货损核验记录"
    OPERATION_TERM = "确认核验"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "关联运单", "受损件序号", "质检员", "委托单号", "经办归属",
        "确认人", "确认归属", "核验结论", "证据摘要", "受理编号",
        "提交时间", "确认时间", "无效原因", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联运单", "受损件序号", "核验结论"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已失效", "已撤回"]
    ACTION_RULES = {
        "提交凭证": "待确认",
        "确认核验": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    ACTOR_REQUIRED_ACTIONS = ["提交凭证", "确认核验"]

    # ── 创建 ────────────────────────────────────────────────────────────

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        try:
            piece = int(values.get("受损件序号"))
        except (TypeError, ValueError):
            return "受损件序号必须为有效整数"
        if piece <= 0:
            return "受损件序号必须大于0"
        values["受损件序号"] = piece
        return None

    def _validate_actor_for_create(
        self, values: dict[str, Any], actor: str | None
    ) -> str | None:
        """在册质检员登记核验前，必须对运单和件号都有生效授权。"""
        if not actor or not damage_rules.is_delegate(actor):
            return None
        waybill = str(values.get("关联运单") or "").strip()
        piece = int(values.get("受损件序号") or 0)
        if self._active_delegation(waybill, actor, piece) is None:
            return (
                f"经办人{actor}在运单{waybill}第{piece}件上没有生效的代办授权，"
                "委托不能延伸到该运单或该件"
            )
        return None

    def _on_created(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        actor = actor_from(values)
        waybill = str(entry.get("关联运单") or "")
        piece = int(entry.get("受损件序号") or 0)
        delegation = self._active_delegation(waybill, actor, piece)
        entry["委托单号"] = entry.get("委托单号") or (delegation or {}).get("授权编号")
        entry["经办归属"] = damage_audit.role_of(actor, delegation)
        entry["质检员"] = entry.get("质检员") or actor
        entry["提交时间"] = None
        entry["确认时间"] = None
        entry["确认人"] = None
        entry["确认归属"] = None
        entry["最终结论"] = False
        entry["无效原因"] = None
        entry["受理编号"] = f"DVR-{int(entry.get('id') or 0):04d}"
        damage_audit.append(
            actor=actor,
            role=entry["经办归属"],
            action="登记核验记录",
            module=self.MODULE,
            entry_id=entry["id"],
            waybill=waybill,
            piece=piece,
            detail=entry.get("核验结论"),
        )
        if delegation:
            damage_rules.refresh_delegation_counters(delegation)

    # ── 动作 ────────────────────────────────────────────────────────────

    def _run_action(self, entry_id, action):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "确认核验" and entry.get("status") == "已确认":
            return entry, f"第{entry.get('受损件序号')}件最终核验已受理，不重复计"
        return super()._run_action(entry_id, action)

    def _pre_action_check(self, entry: dict[str, Any], action: str) -> str | None:
        if action not in ("提交凭证", "确认核验"):
            return None
        terminal = entry.get("status") in ("已失效", "已撤回")
        if terminal:
            return f"该核验记录{entry.get('status')}，不能再{action}"
        if action == "确认核验":
            waybill = str(entry.get("关联运单") or "")
            piece = int(entry.get("受损件序号") or 0)
            existing = damage_rules.conclusions_for_waybill(waybill).get(piece)
            if existing is not None and existing.get("id") != entry.get("id"):
                return (
                    f"运单{waybill}第{piece}件已有最终核验（{existing.get('受理编号')}），"
                    "同一件只认一份结论"
                )
            if not str(entry.get("核验结论") or "").strip():
                return "缺少核验结论，无法确认核验"
        return None

    def _actor_pre_check(
        self, entry: dict[str, Any], action: str, actor: str | None
    ) -> str | None:
        if action not in ("提交凭证", "提交确认", "确认核验"):
            return None
        waybill = str(entry.get("关联运单") or "")
        piece = int(entry.get("受损件序号") or 0)
        delegation = self._active_delegation(waybill, actor, piece)
        owner = self._owner_of(waybill)
        if delegation is not None:
            if action in ("提交凭证", "提交确认"):
                allowed = str(delegation.get("允许动作") or "")
                if "核验受损件" not in allowed:
                    return "该代办授权不含核验受损件的办理动作"
            return None
        if actor and actor == owner:
            # 委托人接回办理：原委托已收回也可以由本人核验。
            return None
        if actor and damage_rules.is_delegate(actor):
            if self._had_delegation(waybill, actor, piece):
                return (
                    f"经办人{actor}对运单{waybill}第{piece}件的代办授权已收回，"
                    "不能再以质检员身份办理；已受理的核验和证据保留可查"
                )
            return (
                f"经办人{actor}对运单{waybill}第{piece}件没有生效授权，"
                "不能跨运单或超范围核验"
            )
        if actor is None:
            return None
        return f"经办人{actor}既不是该运单委托人，也不是在册质检员"

    def _had_delegation(self, waybill: str, actor: str, piece: int) -> bool:
        for row in store.rows("damage_delegation"):
            if str(row.get("关联运单")) != str(waybill):
                continue
            if str(row.get("质检员") or "").strip() != actor:
                continue
            if piece in damage_rules.delegation_scope(row):
                return True
        return False

    def _on_action_applied(
        self, entry: dict[str, Any], action: str, actor: str | None
    ) -> None:
        waybill = str(entry.get("关联运单") or "")
        piece = int(entry.get("受损件序号") or 0)
        delegation = self._delegation_by_ref(entry.get("委托单号"))
        # 提交凭证的人就是该件的经办质检员；确认人可能是接回办理的委托人。
        if action in ("提交凭证", "提交确认"):
            entry["提交时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry["质检员"] = actor or entry.get("质检员")
            entry["经办归属"] = damage_audit.role_of(actor, delegation)
        elif action == "确认核验":
            entry["确认时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            entry["确认人"] = actor
            entry["确认归属"] = damage_audit.role_of(actor, delegation)
            entry["最终结论"] = True
            entry["无效原因"] = None
            if not entry.get("提交时间"):
                entry["提交时间"] = entry["确认时间"]
            if not entry.get("质检员"):
                entry["质检员"] = actor
                entry["经办归属"] = damage_audit.role_of(actor, delegation)
            self._invalidate_competing(entry, waybill, piece)
        elif action == "撤回记录":
            entry["最终结论"] = False
            entry["无效原因"] = "经办人撤回"
        damage_audit.append(
            actor=actor,
            role=damage_audit.role_of(actor, delegation),
            action=action,
            module=self.MODULE,
            entry_id=entry.get("id"),
            waybill=waybill,
            piece=piece,
            after=entry.get("status"),
            detail=action_remark() or entry.get("核验结论"),
        )
        for candidate in store.rows("damage_delegation"):
            if str(candidate.get("关联运单")) == waybill:
                damage_rules.refresh_delegation_counters(candidate)

    def _invalidate_competing(
        self, accepted: dict[str, Any], waybill: str, piece: int
    ) -> None:
        """同一件的其他待确认记录保留证据，但不再产生结论。"""
        for record in store.rows(self.MODULE):
            if record.get("id") == accepted.get("id"):
                continue
            if str(record.get("关联运单")) != waybill:
                continue
            try:
                other_piece = int(record.get("受损件序号"))
            except (TypeError, ValueError):
                continue
            if other_piece != piece:
                continue
            if record.get("status") in ("草稿", "待确认") and not record.get("最终结论"):
                record["status"] = "已失效"
                record["pending"] = False
                record["最终结论"] = False
                record["无效原因"] = (
                    f"同件已由{accepted.get('经办归属')}{accepted.get('质检员')}完成最终核验"
                    f"（{accepted.get('受理编号')}）"
                )
                record["失效时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ── 授权查询 ────────────────────────────────────────────────────────

    def _active_delegation(
        self, waybill: str, actor: str | None, piece: int
    ) -> dict[str, Any] | None:
        if not actor:
            return None
        for row in store.rows("damage_delegation"):
            if row.get("status") != "生效":
                continue
            if str(row.get("关联运单")) != str(waybill):
                continue
            if str(row.get("质检员") or "").strip() != actor:
                continue
            if piece not in damage_rules.delegation_scope(row):
                continue
            return row
        return None

    def _owner_of(self, waybill: str) -> str | None:
        for row in store.rows("damage_delegation"):
            if str(row.get("关联运单")) == str(waybill):
                return str(row.get("委托人") or "").strip()
        return None

    def _delegation_by_ref(self, ref: Any) -> dict[str, Any] | None:
        ref = str(ref or "")
        if not ref:
            return None
        return next(
            (row for row in store.rows("damage_delegation")
             if str(row.get("授权编号")) == ref),
            None,
        )
