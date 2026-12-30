import json
from datetime import timedelta

import httpx
import pytest
import yaml

from safebasket.cli import parser
from safebasket.extract.deepseek_client import SYSTEM
from safebasket.ingest.news import Reader
from safebasket.pipeline import run
from safebasket.state.repository import FileStore


def test_record_replays_raw_retries_without_network_or_budget(tmp_path, now, monkeypatch, alert):
    directory = tmp_path / "sample"
    rss = """<rss version="2.0"><channel><item>
    <title>哈尔滨冷库查获过期猪肉 - 新华社</title><source url="https://example.org">新华社</source>
    <link>https://example.org/report</link><pubDate>Mon, 28 Dec 2026 18:00:00 GMT</pubDate>
    </item></channel></rss>"""
    body = "12月24日哈尔滨查获48吨问题冻猪肉，部分已运往太原。12月26日监管部门查封了冷库，另有冷鲜肉待查。"
    calls = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text=rss)
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "id": "recorded",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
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

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx.Client, "_transport_for_url", lambda self, url: transport)
    monkeypatch.setattr(Reader, "enrich", lambda _, a: a.model_copy(update={"body": body}))
    monkeypatch.setattr("safebasket.extract.deepseek_client.time.sleep", lambda _: None)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "example-secret")
    monkeypatch.setenv("MAX_LLM_CALLS_PER_RUN", "2")
    monkeypatch.setenv("MAX_DAILY_COST_CNY", "1")
    args = parser().parse_args(["run", "--record", str(directory)])
    rules = yaml.safe_load((args.ref_dir / "rss_queries.yaml").read_bytes())
    live = run(args, now)
    assert live.active_event_count == 1 and live.pipeline_status == "healthy"
    assert FileStore(directory / "online/state").load().meta.tokens == 240
    assert len(list((directory / "rss").glob("*.xml"))) == len(rules["queries"])
    log = directory / "llm.jsonl"
    raw = log.read_text()
    first, second = map(json.loads, raw.splitlines())
    assert first["response"]["choices"][0]["message"]["content"] == "{}"
    assert second["request"]["messages"][0]["content"] == SYSTEM
    assert (
        json.loads((directory / "reports.json").read_text())[0]["title_concise"]
        == alert.title_concise
    )
    assert "example-secret" not in raw and len(calls) == 2
    with pytest.raises(FileExistsError):
        run(args, now)
    assert len(calls) == 2

    def block(*args, **kwargs):
        pytest.fail("Unexpected network client during replay")

    again = parser().parse_args(["run", "--reextract", str(directory)])
    monkeypatch.setattr("googlenewsdecoder.GoogleDecoder", block)
    assert run(again, now).active_event_count == 1 and len(calls) == 3
    calls.pop()
    monkeypatch.setattr(httpx, "Client", block)
    monkeypatch.setattr("openai.OpenAI", block)
    monkeypatch.setattr("googlenewsdecoder.GoogleDecoder", block)
    monkeypatch.setenv("MAX_LLM_CALLS_PER_RUN", "0")
    replay = parser().parse_args(["run", "--replay", str(directory)])
    assert run(replay, now + timedelta(days=90)) == live
    assert FileStore(directory / "replay/state").load().meta.tokens == 0
    for name in (
        "data/meta.json",
        "data/summary.json",
        "data/cities/230100.json",
        "state/events_active.json",
    ):
        assert (directory / "online" / name).read_bytes() == (
            directory / "replay" / name
        ).read_bytes()
    assert log.read_text() == raw
    log.write_text(raw.replace("新华社", "另一媒体"))
    with pytest.raises(ValueError, match="input mismatch"):
        run(replay, now)
    log.write_text("")
    failed = run(replay, now)
    assert failed.pipeline_status == "degraded_llm" and failed.active_event_count == 0
    assert len(FileStore(directory / "replay/state").load().pending) == 1
    assert len(calls) == 2
