from datetime import date

import pytest

from safebasket.extract.evidence import (
    confirmed_destination,
    place_pattern,
    reported_destinations,
    timeline,
)


@pytest.mark.parametrize(
    ("adcode", "text"),
    [
        (
            "371300",
            "涉事的福润食品向临沂宏康、日照福之源、临沂宝利这三家公司累计发出917.4吨猪胴体。",
        ),
        (
            "371100",
            "涉事的福润食品向临沂宏康、日照福之源、临沂宝利这三家公司累计发出917.4吨猪胴体。",
        ),
        (
            "371300",
            "福润向山东三家企业累计发货917.4吨猪胴体。 其中临沂宏康食品，2023年就被人举报过。",
        ),
        ("371300", "该批猪肉已发往沂南县多所学校。"),
        ("230700", "哈尔滨宾县公安局、铁力市第一中学等单位，都采购过福润的猪肉。"),
        ("371300", "山东临沂连夜封存涉事企业库存并抽样检测。"),
        ("220200", "问题猪肉已销往吉林市两家批发市场。"),
    ],
)
def test_documented_recipients_are_confirmed(refs, adcode, text):
    city = refs[0][adcode]
    assert confirmed_destination(place_pattern(city.city, city.province, city.counties), text)


@pytest.mark.parametrize(
    ("adcode", "text"),
    [
        ("220200", "问题猪肉、猪内脏一部分在哈尔滨本地销售，另一部分外销至吉林、山东等地。"),
        ("371300", "这批猪肉可能流向临沂。"),
        ("371300", "涉事猪肉未流入临沂市场。"),
        ("371300", "该厂产品常年销往临沂。"),
        ("371300", "福润向山东三家企业累计发货917.4吨。警方已立案。临沂天气晴朗。"),
        ("371300", "临沂市民购买猪肉时应查看检疫证明。"),
        ("371300", "临沂市市场监管局开展节前食品安全检查。"),
        ("371300", "该超市从临沂某商行采购了这批猪肉。"),
    ],
)
def test_speculative_routine_or_unrelated_places_are_not(refs, adcode, text):
    city = refs[0][adcode]
    assert not confirmed_destination(place_pattern(city.city, city.province, city.counties), text)


def test_scan_finds_every_recipient_but_ignores_cited_older_cases(refs):
    cities = refs[0]
    text = (
        "福润向临沂宏康、日照福之源累计发出917.4吨猪胴体。"
        "铁力市第一中学等单位，都采购过福润的猪肉。"
        "此前广东佛山一企业的病死猪肉流入佛山、广州市场。"
        "河北香河曾有注水肉流入北京批发市场。"
    )
    found = reported_destinations(cities["230100"], cities.values(), text)
    assert {city.adcode for city in found} == {"371300", "371100", "230700"}


def test_dated_exposure_and_seizure_notices_count_as_events():
    text = (
        "12月11日，澎湃新闻发布暗访调查报道，揭露两家屠宰企业收购病猪。"
        "12月12日，联合调查组发布通报称涉案现场已被封存。"
        "12月14日，市监局发布情况通报。"
    )
    found = timeline(text, date(2026, 12, 17))
    assert found.events == {date(2026, 12, 11), date(2026, 12, 12)}
    assert found.controls == {date(2026, 12, 12)}
    assert found.publications == {date(2026, 12, 14)}


def test_county_city_is_recognised_without_its_suffix(refs):
    city = refs[0]["421300"]
    place = place_pattern(city.city, city.province, city.counties)
    assert place.search("湖北广水一超市的卤牛腱检出猪肉") and not place.search("广水东流")
