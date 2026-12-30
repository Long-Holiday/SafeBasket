from typing import Annotated

from pydantic import Field

from .output import Version
from .reference import Contract

type Pmid = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,8}$")]
type Topic = Annotated[str, Field(min_length=2, max_length=20)]


class Citation(Contract):
    pmid: Pmid
    title: str = Field(min_length=1)
    journal: str = Field(min_length=1)
    year: int = Field(ge=1900, le=2100)


class Paper(Citation):
    abstract: str = Field(min_length=1)


class Evidence(Citation):
    quote: str = Field(min_length=40)


class Advice(Contract):
    title: str = Field(min_length=4, max_length=40)
    misconception: str = Field(min_length=4, max_length=120)
    fact: str = Field(min_length=10, max_length=240)
    action: str = Field(min_length=4, max_length=120)


class HealthTip(Advice):
    topic: Topic
    evidence: Evidence


class TipPayload(Version):
    tip: HealthTip | None
