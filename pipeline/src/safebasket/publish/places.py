import re
from collections.abc import Collection, Iterable

from safebasket.contracts.reference import City


def short_province(name: str) -> str:
    return re.sub(r"(?:省|市|(?:维吾尔|回族|壮族)?自治区)$", "", name)


class Gazetteer:
    def __init__(self, cities: Collection[City]):
        self.provinces = {city.province for city in cities}
        self.places: dict[str, City] = {}
        self.stems: dict[tuple[str, str], City] = {}
        for city in cities:
            shares_province_name = city.province == f"{city.short}省"
            self.places |= dict.fromkeys((city.city, *city.counties), city)
            if not shares_province_name:
                self.places[city.short] = city
            for county in city.counties:
                if county[-1] in "县市" and len(county) > 2:
                    self.stems[city.province, county[:-1]] = city

    def province(self, text: str) -> str | None:
        return next((p for p in self.provinces if text.startswith(short_province(p))), None)

    def locate(self, name: str, province: str | None = None) -> City | None:
        openings = [name, *re.findall(r"[（(]([^（()）]+)", name)]
        for opening in list(openings):
            if named := self.province(opening):
                openings += [opening.removeprefix(p) for p in (named, short_province(named))]

        def longest(names: Iterable[str]) -> str | None:
            found = (n for n in names if any(o.startswith(n) for o in openings))
            return max(found, key=len, default=None)

        if place := longest(self.places):
            return self.places[place]
        stem = longest(county for region, county in self.stems if region == province)
        return self.stems[province, stem] if province and stem else None
