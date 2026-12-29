import json
from datetime import timedelta

import httpx
import pytest
import yaml
from openai import OpenAI

from safebasket.cli import ROOT, process
from safebasket.contracts.event import Source
from safebasket.extract.deepseek_client import DeepSeek, Unavailable, parse_result
from safebasket.extract.prefilter import Rules, cluster
from safebasket.ingest.news import collect, download
from safebasket.state.deduplicator import activate, aggregate
from safebasket.state.repository import Snapshot


def test_rss_isolation_and_url_title_dedup(now):
    def handler(req):
        assert req.url.params["q"].endswith("when:2d")
        if req.url.params["q"].startswith("bad"):
            return httpx.Response(429)
        return httpx.Response(
            200,
            text="""<rss version="2.0"><channel><item>
        <title>哈尔滨冷库查获过期猪肉 - 新华社</title><source url="https://example.org">新华社</source>
        <link>https://example.org/a?utm_source=abc</link><pubDate>Mon, 28 Dec 2026 18:00:00 GMT</pubDate>
        </item><item><title>无链接</title></item></channel></rss>""",
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        articles, errors = collect(client, {"first": "bad", "second": "good"}, 48)
    (a,) = articles
    assert (
        errors == 1
        and a.source.url == "https://example.org/a"
        and a.source.published_at == now.date()
    )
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


def test_evidence_gates(alert, article, refs, now):
    def parse():
        return parse_result(alert.model_dump_json(), article, now.date(), refs[0])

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
    assert parse().food_categories == ["frozen_pork"]
    rejection = {
        "is_valid_food_safety_alert": False,
        "event_type": "rumor_debunk",
        "reject_reason": "辟谣",
    }
    assert parse_result(json.dumps(rejection), article, now.date(), refs[0]) is None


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
        extractor = DeepSeek(api, refs[0], "deepseek-flash", 2, 2, 0, 0)
        reports, status = process([[article], [other]], state, extractor, lambda a: a, now)
        assert status == "degraded_llm" and len(reports) == 1 and state.pending == [other]
        assert article.source.key in state.seen and other.source.key not in state.seen
        assert calls[0]["messages"][0] == calls[1]["messages"][0] and extractor.tokens == 240
        assert all(
            c["model"] == "deepseek-flash" and c["thinking"] == {"type": "disabled"} for c in calls
        )
        with pytest.raises(Unavailable):
            DeepSeek(api, refs[0], "test", 40, 0.001, 0, 0).extract(other, now.date())
        assert len(calls) == 2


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
        client = DeepSeek(api, refs[0], "test", 40, 2, 0, 0)
        for _ in range(2):
            with pytest.raises(Unavailable):
                client.extract(article, now.date())
        assert len(requests) == 3 and client.remaining == 37 and 0 < client.spent < 2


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
