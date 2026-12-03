"""Conservative, inspectable event rules for the offline demonstration model."""

import re
from typing import NamedTuple


# This fixture recognizes a small Chinese activity vocabulary and quoted names.
# The configured API model handles free-form event descriptions.
_COURSE = re.compile(r"(?:陶艺|拉坯|上釉|手捏|绘画|素描|音乐|编程|烘焙|木工|摄影|舞蹈)"
                     r"[\u4e00-\u9fff]{0,8}?(?:体验课|入门课|基础课|进阶课|工作坊|课程|课)")
_QUOTED = re.compile(r"《([^》]+)》|「([^」]+)」|“([^”]+)”")
_REFERENCE = re.compile(r"那(?:一)?(?:门|堂|场|次|件)|(?:上次|昨天|之前|刚才)(?:说的|提的|提到的|聊过的|聊的|那|的)")
_DISTINCT = re.compile(r"另(?:外)?一(?:门|堂|场|次|件)|另一|其他|其它|不同的|别的")
_WEEK = re.compile(r"(?:上上|下下|上|本|这|下)(?:一)?(?:个)?(?:星期|周)|第[一二三四五六七八九十0-9]+周")
_DAY = re.compile(r"(?:星期|周)[一二三四五六日天末]")
_ACTION = re.compile(r"(?:我|我们|今天|昨天|明天|上次|这周|下周).{0,18}?"
                     r"(?:参加|报名|打算|(?<!下)去了|想去|准备去|要去|遇到|完成|在看|看了|考虑|想起|计划|打球|散步|转行|搬家|辞职|入职|毕业|获得|拿到)")
_INTERVIEW = re.compile(r"(?P<exam>复试|面试)(?:中|时)?(?:落选了?|没(?:有)?通过|没过)")
_IMPACT = re.compile(r"(?P<result>我(?:们)?(?:因此|从此)?(?:换了城市|搬到了[^，。；！？]+|辞去了[^，。；！？]+|"
                     r"失去了工作|改变了职业方向|再也无法工作))|(?:彻底|根本上)改变了我的生活|"
                     r"(?:对我的生活产生了(?:重大|巨大)影响|我的生活发生了重大改变)")
_CAUSE = re.compile(r"(?:因为|由于)([^，。；！？]+?)(?:，|所以|因此|$)")
_STATEMENT = re.compile(r"[^。；！？\n]+")
_SEPARATOR = re.compile(r"[,，、]|以及|还有|并且|和")
_INTRO = re.compile(r"[，。；！？,:：\s]+|(?:报名(?:参加)?|参加|考虑|在看|又看|看了|想起|说起|提到|提起|去上|想学|报名去|去)(?:过|了)?")
_GENERIC = re.compile(r"我|你|他|这|那|上次|下次|昨天|今天|明天|周|星期|上回|之前|"
                      r"一种|一门|一堂|同一|另外|别的|喜欢|想|准备|打算|有趣|普通|基础|入门|进阶|体验")


class _Activity(NamedTuple):
    title: str
    course: str
    named: bool


def _activity(text):
    quoted = _QUOTED.search(text)
    if quoted:
        title = next(group for group in quoted.groups() if group)
        course = _COURSE.search(title)
        return _Activity(title, course.group() if course else "", True)
    course = _COURSE.search(text)
    if not course:
        return None
    # Preserve a venue/name qualifier such as 青禾 in 我报名了青禾陶艺课.
    prefix = _INTRO.split(text[:course.start()])[-1].removesuffix("的")
    day = _DAY.search(prefix)
    if day:
        week = _WEEK.search(prefix)
        schedule = day.group()
        if week and week.start() <= day.start():
            schedule = prefix[week.start():day.end()].replace("的", "")
        venue = prefix[:week.start() if week else day.start()]
        if _GENERIC.search(venue) or not re.fullmatch(r"[A-Za-z\u4e00-\u9fff]{2,12}", venue):
            venue = ""
        return _Activity(venue + schedule + course.group(), course.group(), bool(venue))
    named = bool(re.fullmatch(r"[A-Za-z\u4e00-\u9fff]{2,12}", prefix) and not _GENERIC.search(prefix))
    return _Activity((prefix if named else "") + course.group(), course.group(), named)


def _time_conflicts(left, right):
    for pattern in (_WEEK, _DAY):
        a = {s.replace("星期", "周").replace("天", "日") for s in pattern.findall(left)}
        b = {s.replace("星期", "周").replace("天", "日") for s in pattern.findall(right)}
        if a and b and a.isdisjoint(b):
            return True
    return False


def _event_description(quote, values):
    # Remove exact values from the compact point. Notes retain the originals.
    text = quote
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, "〔笔记〕")
    clauses = [s.strip() for s in re.split(r"[，,]", text)]
    clauses = [s for s in clauses if s and len(s) <= 60 and "〔笔记〕" not in s]
    return "，".join(clauses[:2])


def _event_quotes(text):
    for match in _STATEMENT.finditer(text):
        sentence = match.group().strip()
        # Split joined courses only when each side supplies its own activity.
        start = 0
        separators = list(_SEPARATOR.finditer(sentence))
        for i, separator in enumerate(separators):
            end = separators[i + 1].start() if i + 1 < len(separators) else len(sentence)
            before = sentence[start:separator.start()]
            after = sentence[separator.end():end]
            if _COURSE.search(before) and _COURSE.search(after):
                yield before.strip()
                start = separator.end()
        yield sentence[start:].strip()


def extract_events(user_text, notes):
    """Use only user-authored sentences and their own exact values as evidence."""
    user_values = [note["value"] for note in notes if note["source"] == "user"]
    events = []
    for quote in _event_quotes(user_text):
        name = _activity(quote)
        impact = _IMPACT.search(quote)
        interview = _INTERVIEW.search(quote)
        reference = _REFERENCE.search(quote)
        values = [value for value in user_values if value in quote]
        if re.match(r"(?:先别|暂时不要|先不|还没决定是否)(?:替我)?报名", quote):
            if events:
                events[-1]["summary"] += "。用户希望暂缓报名"
            continue
        if not (impact or interview or reference or _ACTION.search(quote)
                or (name and (name.named or values or _DAY.search(quote)))):
            # A neighboring sentence can supply an event's expressly labeled link or ID.
            if events and values and re.match(r"(?:课程)?(?:链接|网址|编号)", quote):
                events[-1]["notes"].extend(v for v in values if v not in events[-1]["notes"])
            continue
        description = _event_description(quote, values)
        title = name.title if name else (description.split("，")[0] or "用户提及的事项")
        if interview and not name:
            title = interview["exam"] + "落选"
        summary = "用户提到：" + description if description else "用户提供了" + title + "的资料"
        major = None
        if impact and not re.search(r"(?:如果|假如|要是|例如|比如|假设|你说|没说|没说过|听说)", quote):
            cause = _CAUSE.search(quote)
            major = {"impact": impact.group(), "cause": cause.group(1) if cause else "未知",
                     "result": impact.group("result") or "未知"}
        events.append({"title": title, "summary": summary, "quote": quote, "notes": values, "major": major})
    return events


def match_offline(event, candidates):
    quote = event["quote"]
    if _DISTINCT.search(quote):
        return None
    urls = {s for s in event["notes"] if s.lower().startswith(("https://", "http://"))}
    name = _activity(quote)
    reference = _REFERENCE.search(quote)
    matches = []
    for candidate in candidates:
        other = candidate["quote"]
        if _time_conflicts(quote, other):
            continue
        other_name = _activity(other) or _activity(candidate["title"])
        if name and other_name:
            if name.named and other_name.named and name.title != other_name.title:
                continue
            generic_reference = (reference and name.course.endswith("课") and
                                 other_name.course.startswith(name.course[:-1]))
            if name.course and other_name.course and name.course != other_name.course and not generic_reference:
                continue
        other_urls = {s for s in candidate["notes"] if s.lower().startswith(("https://", "http://"))}
        if urls and other_urls:
            if urls & other_urls:
                matches.append(candidate["record_id"])
            continue
        if name and other_name and name.named and other_name.named and name.title == other_name.title:
            matches.append(candidate["record_id"])
        elif reference and name and other_name and name.course and other_name.course:
            matches.append(candidate["record_id"])
        elif reference and re.search(r"(?:那门|那堂)课", quote) and other_name and other_name.course:
            matches.append(candidate["record_id"])
    return matches[0] if len(matches) == 1 else None
