"""货损代办规则：解析签收异常备注、汇总代办回执、判定可结案件数。

本模块只依赖持久层，不依赖任何领域服务，避免服务之间循环引用。
"""
from __future__ import annotations

import re
from typing import Any

from app.store import store

# 异常备注中出现这些词，视为需要受损件核验后才能结案。
DAMAGE_TERMS = (
    "破损", "损坏", "受潮", "污损", "缺失", "少件", "短少",
    "变形", "裂纹", "划伤", "挤压", "泄漏", "渗漏",
)
NEGATION_PREFIXES = ("无", "未", "非", "没有", "不")

_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

# 「第1、2件」「第1件」「件1、件2」都被视为明确点名的受损件序号。
_EXPLICIT_AFTER_PIECE = re.compile(
    r"件\s*([0-9一二两三四五六七八九十]+(?:\s*[、,，和]\s*[0-9一二两三四五六七八九十]+)*)"
)
_EXPLICIT_AFTER_DI = re.compile(
    r"第\s*([0-9一二两三四五六七八九十]+(?:\s*[、,，和]\s*[0-9一二两三四五六七八九十]+)*)\s*件"
)
# 「两件破损」「2件破损」中的数量，不包含「第2件」。
_COUNT = re.compile(r"(?<!第)([0-9一二两三四五六七八九十]+)\s*件")


def _to_int(token: str) -> int | None:
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    if "十" in token:
        head, _, tail = token.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return None


def _numbers(token: str) -> list[int]:
    return [value for value in (_to_int(part) for part in re.split(r"[、,，和]", token)) if value]


def _term_active(note: str, term: str) -> bool:
    """同一个词可能多次出现，只要有一次未被「无/未/非」等否定就视为有效。"""
    start = 0
    while True:
        index = note.find(term, start)
        if index < 0:
            return False
        prefix = note[max(0, index - 2):index]
        if not prefix.endswith(NEGATION_PREFIXES):
            return True
        start = index + len(term)


def analyze_note(note: str | None) -> dict[str, Any]:
    """拆解异常备注：是否涉及货损、明确点名的件号、声明的件数。"""
    text = str(note or "")
    explicit: list[int] = []
    for pattern in (_EXPLICIT_AFTER_DI, _EXPLICIT_AFTER_PIECE):
        for match in pattern.finditer(text):
            explicit.extend(_numbers(match.group(1)))
    damage = any(_term_active(text, term) for term in DAMAGE_TERMS)
    count = None
    if damage:
        matches = [m for m in _COUNT.finditer(text) if not text[max(0, m.start() - 1):m.start()] == "第"]
        if matches:
            count = _to_int(matches[-1].group(1))
    return {
        "备注": text,
        "涉及货损": damage or bool(explicit),
        "明确件号": sorted(set(explicit)),
        "声明件数": count,
    }


def normalize_piece_scope(raw: Any, piece_count: int) -> list[int]:
    """把授权范围规范成件号列表；未指定时按破损件数覆盖第 1..N 件。"""
    pieces: list[int] = []
    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            value = _to_int(str(item))
            if value:
                pieces.append(value)
    elif raw not in (None, ""):
        pieces = _numbers(str(raw))
        if not pieces:
            pieces = [value for value in (_to_int(part) for part in re.findall(r"\d+", str(raw))) if value]
    if not pieces:
        pieces = list(range(1, max(int(piece_count or 0), 0) + 1))
    return sorted({piece for piece in pieces if piece > 0})


def delegation_scope(delegation: dict[str, Any]) -> list[int]:
    return normalize_piece_scope(
        delegation.get("受权件序号"), int(delegation.get("破损件数") or 0)
    )


def _waybill_delegations(waybill: str) -> list[dict[str, Any]]:
    return [
        row for row in store.rows("damage_delegation")
        if str(row.get("关联运单")) == str(waybill)
    ]


def waybill_has_damage_delegation(waybill: str) -> bool:
    return bool(_waybill_delegations(str(waybill)))


def required_pieces(waybill: str, note: str | None) -> tuple[list[int], dict[str, Any]]:
    """根据签收异常备注和该运单的授权范围，得出结案前必须核验的件号。"""
    info = analyze_note(note)
    if not info["涉及货损"]:
        return [], info
    if info["明确件号"]:
        return info["明确件号"], info
    if info["声明件数"]:
        return list(range(1, int(info["声明件数"]) + 1)), info
    # 「外包装破损」没有件数也没有件号：按该运单已登记的代办范围逐件核验，
    # 没有登记授权时按整件（第 1 件）处理，避免无范围可依时直接放行。
    declared: set[int] = set()
    for delegation in _waybill_delegations(str(waybill)):
        declared.update(delegation_scope(delegation))
    return (sorted(declared) if declared else [1]), info


def _delegation_for(record: dict[str, Any]) -> dict[str, Any] | None:
    ref = str(record.get("委托单号") or "")
    if not ref:
        return None
    return next(
        (row for row in store.rows("damage_delegation")
         if str(row.get("授权编号")) == ref or str(row.get("id")) == ref),
        None,
    )


def conclusions_for_waybill(waybill: str) -> dict[int, dict[str, Any]]:
    """返回每件已正式受理且生效的最终核验，同一件取最新受理的一条。"""
    accepted: dict[int, dict[str, Any]] = {}
    for record in store.rows("damage_verification"):
        if str(record.get("关联运单")) != str(waybill):
            continue
        if record.get("status") != "已确认" or not record.get("最终结论"):
            continue
        if record.get("无效原因"):
            continue
        piece = _to_int(str(record.get("受损件序号")))
        if not piece:
            continue
        current = accepted.get(piece)
        if current is None or int(record.get("id", 0)) > int(current.get("id", 0)):
            accepted[piece] = record
    return accepted


def rejected_for_waybill(waybill: str) -> list[dict[str, Any]]:
    return [
        record for record in store.rows("damage_verification")
        if str(record.get("关联运单")) == str(waybill)
        and (record.get("status") == "已失效" or record.get("无效原因"))
    ]


def pending_for_waybill(waybill: str) -> list[dict[str, Any]]:
    return [
        record for record in store.rows("damage_verification")
        if str(record.get("关联运单")) == str(waybill)
        and record.get("status") in ("草稿", "待确认")
        and not record.get("最终结论")
    ]


def _conclusion_view(record: dict[str, Any], delegation: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "受损件序号": _to_int(str(record.get("受损件序号"))),
        "受理编号": record.get("受理编号"),
        "质检员": record.get("质检员"),
        "经办归属": record.get("经办归属"),
        "确认人": record.get("确认人"),
        "确认归属": record.get("确认归属"),
        "委托单号": record.get("委托单号"),
        "核验结论": record.get("核验结论"),
        "证据摘要": record.get("证据摘要"),
        "授权状态": (delegation or {}).get("授权状态"),
        "提交时间": record.get("提交时间"),
        "确认时间": record.get("确认时间"),
    }


def damage_summary(receipt: dict[str, Any]) -> dict[str, Any]:
    """构造可交给收货方核对的货损代办回执。"""
    waybill = str(receipt.get("运单号") or "")
    note = str(receipt.get("异常备注") or "")
    required, info = required_pieces(waybill, note)
    accepted = conclusions_for_waybill(waybill)
    adopted = []
    for piece in required:
        record = accepted.get(piece)
        if record:
            adopted.append(_conclusion_view(record, _delegation_for(record)))
    unresolved = [piece for piece in required if piece not in accepted]

    not_adopted = []
    for record in rejected_for_waybill(waybill):
        piece = _to_int(str(record.get("受损件序号")))
        if piece in required or piece in accepted:
            view = _conclusion_view(record, _delegation_for(record))
            view["未采用原因"] = record.get("无效原因") or "核验未生效"
            not_adopted.append(view)

    delegations = []
    for delegation in _waybill_delegations(waybill):
        delegations.append({
            "授权编号": delegation.get("授权编号"),
            "委托人": delegation.get("委托人"),
            "质检员": delegation.get("质检员"),
            "破损件数": delegation.get("破损件数"),
            "受权件序号": delegation_scope(delegation),
            "授权状态": delegation.get("授权状态") or delegation.get("status"),
            "已受理件数": delegation.get("已受理件数", 0),
            "无效结论件数": delegation.get("无效结论件数", 0),
        })

    if not required:
        verdict = "异常备注未涉及需要核验的货损件，允许正常结案"
    elif unresolved:
        verdict = f"仍有{len(unresolved)}件货损尚未形成有效结论，暂不能结案"
    else:
        verdict = "全部受损件均已有生效的最终核验，允许结案"

    return {
        "回执编号": f"DDR-{int(receipt.get('id') or 0):04d}",
        "运单号": waybill,
        "收货人": receipt.get("收货人"),
        "签收时间": receipt.get("签收时间"),
        "异常备注": note,
        "备注判定": info,
        "授权范围": delegations,
        "需要核验件": required,
        "已核验件": sorted(piece for piece in required if piece in accepted),
        "未形成有效结论件数": len(unresolved),
        "未形成有效结论件": unresolved,
        "结论采纳": adopted,
        "未采用结论": not_adopted,
        "待核验记录数": len(pending_for_waybill(waybill)),
        "允许结案": not unresolved,
        "判定说明": verdict,
    }


def refresh_delegation_counters(delegation: dict[str, Any]) -> None:
    """在同一事务内重算某份授权的受理、待核验与无效结论计数。"""
    ref = str(delegation.get("授权编号") or "")
    records = [
        record for record in store.rows("damage_verification")
        if str(record.get("委托单号")) == ref
    ]
    accepted = {
        _to_int(str(record.get("受损件序号")))
        for record in records
        if record.get("status") == "已确认" and record.get("最终结论")
    }
    pending = {
        _to_int(str(record.get("受损件序号")))
        for record in records
        if record.get("status") in ("草稿", "待确认") and not record.get("最终结论")
    }
    invalid = {
        _to_int(str(record.get("受损件序号")))
        for record in records
        if record.get("status") == "已失效" or record.get("无效原因")
    }
    delegation["已受理件数"] = len({piece for piece in accepted if piece})
    delegation["待核验件数"] = len({piece for piece in pending if piece})
    delegation["无效结论件数"] = len({piece for piece in invalid if piece})
    delegation["有效结论件数"] = len({piece for piece in accepted if piece})


def unresolved_receipt_pieces() -> int:
    """所有签收单中尚未形成有效结论的货损件数，用于拦截付款审批。"""
    total = 0
    for receipt in store.rows("receipt"):
        if receipt.get("status") == "已撤回":
            continue
        total += damage_summary(receipt)["未形成有效结论件数"]
    return total


def is_delegate(actor: str | None) -> bool:
    actor = str(actor or "").strip()
    if not actor:
        return False
    return any(
        str(delegation.get("质检员") or "").strip() == actor
        for delegation in store.rows("damage_delegation")
    )
