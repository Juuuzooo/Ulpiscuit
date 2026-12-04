"""Validation at the boundary between model output and workspace records."""

import ctypes
import ctypes.util
import re
import sys
from functools import lru_cache

from .errors import ModelError


HANDOFF_LIMIT = 130


@lru_cache(maxsize=1)
def _break_iterator_api():
    # ICU's character break iterator applies UAX #29 extended grapheme boundaries.
    if sys.platform == "win32":
        library_name = "icu.dll"  # Provided by Windows 10 1903 and later.
    else:
        library_name = ctypes.util.find_library("icucore" if sys.platform == "darwin" else "icuuc")
    if not library_name:
        raise ModelError("系统缺少 ICU 字符分段库，无法核对接续摘要长度。")
    try:
        library = ctypes.CDLL(library_name)
        # Linux ICU commonly versions its public symbols, e.g. ubrk_open_72.
        match = re.search(r"\.so\.(\d+)", library_name)
        suffix = "_" + match.group(1) if match and not hasattr(library, "ubrk_open") else ""
        begin = getattr(library, "ubrk_open" + suffix)
        advance = getattr(library, "ubrk_next" + suffix)
        close = getattr(library, "ubrk_close" + suffix)
    except (OSError, AttributeError) as exc:
        raise ModelError("系统 ICU 缺少字符分段接口，无法核对接续摘要长度。") from exc
    begin.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int32,
                      ctypes.POINTER(ctypes.c_int32))
    begin.restype = ctypes.c_void_p
    advance.argtypes = (ctypes.c_void_p,)
    advance.restype = ctypes.c_int32
    close.argtypes = (ctypes.c_void_p,)
    close.restype = None
    return begin, advance, close


def _count(text, stop_after=None):
    encoding = "utf-16-le" if sys.byteorder == "little" else "utf-16-be"
    try:
        encoded = text.encode(encoding)
    except UnicodeEncodeError:
        raise ModelError("摘要含无效的 Unicode 字符。") from None
    begin, advance, close = _break_iterator_api()
    error = ctypes.c_int32()
    # Explicit UTF-16 length also handles embedded NUL characters.
    data = ctypes.create_string_buffer(encoded)
    iterator = begin(0, b"root", data, len(encoded) // 2, ctypes.byref(error))
    try:
        if error.value > 0 or not iterator:
            raise ModelError("系统 ICU 无法核对接续摘要长度。")
        count = 0
        while advance(iterator) != -1:
            count += 1
            if count == stop_after:
                break
        return count
    finally:
        if iterator:
            close(iterator)


def grapheme_count(text):
    return _count(text)


def validate_handoff(text):
    if not isinstance(text, str) or not text.strip():
        raise ModelError("模型未返回有效的接续摘要。")
    if _count(text, HANDOFF_LIMIT + 1) > HANDOFF_LIMIT:
        raise HandoffTooLong("模型返回的接续摘要超过 130 个可见字符。")
    return text


class HandoffTooLong(ModelError):
    """Only a length violation warrants another compression call."""


def _valid_text(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _source_value_pattern(value):
    if value.isdecimal():
        # A normalized "7" inside "007" does not substantiate a note with value "7".
        return r"(?<!\d)" + re.escape(value) + r"(?!\d)"
    if value.lower().startswith(("https://", "http://")):
        # A prefix ending before '?', '&', or another URL character is incomplete.
        boundary = r"(?=$|[^A-Za-z0-9_.~:/?#@&*+=%\-]|[.](?=\s|$))"
        return re.escape(value) + boundary
    return re.escape(value)


def _has_source_value(text, value):
    return re.search(_source_value_pattern(value), text) is not None


def replace_source_value(text, value, replacement):
    """Replace only occurrences that would qualify as this exact note value."""
    return re.sub(_source_value_pattern(value), lambda _: replacement, text)


def _check_events(events, user_text, notes):
    if not isinstance(events, list):
        raise ModelError("模型返回的事件证据必须为列表。")
    user_values = {note["value"] for note in notes if note["source"] == "user"}
    for event in events:
        required = {"title", "quote", "notes", "major"}
        if (not isinstance(event, dict) or event.keys() not in (required, required | {"summary"})
                or not _valid_text(event["title"]) or not _valid_text(event["quote"])
                or event["quote"] not in user_text or ("summary" in event and not _valid_text(event["summary"]))):
            raise ModelError("具体事项缺少本轮用户的原文证据。")
        if (not isinstance(event["notes"], list)
                or any(not isinstance(value, str) or value not in user_values for value in event["notes"])):
            raise ModelError("具体事项引用了未核验的用户笔记原值。")
        if "summary" in event:
            for value in event["notes"]:
                if (value.lower().startswith(("https://", "http://")) or re.fullmatch(r"[+\d() -]+", value)):
                    if _has_source_value(event["summary"], value):
                        raise ModelError("事件简述重复了应由笔记保存的精确原值，可重试本轮。")
        major = event["major"]
        if major is None:
            continue
        if (not isinstance(major, dict) or major.keys() != {"impact", "cause", "result"}
                or not all(_valid_text(value) for value in major.values())
                or major["impact"] == "未知" or major["impact"] not in event["quote"]
                or any(major[k] != "未知" and major[k] not in event["quote"] for k in ("cause", "result"))):
            raise ModelError("重大事项的影响、成因或结果缺少用户原文依据。")
    check_note_attribution(events, user_text)


def check_note_attribution(events, user_text):
    """A value mentioned only inside another event's quote cannot substantiate this one."""
    if len(events) < 2:
        return
    for event in events:
        outside = [value for value in event["notes"] if not _has_source_value(event["quote"], value)]
        if not outside:
            continue
        remaining = user_text
        for other in events:
            if other["quote"] != event["quote"]:
                remaining = remaining.replace(other["quote"], " ")
        if any(not _has_source_value(remaining, value) for value in outside):
            raise ModelError("这条笔记的原值只出现在另一件事的引文中。")


_LEGACY_TEXT_FIELDS = ("subject", "event", "outcome")


def summary_text(record):
    """Render the conversational memory, including records saved by older hosts."""
    if "summary" in record:
        return record["summary"]
    subject, event, outcome = (record[key] for key in _LEGACY_TEXT_FIELDS)
    emphasis = "重点：" if record["important"] else ""
    return f"{emphasis}{subject}：{event}\n{outcome}"


def validate_summary(summary, latest, *, require_events=False, allow_legacy=False):
    if not isinstance(summary, dict) or not isinstance(summary.get("notes"), list):
        raise ModelError("模型短期总结的字段或类型有误，可重试本轮。")
    if require_events and "events" not in summary:
        raise ModelError("模型短期总结缺少事件证据列表，可重试本轮。")
    body_fields = summary.keys() - {"notes", "events"}
    if body_fields == {"summary"}:
        valid = _valid_text(summary["summary"])
    elif allow_legacy and body_fields == {*_LEGACY_TEXT_FIELDS, "important"}:
        valid = type(summary["important"]) is bool and all(_valid_text(summary[k]) for k in _LEGACY_TEXT_FIELDS)
    else:
        valid = False
    if not valid:
        raise ModelError("模型短期总结的字段或类型有误，可重试本轮。")
    sources = {"user": latest["message"], "assistant": latest["reply"]}
    for note in summary["notes"]:
        if (not isinstance(note, dict) or note.keys() != {"source", "value"}
                or note["source"] not in ("user", "assistant") or not _valid_text(note["value"])):
            raise ModelError("模型返回了无效的笔记字段，可重试本轮。")
        if not _has_source_value(sources[note["source"]], note["value"]):
            raise ModelError("模型返回的笔记无法在标注的原文中逐字找到，可重试本轮。")
    if "events" in summary:
        _check_events(summary["events"], sources["user"], summary["notes"])
    return summary
