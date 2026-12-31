import json
import re
from types import SimpleNamespace

import httpx
import pytest
import yaml
from googlenewsdecoder import GoogleDecoder

from safebasket.contracts.event import Source
from safebasket.ingest import throttle as module
from safebasket.ingest.bing import Bing
from safebasket.ingest.google import Google, spans
from safebasket.ingest.news import Reader, collect
from safebasket.reference import ROOT

ARTICLE = "https://news.google.com/rss/articles/opaque"
TITLE = "哈尔滨冷库查获过期猪肉，已封存！"


def bing_feed(*items):
    rows = "".join(
        f"<item><title>{title}</title><link>http://www.bing.com/news/apiclick.aspx?url={url}"
        f"&amp;c=1</link><pubDate>{date}</pubDate><News:Source>{media}</News:Source></item>"
        for title, url, date, media in items
    )
    return (
        f'<rss version="2.0" xmlns:News="https://www.bing.com/news"><channel>{rows}</channel></rss>'
    )


@pytest.fixture
def clock(monkeypatch):
    fake = SimpleNamespace(now=0.0)
    fake.monotonic = lambda: fake.now
    fake.sleep = lambda seconds: setattr(fake, "now", fake.now + seconds)
    monkeypatch.setattr(module, "time", fake)
    return fake


@pytest.fixture
def connect(clock, monkeypatch):
    clients = []

    def build(handler):
        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(httpx.Client, "_transport_for_url", lambda *_: transport)
        client, decoder = httpx.Client(), GoogleDecoder()
        clients.extend((client, decoder))
        return client, Google(client, decoder), Bing(client)

    yield build
    for client in clients:
        client.close()


def test_decoder_recovers_from_captcha_and_429_with_growing_cooldown(clock, connect):
    payload = json.dumps(["garturlres", "https://example.org/report"])
    page = httpx.Response(200, text='<i data-n-a-sg="signature" data-n-a-ts="1"></i>')
    replies = [
        httpx.Response(302, headers={"Location": "https://www.google.com/sorry/index"}),
        page,
        httpx.Response(429, headers={"Retry-After": "300"}),
        page,
        httpx.Response(200, text=")]}'\n\n" + json.dumps([["wrb.fr", "Fbv4je", payload, "0"]])),
    ]
    times = []

    def handler(_):
        times.append(clock.now)
        return replies[len(times) - 1]

    _, google, _ = connect(handler)
    assert google.decode(ARTICLE) == "https://example.org/report"
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert gaps[0] == module.COOLDOWN_SECONDS and gaps[2] == 300
    assert min(gaps) >= google.throttle.interval and google.throttle.strikes == 0


def test_persistent_limits_stop_both_engines_but_not_publishers(clock, connect):
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(200 if request.url.host == "example.org" else 429)

    client, google, bing = connect(handler)
    queries = {str(i): "food" for i in range(50)}
    assert collect(google, bing, queries, queries, ["when:1d"], 24) == ([], 50)
    assert clock.now <= module.BUDGET_SECONDS
    assert hosts.count("news.google.com") < 10 and hosts.count("www.bing.com") == 3
    stopped = clock.now
    assert client.get("https://example.org/").status_code == 200 and clock.now == stopped


def test_bing_covers_only_failed_feeds_which_stay_counted(connect, tmp_path):
    date = "Mon, 28 Dec 2026 18:00:00 GMT"
    asked = []

    def handler(request):
        query = request.url.params["q"]
        asked.append(query)
        if query.startswith("bad"):
            return httpx.Response(404)
        items = [(TITLE, f"https%3a%2f%2fexample.org%2f{query[:4]}", date, "人民网 on MSN")]
        return httpx.Response(200, text=bing_feed(*items))

    _, google, bing = connect(handler)
    queries, backup = {"a": "bad", "b": "good"}, {"a": "spare", "b": "unused"}
    articles, failures = collect(google, bing, queries, backup, ["when:2d"], 48, raw_dir=tmp_path)
    assert asked == ["bad when:2d", "spare", "good when:2d"] and failures == 1
    assert [a.source.url[-4:] for a in articles] == ["spar", "good"]
    assert articles[0].source.media == "人民网"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["00.bing.xml", "01.xml"]


def test_empty_google_feed_falls_back_to_bing_without_failure(connect, tmp_path):
    date = "Mon, 28 Dec 2026 18:00:00 GMT"
    asked = []

    def handler(request):
        query = request.url.params["q"]
        asked.append(query)
        if query.startswith("empty"):
            return httpx.Response(200, text=bing_feed())
        items = [(TITLE, "https%3a%2f%2fexample.org%2ffill", date, "人民网")]
        return httpx.Response(200, text=bing_feed(*items))

    _, google, bing = connect(handler)
    articles, failures = collect(
        google, bing, {"a": "empty"}, {"a": "fill"}, ["when:2d"], 48, raw_dir=tmp_path
    )
    assert asked == ["empty when:2d", "fill"] and failures == 0
    assert [a.source.url[-4:] for a in articles] == ["fill"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["00.bing.xml"]


def test_reprint_replaces_decoding_only_for_same_recent_equally_trusted_story(
    connect, monkeypatch, article, now
):
    article.title = TITLE
    article.source = Source(media="地方网", url=ARTICLE, published_at=now.date())
    today, old = "Tue, 29 Dec 2026 02:00:00 GMT", "Tue, 29 Dec 2020 02:00:00 GMT"
    feed = bing_feed(
        ("太原" + TITLE[3:], "https://1.1.1.1/city", today, "搜狐"),
        (TITLE, "https://1.1.1.1/old", old, "搜狐"),
        (TITLE, "https://1.1.1.1/empty", today, "搜狐"),
        (TITLE.replace("，", ",").replace("！", "!"), "https://1.1.1.1/match", today, "腾讯网"),
    )
    visited = []

    def download(_, url, keep):
        visited.append(url.rpartition("/")[2])
        return url, "" if url.endswith("empty") else "正文" * 20

    client, google, bing = connect(lambda _: httpx.Response(200, text=feed))
    monkeypatch.setattr("safebasket.ingest.news.download", download)
    monkeypatch.setattr(google, "decode", lambda _: "https://example.org/decoded")
    reader = Reader(client, google, bing, lambda _: "")
    found = reader.enrich(article)
    assert visited == ["empty", "match"] and found.body
    assert (found.source.media, found.title) == ("腾讯网", TITLE)
    article.source.media = "新华社"
    decoded = reader.enrich(article)
    assert decoded.source.url == "https://example.org/decoded" and visited[2:] == ["decoded"]


def test_long_lookback_is_sliced_without_gaps(now):
    assert spans(now, 48) == ["when:2d"]
    slices = [re.findall(r"\d{4}-\d\d-\d\d", span) for span in spans(now, 360)]
    assert slices[0][0] == "2026-12-14" and slices[-1][1] == "2026-12-30"
    assert all(a[1] == b[0] for a, b in zip(slices, slices[1:], strict=False))


def test_workflow_fits_request_budget_inside_update_period():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pipeline-6h.yml").read_bytes())
    (trigger,) = workflow[True]["schedule"]
    period = int(trigger["cron"].split()[1].removeprefix("*/")) * 60
    timeout = workflow["jobs"]["pipeline"]["timeout-minutes"]
    assert module.BUDGET_SECONDS / 60 + 30 <= timeout < period
