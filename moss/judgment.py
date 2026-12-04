"""Contract and deterministic replay model for a single pre-draft memory decision."""

import re

from .errors import ModelError
from .events import _activity, _time_conflicts, extract_events
from .summary import _check_events, _has_source_value, _valid_text, check_note_attribution, summary_text


EXACT = re.compile(r"""https?://[^\s<>"'，。！？；、（）【】「」“”]+|[0-9]+""", re.IGNORECASE)
_NAME = re.compile(r"(?:姓名(?:是|为)?|(?:老师|联系人)(?:叫|名叫|是))\s*[:：]?\s*([\u4e00-\u9fff]{2,6})(?=[\s，。、；！？,;]|$)")
_FIELDS = {"url": r"网址|链接|网站|地址", "number": r"编号|号码|电话|序号", "name": r"姓名|名字|叫什么"}
_LABELS = {"url": "链接", "number": "编号", "name": "姓名"}
_DAY = re.compile(r"(?:星期|周)([一二三四五六日天末])")
_TOPICS = re.compile(r"拉坯|上釉|陶艺|手捏|绘画|素描|音乐|编程|烘焙|木工|摄影|舞蹈")
_QUOTED_ROLE = re.compile(r"角色(?:的)?台词|角色(?:说|自述)|小说(?:中|里)|剧本(?:中|里)|这是台词")
_QUOTED_OTHER = re.compile(r"(?:朋友|同事|室友|同学|家人)(?:说|告诉我)[：:“\"]")
_QUESTION = re.compile(r"[？?]|呢[。！]?$|是什么|是多少|在哪里|是哪[一门个]|叫什么|发给我|再发|找出|帮我找")
_CONTINUING = re.compile(r"还没(?:有)?(?:讲|说)完|还在(?:讲|说)|还有.{0,9}(?:没说|没讲)|想接着(?:讲|说)|让我说完")
_HELP = re.compile(r"陪我练|帮我(?:练|想|分析|决定|选|梳理)|给我.{0,6}(?:建议|选项)|怎么(?:办|搬)|一起练")
_INTERRUPTED = re.compile(r"给建议|打断|急着(?:复盘|分析)|说不下去|先别(?:分析|给建议)")
_SCENES = ("复试", "面试", "落选", "分别", "告别", "搬家", "做决定", "选项")
_NOT_A_CHANGE = re.compile(r"(?:如果|假如|假设|要是|例如|举例|会怎样|不要|不想|不应|不打算|别把|先别|不必|不用)")


def _correction_allowed(message):
    return not (_NOT_A_CHANGE.search(message) or _QUOTED_ROLE.search(message) or _QUOTED_OTHER.search(message))


def exact_values(text):
    matches = [(m.start(), m.group()) for m in EXACT.finditer(text)]
    matches.extend((m.start(1), m[1]) for m in _NAME.finditer(text))
    return list(dict.fromkeys(value for _, value in sorted(matches)))


def empty_judgment():
    return {"reference": {"status": "none", "ids": [], "reason": "本轮没有明确的事件指代"},
            "fields": [], "events": [], "feedback": [], "rules": [], "intent": "other"}


class ShortReadError(ModelError):
    """A model selected an invalid short-term memory source."""


def short_read_sources(latest, summaries):
    sources = {source for summary in summaries
               for source in (summary.get("source_turns") or [summary["source_turn"]])}
    if latest:
        sources.add(latest["request_id"])
    return sources


def _require(condition, detail, *, error_type=ModelError):
    if not condition:
        raise error_type("答前记忆判断无效：" + detail + "。")


def validate_judgment(plan, message, index, *, latest=None, summaries=()):
    """Verify the model's references, provenance, note values, and rule versions."""
    required = empty_judgment().keys()
    _require(isinstance(plan, dict) and required <= plan.keys()
             and plan.keys() <= required | {"correction", "short_reads"}, "字段不完整或含未知字段")
    ref = plan["reference"]
    _require(isinstance(ref, dict) and ref.keys() == {"status", "ids", "reason"}
             and _valid_text(ref["reason"]), "事件指代缺少理由")
    status, ids = ref["status"], ref["ids"]
    event_ids = {event["record_id"] for event in index["events"]}
    _require(isinstance(ids, list) and all(isinstance(i, str) and i in event_ids for i in ids)
             and len(set(ids)) == len(ids), "含工作区索引之外或重复的事件")
    _require((status in ("none", "new") and not ids) or (status == "existing" and len(ids) == 1)
             or (status == "ambiguous" and len(ids) > 1), "事件指代状态与候选数不符")
    _require(plan["intent"] in ("listen", "help", "recall", "other"), "意图未知")
    for key in ("fields", "rules", "events", "feedback"):
        _require(isinstance(plan[key], list), key + " 应为数组")
    _require(all(isinstance(f, str) and f in _FIELDS for f in plan["fields"])
             and len(set(plan["fields"])) == len(plan["fields"]), "笔记字段未知或重复")
    _require(status not in ("none", "ambiguous") or not plan["events"], "指代未决时不能计入事件证据")
    _require(status != "new" or bool(plan["events"]), "新事件缺少来源")
    mentions = set()
    for event in plan["events"]:
        _require(isinstance(event, dict) and {"title", "summary", "quote", "notes", "major", "speaker",
                 "experiencer"} <= event.keys() and event["speaker"] == "user"
                 and event["experiencer"] in ("user", "character", "other", "unknown"), "事件归属无效")
        base = {k: event[k] for k in ("title", "summary", "quote", "notes", "major")}
        _require(isinstance(base["notes"], list) and all(_valid_text(v) and _has_source_value(message, v)
                 for v in base["notes"]), "事件笔记必须逐字出自本条消息")
        _check_events([base], message, [{"source": "user", "value": v} for v in base["notes"]])
        assigned = event.get("record_id")
        _require(assigned is None or (isinstance(assigned, str) and assigned in event_ids
                 and (status != "existing" or assigned == ids[0])), "证据归到了未选中的事件")
        _require(event["experiencer"] == "user" or event["major"] is None, "重大生活影响的经历者不符")
        # The speaker label can precede the excerpt returned by the model.
        position = message.index(event["quote"])
        attributed = re.split(r"[\n。！？]", message[:position])[-1] + event["quote"]
        if _QUOTED_ROLE.search(attributed) or _QUOTED_OTHER.search(attributed):
            _require(event["experiencer"] != "user", "转述或台词被归为用户经历")
        key = (event["title"], event["quote"], event["experiencer"])
        _require(key not in mentions, "同一引用被作为多条证据")
        mentions.add(key)
    check_note_attribution(plan["events"], message)
    for item in plan["feedback"]:
        _require(isinstance(item, dict) and all(_valid_text(item.get(k)) for k in ("scope", "action", "quote"))
                 and item["quote"] in message and item.get("kind") in ("listen", "help", "other"), "反馈缺少本轮原话或适用范围")
    rules = {r["record_id"]: r for r in index["rules"]}
    seen = set()
    for selection in plan["rules"]:
        _require(isinstance(selection, dict), "规则选择必须为对象")
        key = selection.get("record_id")
        _require(isinstance(key, str) and key in rules and key not in seen and _valid_text(selection.get("reason"))
                 and type(selection.get("version")) is int and selection["version"] == rules[key]["version"],
                 "规则依据不在当前有效版本内")
        seen.add(key)
        counter = selection.get("counterevidence")
        _require(counter is None or (isinstance(counter, str) and counter in message), "限制依据须引用本轮原话")
    chosen_short = plan.get("short_reads", [])
    sources = short_read_sources(latest, summaries)
    _require(isinstance(chosen_short, list), "短期读取应为数组", error_type=ShortReadError)
    seen_short = set()
    for short in chosen_short:
        _require(isinstance(short, dict) and short.keys() == {"source_turn", "reason"}
                 and _valid_text(short["source_turn"]) and short["source_turn"] in sources
                 and short["source_turn"] not in seen_short and _valid_text(short["reason"]),
                 "短期读取引用无效", error_type=ShortReadError)
        seen_short.add(short["source_turn"])
    correction = plan.get("correction")
    if correction is not None:
        _require(_correction_allowed(message) and isinstance(correction, dict)
                 and status == "existing" and correction.get("record_id") == ids[0]
                 and all(_valid_text(correction.get(k)) for k in ("field", "old", "value", "quote"))
                 and correction["field"] in _FIELDS and correction["quote"] in message
                 and correction["old"] != correction["value"]
                 and all(_has_source_value(correction["quote"], correction[k]) for k in ("old", "value")),
                 "笔记更正缺少明确的原值、新值或事件")
    return plan


def _event_matches(text, candidates):
    """Match explicit qualifiers first; never break a tie by index order."""
    day = _DAY.search(text)
    activity = _activity(text)
    topics = set(_TOPICS.findall(text))
    candidates = [c for c in candidates if not _time_conflicts(text, c["title"])]
    if "课" in text or topics:
        candidates = [c for c in candidates if re.search(r"课|工作坊", c["title"])]
    named = [c for c in candidates if c["title"] in text]
    if named:
        longest = max(len(c["title"]) for c in named)
        return [c for c in named if len(c["title"]) == longest]
    matches = []
    for event in candidates:
        title = event["title"]
        if activity and activity.named and activity.title not in title:
            continue
        other_day = _DAY.search(title)
        if day and (not other_day or other_day[1].replace("天", "日") != day[1].replace("天", "日")):
            continue
        if topics and not topics.issubset(set(_TOPICS.findall(title))):
            continue
        matches.append(event)
    return matches


def _set_reference(plan, status, matches, reason):
    plan["reference"] = {"status": status, "ids": [e["record_id"] for e in matches], "reason": reason}


def _recall(plan, message, candidates, pending):
    prose = EXACT.sub(" ", message)  # A query string inside a supplied URL is not a user question.
    fields = [field for field, pattern in _FIELDS.items() if re.search(pattern, prose)]
    question = bool(fields and (_QUESTION.search(prose) or re.search(r"(?:上次|之前|那门|刚才).{0,15}(?:链接|编号|名字)$", prose)))
    confirmation = bool(pending and len(message.strip()) <= 26 and not exact_values(message)
                        and not re.search(r"报名|新增|参加|今天我|记[一下]|另外|一门新的", message)
                        and (_DAY.search(message) or _TOPICS.search(message)
                             or re.search(r"那[门堂个]|第[一二]个", message)))
    generic_reference = bool(re.search(r"(?:上次|之前)?(?:那|这)(?:一)?(?:门|堂)课", message))
    if not question and not confirmation and not generic_reference:
        return False
    if confirmation and not question:
        candidates = [c for c in candidates if c["record_id"] in pending["ids"]]
        fields = pending["fields"]
    plan["intent"] = "recall"
    plan["fields"] = fields
    ordinal = re.fullmatch(r"(?:是)?第([一二])个[。！]?", message.strip())
    if ordinal and confirmation:
        position = "一二".index(ordinal[1])
        matches = candidates[position:position + 1]
    else:
        matches = _event_matches(message, candidates)
    if len(matches) == 1:
        _set_reference(plan, "existing", matches, "用户回指唯一匹配的具体事项")
        # A user's explicit confirmation identifies an event. A system lookup alone does not.
        if (confirmation or generic_reference) and not question:
            plan["events"].append({"title": matches[0]["title"], "summary": "用户确认所指为" + matches[0]["title"],
                                   "quote": message, "notes": [], "major": None, "speaker": "user", "experiencer": "user"})
    elif matches:
        _set_reference(plan, "ambiguous", matches, "多件事项均符合本轮描述，须确认后再读笔记")
    else:
        _set_reference(plan, "none", [], "索引中没有符合描述的事项")
    return True


def _narrative(plan, message, candidates):
    values = exact_values(message)
    notes = [{"source": "user", "value": v} for v in values]
    events = extract_events(message, notes)
    experiencer = "character" if _QUOTED_ROLE.search(message) else "other" if _QUOTED_OTHER.search(message) else "user"
    for event in events:
        event.update(speaker="user", experiencer=experiencer)
        if experiencer != "user":
            event["major"] = None
            continue
        # A date/venue qualified activity, or repeated explicit life event, can identify an event.
        matches = [c for c in candidates if c["title"] == event["title"]]
        specific = _DAY.search(event["quote"]) or event["major"] or re.search(r"上次|那门|同一|之前", event["quote"])
        topic = _TOPICS.search(event["title"])
        if topic and topic.start() > 0:
            specific = True
        if len(matches) == 1 and specific and not re.search(r"另.{0,2}一|别的|不同", event["quote"]):
            event["record_id"] = matches[0]["record_id"]
    if not events:
        return
    plan["events"] = events
    identified = {e.get("record_id") for e in events}
    if None not in identified and len(identified) == 1:
        matches = [c for c in candidates if c["record_id"] in identified]
        _set_reference(plan, "existing", matches, "本轮明确再次陈述了同一事项")
    else:
        _set_reference(plan, "new", [], "本轮陈述了有来源的具体事项")


def _behavior(plan, message, latest, summaries, handoff, rules):
    previous = latest["message"] if latest else ""
    # Only short-window evidence can connect an unnamed continuation to an earlier topic.
    recent = [previous, *(summary_text(s) for s in reversed(summaries)), handoff or ""]
    context = next((text for text in recent if any(s in text for s in _SCENES)), "")
    if _HELP.search(message):
        plan["intent"] = "help"
    elif _CONTINUING.search(message):
        plan["intent"] = "listen"
    scope = next((s for s in _SCENES if s in message), None)
    if not scope:
        scope = next((s for s in _SCENES if s in context), "这次讲述")
    feedback = None
    if _INTERRUPTED.search(message) and (_CONTINUING.search(message) or "说不下去" in message):
        feedback = ("listen", "让用户把经历讲完；用户明确求助时再一起想办法")
    elif re.search(r"(?:等我|听我|让我)说完", message) and re.search(r"才|谢谢|想明白|有帮助", message):
        feedback = ("listen", "用户还想讲这件事时给对方继续说的空间")
    elif re.search(r"选项|选择|办法", message) and re.search(r"帮到了我|有帮助|帮了我|很有用", message):
        feedback = ("help", "用户明确求助做决定时，一起列出可选做法")
    if feedback and not _QUOTED_ROLE.search(message) and not _QUOTED_OTHER.search(message):
        plan["feedback"].append({"quote": message, "scope": "用户在谈" + scope, "kind": feedback[0], "action": feedback[1]})
    for rule in rules:
        kind = rule["kind"]
        intent = plan["intent"]
        reason, counter = None, None
        if kind == "persona" and (intent == "help" or any(s in message for s in ("落选", "难题", "困扰"))):
            reason = "本轮求助或在谈难处，参考人格条款的做法"
        elif kind == "habit" and rule["scope"] in message and intent not in ("listen", "help"):
            reason = "本轮明确提到了经复评习惯的适用情境"
        elif kind in ("listen", "help") and intent in ("listen", "help"):
            topics = [s for s in _SCENES if s in rule["scope"]]
            current = [s for s in _SCENES if s in message]
            same_topic = bool(set(topics) & set(current))
            related_context = any(s in context for s in topics) or (latest and rule.get("source_turn") == latest.get("request_id"))
            if same_topic or (not current and related_context):
                reason = "本轮仍在谈反馈所指的经历"
                if kind == "listen" and intent == "help":
                    counter = message
                    reason = "用户已明确求助，按原反馈的适用条件改为直接帮忙"
        if reason:
            plan["rules"].append({"record_id": rule["record_id"], "version": rule["version"],
                                  "reason": reason, "counterevidence": counter})


def offline_judgment(message, latest, summaries, handoff, index):
    plan = empty_judgment()
    candidates = index["events"]
    correction = re.search(r"(?:编号|号码)(?:原来是|写成了?|是|从|由)?\s*([0-9]+)\s*(?:不对|有误)?[，,]?\s*"
                           r"(?:更正为|改为|改成|应该是|应为)\s*([0-9]+)", message)
    if correction:
        if _correction_allowed(message):
            candidates = [c for c in candidates if "number" in c.get("fields", [])]
            matches = _event_matches(message, candidates)
            if len(matches) == 1:
                _set_reference(plan, "existing", matches, "用户明确给出了编号的旧值与更正值")
                plan["correction"] = {"record_id": matches[0]["record_id"], "field": "number",
                                      "old": correction[1], "value": correction[2], "quote": message}
            elif matches:
                _set_reference(plan, "ambiguous", matches, "需先确认要更正的事项")
    elif not _recall(plan, message, candidates, index.get("pending")):
        _narrative(plan, message, candidates)
    if plan["intent"] != "recall":
        _behavior(plan, message, latest, summaries, handoff, index["rules"])
    if latest and re.search(r"上一轮|上一条|刚才我说", message):
        plan["short_reads"] = [{"source_turn": latest["request_id"], "reason": "用户询问上一轮原话"}]
    return validate_judgment(plan, message, index, latest=latest, summaries=summaries)


def recall_reply(material):
    if material["intent"] != "recall":
        return None
    if material["reference"]["status"] == "ambiguous":
        return "，还是".join(c["title"] for c in material["choices"]) + "？"
    if not material["events"]:
        return "我还找不到对应的记录。你记得课程或事项的名称吗？"
    event = material["events"][0]
    parts = []
    for field in material["fields"]:
        values = list(dict.fromkeys(note["value"] for note in event["notes"] if note["field"] == field))
        if values:
            parts.append(_LABELS[field] + "是 " + "、".join(values))
        else:
            parts.append("还没有记下" + _LABELS[field])
    return event["title"] + "：" + "，".join(parts) + "。" if parts else event["summary"]


def _exact_in_reply(reply, field, value):
    if field == "number":
        prose = EXACT.sub(lambda match: "" if match.group().lower().startswith(("http://", "https://"))
                          else match.group(), reply)
        if not re.search(r"(?<![A-Za-z0-9_.+\-])" + re.escape(value) + r"(?![A-Za-z0-9_+\-]|\.\d)", prose):
            return False
        if value.isdecimal():
            claimed = re.findall(r"(?:编号|号码|序号|电话|或者?|也可能是)(?:现在)?[为是:：\s]*([0-9]+)", prose)
            if any(claim != value for claim in claimed):
                return False
        return True
    if field == "url":
        boundary = r"""(?=$|[\s，。！？；、（）【】「」“”<>"'\]\)]|[.,!;](?=\s|$)|\*{1,2}(?=\s|$))"""
        rest, found = re.subn(re.escape(value) + boundary, " ", reply)
        return bool(found) and not re.search(r"https?://", rest, re.IGNORECASE)
    return _has_source_value(reply, value)


def validate_final_reply(reply, material):
    """Only verified, uniquely resolved exact values may answer a field lookup."""
    if not _valid_text(reply):
        raise ModelError("校正模型未返回有效回复。")
    fields = material["fields"]
    if material["intent"] != "recall" or not fields:
        return reply
    resolved = material["reference"]["status"] == "existing" and len(material["events"]) == 1
    notes = material["events"][0]["notes"] if resolved else []
    missing = []
    for field in fields:
        values = set(n["value"] for n in notes if n["field"] == field)
        if len(values) == 1 and not _exact_in_reply(reply, field, next(iter(values))):
            raise ModelError("校正后的答复未保留已核实的笔记原值，可重试本轮。")
        if not values:
            missing.append(field)
    if missing:
        # Keep a suitable clarification; replace guesses with an answer grounded in the choices.
        evidence = " ".join([*(c["title"] for c in material["choices"]),
                             *(e["title"] for e in material["events"]), *(n["value"] for n in notes)])
        guesses = any(value not in evidence for value in exact_values(reply))
        qualified = re.search(r"[？?]|没有|未(?:记录|提供|找到)|缺少|尚缺|不确定|找不到|还需要|记不清", reply)
        if guesses or not qualified:
            return recall_reply(material)
    return reply


def help_reply(message):
    if "练" in message and re.search(r"复试|面试|练一道", message):
        return "好，我们来练一道复试题。请用两分钟介绍一个你亲自解决过的问题：你做了什么，结果怎样？"
    if "搬" in message:
        return "先把最重的那箱分轻些。两箱都封好后，先搬轻的一箱试试路线，再搬另一箱。"
    if "选" in message or "决定" in message:
        return "我们一起比较。你在考虑哪几个选项？你最在意它们的哪个区别？"
    return None
