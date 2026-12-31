import json
import re
from collections.abc import Callable
from typing import Protocol

from safebasket.contracts.reference import Contract


class Answer(Protocol):
    def __call__[T](self, system: str, prompt: str, key: str, parse: Callable[[str], T]) -> T: ...


def prompt_with_schema(template: str, model: type[Contract]) -> str:
    schema = json.dumps(model.model_json_schema(), ensure_ascii=False)
    return template.replace("{schema}", schema)


def numbers(text: str) -> set[float]:
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text))}
