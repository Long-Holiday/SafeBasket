from datetime import UTC, datetime
from pathlib import Path

import pytest

from safebasket.contracts.event import Alert, Article, Incident, Report, Source
from safebasket.reference import ROOT, reference


@pytest.fixture(scope="session")
def refs():
    return reference(ROOT / "data_ref")


@pytest.fixture
def now():
    return datetime(2026, 12, 29, 6, tzinfo=UTC)


@pytest.fixture
def alert():
    return Alert.model_validate_json(
        (Path(__file__).parents[1] / "src/safebasket/harbin.json").read_bytes()
    )


@pytest.fixture
def article(alert, now):
    return Article(
        title=alert.title_concise,
        source=Source(
            media="央视新闻",
            published_at=now.date(),
            url="https://example.org/1?utm_medium=abc#source",
        ),
        timestamp=now,
        snippet=(
            f"{alert.incident_date}，{alert.plain_summary_for_elderly}"
            f"{alert.exposure_or_seizure_date}查封了涉事冷库。"
        ),
    )


@pytest.fixture
def report(alert, article):
    return Report(
        **alert.model_dump(include=set(Incident.model_fields)), media_sources=[article.source]
    )
