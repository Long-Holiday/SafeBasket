import re
from collections.abc import Collection, Mapping

from safebasket.contracts.reference import City

NATIONAL_SEAT = "北京市"


def short_province(name: str) -> str:
    return re.sub(r"(?:省|市|(?:维吾尔|回族|壮族)?自治区)$", "", name)


class Gazetteer:
    def __init__(self, cities: Collection[City]):
        self.provinces = {city.province for city in cities}
        self.places: dict[str, City] = {}
        self.stems: dict[str, City] = {}
        self.capitals = {city.province: city for city in cities if city.is_capital}
        for city in cities:
            shares_province_name = city.province == f"{city.short}省"
            self.places |= dict.fromkeys((city.city, *city.counties), city)
            if not shares_province_name:
                self.places[city.short] = city
            for county in city.counties:
                if county[-1] in "县市" and len(county) > 2:
                    self.stems[county[:-1]] = city

    def province(self, text: str) -> str | None:
        return next((p for p in self.provinces if text.startswith(short_province(p))), None)

    def openings(self, name: str) -> list[str]:
        openings = [name, *re.findall(r"[（(]([^（()）]+)", name)]
        for opening in list(openings):
            if named := self.province(opening):
                openings += [opening.removeprefix(p) for p in (named, short_province(named))]
        return openings

    def match(self, name: str, places: Mapping[str, City]) -> City | None:
        openings = self.openings(name)
        found = (p for p in places if any(o.startswith(p) for o in openings))
        longest = max(found, key=len, default=None)
        return places[longest] if longest else None

    def locate(self, name: str) -> City | None:
        return self.match(name, self.places)

    def locate_abbreviated(self, name: str, province: str | None = None) -> City | None:
        within = {s: c for s, c in self.stems.items() if province in (None, c.province)}
        return self.match(name, within)

    def regulator_seat(self, issuer: str) -> City | None:
        province = NATIONAL_SEAT if "总局" in issuer else self.province(issuer)
        return self.locate(issuer) or (self.capitals[province] if province else None)
