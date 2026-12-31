import gzip
import json
import re
from datetime import date, timedelta

import httpx
import pytest
import yaml
from openai import OpenAI
from pydantic import ValidationError

from safebasket.contracts.budget import Budget
from safebasket.contracts.event import Alert, Finding, Food, Incident, Report, Source
from safebasket.contracts.reference import NATION
from safebasket.extract.deepseek_client import (
    DeepSeek,
    InvalidExtraction,
    Refused,
    Unavailable,
    parse_result,
)
from safebasket.extract.evidence import timeline
from safebasket.extract.prefilter import Rules, cluster, reviewable
from safebasket.ingest.feed import parse_rss
from safebasket.ingest.news import download
from safebasket.model.risk_fusion import Forecast
from safebasket.pipeline import allowance, process
from safebasket.recording import Recorder, Replay
from safebasket.reference import ROOT
from safebasket.state.deduplicator import activate, aggregate
from safebasket.state.repository import Snapshot


def extract_one(alert, article, refs, now):
    incidents = parse_result(alert.model_dump_json(), article, now.date(), refs[0], {})
    assert len(incidents) <= 1
    return next(iter(incidents), None)


def test_rss_queries_cover_official_notice_titles():
    rules = Rules.model_validate(yaml.safe_load((ROOT / "data_ref/rss_queries.yaml").read_bytes()))
    manifest = json.loads((ROOT / "data_ref/real_inspections/manifest.json").read_bytes())
    titles = {notice["title"] for notice in manifest["notices"]}
    queries = [
        [re.findall(r'"([^"]+)"', group) for group in re.findall(r"\(([^)]+)\)", query)]
        for query in rules.queries.values()
    ]
    missed = {
        title
        for title in titles
        if not any(
            groups and all(any(term in title for term in group) for group in groups)
            for groups in queries
        )
    }
    assert len(missed) <= 0.1 * len(titles), missed


def test_url_title_dedup(now):
    articles = parse_rss(
        """<rss version="2.0"><channel><item>
        <title>哈尔滨冷库查获过期猪肉 - 新华社</title><source url="https://example.org">新华社</source>
        <link>https://example.org/a?utm_source=abc</link><pubDate>Mon, 28 Dec 2026 18:00:00 GMT</pubDate>
        </item><item><title>无链接</title></item></channel></rss>""".encode()
    )
    (a,) = articles
    assert a.source.url == "https://example.org/a" and a.source.published_at == now.date()
    b = a.model_copy(
        update={
            "source": Source(media="网站", url="https://example.org/b", published_at=now.date())
        }
    )
    stale = a.model_copy(update={"timestamp": now - timedelta(hours=73)})
    rules = Rules.model_validate(yaml.safe_load((ROOT / "data_ref/rss_queries.yaml").read_bytes()))
    assert cluster([a, b, a], set(), rules, now) == [[a, b]]
    another_city = b.model_copy(update={"title": b.title.replace("哈尔滨", "太原")})
    assert cluster([a, another_city], set(), rules, now, ("哈尔滨", "太原")) == [
        [a],
        [another_city],
    ]
    assert not cluster([stale, b], {b.source.key}, rules, now)
    assert cluster([stale], set(), rules, now, hours=360) == [[stale]]
    assert not cluster([a.model_copy(update={"title": "猪肉股价涨停"})], set(), rules, now)


def test_redirect_to_local_address_is_never_fetched():
    seen = []

    def handler(req):
        seen.append(req.url.host)
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/"})

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(ValueError, match="Non-public"),
    ):
        download(client, "https://1.1.1.1/news")
    assert seen == ["1.1.1.1"]


def test_raw_page_is_archived_for_later_reprocessing(tmp_path):
    page = "<html><body><p>哈尔滨查获问题猪肉</p></body></html>".encode()
    recorder = Recorder(tmp_path / "run")
    reply = httpx.Response(200, headers={"Content-Type": "text/html"}, content=page)
    with httpx.Client(transport=httpx.MockTransport(lambda _: reply)) as client:
        download(client, "https://1.1.1.1/news", recorder.page)
    row = json.loads((recorder.path / "pages.jsonl").read_text())
    assert row["url"] == "https://1.1.1.1/news"
    assert gzip.decompress((recorder.pages / row["file"]).read_bytes()) == page


@pytest.mark.parametrize("host", ["www.msn.com", "www.msn.cn"])
def test_msn_story_is_read_from_its_content_feed(host, tmp_path):
    story = "山东省市场监督管理局发布通告，本次监督抽检发现26批次食品不合格，已责令召回下架。"
    url = f"https://{host}/zh-cn/money/%E9%80%9A%E7%94%A8/title/ar-AA2kAtvS"
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(200, json={"body": f"<p>{story}</p>"})

    recorder = Recorder(tmp_path / "run")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert download(client, url, recorder.page) == (url, story)
    assert asked == ["https://assets.msn.com/content/view/v2/Detail/zh-cn/AA2kAtvS"]
    assert json.loads((recorder.path / "pages.jsonl").read_text())["url"] == asked[0]


@pytest.mark.parametrize("reply", ["{}", "not json"])
def test_msn_story_without_text_stays_empty(reply):
    url = "https://www.msn.com/zh-cn/news/title/ar-AA2kAtvS"
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=reply))
    with httpx.Client(transport=transport) as client:
        assert download(client, url) == (url, "")


def test_evidence_gates(alert, article, refs, now):
    def parse():
        return extract_one(alert, article, refs, now)

    alert.origin_location.adcode = "110000"
    alert.supply_chain_level = "L1"
    event = parse()
    assert event.origin_location.adcode == "230100" and event.confidence == 0.7
    assert event.supply_chain_level == "L2" and [d.adcode for d in event.explicit_destinations] == [
        "140100"
    ]
    alert.incident_date -= timedelta(days=30)
    assert parse() is None
    alert.frozen_distribution_newly_confirmed = True
    assert parse().food_names == ["冻猪肉"]
    rejection = {
        "is_valid_food_safety_alert": False,
        "event_type": "rumor_debunk",
        "reject_reason": "辟谣",
    }
    assert parse_result(json.dumps(rejection), article, now.date(), refs[0], {}) == []


def test_article_dates_distinguish_coverage_from_enforcement(article):
    article.title = "市监部门通报蔬菜抽检情况"
    article.body = (
        "新华社12月29日电（记者）近日一批蔬菜超标。12月28日，市监局发布情况通报。"
        "12月27日，市领导约谈涉事企业。12月22日召开会议，次日凌晨现场查获。"
    )
    assert timeline(article.evidence, article.source.published_at).events == {date(2026, 12, 23)}
    article.source.published_at = date(2027, 1, 2)
    article.body = "十二月三十一日查获猪肉，次日查封。昨天另有一批下架。"
    assert timeline(article.evidence, article.source.published_at).events == {
        date(2026, 12, 31),
        date(2027, 1, 1),
    }


def test_grounding_county_destinations_control_and_weight(article, alert, refs, now):
    article.title = "通许县冷库查获问题冻肉"
    article.body = (
        "12月24日，通许县查获问题冻肉共96000斤。该批肉已发往太原，未流入长春。"
        "当地产品主要销往上海。12月26日，市监部门约谈负责人，尚未召回。"
    )
    alert.foods = [Food(name="冻猪肉", mention="冻肉", storage="frozen")]
    alert.origin_location = refs[0]["410200"].location()
    alert.explicit_destinations.append(refs[0]["310000"].location())
    event = extract_one(alert, article, refs, now)
    assert event.origin_location.adcode == "410200"
    assert [d.adcode for d in event.explicit_destinations] == ["140100"]
    assert not event.is_seized_or_recalled and event.exposure_or_seizure_date is None
    assert event.involved_volume_kg == 48000
    article.body = "12月24日，通许县冷库查获问题冻肉，追回540公斤，另查扣225公斤。"
    alert.involved_volume_kg = 765
    event = extract_one(alert, article, refs, now)
    assert event.involved_volume_kg is None and not event.explicit_destinations
    article.title = "鼓楼区冷库查获问题冻肉"
    article.body = "12月24日，鼓楼区冷库查获问题冻肉。"
    assert extract_one(alert, article, refs, now) is None
    article.title = "通许县通报"
    article.body = "近日，通许县通报冻肉抽检不合格。"
    alert.incident_date = now.date()
    alert.is_seized_or_recalled = False
    alert.exposure_or_seizure_date = None
    assert extract_one(alert, article, refs, now) is None


def test_publication_date_repair_requires_one_local_action_for_the_food(article, alert, refs, now):
    alert.incident_date = now.date()
    alert.is_seized_or_recalled = False
    alert.exposure_or_seizure_date = None
    alert.foods = [Food(name="冻猪肉", mention="冷链冻猪排", storage="frozen")]
    article.body = "12月29日，哈尔滨市发布情况通报。12月25日哈尔滨市执法人员查获冷链冻猪排。"

    def parse():
        return extract_one(alert, article, refs, now)

    assert parse().incident_date == date(2026, 12, 25)
    article.body = article.body.replace("冷链冻猪排", "水产品") + "冷链冻猪排价格平稳。"
    assert parse() is None
    article.body += "12月27日哈尔滨市另查获冷链冻猪排。"
    assert parse() is None


def test_cluster_and_aggregate_keep_distinct_batches_and_products(article, report, now):
    first = article.model_copy(update={"title": "哈尔滨市场蔬菜抽检超标，批号A103"})
    other = article.model_copy(deep=True)
    other.title = "哈尔滨市场蔬菜抽检超标，批号A104"
    other.source.url = "https://example.org/other"
    rules = Rules.model_validate(yaml.safe_load((ROOT / "data_ref/rss_queries.yaml").read_bytes()))
    assert len(cluster([first, other], set(), rules, now)) == 2
    report.title_concise = "哈尔滨市场蔬菜抽检超标"
    spinach, lettuce = (Food(name=n, mention=n, storage="perishable") for n in ("菠菜", "生菜"))
    report.foods = [spinach]
    second = report.model_copy(update={"media_sources": [other.source], "foods": [lettuce]})
    events = aggregate([], [report, second], set(), now.date(), lambda _: False)
    assert sorted(e.food_names for e in events) == [["生菜"], ["菠菜"]]
    report.batch_id = "A103"
    second.batch_id = "A104"
    second.foods = [spinach]
    events = aggregate([], [report, second, report], set(), now.date(), lambda _: False)
    assert {e.batch_id for e in events} == {"A103", "A104"}


def test_reworded_coverage_of_one_scandal_is_linked_in_any_order(report, now):
    def story(title, summary, day, volume=None, batch=None):
        url = f"https://example.org/{title}"
        return report.model_copy(
            update={
                "title_concise": title,
                "plain_summary_for_elderly": summary,
                "incident_date": date(2026, 12, day),
                "involved_volume_kg": volume,
                "batch_id": batch,
                "media_sources": [Source(media=title[-4:], published_at=now.date(), url=url)],
            }
        )

    school = story(
        "哈尔滨巴彦县病猪屠宰流入市场及山东学校食堂",
        "猪贩子低价收购病猪、濒死猪，送到定点屠宰场宰杀，还配上合格证。",
        11,
        917400,
    )
    chain = story(
        "哈尔滨病猪肉产业链曝光，涉两家定点屠宰企业",
        "两家有证的定点屠宰企业宰杀濒死病猪，问题猪肉和猪内脏卖到吉林、山东。",
        11,
    )
    hub = story(
        "哈尔滨定点屠宰企业宰销濒死病猪并跨省销售",
        "定点屠宰企业把濒死病猪宰杀后当合格肉卖，部分肉还卖到吉林、山东等地。",
        12,
        917400,
    )
    oversight = story(
        "哈尔滨屠宰销售濒死猪肉事件被国务院食安办挂牌督办",
        "国务院食安办挂牌督办，责成黑龙江省彻查。",
        17,
    )
    unrelated = story("哈尔滨冷库查获过期冻猪肉", "冷库查获过期冻猪肉，执法人员已查封现场。", 13)
    stories = [school, chain, hub, oversight, unrelated]

    def merge(events, reports):
        return aggregate(events, reports, set(), now.date(), lambda _: False)

    expected = [1, 4]
    for shift in range(len(stories)):
        events = merge([], stories[shift:] + stories[:shift])
        assert sorted(len(e.media_sources) for e in events) == expected
    split = [activate(item) for item in stories]
    healed = merge(split, [])
    assert sorted(len(e.media_sources) for e in healed) == expected
    assert {e.event_id for e in healed} < {e.event_id for e in split}
    assert merge(healed, []) == healed
    batches = [hub.model_copy(update={"batch_id": b}) for b in ("A103", "A104")]
    assert len(merge([], [school, *batches])) == 2
    recurrence = story("哈尔滨又有企业屠宰销售濒死猪肉", oversight.plain_summary_for_elderly, 22)
    assert len(merge([], [oversight, recurrence])) == 1
    assert len(merge([], [hub, oversight, recurrence])) == 2


def test_retry_budget_and_queue(monkeypatch, refs, now, alert, article):
    calls = []

    def handler(req):
        calls.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "id": "x",
                "created": 1,
                "object": "chat.completion",
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "{}" if len(calls) == 1 else alert.model_dump_json(),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            },
        )

    monkeypatch.setattr("safebasket.extract.deepseek_client.time.sleep", lambda _: None)
    state = Snapshot()
    other = article.model_copy(
        update={
            "source": Source(media="报纸", url="https://example.org/news", published_at=now.date())
        }
    )
    with OpenAI(
        api_key="offline", http_client=httpx.Client(transport=httpx.MockTransport(handler))
    ) as api:
        extractor = DeepSeek(api, refs[0], "deepseek-flash", 2, Budget(2), 0)
        reports, status = process([[article], [other]], state, extractor, lambda a: a, now)
        assert status == "degraded_llm" and len(reports) == 1 and state.pending == [other]
        assert article.source.key in state.seen and other.source.key not in state.seen
        assert calls[0]["messages"][0] == calls[1]["messages"][0] and extractor.tokens == 240
        assert all(
            c["model"] == "deepseek-flash" and c["thinking"] == {"type": "disabled"} for c in calls
        )
        with pytest.raises(Unavailable):
            DeepSeek(api, refs[0], "test", 40, Budget(0.001), 0).extract(other, now.date(), {})
        assert len(calls) == 2


def test_named_business_links_reports_with_different_hazard_labels(report, now):
    def notice(url, title, hazard, *subjects):
        source = Source(media=url, published_at=now.date(), url=f"https://example.org/{url}")
        return report.model_copy(
            update={
                "title_concise": title,
                "plain_summary_for_elderly": title,
                "hazard_type": hazard,
                "involved_volume_kg": None,
                "subjects": list(subjects),
                "media_sources": [source],
            }
        )

    batch = notice("a", "抽检通报多批次不合格", "residue", "哈尔滨丰盛隆肉类制品厂", "某超市")
    single = notice("b", "一厂家产品检出禁药", "illegal_additive", "丰盛隆肉类制品厂")
    other = notice("c", "执法人员查处小作坊", "illegal_additive", "某超市")
    events = aggregate([], [batch, single, other], set(), now.date(), lambda _: False)
    assert sorted(len(e.media_sources) for e in events) == [1, 2]
    first = notice("d", "广水超市卤牛腱子实为纯猪肉被罚", "label")
    relabelled = notice("e", "湖北广水超市卤牛腱检出猪肉冒充牛肉", "other")
    unrelated = notice("f", "超市牛肉检出禁用兽药", "illegal_additive")
    events = aggregate([], [first, relabelled, unrelated], set(), now.date(), lambda _: False)
    assert sorted(len(e.media_sources) for e in events) == [1, 2]


@pytest.fixture
def roundup(alert, article, refs):
    def finding(shop, name, mention, problem, hazard, severity, level, storage):
        text = f"{shop}的{mention}{problem}"
        return Finding(
            title_concise=text,
            foods=[Food(name=name, mention=mention, storage=storage)],
            subjects=[shop],
            hazard_type=hazard,
            hazard_severity=severity,
            supply_chain_level=level,
            plain_summary_for_elderly=text + "。",
        )

    sausage = finding(
        "丰盛隆肉类制品厂", "广式腊肠", "广式腊肠", "检出氯霉素", "residue", 3, "L2", "ambient"
    )
    banana = finding(
        "五桂山细玲生果店", "香蕉", "香蕉500g", "噻虫胺超标", "residue", 2, "L1", "durable"
    )
    article.title = "中山通报多批次食品不合格"
    article.body = "12月18日，中山市市场监管局发布关于多批次食品不合格情况的通告。" + "".join(
        f.plain_summary_for_elderly for f in (sausage, banana)
    )
    return alert.model_copy(
        update=dict(sausage)
        | {
            "incident_date": date(2026, 12, 18),
            "origin_location": refs[0]["442000"].location(),
            "explicit_destinations": [],
            "is_seized_or_recalled": False,
            "exposure_or_seizure_date": None,
            "involved_volume_kg": None,
            "other_findings": [banana],
        }
    )


def test_roundup_explains_each_food_with_its_own_finding(roundup, article, refs, now, monkeypatch):
    monkeypatch.setattr(DeepSeek, "request", lambda *_: roundup.model_dump_json())
    extractor = DeepSeek(None, refs[0], "test", 40, Budget(2), 0)
    reports, _ = process([[article]], Snapshot(), extractor, lambda a: a, now)
    cities, edges, params = refs
    forecast = Forecast(cities, edges, params, now.date())
    events = aggregate([], reports, set(), now.date(), forecast.significant_today)
    assert aggregate(events, [], set(), now.date(), forecast.significant_today) == events
    series, traces = next(
        (series, traces)
        for city, series, traces in forecast.compute(events)
        if city.adcode == "442000"
    )
    explained = {
        food: {
            (traces[point.event_id].title, traces[point.event_id].hazard_severity)
            for points in curve.point_explanations.values()
            for point in points
        }
        for food, curve in series.items()
    }
    assert explained == {
        "广式腊肠": {("丰盛隆肉类制品厂的广式腊肠检出氯霉素", 3)},
        "香蕉": {("五桂山细玲生果店的香蕉500g噻虫胺超标", 2)},
    }


def test_roundup_finding_must_describe_its_own_food(roundup, article, refs, now):
    raw = roundup.model_dump(mode="json")
    for field in ("title_concise", "plain_summary_for_elderly"):
        raw["other_findings"][0][field] = raw[field]
    with pytest.raises(ValidationError, match="香蕉"):
        parse_result(json.dumps(raw), article, now.date(), refs[0], {})


def test_foods_of_unrelated_shops_must_be_divided(roundup, article, refs, now):
    (banana,) = roundup.other_findings
    lumped = roundup.model_copy(
        update={
            "foods": roundup.foods + banana.foods,
            "subjects": roundup.subjects + banana.subjects,
            "other_findings": [],
        }
    )
    with pytest.raises(ValueError, match="香蕉"):
        parse_result(lumped.model_dump_json(), article, now.date(), refs[0], {})
    lumped.subjects = roundup.subjects
    article.body = article.body.replace(banana.subjects[0], roundup.subjects[0])
    assert extract_one(lumped, article, refs, now).food_names == ["广式腊肠", "香蕉"]


def test_undivided_coverage_does_not_fuse_separate_findings(roundup, article, refs, now):
    source = article.source.model_copy(update={"url": "https://example.org/undivided"})
    incidents = parse_result(roundup.model_dump_json(), article, now.date(), refs[0], {})
    separate = [Report(**i.model_dump(), media_sources=[article.source]) for i in incidents]
    undivided = separate[0].model_copy(
        update={"foods": [f for r in separate for f in r.foods], "media_sources": [source]}
    )
    events = aggregate([], [*separate, undivided], set(), now.date(), lambda _: False)
    assert len(events) == 2


def test_missing_seizure_date_does_not_discard_the_incident(alert, article, refs, now):
    raw = alert.model_dump(mode="json") | {"exposure_or_seizure_date": None}
    (event,) = parse_result(json.dumps(raw), article, now.date(), refs[0], {})
    assert not event.is_seized_or_recalled


def test_failed_or_rejected_articles_do_not_lose_the_story(article, report, now):
    first, second = (
        article.model_copy(
            update={"source": article.source.model_copy(update={"url": f"https://example.org/{n}"})}
        )
        for n in "ab"
    )

    class Extractor:
        def __init__(self, *answers):
            self.answers = list(answers)

        def extract(self, *_):
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    incident = Incident(**report.model_dump(include=set(Incident.model_fields)))
    group = [[first, second]]
    state = Snapshot()
    reports, status = process(group, state, Extractor([], [incident]), lambda a: a, now)
    assert len(reports) == 1 and status == "healthy" and len(state.seen) == 2
    state = Snapshot()
    broken = Extractor(InvalidExtraction(), InvalidExtraction())
    reports, status = process(group, state, broken, lambda a: a, now)
    assert not reports and status == "degraded_llm"
    assert state.pending == [first, second] and not state.seen


def test_refused_article_never_blocks_the_queue_unless_nothing_is_answered(
    monkeypatch, refs, alert, article, now, tmp_path
):
    refused, reprint, other = (
        article.model_copy(
            update={
                "title": title,
                "source": article.source.model_copy(update={"url": f"https://example.org/{title}"}),
            }
        )
        for title in ("敏感", "转载", "其他")
    )

    def handler(request):
        sent = json.loads(json.loads(request.content)["messages"][1]["content"])
        if sent["title"] == "敏感":
            return httpx.Response(400, json={"error": {"message": "Content Exists Risk"}})
        answer = {"role": "assistant", "content": alert.model_dump_json()}
        return httpx.Response(
            200,
            json={
                "id": "x",
                "created": 1,
                "object": "chat.completion",
                "model": "test",
                "choices": [{"index": 0, "message": answer, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr("safebasket.extract.deepseek_client.time.sleep", lambda _: None)
    recorder = Recorder(tmp_path / "run")
    recorder.start(now, Snapshot(), 0, 0, 24)
    transport = httpx.MockTransport(handler)
    with OpenAI(
        api_key="offline", max_retries=0, http_client=httpx.Client(transport=transport)
    ) as api:

        def run(groups):
            state = Snapshot()
            client = DeepSeek(api, refs[0], "test", 9, Budget(1), 0, recorder.completion)
            reports, status = process(groups, state, client, lambda a: a, now)
            return len(reports), status, state

        for groups in ([[refused], [other]], [[refused, reprint]]):
            count, status, state = run(groups)
            assert (count, status, state.pending) == (1, "healthy", [])
            assert refused.source.key in state.seen
        with pytest.raises(Refused, match="Content Exists Risk"):
            Replay(recorder.path, refs[0]).extract(refused, now.date(), {})
        count, status, state = run([[refused]])
        assert (count, status) == (0, "degraded_llm")
        assert state.pending == [refused] and not state.seen


def test_known_foods_are_offered_to_the_llm_and_reused(monkeypatch, refs, alert, article, now):
    sent = []

    def answer(_, messages, key):
        sent.append(json.loads(messages[1]["content"])["known_foods"])
        return alert.model_dump_json()

    monkeypatch.setattr(DeepSeek, "request", answer)
    extractor = DeepSeek(None, refs[0], "test", 40, Budget(2), 0)
    article.title = "哈尔滨12月24日通报番茄、冻猪肉抽检不合格"
    alert.foods = [Food(name="番茄", mention="番茄", storage="perishable")]
    other = article.model_copy(deep=True)
    other.title = "哈尔滨12月24日通报西红柿抽检不合格"
    other.source.url = "https://example.org/other"
    state = Snapshot()
    reports, _ = process([[article]], state, extractor, lambda a: a, now)
    state.events = aggregate([], reports, set(), now.date(), lambda _: False)
    alert.foods = [
        Food(name="番茄", mention="西红柿", storage="durable"),
        Food(name="番茄", mention="番茄", storage="durable"),
        Food(name="虾", mention="基围虾", storage="live"),
    ]
    reports, _ = process([[other]], state, extractor, lambda a: a, now)
    assert sent == [{}, {"番茄": "perishable"}]
    assert reports[0].foods == [Food(name="番茄", mention="西红柿", storage="perishable")]
    (event,) = aggregate(state.events, reports, set(), now.date(), lambda _: False)
    assert event.food_names == ["番茄"]


@pytest.mark.parametrize("name", ["蔬菜", "猪肉、牛肉"])
def test_food_name_must_be_one_specific_ingredient(name):
    with pytest.raises(ValidationError):
        Food(name=name, mention=name, storage="chilled")


def test_llm_usage_is_unlimited_unless_configured(monkeypatch, refs, article, now):
    calls = []

    def reject(request):
        calls.append(request)
        content = json.dumps(
            {
                "is_valid_food_safety_alert": False,
                "event_type": "rumor_debunk",
                "reject_reason": "辟谣",
            }
        )
        message = {"role": "assistant", "content": content}
        return httpx.Response(
            200,
            json={
                "id": "x",
                "created": 1,
                "object": "chat.completion",
                "model": "test",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10**6, "completion_tokens": 0, "total_tokens": 10**6},
            },
        )

    monkeypatch.setattr("safebasket.extract.deepseek_client.time.sleep", lambda _: None)
    names = ("MAX_LLM_CALLS_PER_RUN", "MAX_DAILY_COST_CNY")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    with OpenAI(
        api_key="offline", http_client=httpx.Client(transport=httpx.MockTransport(reject))
    ) as api:
        calls_left, daily_cny = map(allowance, names)
        client = DeepSeek(api, refs[0], "test", calls_left, Budget(daily_cny), 0)
        for _ in range(41):
            assert client.extract(article, now.date(), {}) == []
        assert len(calls) == 41 and client.budget.spent > 2
        monkeypatch.setenv(names[0], "1")
        limited = DeepSeek(api, refs[0], "test", allowance(names[0]), Budget(daily_cny), 0)
        limited.extract(article, now.date(), {})
        with pytest.raises(Unavailable):
            limited.extract(article, now.date(), {})


def test_transient_failure_opens_circuit(monkeypatch, refs, article, now):
    requests = []

    def unavailable(request):
        requests.append(request)
        return httpx.Response(503, json={"error": {"message": "unavailable"}})

    monkeypatch.setattr("safebasket.extract.deepseek_client.time.sleep", lambda _: None)
    with OpenAI(
        api_key="offline",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(unavailable)),
    ) as api:
        client = DeepSeek(api, refs[0], "test", 40, Budget(2), 0)
        for _ in range(2):
            with pytest.raises(Unavailable):
                client.extract(article, now.date(), {})
        assert len(requests) == 3 and client.remaining == 37 and 0 < client.budget.spent < 2


def test_merge_idempotence_and_suppression(report, now):
    first = activate(report)
    update = report.model_copy(deep=True)
    update.media_sources += [
        Source(media="央视新闻", published_at=now.date(), url="https://example.org/2"),
        Source(media="地方日报", published_at=now.date(), url="https://example.org/3"),
    ]
    update.involved_volume_kg = 90000
    update.supply_chain_level = "L4"
    update.exposure_or_seizure_date += timedelta(days=1)

    def merge(events, suppressed=frozenset()):
        return aggregate(events, [update], suppressed, now.date(), lambda _: False)

    (merged,) = merge([first])
    assert merged.event_id == first.event_id and merged.supply_chain_level == "L4"
    assert merged.exposure_or_seizure_date == first.exposure_or_seizure_date
    assert (
        merged.weighted_score == 4 and len(merged.media_sources) == 3 and merged.scale > first.scale
    )
    assert merge([merged]) == [merged] and not merge([merged], {merged.event_id})
    update.incident_date -= timedelta(days=8)
    assert len(merge([first])) == 2


def test_export_return_prefilter_and_reviewable(article, now):
    rules = Rules.model_validate(yaml.safe_load((ROOT / "data_ref/rss_queries.yaml").read_bytes()))
    city_names = ("哈尔滨", "景德镇")
    china_export = article.model_copy(
        update={
            "title": "中国出口到德国的瓷器餐具铅含量超标被退回",
            "snippet": "12月28日，欧盟通报中国出口德国瓷器餐具铅迁移量超标并退运。",
            "body": "",
            "source": Source(media="媒体", url="https://example.org/exp1", published_at=now.date()),
        }
    )
    city_in_snippet = article.model_copy(
        update={
            "title": "德国通报一批瓷器餐具铅超标被退回",
            "snippet": "12月28日，景德镇一家企业生产的瓷器餐具被通报退回。",
            "body": "",
            "source": Source(media="媒体", url="https://example.org/exp2", published_at=now.date()),
        }
    )
    foreign_only = article.model_copy(
        update={
            "title": "美国出口到欧盟的牛肉被退回",
            "snippet": "12月28日，欧盟通报美国牛肉违规并退回。",
            "body": "",
            "source": Source(media="媒体", url="https://example.org/exp3", published_at=now.date()),
        }
    )
    assert cluster([china_export], set(), rules, now, city_names) == [[china_export]]
    assert cluster([city_in_snippet], set(), rules, now, city_names) == [[city_in_snippet]]
    assert not cluster([foreign_only], set(), rules, now, city_names)
    assert reviewable(china_export, city_names)


def test_export_return_extraction_grounding_and_constraints(alert, article, refs, now):
    tableware = article.model_copy(
        update={
            "title": "中国出口到德国的瓷器餐具铅含量超标被退回",
            "body": "12月26日，欧盟RASFF通报中国出口到德国的瓷器餐具铅迁移量超标，涉事批次被退回。部分产品已发往太原。",
        }
    )
    raw = alert.model_copy(
        update={
            "title_concise": "中国出口德国瓷器餐具铅超标被退回",
            "foods": [Food(name="瓷器餐具", mention="瓷器餐具", storage="ambient")],
            "hazard_type": "residue",
            "hazard_severity": 4,
            "supply_chain_level": "L2",
            "origin_location": refs[0]["360200"].location(),
            "explicit_destinations": [],
            "incident_date": date(2026, 12, 26),
            "exposure_or_seizure_date": None,
            "is_seized_or_recalled": False,
            "is_export_return": False,
            "involved_volume_kg": None,
            "plain_summary_for_elderly": "中国出口德国的瓷器餐具铅超标被退回，出口转内销需留意。",
        }
    )
    event = extract_one(raw, tableware, refs, now)
    assert event is not None
    assert event.origin_location == NATION
    assert event.supply_chain_level == "L4"
    assert not event.is_seized_or_recalled
    assert event.food_names == ["瓷器餐具"]
    assert [d.adcode for d in event.explicit_destinations] == ["140100"]

    food_alert = tableware.model_copy(
        update={
            "title": "欧盟通报我国出口冻菠菜农残超标",
            "body": "12月26日，欧盟RASFF通报我国出口冻菠菜毒死蜱超标并退运。",
        }
    )
    food_raw = raw.model_copy(
        update={
            "title_concise": "我国出口冻菠菜农残超标",
            "foods": [Food(name="冻菠菜", mention="冻菠菜", storage="frozen")],
            "origin_location": NATION,
            "supply_chain_level": "L4",
            "is_export_return": True,
            "plain_summary_for_elderly": "我国出口冻菠菜农残超标被退运。",
        }
    )
    food_event = extract_one(food_raw, food_alert, refs, now)
    assert food_event is not None and food_event.origin_location == NATION

    hallucinated_raw = food_raw.model_copy(
        update={
            "foods": [Food(name="冻猪肉", mention="冻猪肉", storage="frozen")],
            "title_concise": "哈尔滨冷库查获过期冻猪肉",
            "plain_summary_for_elderly": "哈尔滨冷库查获过期冻猪肉。",
        }
    )
    assert extract_one(hallucinated_raw, article, refs, now) is None

    with pytest.raises(ValidationError, match="L4"):
        Incident.model_validate(
            {
                **raw.model_dump(include=set(Incident.model_fields)),
                "origin_location": NATION.model_dump(),
                "supply_chain_level": "L1",
            }
        )
    with pytest.raises(ValidationError, match="Export-return"):
        Alert.model_validate(
            {
                **raw.model_dump(),
                "is_export_return": True,
                "origin_location": refs[0]["230100"].location().model_dump(),
                "supply_chain_level": "L4",
            }
        )
