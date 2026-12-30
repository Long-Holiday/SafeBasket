import json
import re

import httpx
import pytest
import yaml

from safebasket.contracts.tip import HealthTip
from safebasket.extract.deepseek_client import Unavailable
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


def answers(*drafts, topics=("冻肉化冻",), query="meat thawing"):
    ideas = json.dumps({"ideas": [{"topic": topic, "query": query} for topic in topics]})
    replies = iter([ideas, *drafts])
    sent = []

    def ask(messages, key):
        sent.append(json.loads(messages[-1]["content"]))
        return next(replies)

    return ask, sent


def test_tip_cites_a_retrieved_paper_and_is_never_repeated(search, now):
    ask, sent = answers(draft())
    tip = discover(ask, search, [], now)
    assert tip.topic == "冻肉化冻" and tip.evidence.quote == QUOTE
    assert (tip.evidence.pmid, tip.evidence.journal, tip.evidence.year) == (
        "7",
        "Food Control",
        2019,
    )
    assert [paper["pmid"] for paper in sent[1]["papers"]] == ["7"]
    ask, sent = answers(topics=("冻肉化冻", "换个说法的化冻"))
    assert discover(ask, search, [tip], now) is None
    assert sent == [{"domain": sent[0]["domain"], "avoid_topics": ["冻肉化冻"]}]


@pytest.mark.parametrize(
    "fabricated",
    [
        {"pmid": "12345"},
        {"quote": "Thawing meat on the counter is always dangerous for everyone."},
        {"fact": "室温化冻时，肉里的细菌会增加99%。"},
    ],
)
def test_fabricated_evidence_is_replaced_by_the_next_grounded_idea(search, now, fabricated):
    ask, sent = answers(draft(**fabricated), draft(), topics=("错误选题", "冻肉化冻"))
    assert discover(ask, search, [], now).topic == "冻肉化冻"
    assert len(sent) == 3


def test_no_evidence_or_no_budget_publishes_nothing(search, now):
    ask, sent = answers(query="nothing found")
    assert discover(ask, search, [], now) is None and len(sent) == 1

    def exhausted(messages, key):
        raise Unavailable("Budget or circuit open")

    assert discover(exhausted, search, [], now) is None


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
