import json
from datetime import timedelta

import httpx
import pytest

from safebasket.contracts.board import (
    CompanyProfile,
    Failure,
    NamedFinding,
    OfficialNotice,
    Page,
    identifiable,
    is_producer,
)
from safebasket.contracts.budget import Budget
from safebasket.contracts.event import Article, Incident, Source
from safebasket.extract.board import profile_company, review_notice
from safebasket.extract.deepseek_client import Unavailable
from safebasket.extract.evidence import relays_official_notice
from safebasket.ingest.deepseek_search import CNY_PER_SEARCH, DeepSeekSearch
from safebasket.pipeline import process, survey
from safebasket.publish.board import companies, stated_city
from safebasket.publish.places import Gazetteer
from safebasket.state.deduplicator import activate
from safebasket.state.repository import FileStore, Snapshot

FACTORY = "烟台优美食品有限公司"
SHOP = "商河县海峰生鲜便利超市"
BODY = (
    f"山东省市场监督管理局近日发布关于26批次食品不合格情况的通告。{FACTORY}、{SHOP}等生产、"
    "销售的26批次食品不合格，已责令召回、下架不合格产品。"
)


@pytest.fixture
def gazetteer(refs):
    return Gazetteer(refs[0].values())


def replying(payload):
    return lambda system, prompt, key, parse: parse(json.dumps(payload, ensure_ascii=False))


def interrupted(*_):
    raise Unavailable("down")


@pytest.fixture
def bulletin(now):
    source = Source(media="腾讯网", url="https://example.org/sd", published_at=now.date())
    return Article(title="26批食品不合格", source=source, timestamp=now, snippet="", body=BODY)


@pytest.fixture
def notice(bulletin):
    return OfficialNotice(
        title=bulletin.title,
        issuer="山东省市场监督管理局",
        is_dated=False,
        summary="山东抽检发现26批次食品不合格。",
        advice="请核对通告名单。",
        source=bulletin.source,
        findings=[
            NamedFinding(company=FACTORY, food=None, problem=None),
            NamedFinding(company=SHOP, food="芒果", problem="吡唑醚菌酯不合格"),
        ],
    )


def test_undated_notice_never_reaches_the_index_extractor(bulletin, now):
    class Extractor:
        def extract(self, *_):
            raise AssertionError("undated notices must not become index events")

    bulletins = []
    reports, _ = process(
        [[bulletin]], Snapshot(), Extractor(), lambda a: a, now, ("烟台",), bulletins
    )
    assert reports == [] and bulletins == [bulletin]


def test_notice_is_listed_even_when_its_story_becomes_an_event(bulletin, report, now):
    incident = Incident.model_validate(report.model_dump(include=set(Incident.model_fields)))

    class Extractor:
        def extract(self, *_):
            return [incident]

    source = bulletin.source.model_copy(update={"url": "https://example.org/dated"})
    body = "烟台" + BODY.replace("近日", f"{now.month}月{now.day}日抽检后")
    dated = bulletin.model_copy(update={"source": source, "body": body})
    bulletins = []
    reports, _ = process(
        [[bulletin, dated]], Snapshot(), Extractor(), lambda a: a, now, ("烟台",), bulletins
    )
    assert len(reports) == 1 and bulletins == [bulletin]


@pytest.mark.parametrize(
    "body",
    [
        BODY.replace("山东省市场监督管理局", "记者"),
        BODY.replace("近日", "11月2日"),
        "你点我检活动走进社区，工作人员现场讲解食品安全知识。",
    ],
)
def test_unofficial_stale_or_promotional_articles_are_not_notices(bulletin, body):
    assert relays_official_notice(bulletin)
    assert not relays_official_notice(bulletin.model_copy(update={"body": body}))


def test_notice_keeps_only_companies_and_foods_quoted_from_the_text(bulletin):
    finding = {"food": None, "problem": None}
    draft = {
        "subject": "食品",
        "issuer": "山东省市场监督管理局",
        "summary": "山东抽检发现26批次食品不合格。",
        "advice": "请核对通告名单，停止食用。",
        "findings": [
            {"company": FACTORY, "food": "鱿鱼丝", "problem": "超标"},
            {"company": "编造食品有限公司", **finding},
            {"company": "超市", **finding},
            {"company": SHOP, "food": "餐盘（复用餐饮具）", "problem": None},
        ],
    }
    found = review_notice(replying({"notice": draft}), bulletin)
    assert found.findings[0] == NamedFinding(company=FACTORY, food=None, problem=None)
    assert not found.is_dated
    body = BODY.replace("近日", "12月28日抽检后")
    dated = bulletin.model_copy(update={"body": body})
    assert review_notice(replying({"notice": draft}), dated).is_dated
    assert {f.company for f in found.findings} == {FACTORY}
    other = draft | {"subject": "其他商品"}
    assert review_notice(replying({"notice": other}), bulletin) is None
    assert review_notice(replying({"notice": None}), bulletin) is None
    short = {"issuer": "山东省市场监管局"}
    assert review_notice(replying({"notice": draft | short}), bulletin)
    with pytest.raises(ValueError, match="issuer"):
        review_notice(replying({"notice": draft | {"issuer": "山东省"}}), bulletin)
    with pytest.raises(ValueError, match="数字不在原文中"):
        review_notice(replying({"notice": draft | {"summary": "共有99批次食品不合格。"}}), bulletin)


def test_profile_cites_recent_pages_naming_the_exact_company(now):
    today = now.date()

    def page(name, days, text):
        day = today - timedelta(days=days)
        return Page(title=name, url=f"https://example.org/{days}", text=text, published_at=day)

    pages = [
        page("优美食品有限公司", 1, "主营月饼，1批次不合格"),
        page("通告", 2, f"{FACTORY}生产的原味鱿鱼仔不合格，检出禁用添加剂。\n虾干\n{SHOP}\n镉超标"),
        page(
            FACTORY, 400, f"{FACTORY}的烤鱼片不合格，镉超标。主营鱿鱼丝。\n地址：山东省烟台市福山区"
        ),
        page("通告", 3, f"{FACTORY}生产的烤虾不合格。\n咪鲜胺超标\n话梅"),
    ]
    reply = {
        "address": {"text": "山东省烟台市福山区", "page": 1},
        "failures": [
            {"food": "原味鱿鱼仔", "problem": "检出禁用添加剂", "page": 0},
            {"food": "虾干", "problem": "镉超标", "page": 0},
            {"food": "烤鱼片", "problem": "镉超标", "page": 1},
            {"food": "烤虾", "problem": "咪鲜胺超标", "page": 2},
            {"food": "烤虾", "problem": "咪鲜胺超标", "page": 9},
        ],
        "products": [
            {"name": "鱿鱼丝", "page": 1},
            {"name": "话梅", "page": 2},
            {"name": "月饼", "page": 0},
        ],
    }
    found = profile_company(replying(reply), lambda _: pages, FACTORY, today)
    assert [(f.food, f.problem) for f in found.failures] == [
        ("原味鱿鱼仔", "检出禁用添加剂"),
        ("烤虾", None),
    ]
    assert found.products == ["鱿鱼丝"] and found.products_url == "https://example.org/400"
    assert found.address == "山东省烟台市福山区"
    elsewhere = reply | {"address": {"text": "镉超标", "page": 0}}
    assert not profile_company(replying(elsewhere), lambda _: pages, FACTORY, today).address
    assert profile_company(interrupted, lambda _: None, FACTORY, today) is None
    unnamed = profile_company(interrupted, lambda _: pages[:1], FACTORY, today)
    assert unnamed.failures == unnamed.products == []


def test_board_merges_mentions_and_separates_failed_from_usual_foods(
    report, notice, now, gazetteer
):
    report.subjects = [FACTORY, "优美食品有限公司", "一家超市", "张某"]
    event = activate(report)
    profile = CompanyProfile(
        name=FACTORY,
        failures=[Failure(food="原味鱿鱼仔", problem=None, url="https://example.org/f")],
        products=["原味鱿鱼仔", "鱿鱼丝"],
        products_url="https://example.org/p",
        checked_at=now.date(),
    )
    listed = {c.name: c for c in companies([event], [notice], [profile], gazetteer)}
    assert listed.keys() == {FACTORY, SHOP}
    factory = listed[FACTORY]
    assert {m.is_dated for m in factory.mentions} == {True, False}
    assert factory.foods == event.food_names and factory.products == ["鱿鱼丝"]
    assert listed[SHOP].foods == ["芒果"] and listed[SHOP].products_url is None


def test_companies_with_known_foods_come_before_newer_bare_names(report, notice, now, gazetteer):
    report.subjects = [FACTORY]
    notice.source.published_at = now.date() + timedelta(days=1)
    notice.findings = [NamedFinding(company=SHOP, food=None, problem=None)]
    assert [c.name for c in companies([activate(report)], [notice], [], gazetteer)] == [
        FACTORY,
        SHOP,
    ]


def test_companies_are_placed_only_on_stated_or_corroborated_cities(gazetteer):
    def code(name, region=None):
        city = stated_city(name, None, region, gazetteer)
        return city and city.adcode

    assert code("兰陵县瑶瑶食品厂") == "371300"
    assert code("沃野说（南京）食品科技有限公司") == "320100"
    assert code("美团海丰生鲜超市（商河县店）") == "370100"
    assert code("山东省枣庄市薛城区京瑞蔬果超市") == "370400"
    assert code("青岛中山路便利店") == "370200"
    assert code("高唐麦嘉食品厂", "山东省") == "371500"
    assert code("昌图奉鼎食品有限公司", "山东省") == "211200"
    assert code("昌图生鲜超市", "山东省") is None
    assert code("安徽省高唐食品有限公司", "山东省") == "340100"
    assert code("吉林省相伯酒业有限公司", "山东省") == "220100" and code("吉林市某店") == "220200"


@pytest.mark.parametrize(
    ("issuer", "adcode"),
    [
        ("临沂市市场监管局", "371300"),
        ("广东省中山市市场监督管理局", "442000"),
        ("山东省市场监督管理局", "370100"),
        ("吉林省市场监督管理局", "220100"),
        ("国家市场监督管理总局", "110000"),
    ],
)
def test_companies_without_a_place_belong_to_the_issuing_regulator(
    notice, gazetteer, issuer, adcode
):
    names = ["美团小七生活超市", "小七食品有限公司"]
    findings = [NamedFinding(company=name, food=None, problem=None) for name in names]
    notice = notice.model_copy(update={"issuer": issuer, "findings": findings})
    listed = {c.name: c.adcode for c in companies([], [notice], [], gazetteer)}
    assert listed == dict.fromkeys(names, adcode)


def test_companies_without_a_place_or_regulator_fall_back_to_the_event_city(report, gazetteer):
    shop, factory = "小七生鲜超市", "小七食品有限公司"
    report.subjects = [shop, f"{shop}（个体工商户）", factory]
    listed = {c.name: c.adcode for c in companies([activate(report)], [], [], gazetteer)}
    assert listed == dict.fromkeys([shop, factory], report.origin_location.adcode)


def test_companies_are_left_out_when_even_the_regulator_has_no_city(notice, gazetteer):
    notice = notice.model_copy(update={"issuer": "市场监督管理局"})
    assert {c.name for c in companies([], [notice], [], gazetteer)} == {FACTORY, SHOP}
    notice.findings = [NamedFinding(company="小七生鲜超市", food=None, problem=None)]
    assert companies([], [notice], [], gazetteer) == []


def test_searched_address_places_a_company_whose_name_has_no_city(report, gazetteer, now):
    name = "安徽省金宜时光食品有限公司"
    report.subjects = [name]
    found = CompanyProfile(
        name=name,
        address="安徽省合肥市肥东县",
        failures=[],
        products=[],
        products_url=None,
        checked_at=now.date(),
    )
    (listed,) = companies([activate(report)], [], [found], gazetteer)
    assert listed.adcode == "340100"


def test_names_that_do_not_identify_a_business_are_hidden():
    assert all(map(identifiable, [FACTORY, SHOP, "中山市湘七嫂餐饮店（个体工商户）"]))
    assert not any(
        map(identifiable, ["张某", "郭东华", "广水市一家超市", "某食品有限公司", "便利店（一号店"])
    )
    assert is_producer(FACTORY) and not is_producer(SHOP)


def test_interrupted_survey_retries_the_notice_next_run(bulletin, now):
    state = Snapshot(seen={bulletin.source.key: now.date()})
    survey(state, [], [bulletin], interrupted, lambda _: [], now.date())
    assert state.pending == [bulletin] and not state.seen and not state.notices


def test_board_state_survives_restart_and_expires(tmp_path, notice, now):
    empty = CompanyProfile(
        name=SHOP, failures=[], products=[], products_url=None, checked_at=now.date()
    )
    state = Snapshot()
    state.add_notice(notice)
    state.add_notice(notice.model_copy(update={"title": "转载"}))
    state.add_profile(empty)
    state.add_profile(empty.model_copy(update={"name": FACTORY, "products": ["鱿鱼丝"]}))
    FileStore(tmp_path).save(state)
    loaded = FileStore(tmp_path).load()
    assert loaded == state and len(loaded.notices) == 1
    loaded.roll(now + timedelta(days=5))
    assert loaded.notices and [p.name for p in loaded.profiles] == [FACTORY]
    loaded.roll(now + timedelta(days=31))
    assert not loaded.notices and not loaded.profiles


@pytest.mark.parametrize(
    ("reply", "pages", "charged"),
    [
        (httpx.Response(429), None, 0),
        (httpx.Response(200, json={"results": []}), 0, 0),
        (
            httpx.Response(
                200,
                json={
                    "results": [
                        {"title": "a", "url": "https://example.org/", "summary": "b", "date": None},
                        {"title": "a", "url": "not a url", "summary": "b", "date": None},
                    ]
                },
            ),
            1,
            CNY_PER_SEARCH,
        ),
    ],
)
def test_search_is_charged_only_for_results(reply, pages, charged):
    budget = Budget(1)
    with httpx.Client(transport=httpx.MockTransport(lambda _: reply)) as client:
        found = DeepSeekSearch(client, "secret", budget)("q")
    assert (found if found is None else len(found)) == pages
    assert budget.spent == pytest.approx(charged)
