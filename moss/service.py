"""Shared entry point for browser and in-process turns."""

import re
from datetime import datetime, timezone

from .persona import read_persona


def utc_now():
    return datetime.now(timezone.utc)


class Conversation:
    def __init__(self, store, model, clock=utc_now, *, persona_name=None):
        self.store = store
        if persona_name is None:
            persona_name = read_persona(store)["name"] if hasattr(store, "path") else store.name
        self.persona_name = persona_name
        bind = getattr(model, "with_persona", None)
        self.model = bind(persona_name) if callable(bind) else model
        self.clock = clock

    def state(self):
        latest, pending = self.store.snapshot()
        return {"workspace": self.store.name, "persona_name": self.persona_name, "mode": self.model.label,
                "latest": latest, "pending": pending}

    def send(self, request_id, message):
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
            raise ValueError("请求编号须为 1 至 80 位字母、数字、下划线或连字符。")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("请输入一条消息。")
        if len(message) > 16000:
            raise ValueError("每条消息最多 16000 个字符。")
        try:
            message.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("消息包含无效的 Unicode 字符。") from None
        return self.store.run_turn(request_id, message, self.clock, self.model)
