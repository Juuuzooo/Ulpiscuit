"""Send Ulpiscuit's model operations through DeepSeek Harness."""

import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from .errors import ModelError, TemporaryModelError
from .models import ModelPrompts


class DshModel(ModelPrompts):
    def __init__(self, harness, model, key, base_url=None):
        self.harness = harness
        self.model = model
        self.key = key
        self.base_url = base_url
        self.label = "DeepSeek Harness · " + model
        self.identity = "dsh:" + hashlib.sha256(
            json.dumps([base_url, model]).encode("utf-8")).hexdigest()

    @classmethod
    def from_env(cls):
        try:
            from deepseek_harness import DeepSeekHarness
        except ImportError:
            raise ValueError(
                "DSH 模式需要官方 SDK：python -m pip install deepseek-harness-sdk==0.2.3a3"
            ) from None
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise ValueError("DSH 模式需要在启动环境中设置 DEEPSEEK_API_KEY。")
        model = os.getenv("MOSS_DSH_MODEL", "deepseek-v4-flash").strip()
        if not model:
            raise ValueError("MOSS_DSH_MODEL 不能为空。")
        base_url = os.getenv("DEEPSEEK_BASE_URL", "").strip() or None
        if base_url:
            address = urlsplit(base_url)
            local = address.hostname in {"localhost", "127.0.0.1", "::1"}
            if (not address.hostname or address.username is not None or address.query
                    or address.fragment or address.scheme not in ({"http", "https"} if local else {"https"})):
                raise ValueError("DEEPSEEK_BASE_URL 须为 HTTPS 地址，本机测试可使用 HTTP。")
        return cls(DeepSeekHarness, model, key, base_url)

    def _complete(self, messages):
        from deepseek_harness.errors import HarnessError

        instruction, *conversation = messages
        # Each operation has its own system prompt, process and disposable session.
        # The JSON envelope also prevents user text from becoming a native DSH command.
        system_prompt = instruction["content"] + (
            "\n下一条消息是带角色标签的 JSON 消息序列。按原顺序理解，"
            "assistant 条目是已有回复，最后一个 user 条目是当前输入。不要额外输出说明或代码围栏。"
        )
        prompt = json.dumps(conversation, ensure_ascii=False)
        patch = Path(__file__).with_name("dsh.patch.yml")
        try:
            with TemporaryDirectory(prefix="ulpiscuit-dsh-") as folder:
                with closing(self.harness(
                    dsh_home=folder, cwd=folder, profile="sdk-minimal",
                    patches=(str(patch),), provider="deepseek-official",
                    model=self.model, api_key=self.key, base_url=self.base_url,
                    request_timeout_seconds=30,
                    env={"DSH_SYSTEM_PROMPT": system_prompt},
                )) as harness:
                    result = harness.run(prompt)
            reply = result.final_response
            if result.finish_reason != "completed" or not isinstance(reply, str) or not reply.strip():
                raise ModelError("DSH 未返回完整的模型回复，可重试本轮。")
            if len(reply.encode("utf-8")) > 1024 * 1024:
                raise ModelError("DSH 回复超出 1 MiB，可重试本轮。")
            return reply
        except ModelError:
            raise
        except TimeoutError:
            raise TemporaryModelError("DSH 响应超时，可重试本轮。", reason="timeout") from None
        except (HarnessError, RuntimeError, ValueError, OSError):
            raise ModelError("DSH 调用失败，请检查 SDK、模型和凭据后重试本轮。") from None
