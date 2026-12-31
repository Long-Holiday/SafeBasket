import httpx
import pytest
from googlenewsdecoder import GoogleDecoder

from safebasket.contracts.budget import Budget
from safebasket.contracts.event import Source
from safebasket.ingest.bing import Bing
from safebasket.ingest.deepseek_fetch import CNY_PER_PAGE, ENDPOINT, MAX_FAILURES, DeepSeekFetch
from safebasket.ingest.google import Google
from safebasket.ingest.news import Reader

NEWS = "https://1.1.1.1/news"
STORY = "12月24日，哈尔滨市监管部门在[一处冷库](https://example.org/a)查获**48吨**问题冻猪肉，已全部查封。"
TABLE = "| 三文鱼 | 某水产店 | 菌落总数超标 |"
RECOMMENDED = "# 推荐视频\n\n704|00:38\n\n蛋糕“卖家秀”背刺后，武汉妈妈发现了“幽灵外卖”"


@pytest.fixture
def enrich(article):
    article.source = Source(media="新华社", url=NEWS, published_at=article.source.published_at)

    def run(publisher, fetched, budget):
        fetches = []

        def handler(request):
            if str(request.url) != ENDPOINT:
                assert "authorization" not in request.headers
                return publisher
            fetches.append(request)
            if isinstance(fetched, Exception):
                raise fetched
            return fetched

        with (
            httpx.Client(transport=httpx.MockTransport(handler)) as client,
            GoogleDecoder() as decoder,
        ):
            fallback = DeepSeekFetch(client, "secret", budget)
            reader = Reader(client, Google(client, decoder), Bing(client), fallback)
            results = [reader.enrich(article) for _ in range(MAX_FAILURES + 1)]
        return results[0], len(fetches)

    return run


@pytest.mark.parametrize(
    "publisher",
    [
        httpx.Response(403),
        httpx.Response(200, headers={"Content-Type": "text/html"}, text="captcha"),
    ],
)
def test_unreadable_page_is_recovered_as_prose_within_budget(enrich, publisher):
    page = {"title": "", "content": f"{RECOMMENDED}\n\n{STORY}\n\n{TABLE}"}
    budget = Budget(CNY_PER_PAGE * 1.5)
    found, fetches = enrich(publisher, httpx.Response(200, json=page), budget)
    story = "12月24日，哈尔滨市监管部门在一处冷库查获48吨问题冻猪肉，已全部查封。"
    assert found.body == f"{story}\n{TABLE}" and found.source.url == NEWS
    assert fetches == 1 and budget.spent == CNY_PER_PAGE


def test_page_without_prose_keeps_the_rss_snippet(enrich, article):
    page = httpx.Response(200, json={"title": "", "content": RECOMMENDED})
    found, _ = enrich(httpx.Response(403), page, Budget(1))
    assert found == article


@pytest.mark.parametrize(
    ("reply", "fetches", "charged"),
    [
        (httpx.Response(402), 1, 0),
        (httpx.Response(504), MAX_FAILURES, 0),
        (httpx.ReadTimeout("slow"), MAX_FAILURES, MAX_FAILURES),
        (httpx.Response(404), MAX_FAILURES + 1, 0),
    ],
)
def test_only_service_failures_open_the_circuit(enrich, article, reply, fetches, charged):
    budget = Budget(1)
    found, sent = enrich(httpx.Response(403), reply, budget)
    assert found == article and sent == fetches
    assert budget.spent == pytest.approx(charged * CNY_PER_PAGE)


def test_private_redirect_is_never_handed_to_the_fallback(enrich, article):
    redirect = httpx.Response(302, headers={"Location": "http://127.0.0.1/"})
    assert enrich(redirect, httpx.Response(500), Budget(1)) == (article, 0)
