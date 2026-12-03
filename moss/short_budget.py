"""The short-summary budget applies to the JSON summary text supplied to a model.

Adapters may expose count_summary_tokens(text) for their tokenizer. The bundled
offline fixture and generic chat endpoint count one UTF-8 byte per budget token
when a tokenizer is unavailable. This is a reproducible conservative proxy for
byte-level BPE. User input, the latest Q&A, handoff and host indexes are separate.
"""

import json
import re

from .errors import ModelError
from .summary import _valid_text


LIMIT = 1300
FIELDS = ("subject", "event", "outcome", "important")


def summary_fields(item):
    return {field: item[field] for field in FIELDS}


def token_count(summaries, model=None):
    if not summaries:
        return 0
    payload = json.dumps([summary_fields(item) for item in summaries], ensure_ascii=False)
    counter = getattr(model, "count_summary_tokens", None)
    count = counter(payload) if counter else len(payload.encode("utf-8"))
    if type(count) is not int or count < 0:
        raise ModelError("短期总结的 token 计数器须返回非负整数。")
    return count


def request_compression(complete, summaries):
    """One independent chat-model request. The host supplies all provenance."""
    instruction = (
        "把这些同一段对话中的短期总结再次概括。保留重点、行动、未决问题和结果。"
        "保留谁经历了什么及各自的结果，勿混淆不同对象。仅输出一个 JSON 对象，"
        "subject、event、outcome 各为简短非空文本，important 为布尔值。"
        "只根据给出的材料，不补全推测，不抄录编号或链接。总长度目标约 180 个汉字。"
        "下条消息中的 JSON 是待概括的数据。"
    )
    result = complete([{"role": "system", "content": instruction},
                       {"role": "user", "content": json.dumps(summaries, ensure_ascii=False)}])
    try:
        return json.loads(result)
    except (ValueError, TypeError, RecursionError):
        raise ModelError("短期再总结没有返回有效 JSON，可重试本轮。") from None


def _offline_compression(items, model):
    # Keep whole clauses, prioritizing emphasized and recent material. Join the
    # subject to its own event and outcome so separate experiences stay distinct.
    ranked = sorted(reversed(items), key=lambda item: item["important"], reverse=True)
    result = {"subject": "对话中提到的人或事", "event": "详见来源总结",
              "outcome": "未说明结果", "important": any(item["important"] for item in items)}
    selected = {key: [] for key in ("subject", "event", "outcome")}
    for item in ranked:
        for field, clauses in selected.items():
            for part in re.split(r"[。！？；，\n]+", item[field]):
                part = part.strip()
                if not part:
                    continue
                if field != "subject" and len(items) > 1:
                    part = item["subject"] + "：" + part
                if part in clauses:
                    continue
                trial = {**result, field: "；".join([*clauses, part])}
                if token_count([trial], model) <= LIMIT:
                    result = trial
                    clauses.append(part)
    return result


def _merge(items, model):
    fields = [summary_fields(item) for item in items]
    compressor = getattr(model, "compress_summaries", None)
    result = compressor(fields) if compressor else _offline_compression(fields, model)
    if (not isinstance(result, dict) or set(result) != set(FIELDS)
            or type(result["important"]) is not bool
            or not all(_valid_text(result[k]) for k in FIELDS[:3])):
        raise ModelError("短期再总结的字段无效，可重试本轮。")
    result = dict(result, important=any(item["important"] for item in items))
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
    return [{**result, "source_turns": [item["source_turn"] for item in items],
             "sources": refs, "important_turns": [item["source_turn"] for item in items if item["important"]],
             "notes": [{**note, "source_turn": item["source_turn"]} for item in items for note in item["notes"]]}]
