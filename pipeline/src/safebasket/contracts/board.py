import re
from datetime import date, timedelta

from pydantic import Field

from .event import Link, Source
from .output import Version
from .reference import Adcode, Contract, Text

KNOWN_PROFILE = timedelta(days=30)
EMPTY_PROFILE = timedelta(days=3)
SHORTEST_NAME = 5
ORGANISATION = re.compile(
    r"(?:公司|集团|厂|合作社|超市|商店|便利店|商行|经营部|批发部|餐厅|酒店|酒楼|饭店|食堂"
    r"|[店部行铺坊馆场档摊社])(?:[（(][^（()）]*[）)])?$"
)
ANONYMOUS = re.compile(r"某|一家|多家|涉事|该")
PRODUCER = re.compile(r"(?:公司|集团|厂|合作社)(?:[（(][^（()）]*[）)])?$")


def identifiable(name: str) -> bool:
    balanced = sum(map(name.count, "（(")) == sum(map(name.count, "）)"))
    named = len(name) >= SHORTEST_NAME and balanced
    return named and bool(ORGANISATION.search(name)) and not ANONYMOUS.search(name)


def trade_name(name: str) -> str:
    return re.sub(r"[（(]个体工商户[）)]$", "", name)


def same_food(one: str, other: str) -> bool:
    return one in other or other in one


def is_producer(name: str) -> bool:
    return bool(PRODUCER.search(name))


class NamedFinding(Contract):
    company: Text
    food: Text | None
    problem: Text | None


class OfficialNotice(Contract):
    title: Text
    issuer: Text
    is_dated: bool
    summary: Text
    advice: Text
    source: Source
    findings: list[NamedFinding] = Field(min_length=1)


class Page(Contract):
    title: str
    url: Link
    text: str
    published_at: date | None


class Failure(Contract):
    food: Text
    problem: Text | None
    url: Link


class CompanyProfile(Contract):
    name: Text
    address: Text | None = None
    failures: list[Failure]
    products: list[Text] = Field(max_length=3)
    products_url: Link | None
    checked_at: date

    def is_fresh(self, today: date) -> bool:
        lifetime = (
            KNOWN_PROFILE if self.failures or self.products or self.address else EMPTY_PROFILE
        )
        return today - self.checked_at < lifetime


class DemoBoard(Contract):
    notice: OfficialNotice
    profile: CompanyProfile


class Mention(Contract):
    title: Text
    is_dated: bool
    source: Source


class Company(Contract):
    name: Text
    adcode: Adcode | None
    mentions: list[Mention] = Field(min_length=1)
    foods: list[Text]
    failures: list[Failure]
    products: list[Text]
    products_url: Link | None


class BoardPayload(Version):
    notices: list[OfficialNotice]
    companies: list[Company]
