import logging
import xml.etree.ElementTree as ET
from functools import partial

import httpx

from safebasket.contracts.tip import Paper

from .throttle import Throttle

ENDPOINT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
SYNTHESIS = (
    "(systematic[sb] OR meta-analysis[pt] OR practice guideline[pt] OR review[pt])"
    " AND hasabstract AND 2005:3000[dp] NOT retracted publication[pt]"
)
MAX_PAPERS = 8
logger = logging.getLogger(__name__)


def _text(node: ET.Element, path: str) -> str:
    return " ".join(" ".join("".join(n.itertext()).split()) for n in node.findall(path))


def parse_papers(xml: bytes) -> list[Paper]:
    papers = []
    for record in ET.fromstring(xml).iter("PubmedArticle"):
        article = "MedlineCitation/Article"
        published = f"{article}/Journal/JournalIssue/PubDate"
        year = _text(record, f"{published}/Year") or _text(record, f"{published}/MedlineDate")
        try:
            papers.append(
                Paper(
                    pmid=_text(record, "MedlineCitation/PMID"),
                    title=_text(record, f"{article}/ArticleTitle"),
                    journal=_text(record, f"{article}/Journal/Title"),
                    year=int(year[:4]),
                    abstract=_text(record, f"{article}/Abstract/AbstractText"),
                )
            )
        except ValueError:
            continue
    return papers


class Literature:
    def __init__(self, client: httpx.Client):
        self.client = client
        self.throttle = Throttle("ncbi.nlm.nih.gov", interval=1, attempts=2)
        self.throttle.attach(client)

    def fetch(self, tool: str, params: dict[str, str]) -> bytes:
        response = self.client.get(f"{ENDPOINT}/{tool}.fcgi", params={"db": "pubmed", **params})
        response.raise_for_status()
        return response.content

    def search(self, query: str) -> list[Paper]:
        search = {
            "term": f"({query}) AND {SYNTHESIS}",
            "retmax": str(MAX_PAPERS),
            "sort": "relevance",
        }
        try:
            found = ET.fromstring(self.throttle.run(partial(self.fetch, "esearch", search)))
            ids = [node.text or "" for node in found.findall("IdList/Id")]
            if not ids:
                return []
            wanted = {"id": ",".join(ids), "retmode": "xml"}
            return parse_papers(self.throttle.run(partial(self.fetch, "efetch", wanted)))
        except (httpx.HTTPError, ET.ParseError) as exc:
            logger.warning("PubMed search failed for %r: %s", query, exc)
            return []
