import json
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
import yaml
from googlenewsdecoder import GoogleDecoder

from safebasket.cli import ROOT
from safebasket.ingest import throttle as module
from safebasket.ingest.news import Reader, collect
from safebasket.ingest.throttle import GoogleThrottle, RateLimited

ARTICLE = "https://news.google.com/rss/articles/opaque"


@pytest.fixture
def clock(monkeypatch):
    fake = SimpleNamespace(now=0.0)
    fake.monotonic = lambda: fake.now
    fake.sleep = lambda seconds: setattr(fake, "now", fake.now + seconds)
    monkeypatch.setattr(module, "time", fake)
    return fake


def test_decoder_recovers_from_captcha_and_429_with_growing_cooldown(clock, monkeypatch):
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

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx.Client, "_transport_for_url", lambda *_: transport)
    throttle = GoogleThrottle()
    with GoogleDecoder() as decoder:
        decoder.client.event_hooks = throttle.hooks
        reader = Reader(decoder.client, decoder, throttle)
        assert throttle.run(partial(reader.decode, ARTICLE)) == "https://example.org/report"
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert gaps[0] == module.COOLDOWN_SECONDS and gaps[2] == 300
    assert min(gaps) >= module.INTERVAL_SECONDS and throttle.strikes == 0


def test_persistent_limit_stops_requests_at_budget_but_not_publishers(clock):
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(429 if "google" in request.url.host else 200)

    throttle = GoogleThrottle()
    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, event_hooks=throttle.hooks) as client:
        queries = {str(i): "food" for i in range(50)}
        assert collect(client, throttle, queries, 24) == ([], 50)
        assert clock.now <= module.BUDGET_SECONDS and len(hosts) < 10
        with pytest.raises(RateLimited):
            client.get(ARTICLE)
        stopped = clock.now
        assert client.get("https://example.org/").status_code == 200 and clock.now == stopped


def test_workflow_fits_google_budget_inside_update_period():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pipeline-6h.yml").read_bytes())
    (trigger,) = workflow[True]["schedule"]
    period = int(trigger["cron"].split()[1].removeprefix("*/")) * 60
    timeout = workflow["jobs"]["pipeline"]["timeout-minutes"]
    assert module.BUDGET_SECONDS / 60 + 30 <= timeout < period
