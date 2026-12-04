"""The short-summary budget applies to the JSON summary text supplied to a model.

Adapters may expose count_summary_tokens(text) for their tokenizer. The bundled
offline fixture and generic chat endpoint count one UTF-8 byte per budget token
when a tokenizer is unavailable. This is a reproducible conservative proxy for
byte-level BPE. User input, the latest Q&A, handoff and host indexes are separate.
"""

import json
import re

from .errors import ModelError
from .summary import _valid_text, summary_text


LIMIT = 1300


def token_count(summaries, model=None):
    if not summaries:
        return 0
    payload = json.dumps([summary_text(item) for item in summaries], ensure_ascii=False)
    counter = getattr(model, "count_summary_tokens", None)
    count = counter(payload) if counter else len(payload.encode("utf-8"))
    if type(count) is not int or count < 0:
        raise ModelError("短期总结的 token 计数器须返回非负整数。")
    return count


def request_compression(complete, summaries):
    """One independent chat-model request. The host supplies all provenance."""
    instruction = (
        "把按时间排列的短期记忆合写成一段更简短的自然语言记忆，供之后接着交谈。"
        "根据内容决定值得保留什么，分清各方的说法，原文未确定的事保持未定。"
        "措辞影响理解时可保留必要原话。精确编号和链接另存于笔记。"
        "目标约 180 个汉字，只输出摘要正文。下条消息中的 JSON 数组是待概括的数据。"
    )
    result = complete([{"role": "system", "content": instruction},
                       {"role": "user", "content": json.dumps(summaries, ensure_ascii=False)}])
    if not _valid_text(result):
        raise ModelError("短期再总结没有返回有效正文，可重试本轮。")
    return result.strip()


def _offline_compression(items, model):
    # Recent material and previously flagged legacy records get first choice.
    # Render the sentences in source order even when selecting them by priority.
    priority = sorted(range(len(items)), key=lambda i: (bool(items[i].get("important")), i), reverse=True)
    selected = {}
    seen = set()
    for i in priority:
        parts = re.split(r"(?<=[。！？；])|\n+", summary_text(items[i]))
        for j, part in enumerate(parts):
            part = part.strip()
            if not part or part in seen:
                continue
            seen.add(part)
            selected[i, j] = part
            text = " ".join(selected[key] for key in sorted(selected))
            if token_count([{"summary": text}], model) > LIMIT:
                del selected[i, j]
    return " ".join(selected[key] for key in sorted(selected)) or "此前有一段较长的对话，细节需要再确认。"


def _merge(items, model):
    compressor = getattr(model, "compress_summaries", None)
    result = compressor([summary_text(item) for item in items]) if compressor else _offline_compression(items, model)
    if not _valid_text(result):
        raise ModelError("短期再总结没有返回有效正文，可重试本轮。")
    result = {"summary": result.strip()}
    if token_count([result], model) > LIMIT:
        raise ModelError("模型再次概括后仍超过 1300 tokens，可重试本轮。")
    return result


def bounded(summaries, model=None):
    # Event evidence includes exact quotes and values. Keep it in durable source
    # records for later archive, outside the short input to judgment and drafting.
    items = [{key: value for key, value in row.items() if key != "events"} for row in summaries]
    if token_count(items, model) <= LIMIT:
        return items

    # Bound each re-summary request even after opening a long-running workspace.
    # A single oversized historical record still needs its original contents.
    partials = []
    batch = []
    batch_tokens = 0
    for item in items:
        size = token_count([item], model)
        if batch and batch_tokens + size > 4 * LIMIT:
            partials.append(_merge(batch, model))
            batch = []
            batch_tokens = 0
        batch.append(item)
        batch_tokens += size
    partials.append(_merge(batch, model))
    result = partials[0]
    for part in partials[1:]:
        result = _merge([result, part], model)

    refs = [{key: item[key] for key in ("source_turn", "record_id", "version")} for item in items]
    legacy_important = [item["source_turn"] for item in items if item.get("important")]
    if legacy_important:
        result["important_turns"] = legacy_important
    return [{**result, "source_turns": [item["source_turn"] for item in items], "sources": refs,
             "notes": [{**note, "source_turn": item["source_turn"]} for item in items for note in item["notes"]]}]
