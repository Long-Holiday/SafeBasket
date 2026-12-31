import json
import re

import httpx
import pytest
import yaml

from safebasket.contracts.budget import Budget
from safebasket.contracts.tip import HealthTip
from safebasket.extract.deepseek_client import DeepSeek, Unavailable
from safebasket.extract.health_tip import DOMAINS, ROTATION_SECONDS, discover
from safebasket.ingest.literature import Literature
from safebasket.reference import ROOT
from safebasket.state.repository import MAX_TIPS, FileStore, Snapshot

QUOTE = "Thawing meat at room temperature increased bacterial counts within 4 hours."
RECORD = """<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article><Journal>
<JournalIssue><PubDate><MedlineDate>2019 Jan-Feb</MedlineDate></PubDate></JournalIssue>
<Title>Food Control</Title></Journal><ArticleTitle>Thawing of <i>meat</i></ArticleTitle>
<Abstract><AbstractText>Thawing <b>meat</b> at room temperature
increased bacterial counts within 4 hours.</AbstractText></Abstract></Article></MedlineCitation>
<PubmedData><ReferenceList><Reference><ArticleIdList><ArticleId>9</ArticleId></ArticleIdList>
</Reference></ReferenceList></PubmedData></PubmedArticle>"""
NO_ABSTRACT = RECORD.replace("AbstractText", "Other").format(pmid=8)


@pytest.fixture
def search(monkeypatch):
    monkeypatch.setattr("safebasket.ingest.throttle.time.sleep", lambda _: None)

    def handler(request):
        if "esearch" in request.url.path:
            term = request.url.params["term"]
            assert "systematic[sb]" in term and "NOT retracted publication[pt]" in term
            ids = "" if "nothing" in term else "<Id>7</Id><Id>8</Id>"
            return httpx.Response(200, text=f"<R><IdList>{ids}</IdList></R>")
        body = RECORD.format(pmid=7) + NO_ABSTRACT
        return httpx.Response(200, text=f"<PubmedArticleSet>{body}</PubmedArticleSet>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        yield Literature(client).search


def draft(**changes):
    tip = {
        "title": "冻肉别放在台面上化冻",
        "misconception": "把冻肉直接放在厨房台面上化冻。",
        "fact": "室温化冻时，肉里的细菌在4小时内就会增多。",
        "action": "提前把肉放进冰箱冷藏室化冻。",
        "pmid": "7",
        "quote": QUOTE,
    }
    return json.dumps({"tip": tip | changes})


def ideas(*topics, query="meat thawing"):
    return json.dumps({"ideas": [{"topic": topic, "query": query} for topic in topics]})


@pytest.fixture
def scripted(monkeypatch):
    def script(*replies):
        pending = iter(replies)
        sent = []

        def request(_, messages, key):
            sent.append([message["content"] for message in messages[1:]])
            reply = next(pending)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(DeepSeek, "request", request)
        return DeepSeek(None, {}, "test", 40, Budget(2), 0).answer, sent

    return script


def test_tip_cites_a_retrieved_paper_and_is_never_repeated(scripted, search, now):
    answer, sent = scripted(ideas("冻肉化冻"), draft())
    tip = discover(answer, search, [], now)
    assert tip.topic == "冻肉化冻" and tip.evidence.quote == QUOTE
    assert (tip.evidence.pmid, tip.evidence.journal, tip.evidence.year) == (
        "7",
        "Food Control",
        2019,
    )
    assert [paper["pmid"] for paper in json.loads(sent[1][0])["papers"]] == ["7"]
    answer, sent = scripted(*[ideas("冻肉化冻", "换个说法的化冻")] * 2)
    assert discover(answer, search, [tip], now) is None
    assert json.loads(sent[0][0])["avoid_topics"] == ["冻肉化冻"] and len(sent) == 2


@pytest.mark.parametrize(
    "fabricated",
    [
        {"pmid": "12345"},
        {"quote": "Thawing meat on the counter is always dangerous for everyone."},
        {"fact": "室温化冻时，肉里的细菌会增加99%。"},
    ],
)
def test_fabricated_evidence_is_repaired_or_replaced(scripted, search, now, fabricated):
    fake = draft(**fabricated)
    answer, sent = scripted(ideas("错误选题", "冻肉化冻"), fake, draft())
    assert discover(answer, search, [], now).topic == "错误选题"
    assert sent[2][1] == fake and "修正以下问题" in sent[2][2]
    answer, _ = scripted(ideas("错误选题", "冻肉化冻"), fake, fake, draft())
    assert discover(answer, search, [], now).topic == "冻肉化冻"


def test_unsupported_ideas_are_replaced_but_an_exhausted_budget_stops(scripted, search, now):
    unsupported = ideas("无依据选题", query="nothing found")
    for rejected in ("not json", unsupported):
        answer, sent = scripted(rejected, ideas("冻肉化冻"), draft())
        assert discover(answer, search, [], now).topic == "冻肉化冻"
    assert "无依据选题" in sent[1][2]
    answer, sent = scripted(Unavailable("Budget or circuit open"))
    assert discover(answer, search, [], now) is None and len(sent) == 1


def test_every_scheduled_run_moves_to_another_domain():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pipeline-6h.yml").read_bytes())
    (trigger,) = workflow[True]["schedule"]
    assert int(trigger["cron"].split()[1].removeprefix("*/")) * 3600 == ROTATION_SECONDS
    assert len(set(DOMAINS)) == len(DOMAINS)


def test_workflow_restores_every_state_file_and_history_is_bounded(tmp_path):
    sample = (ROOT / "pipeline/src/safebasket/health_tip.json").read_bytes()
    state = Snapshot()
    for _ in range(MAX_TIPS + 1):
        state.add_tip(HealthTip.model_validate_json(sample))
    FileStore(tmp_path).save(state)
    assert FileStore(tmp_path).load().tips == state.tips and len(state.tips) == MAX_TIPS
    workflow = (ROOT / ".github/workflows/pipeline-6h.yml").read_text(encoding="utf-8")
    (restored,) = re.findall(r"for file in (.+); do", workflow)
    assert set(restored.split()) == {path.name for path in tmp_path.iterdir()}
    (tmp_path / "health_tips.json").unlink()
    assert FileStore(tmp_path).load().tips == []
