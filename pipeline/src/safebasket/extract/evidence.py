import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from itertools import combinations
from math import isclose

from safebasket.contracts.event import Article, Finding, Food, Incident
from safebasket.contracts.reference import NATION, City, Storage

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
_NOTICE = re.compile(
    r"(?:监管局|监管总局|监督管理局|监督管理总局|市监局)[^。！？\n]{0,40}(?:通告|通报|公告|公示|公布|抽检)"
    r"|(?:抽检|抽样检验)[^。！？\n]{0,40}(?:通告|通报|公告|公布)"
)
_FAILURE = re.compile(r"不合格|不符合|超标|检出")
_EXPOSURE = re.compile(r"曝光|暗访|揭露|卧底|揭秘")
_CONTROL = re.compile(r"查封|查扣|查获|封存|扣押|没收|召回|下架|销毁|收缴|扣留")
_SHIPMENT = re.compile(
    r"(?:发|运|销|售|供|送|调|输|流|卖|配送|销售|出售|供应|批发|运送|输送|发货)(?:往|至|到|向|给|入)|运抵"
)
_SUPPLY = re.compile(
    r"(?:向|给|为)(?P<to>.+?)(?:发货|发出|供货|供应|出售|销售|配送|批发|运送|输送|提供)"
)
_RECIPIENTS = re.compile(r"[\d一二两三四五六七八九十多几]+(?:余|多)?家")
_LISTING = re.compile(r"\s*(?:其中|分别|包括|即|依次)")
_PURCHASE = re.compile(
    r"(?:采购|购进|购入|购买|进货|收购)(?:过|了)|(?:从|自).+?(?:采购|购进|购入|进货)"
)
_SELLER = re.compile(r"(?:从|自|向)[^，,]*$")
_RECEIVED = re.compile(
    r"(?:封存|下架|召回|停用|停售|查封|追回).{0,12}(?:库存|涉事|涉案|问题|该批|同批|相关)"
)
_UNCERTAIN = re.compile(
    r"未(?!经)|没有|并无|不曾|否认|辟谣|不实|防止|严防|拟|计划|可能|疑似|尚无|不明|待核|被指|网传|是否|或将"
)
_ROUTINE = re.compile(r"主要|常年|通常|一般|平时|往年|以往|历年|长期|日常")
_BATCH = re.compile(r"涉案|涉事|问题|不合格|该批|这批|此批|本批|同批|违规")
_EXPORT_ORIGIN = re.compile(
    r"(?:中国|我国|国产|内地|大陆|华产)[^。！？；\n]{0,20}(?:出口|输(?:欧|美|日|韩|德|英|法|澳))"
    r"|出口[^。！？；\n]{0,16}(?:转内销|退运|退回)"
    r"|外贸尾单|出口转内销|输(?:欧|美|日|韩|德|英|法|澳)"
    r"|(?:退运|退回)[^。！？；\n]{0,12}(?:中国|我国|国内|转内销)"
    r"|(?:欧盟|RASFF|FDA|德国|美国|日本|韩国|英国|法国|澳大利亚|加拿大|厚生劳动省|食品药品安全部)[^。！？；\n]{0,24}(?:中国|我国|国产|来源于中国|原产中国|产自中国)[^。！？；\n]{0,24}(?:退回|退运|扣留|召回|超标|不合格|通报|强化检查)"
    r"|(?:中国|我国|国产)[^。！？；\n]{0,24}(?:被|遭)(?:欧盟|德国|美国|日本|韩国|英国|法国|澳大利亚|加拿大|海外|境外)[^。！？；\n]{0,12}(?:退回|退运|扣留|召回|通报|拦截|拒绝入境)",
    re.I,
)
_EXPORT_HAZARD = re.compile(
    r"退回|退运|扣留|扣押|拦截|拒绝入境|禁止入境|召回|通报|预警|超标|不合格|检出|下架|查封|查获|查处|转内销|强化检查"
)
_OVERSEAS_ALERT = re.compile(r"RASFF|欧盟食品|欧盟通报|FDA|厚生劳动省|食品药品安全部", re.I)
_CHINA_EXPORT_ORIGIN = re.compile(
    r"(?:来源于|原产|产自)(?:中国|我国)|(?:中国产|我国产)|(?:我国|中国)出口"
)
_IMPORT_REJECTION = re.compile(r"进口[^。！？；\n]{0,20}(?:退运|不合格|超标)")
_FOREIGN_EXPORT = re.compile(
    r"(?:美国|日本|韩国|印度|德国|法国|英国|加拿大|澳大利亚|澳洲|泰国|越南|巴西|俄罗斯|西班牙|意大利)出口"
)
_CHINA_SUBJECT = re.compile(r"中国|我国|国产|内地|大陆|华产|转内销|外贸尾单")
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
        if _PUBLICATION.match(context) and not (
            _EXPOSURE.search(context) or has_control_action(context) or is_export_return(context)
        ):
            result.publications.add(anchor)
            continue
        if _FOLLOWUP.search(context) and not has_control_action(context):
            continue
        result.events.add(anchor)
        if has_control_action(period):
            result.controls.add(anchor)
    return result


def undated_notice(article: Article) -> date | None:
    published = article.source.published_at
    dates = timeline(article.evidence, published)
    if dates.events or not (_NOTICE.search(article.evidence) and _FAILURE.search(article.evidence)):
        return None
    day = min(dates.publications, default=published)
    return day if (published - day).days <= 14 else None


def enforcement_date(article: Article, incident: Incident, dates: Timeline) -> date | None:
    if incident.incident_date not in dates.publications or len(dates.events) != 1:
        return None
    day = next(iter(dates.events))
    if day >= incident.incident_date or (article.source.published_at - day).days > 14:
        return None
    for sentence in re.split(r"[。！？；\n]", article.evidence):
        if re.search(r"计划|拟于|将于|预计", sentence):
            continue
        if incident.origin_location == NATION:
            if not is_export_return(sentence):
                continue
        elif not city_mentioned(incident.origin_location.city.removesuffix("市"), sentence):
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


def grounded_subjects(subjects: list[str], text: str) -> list[str]:
    return list(dict.fromkeys(s for s in subjects if len(s) > 1 and s in text))


def unrelated_foods(finding: Finding, text: str) -> list[tuple[str, str]]:
    sentences = re.split(r"[。！？；\n]", text)
    owners = {
        food.name: {
            subject
            for sentence in sentences
            if food.mention in sentence
            for subject in finding.subjects
            if subject in sentence
        }
        for food in finding.foods
    }
    named = [(name, shops) for name, shops in owners.items() if shops]
    return [(a, b) for (a, x), (b, y) in combinations(named, 2) if x.isdisjoint(y)]


def city_mentioned(name: str, text: str) -> bool:
    return bool(name and re.search(re.escape(name) + r"(?!省|自治区)", text))


@lru_cache(maxsize=1024)
def place_pattern(city: str, province: str, counties: tuple[str, ...]) -> re.Pattern[str]:
    short = city.removesuffix("市")
    name = city if province == f"{short}省" else short
    region = re.sub(r"(?:省|市|(?:维吾尔|回族|壮族)?自治区)$", "", province)
    stems = [region + n[:-1] for n in counties if len(n) > 2]
    return re.compile(
        "|".join([re.escape(name) + "(?!省|自治区)", *map(re.escape, [*counties, *stems])])
    )


def confirmed_destination(place: re.Pattern[str], text: str) -> bool:
    listing = False
    for sentence in re.split(r"[。！？；\n]", text):
        if not sentence.strip():
            continue
        listed, listing = listing, False
        for clause in re.split(r"[，,]", sentence):
            if _UNCERTAIN.search(clause) or (_ROUTINE.search(clause) and not _BATCH.search(clause)):
                continue
            found = place.search(clause)
            shipments = list(_SHIPMENT.finditer(clause))
            supplies = list(_SUPPLY.finditer(clause))
            if found and (
                any(place.search(clause, verb.end()) for verb in shipments)
                or any(place.search(verb["to"]) for verb in supplies)
                or _RECEIVED.search(clause, found.end())
                or ((listed or listing) and _LISTING.match(clause))
            ):
                return True
            listing |= bool((shipments or supplies) and _RECIPIENTS.search(clause))
        buyer = place.search(sentence)
        if (
            buyer
            and _PURCHASE.search(sentence, buyer.end())
            and not _SELLER.search(sentence[: buyer.start()])
            and not _UNCERTAIN.search(sentence)
        ):
            return True
    return False


def reported_destinations(origin: City | None, cities: Iterable[City], text: str) -> list[City]:
    others = [city for city in cities if origin is None or city.adcode != origin.adcode]
    patterns = {
        city.adcode: place_pattern(
            city.city, city.province, tuple(n for n in city.counties if len(n) > 2)
        )
        for city in others
    }
    present = [city for city in others if patterns[city.adcode].search(text)]
    provinces = {city.province[:2] for city in others} - (
        {origin.province[:2]} if origin is not None else set()
    )

    def about_another_source(sentence: str) -> bool:
        verbs = [m.start() for p in (_SHIPMENT, _SUPPLY) if (m := p.search(sentence))]
        lead = sentence[: min(verbs)] if verbs else ""
        return any(name in lead for name in provinces) or any(
            patterns[city.adcode].search(lead) for city in present
        )

    scoped = "。".join(
        sentence
        for sentence in re.split(r"[。！？；\n]", text)
        if sentence.strip() and not about_another_source(sentence)
    )
    return [city for city in present if confirmed_destination(patterns[city.adcode], scoped)]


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


def is_export_return(text: str) -> bool:
    for sentence in re.split(r"[。！？；\n]", text):
        if (
            _EXPORT_ORIGIN.search(sentence)
            and _EXPORT_HAZARD.search(sentence)
            and not (_FOREIGN_EXPORT.search(sentence) and not _CHINA_SUBJECT.search(sentence))
        ):
            return True
    if (
        _OVERSEAS_ALERT.search(text)
        and _CHINA_EXPORT_ORIGIN.search(text)
        and _EXPORT_HAZARD.search(text)
    ):
        return not (_IMPORT_REJECTION.search(text) and not _CHINA_EXPORT_ORIGIN.search(text))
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
