"""请求级经办人上下文：让统一资源路由把操作人传给领域服务，且并发请求互不干扰。"""
from __future__ import annotations

from contextvars import ContextVar

current_actor: ContextVar[str | None] = ContextVar("current_actor", default=None)
current_action_values: ContextVar[dict | None] = ContextVar("current_action_values", default=None)

_ACTOR_KEYS = ("经办人", "操作人", "actor", "operator", "办理人")


def actor_from(values: dict | None = None) -> str | None:
    """从显式值或请求上下文中取经办人，兼容中英文字段名。"""
    for key in _ACTOR_KEYS:
        if values and values.get(key):
            return str(values[key]).strip()
    actor = current_actor.get()
    return str(actor).strip() if actor else None


def strip_actor(values: dict) -> dict:
    """经办人只用于权限判定，不能作为普通业务字段落库。"""
    return {key: value for key, value in values.items() if key not in _ACTOR_KEYS}


def action_remark() -> str | None:
    """取当前动作请求携带的说明，供领域服务补充审计信息。"""
    values = current_action_values.get() or {}
    remark = values.get("remark")
    return str(remark).strip() if remark else None


def header_actor(value: str | None) -> str | None:
    """HTTP 头按 latin-1 解码，中文经办人需要还原成 UTF-8。"""
    if not value:
        return None
    try:
        return value.encode("latin-1").decode("utf-8").strip()
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value.strip()
