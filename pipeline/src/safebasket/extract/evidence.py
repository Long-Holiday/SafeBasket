import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from math import isclose

from safebasket.contracts.event import Article, Food, Incident
from safebasket.contracts.reference import Storage

_NUMBER = r"(?:\d{1,2}|[一二三]?十[一二三四五六七八九]?|[一二三四五六七八九])"
_YEAR_DIGITS = str.maketrans("〇零一二三四五六七八九", "00123456789")
_DAY = re.compile(
    r"(?<!\d)(?:(?P<year>[\d〇零一二三四五六七八九]{4})年)?"
    rf"(?:(?P<month>{_NUMBER})月)?(?P<day>(?(month){_NUMBER}|\d{{1,2}}))[日号](?!线)"
    r"|(?<!\d)(?P<iso>\d{4}[-./]\d{1,2}[-./]\d{1,2})(?!\d)"
    r"|前天|前日|昨天|昨日|昨晚|昨夜|昨晨|今天|今日|今晨|今早|次日|翌日|第二天|当天|当晚|同日|当日|连夜"
)
_RELATIVE = {"前": -2, "昨": -1, "今": 0}
_PUBLICATION = re.compile(
    r"\s*(?:电(?:[（(，\s]|$)|讯|消息|报道|公布|发布|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\s*(?:来源|$)"
    r"|(?:上午|下午|晚间|夜间|早间)?[，,]?\s*一[纸份][“《]?(?:情况)?通报"
    r"|[，,]?\s*[^，,。；\n]{0,35}?(?:发布(?:了)?(?:情况通报|通[报告]|《)|报道|记者获悉))"
)
_FOLLOWUP = re.compile(r"约谈|挂牌督办|新闻发布会|审查起诉|开庭|判决|宣判|召开.{0,10}会议")
_CONTROL = re.compile(r"查封|查扣|查获|封存|扣押|没收|召回|下架|销毁|收缴|扣留")
_SHIPMENT = re.compile(
    r"发往|运往|运至|销往|销至|销售到|流向|流入|配送至|售往|发至|运抵|发货至|送往"
)
_UNCERTAIN = re.compile(
    r"未(?!经)|没有|并无|不曾|否认|辟谣|不实|防止|严防|拟|计划|可能|疑似|尚无|不明|待核|被指|网传|是否|或将"
)
_ROUTINE = re.compile(r"主要|常年|通常|一般|平时|往年|以往|历年|长期|日常")
_BATCH = re.compile(r"涉案|涉事|问题|不合格|该批|这批|此批|本批|同批|违规")
_MASS = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(万)?[多余约]?\s*(公斤|千克|斤|吨|kg)", re.I)
_KG = {"公斤": 1, "千克": 1, "斤": 0.5, "吨": 1000, "kg": 1}


def _number(value: str) -> int:
    if value.isdecimal():
        return int(value)
    digits = "〇一二三四五六七八九"
    tens, sep, units = value.partition("十")
    if not sep:
        return digits.index(value)
    return 10 * digits.index(tens or "一") + digits.index(units or "〇")


def _calendar_day(match: re.Match[str], published: date) -> date:
    if value := match["iso"]:
        year, month, day = map(int, re.split(r"[-./]", value))
        return date(year, month, day)
    day = _number(match["day"])
    if not match["month"] and day > published.day:
        published = published.replace(day=1) - timedelta(days=1)
    month = _number(match["month"]) if match["month"] else published.month
    year = (
        int(match["year"].translate(_YEAR_DIGITS))
        if match["year"]
        else published.year - (month > published.month)
    )
    return date(year, month, day)


@dataclass
class Timeline:
    events: set[date] = field(default_factory=set)
    publications: set[date] = field(default_factory=set)
    controls: set[date] = field(default_factory=set)


def timeline(text: str, published: date) -> Timeline:
    result = Timeline()
    anchor = None
    matches = list(_DAY.finditer(text))
    for index, match in enumerate(matches):
        word = match.group()
        if match["day"] or match["iso"]:
            try:
                anchor = _calendar_day(match, published)
            except ValueError:
                anchor = None
                continue
        elif word in ("次日", "翌日", "第二天"):
            if anchor is None:
                continue
            anchor += timedelta(days=1)
        elif word[0] in _RELATIVE:
            anchor = published + timedelta(days=_RELATIVE[word[0]])
        if not anchor or anchor > published:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        period = text[match.end() : end]
        context = re.split(r"[。！？；\n]", period, maxsplit=1)[0]
        if _PUBLICATION.match(context):
            result.publications.add(anchor)
            continue
        if _FOLLOWUP.search(context) and not has_control_action(context):
            continue
        result.events.add(anchor)
        if has_control_action(period):
            result.controls.add(anchor)
    return result


def enforcement_date(article: Article, incident: Incident, dates: Timeline) -> date | None:
    if incident.incident_date not in dates.publications or len(dates.events) != 1:
        return None
    day = next(iter(dates.events))
    if day >= incident.incident_date or (article.source.published_at - day).days > 14:
        return None
    for sentence in re.split(r"[。！？；\n]", article.evidence):
        if re.search(r"计划|拟于|将于|预计", sentence):
            continue
        if not city_mentioned(incident.origin_location.city.removesuffix("市"), sentence):
            continue
        if not any(food.mention in sentence for food in incident.foods):
            continue
        if not has_control_action(sentence) and not re.search(
            r"(?:启动|开展|实施).{0,15}(?:联合执法|专项整治行动)", sentence
        ):
            continue
        if timeline(sentence, article.source.published_at).events == dates.events:
            return day
    return None


def grounded_foods(foods: list[Food], known: Mapping[str, Storage], text: str) -> list[Food]:
    return [
        food.model_copy(update={"mention": mention, "storage": known.get(food.name, food.storage)})
        for food in foods
        if (mention := next((m for m in (food.mention, food.name) if m in text), None))
    ]


def city_mentioned(name: str, text: str) -> bool:
    return bool(name and re.search(re.escape(name) + r"(?!省|自治区)", text))


def confirmed_destination(name: str, text: str) -> bool:
    for clause in re.split(r"[。！？；，,\n]", text):
        if _UNCERTAIN.search(clause) or (_ROUTINE.search(clause) and not _BATCH.search(clause)):
            continue
        for verb in _SHIPMENT.finditer(clause):
            if city_mentioned(name, clause[verb.end() :]):
                return True
    return False


def supported_volume(kg: float, text: str) -> bool:
    for clause in re.split(r"[。！？；，,\n]", text):
        if re.search(r"年产|日产|年销|日销|产能|设计容量|日均|每[日天年]|追回|召回", clause):
            continue
        for match in _MASS.finditer(clause):
            if clause[: match.start()].rstrip().endswith("添加剂"):
                continue
            value, ten_thousand, unit = match.groups()
            amount = float(value) * (10000 if ten_thousand else 1) * _KG[unit.lower()]
            if isclose(kg, amount):
                return True
    return False


def has_control_action(text: str) -> bool:
    return any(
        _CONTROL.search(clause) and not _UNCERTAIN.search(clause)
        for clause in re.split(r"[。！？；，,\n]", text)
    )


def confirmed_no_distribution(article: Article, incident: Incident) -> bool:
    if not incident.is_seized_or_recalled or incident.explicit_destinations:
        return False
    for sentence in re.split(r"[。！？；\n]", article.evidence):
        if not re.search(
            r"(?:全部|全数|均已|悉数)(?:被|已)?(?:封存|查扣|查封|销毁|扣押)", sentence
        ):
            continue
        if not re.search(r"(?:未|没有)(?:曾)?(?:流入|进入|流向)市场", sentence):
            continue
        if re.search(r"部分|剩余|尚未确认|无法确认|能否|是否|网传|谣言|可能|如果|尚待", sentence):
            continue
        if all(food.mention in sentence for food in incident.foods):
            return True
    return False
