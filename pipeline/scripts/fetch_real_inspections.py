from __future__ import annotations

import argparse
import hashlib
import html as html_mod
import io
import json
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Self

import httpx
from pydantic import Field, PositiveInt, model_validator

from safebasket.contracts.event import (
    BROAD_FOODS,
    UNKNOWN_VOLUME_TIERS,
    ActiveEvent,
    Food,
    Report,
    Source,
    clean_url,
)
from safebasket.contracts.freight import LogisticsFlowRecord
from safebasket.contracts.reference import Adcode, City, Contract, Level, Storage, Text
from safebasket.reference import ROOT, reference
from safebasket.state.deduplicator import activate


class InspectionRecord(Contract):
    inspection_date: date
    adcode: Adcode
    storage: Storage
    sample_count: PositiveInt
    fail_count: int = Field(ge=0)
    source: Text | None = None

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if self.fail_count > self.sample_count:
            raise ValueError("fail_count exceeds sample_count")
        return self


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BASE_INDEX = "https://news.foodmate.net/shiyao/"
SS_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
COL_REF_RE = re.compile(r"^([A-Z]+)")
DATE_RE = re.compile(r"(202[56])[-/.年](\d{1,2})[-/.月](\d{1,2})")
GOV_DATE_RE = re.compile(r"(?:t|/)?(202[56])(\d{2})(\d{2})(?:[_/]|$)")
NON_FOOD_RE = re.compile(
    r"餐饮具|复用餐饮具|消毒餐具|食品相关产品|餐盘|茶杯|筷子?|勺子?|饭碗|面碗|汤碗|碟子?|菜盘|果盘|托盘|杯子"
)
SKIP_NOTICE_RE = re.compile(
    r"风险控制|核查处置|实施细则|工作方案|抽检计划|解读|专家|招标|采购|培训|征求意见|反馈|管理办法|监督抽查"
)
QUALIFIED_RE = re.compile(r"合格(?!.*不合格)|监督抽检合格|抽检合格")
UNQUALIFIED_RE = re.compile(r"不合格")
MUNICIPALITIES: dict[str, str] = {
    "北京市": "110000",
    "天津市": "120000",
    "上海市": "310000",
    "重庆市": "500000",
}
TARGET_PROVINCE_PREFIXES: dict[str, str] = {
    "重庆市": "重庆市",
    "山东省": "山东省",
    "广西壮族自治区": "广西壮族自治区",
    "江西省": "江西省",
    "内蒙古自治区": "内蒙古自治区",
    "新疆维吾尔自治区": "新疆维吾尔自治区",
    "青海省": "青海省",
    "云南省": "云南省",
    "辽宁省": "辽宁省",
    "天津市": "天津市",
    "上海市": "上海市",
    "北京市": "北京市",
}
FALLBACK_FOOD_BY_STORAGE: dict[Storage, str] = {
    "chilled": "冷鲜肉品",
    "frozen": "速冻制品",
    "perishable": "生鲜蔬菜",
    "durable": "耐储果蔬",
    "live": "鲜活水产",
    "ambient": "包装食品",
}


@dataclass(frozen=True)
class NoticeMeta:
    mirror_url: str
    title: str
    agency: str
    gov_url: str
    notice_date: date
    attachments: tuple[tuple[str, str], ...]


class CachedHttp:
    def __init__(self, cache_dir: Path, delay_sec: float = 0.2) -> None:
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.delay_sec = delay_sec
        self.last_fetch = 0.0
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=20.0,
            follow_redirects=True,
        )

    def close(self) -> None:
        self.client.close()

    def _path(self, url: str, suffix: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{digest}{suffix}"

    def get_bytes(self, url: str, suffix: str = ".bin", refresh: bool = False) -> bytes:
        path = self._path(url, suffix)
        if path.exists() and not refresh:
            return path.read_bytes()
        wait = self.delay_sec - (time.monotonic() - self.last_fetch)
        if wait > 0:
            time.sleep(wait)
        resp = self.client.get(url)
        self.last_fetch = time.monotonic()
        resp.raise_for_status()
        data = resp.content
        path.write_bytes(data)
        return data

    def get_text(self, url: str, suffix: str = ".html", refresh: bool = False) -> str:
        raw = self.get_bytes(url, suffix=suffix, refresh=refresh)
        return raw.decode("utf-8", errors="ignore")


class CityResolver:
    def __init__(self, cities: dict[str, City]) -> None:
        self.cities = cities
        self.prov_by_code: dict[str, str] = {c.adcode[:2]: c.province for c in cities.values()}
        self.prov_code_by_name: dict[str, str] = {}
        self.by_prov: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.all_terms: list[tuple[str, str]] = []
        self.prov_terms: list[tuple[str, str]] = []

        for prov_code, prov_name in sorted(self.prov_by_code.items()):
            short = re.sub(r"(?:壮族|回族|维吾尔)?自治区$|省$|市$", "", prov_name)
            self.prov_code_by_name[prov_name] = prov_code
            self.prov_code_by_name[short] = prov_code
            self.prov_terms.append((prov_name, prov_code))
            self.prov_terms.append((short, prov_code))
        self.prov_terms.sort(key=lambda item: -len(item[0]))

        for code, city in cities.items():
            prov_code = code[:2]
            terms: set[str] = {city.city}
            short = city.short
            if len(short) >= 2:
                terms.add(short)
            if city.city.endswith(("地区", "自治州", "盟")):
                stem = re.sub(r"(?:地区|盟|(?:.{1,4})自治州)$", "", city.city)
                if len(stem) >= 2:
                    terms.add(stem)
            for county in city.counties:
                if len(county) >= 2:
                    terms.add(county)
                    if len(county) >= 3 and county.endswith(("县", "市", "区", "旗")):
                        stem = county[:-1]
                        if len(stem) >= 2:
                            terms.add(stem)
            for term in terms:
                self.by_prov[prov_code].append((term, code))
                self.all_terms.append((term, code))

        for prov_code in self.by_prov:
            self.by_prov[prov_code].sort(key=lambda item: -len(item[0]))
        self.all_terms.sort(key=lambda item: -len(item[0]))

        self._national_ambiguous: set[str] = set()
        seen: dict[str, str] = {}
        for term, code in self.all_terms:
            if term in seen and seen[term] != code:
                self._national_ambiguous.add(term)
            seen[term] = code
        self.national_exact = [
            (t, c)
            for t, c in self.all_terms
            if t not in self._national_ambiguous and (len(t) >= 3 or t.endswith(("市", "县", "州")))
        ]
        self._prov_exact: dict[str, list[tuple[str, str]]] = {}
        for prov_code, items in self.by_prov.items():
            p_seen: dict[str, str] = {}
            p_ambig: set[str] = set()
            for term, code in items:
                if term in p_seen and p_seen[term] != code:
                    p_ambig.add(term)
                p_seen[term] = code
            self._prov_exact[prov_code] = [(t, c) for t, c in items if t not in p_ambig]

    def resolve_province(self, text: str) -> str | None:
        if not text:
            return None
        for name, pcode in self.prov_terms:
            if name in text:
                return pcode
        return None

    def resolve(self, text: str, province_hint: str | None = None) -> str | None:
        cleaned = text.strip()
        if not cleaned or cleaned in ("/", "-", "无", "不详"):
            return None
        pcode = self.resolve_province(cleaned) or province_hint
        if pcode in ("11", "12", "31", "50"):
            return f"{pcode}0000"
        if pcode is not None and pcode in self._prov_exact:
            for term, code in self._prov_exact[pcode]:
                if term in cleaned:
                    return code
        for term, code in self.national_exact:
            if term in cleaned:
                return code
        return None


def _col_index(cell_ref: str) -> int:
    match = COL_REF_RE.match(cell_ref)
    if not match:
        return -1
    idx = 0
    for ch in match.group(1):
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _sheet_sort_key(name: str) -> int:
    m = re.search(r"sheet(\d+)\.xml$", name)
    return int(m.group(1)) if m else 9999


def iter_xlsx_sheets(data: bytes, max_empty_streak: int = 500) -> Iterator[list[list[str]]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as sfp:
                for _, el in ET.iterparse(sfp, events=("end",)):
                    if el.tag == f"{{{SS_NS}}}si":
                        shared.append(
                            "".join(t.text or "" for t in el.iter(f"{{{SS_NS}}}t")).strip()
                        )
                        el.clear()
        sheets = sorted(
            (
                n
                for n in zf.namelist()
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            ),
            key=_sheet_sort_key,
        )
        for sheet_name in sheets:
            rows: list[list[str]] = []
            empty_streak = 0
            with zf.open(sheet_name) as wfp:
                for _, el in ET.iterparse(wfp, events=("end",)):
                    if el.tag != f"{{{SS_NS}}}row":
                        continue
                    cells: dict[int, str] = {}
                    seq_idx = 0
                    for cell in el.findall(f"{{{SS_NS}}}c"):
                        ref = cell.attrib.get("r", "")
                        col = _col_index(ref) if ref else seq_idx
                        if col < 0:
                            col = seq_idx
                        seq_idx = col + 1
                        ctype = cell.attrib.get("t", "")
                        val = ""
                        if ctype == "s":
                            v_el = cell.find(f"{{{SS_NS}}}v")
                            if v_el is not None and v_el.text is not None:
                                s_idx = int(v_el.text)
                                if 0 <= s_idx < len(shared):
                                    val = shared[s_idx]
                        elif ctype == "inlineStr":
                            is_el = cell.find(f"{{{SS_NS}}}is")
                            if is_el is not None:
                                val = "".join(
                                    t.text or "" for t in is_el.iter(f"{{{SS_NS}}}t")
                                ).strip()
                        else:
                            v_el = cell.find(f"{{{SS_NS}}}v")
                            if v_el is not None and v_el.text is not None:
                                val = v_el.text.strip()
                        if val:
                            cells[col] = val.replace("\r", " ").replace("\n", " ").strip()
                    el.clear()
                    if cells:
                        empty_streak = 0
                        width = max(cells) + 1
                        row = [""] * width
                        for c_idx, text in cells.items():
                            row[c_idx] = text
                        rows.append(row)
                    else:
                        empty_streak += 1
                        if rows and empty_streak >= max_empty_streak:
                            break
            if rows:
                yield rows


def parse_excel_date(raw: str) -> date | None:
    text = raw.strip()
    if not text or text in ("/", "-"):
        return None
    if re.fullmatch(r"\d{5}(?:\.\d+)?", text):
        serial = int(float(text))
        if 44000 <= serial <= 48000:
            return date(1899, 12, 30) + timedelta(days=serial)
    if re.fullmatch(r"202[0-6]\d{4}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    match = DATE_RE.search(text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _norm_header(text: str) -> str:
    return re.sub(r"[\s()（）/\\：:，,]+", "", text)


def _find_header_row(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    best: tuple[int, int, dict[str, int]] | None = None
    for idx, row in enumerate(rows[:12]):
        normed = [_norm_header(c) for c in row]
        score = 0
        cols: dict[str, int] = {}
        for c_idx, name in enumerate(normed):
            if not name:
                continue
            if "样品名称" in name or "食品名称" in name:
                cols.setdefault("food", c_idx)
                score += 3
            elif any(k in name for k in ("食品大类", "分类", "大类")) and "细类" not in name:
                cols.setdefault("category", c_idx)
                score += 2
            elif (
                "标称生产" in name or "标识生产" in name or name == "生产企业名称"
            ) and "地址" in name:
                cols.setdefault("prod_addr", c_idx)
                score += 2
            elif "标称生产" in name or "标识生产" in name or name == "生产企业名称":
                cols.setdefault("prod_name", c_idx)
                score += 2
            elif "被抽样单位" in name and "地址" in name:
                cols.setdefault("samp_addr", c_idx)
                score += 3
            elif "被抽样单位" in name and ("省" in name):
                cols.setdefault("samp_prov", c_idx)
                score += 1
            elif "被抽样单位" in name and "名称" in name:
                cols.setdefault("samp_name", c_idx)
                score += 2
            elif "不合格项目" in name:
                cols.setdefault("issue", c_idx)
                score += 3
            elif any(k in name for k in ("生产日期", "购进日期", "生产加工", "加工日期")):
                cols.setdefault("prod_date", c_idx)
                score += 1
        if "food" in cols and score >= 5 and (best is None or score > best[0]):
            best = (score, idx, cols)
    return (best[1], best[2]) if best is not None else None


def map_storage(category: str, food_name: str) -> Storage | None:
    text = f"{category} {food_name}"
    if NON_FOOD_RE.search(text):
        return None
    if re.search(
        r"速冻|冷冻|冻品|冻肉|冻虾|冻鱼|冰淇淋|雪糕|冰棍|冷冻饮品|冷饮|汤圆|水饺|速冻面米", text
    ):
        return "frozen"
    if re.search(
        r"活鱼|鲜活|牛蛙|黄鳝|泥鳅|蟹|螃蟹|虾|贝|蛤|牡蛎|生蚝|田螺|花甲|海参|水产品|水产|鱼生", text
    ):
        return "live"
    if re.search(
        r"绿叶|菠菜|油麦菜|小白菜|普通白菜|生菜|芹菜|韭菜|空心菜|香菜|茼蒿|豇豆|豆角|豆制品|豆腐|豆干|豆芽|腐竹|鲜奶|巴氏|鲜肉|鲜蛋|熟食|卤|酱肉|散装糕点|面包|馒头|花卷|包子|油条|蒸饺|餐饮食品|自制|鲜榨|凉菜|沙拉|蛋糕|芽菜|鲜切",
        text,
    ):
        return "perishable"
    if re.search(
        r"冷鲜|生猪肉|猪肉|牛肉|羊肉|鸡肉|鸭肉|鹅肉|鲜禽|禽肉|鲜畜|畜禽肉|排骨|里脊|肉类", text
    ):
        if not re.search(r"腊|干|酱|卤|罐头|香肠|火腿|肉松|脯|肉制品|调味", text):
            return "chilled"
    if re.search(
        r"胡萝卜|白萝卜|萝卜|马铃薯|土豆|红薯|山药|姜|大蒜|蒜|洋葱|葱|莲藕|南瓜|冬瓜|黄瓜|丝瓜|苦瓜|茄子|番茄|西红柿|辣椒|甜椒|青椒|苹果|梨|香蕉|橙|橘|柑|沃柑|芒果|荔枝|龙眼|葡萄|桃|李|西瓜|哈密瓜|猕猴桃|柚|水果|鸡蛋|鸭蛋|鹅蛋|皮蛋|咸蛋|鲜蛋|蛋类|坚果|核桃|瓜子|食用农产品|蔬菜",
        text,
    ):
        return "durable"
    return "ambient"


def map_severity(issue_text: str) -> int:
    if re.search(
        r"氯霉素|孔雀石绿|硝基呋喃|沙门氏菌|金黄色葡萄球菌|单核细胞增生李斯特|致病菌|克伦特罗|莱克多巴胺|沙丁胺醇|氟虫腈|甲拌磷|氧乐果|克百威|毒死蜱|甲胺磷|地西泮|五氯酚酸|苏丹红|硼砂|甲醛|吊白块|瘦肉精",
        issue_text,
    ):
        return 4
    if re.search(
        r"镉|铅|砷|汞|黄曲霉|呕吐毒素|赭曲霉|展青霉素|噻虫胺|噻虫嗪|吡虫啉|啶虫脒|恩诺沙星|环丙沙星|氟苯尼考|戊唑醇|苯醚甲环唑|氯氟氰菊酯|咪鲜胺|联苯菊酯|倍硫磷|脱氢乙酸|防腐剂|苯甲酸|山梨酸|糖精钠|甜蜜素|安赛蜜|亚硝酸盐|柠檬黄|日落黄|苋菜红|胭脂红|诱惑红|亮蓝|二氧化硫|铝的残留|农残|兽残",
        issue_text,
    ):
        return 3
    if re.search(
        r"菌落总数|大肠菌群|霉菌|酵母|铜绿假单胞菌|过氧化值|酸价|溴酸盐|阴离子|挥发性盐基氮|组胺|山梨酸|亚氯酸盐|氯酸盐",
        issue_text,
    ):
        return 2
    return 1


def sanitize_food_name(raw_name: str, storage: Storage) -> str:
    base = re.split(r"[（(【\[、，,/;；\s]", raw_name.strip(), maxsplit=1)[0]
    cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", base)[:20]
    if not cleaned or cleaned in BROAD_FOODS:
        return FALLBACK_FOOD_BY_STORAGE[storage]
    return cleaned


def _extract_agency(title: str) -> str:
    for prefix in TARGET_PROVINCE_PREFIXES:
        if title.startswith(prefix):
            return prefix
    if title.startswith("市场监管总局"):
        return "市场监管总局"
    match = re.match(r"^([^省市自治总局]{2,12}(?:省|市|自治区|兵团))", title)
    return match.group(1) if match else title[:10]


def _extract_notice_meta(mirror_url: str, title: str, html_text: str) -> NoticeMeta | None:
    if SKIP_NOTICE_RE.search(title):
        return None
    gov_urls = [
        u
        for u in re.findall(r'https?://[a-zA-Z0-9.-]+\.gov\.cn[^\s"\'<>\\]*', html_text)
        if "beian.gov.cn" not in u and "miit.gov.cn" not in u
    ]
    if not gov_urls:
        return None
    gov_url = html_mod.unescape(gov_urls[0]).rstrip(").,;")
    try:
        gov_url = clean_url(gov_url)
    except Exception:
        return None

    attachments: list[tuple[str, str]] = []
    seen_att: set[str] = set()
    for href, label in re.findall(r'href="([^"]+\.xlsx)"[^>]*>([^<]*)<', html_text, re.I):
        if href in seen_att:
            continue
        seen_att.add(href)
        attachments.append((html_mod.unescape(href), html_mod.unescape(label).strip()))
    if not attachments:
        return None

    notice_date: date | None = None
    gov_m = GOV_DATE_RE.search(gov_url)
    if gov_m:
        try:
            notice_date = date(int(gov_m.group(1)), int(gov_m.group(2)), int(gov_m.group(3)))
        except ValueError:
            notice_date = None
    if notice_date is None:
        pub_m = re.search(r"发布日期[：:]\s*(202[56]-\d{1,2}-\d{1,2})", html_text)
        if not pub_m:
            pub_m = re.search(r"(202[56]-\d{2}-\d{2})", html_text)
        if pub_m:
            notice_date = parse_excel_date(pub_m.group(1))
    if notice_date is None or notice_date.year != 2026:
        return None

    return NoticeMeta(
        mirror_url=mirror_url,
        title=title.strip(),
        agency=_extract_agency(title.strip()),
        gov_url=gov_url,
        notice_date=notice_date,
        attachments=tuple(attachments),
    )


def _cell(row: list[str], cols: dict[str, int], key: str) -> str:
    idx = cols.get(key)
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _parse_sheet_rows(
    data: bytes,
) -> list[dict[str, str]]:
    parsed: list[dict[str, str]] = []
    for rows in iter_xlsx_sheets(data):
        hdr = _find_header_row(rows)
        if hdr is None:
            continue
        h_idx, cols = hdr
        for row in rows[h_idx + 1 :]:
            food = _cell(row, cols, "food")
            if not food or food in ("/", "-", "样品名称", "食品名称"):
                continue
            parsed.append(
                {
                    "food": food,
                    "category": _cell(row, cols, "category"),
                    "prod_name": _cell(row, cols, "prod_name"),
                    "prod_addr": _cell(row, cols, "prod_addr"),
                    "samp_name": _cell(row, cols, "samp_name"),
                    "samp_addr": _cell(row, cols, "samp_addr"),
                    "samp_prov": _cell(row, cols, "samp_prov"),
                    "issue": _cell(row, cols, "issue"),
                    "prod_date": _cell(row, cols, "prod_date"),
                    "has_samp_addr": "1" if "samp_addr" in cols else "0",
                }
            )
    return parsed


def _load_existing_news_events(
    cities: dict[str, City], forbidden_urls: set[str]
) -> list[ActiveEvent]:
    seen_keys: set[tuple[date, str, str]] = set()
    events: list[ActiveEvent] = []
    paths: list[Path] = [ROOT / ".state/events_active.json"]
    paths.extend(sorted((ROOT / ".recordings").rglob("reports.json")))
    for path in paths:
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                rep = Report.model_validate(item)
            except Exception:
                continue
            if rep.incident_date.year != 2026:
                continue
            if any(s.url in forbidden_urls for s in rep.media_sources):
                continue
            if rep.origin_location.adcode not in cities:
                continue
            key = (rep.incident_date, rep.origin_location.adcode, rep.title_concise)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            events.append(activate(rep))
    return events


def _supply_level(origin: str, dests: list[str], storage: Storage) -> Level:
    if not dests:
        return "L1"
    cross_prov = any(d[:2] != origin[:2] for d in dests)
    if cross_prov and storage in ("ambient", "frozen"):
        return "L4"
    if cross_prov or len(dests) >= 2:
        return "L3"
    return "L2"


def _build_events_from_unqualified(
    meta: NoticeMeta,
    rows: list[dict[str, str]],
    resolver: CityResolver,
    cities: dict[str, City],
    default_prov: str | None,
) -> list[ActiveEvent]:
    grouped: dict[tuple[str, Storage], list[tuple[str, str, str]]] = defaultdict(list)
    dests_by_key: dict[tuple[str, Storage], set[str]] = defaultdict(set)
    for row in rows:
        storage = map_storage(row["category"], row["food"])
        if storage is None:
            continue
        origin = resolver.resolve(row["prod_addr"], None) or resolver.resolve(
            row["prod_name"], default_prov
        )
        samp = resolver.resolve(row["samp_addr"], default_prov) or resolver.resolve(
            row["samp_name"], default_prov
        )
        if origin is None:
            origin = samp
        if origin is None or origin not in cities:
            continue
        key = (origin, storage)
        grouped[key].append((row["food"], row["issue"], row["prod_date"]))
        if samp is not None and samp in cities and samp != origin:
            dests_by_key[key].add(samp)

    events: list[ActiveEvent] = []
    for (origin, storage), items in sorted(grouped.items()):
        dest_codes = sorted(dests_by_key.get((origin, storage), set()))
        level = _supply_level(origin, dest_codes, storage)
        max_sev = max(map_severity(issue) for _, issue, _ in items)
        foods: list[Food] = []
        seen_food: set[str] = set()
        for raw_food, _, _ in items:
            fname = sanitize_food_name(raw_food, storage)
            if fname in seen_food:
                continue
            seen_food.add(fname)
            foods.append(Food(name=fname, mention=raw_food[:80] or fname, storage=storage))
            if len(foods) >= 6:
                break
        if not foods:
            continue
        source_url = meta.gov_url
        try:
            source = Source(media=meta.agency, url=source_url, published_at=meta.notice_date)
        except Exception:
            source = Source(media=meta.agency, url=meta.mirror_url, published_at=meta.notice_date)
        rep = Report(
            title_concise=f"{meta.agency}抽检不合格({cities[origin].short}/{storage})"[:80],
            incident_date=meta.notice_date,
            exposure_or_seizure_date=meta.notice_date,
            is_seized_or_recalled=True,
            foods=foods,
            hazard_type="official_inspection_fail",
            hazard_severity=max_sev,
            supply_chain_level=level,
            origin_location=cities[origin].location(),
            explicit_destinations=[cities[d].location() for d in dest_codes[:8]],
            involved_volume_kg=None,
            volume_tier=UNKNOWN_VOLUME_TIERS[level],
            plain_summary_for_elderly=(
                f"{meta.agency} {meta.notice_date.isoformat()} 通报 {len(items)} 批次"
                f"（{cities[origin].short}）抽检不合格。"
            ),
            confidence=0.95,
            media_sources=[source],
        )
        events.append(activate(rep))
    return events


def discover_notices(http: CachedHttp, max_pages: int) -> list[NoticeMeta]:
    links: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    for page in range(1, max_pages + 1):
        index_url = BASE_INDEX if page == 1 else f"{BASE_INDEX}list_{page}.html"
        html_text = http.get_text(index_url, suffix=".html")
        for url, title in re.findall(
            r'href="(https?://news\.foodmate\.net/2026/[^"]+)"[^>]*title="([^"]+)"',
            html_text,
        ):
            if url in seen_urls:
                continue
            if "抽检" not in title or SKIP_NOTICE_RE.search(title):
                continue
            seen_urls.add(url)
            links.append((url, html_mod.unescape(title).strip()))

    metas: list[NoticeMeta] = []
    for url, title in links:
        try:
            page_html = http.get_text(url, suffix=".html")
        except httpx.HTTPError:
            continue
        meta = _extract_notice_meta(url, title, page_html)
        if meta is not None:
            metas.append(meta)
    return metas


def _classify_attachments(
    attachments: tuple[tuple[str, str], ...],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    qual: list[tuple[str, str]] = []
    unqual: list[tuple[str, str]] = []
    for url, label in attachments:
        if UNQUALIFIED_RE.search(label):
            unqual.append((url, label))
        elif QUALIFIED_RE.search(label):
            qual.append((url, label))
    return qual, unqual


def build_dataset(max_pages: int, out_dir: Path, cache_dir: Path) -> dict[str, Any]:
    cities, _, _ = reference(ROOT / "data_ref")
    resolver = CityResolver(cities)
    http = CachedHttp(cache_dir=cache_dir)
    try:
        metas = discover_notices(http, max_pages=max_pages)
        inspection_counts: dict[tuple[date, str, Storage], list[int]] = defaultdict(lambda: [0, 0])
        logistics_counts: Counter[tuple[date, str, str, Storage]] = Counter()
        notice_records: list[dict[str, Any]] = []
        prov_match_stats: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
        inspection_urls: set[str] = set()
        inspection_agencies: set[str] = set()
        target_candidates: list[NoticeMeta] = []
        event_candidates: list[NoticeMeta] = []

        for meta in metas:
            qual_atts, unqual_atts = _classify_attachments(meta.attachments)
            if meta.agency in TARGET_PROVINCE_PREFIXES and qual_atts and unqual_atts:
                target_candidates.append(meta)
            elif unqual_atts:
                event_candidates.append(meta)

        for meta in target_candidates:
            qual_atts, unqual_atts = _classify_attachments(meta.attachments)
            pcode = resolver.prov_code_by_name.get(meta.agency)
            if pcode is None:
                continue
            q_rows: list[dict[str, str]] = []
            u_rows: list[dict[str, str]] = []
            sha256s: dict[str, str] = {}
            failed = False
            for url, _ in qual_atts:
                try:
                    raw = http.get_bytes(url, suffix=".xlsx")
                except httpx.HTTPError:
                    failed = True
                    break
                sha256s[url] = hashlib.sha256(raw).hexdigest()
                q_rows.extend(_parse_sheet_rows(raw))
            if failed:
                continue
            for url, _ in unqual_atts:
                try:
                    raw = http.get_bytes(url, suffix=".xlsx")
                except httpx.HTTPError:
                    failed = True
                    break
                sha256s[url] = hashlib.sha256(raw).hexdigest()
                u_rows.extend(_parse_sheet_rows(raw))
            if failed or not q_rows:
                continue

            q_food = [r for r in q_rows if map_storage(r["category"], r["food"]) is not None]
            u_food = [r for r in u_rows if map_storage(r["category"], r["food"]) is not None]
            if not q_food:
                continue

            is_municipality = meta.agency in MUNICIPALITIES
            both_have_addr = all(r["has_samp_addr"] == "1" for r in q_food[:20]) and (
                not u_food or all(r["has_samp_addr"] == "1" for r in u_food[:20])
            )
            match_mode = (
                "municipality"
                if is_municipality
                else "symmetric_address"
                if both_have_addr
                else "symmetric_name_only"
            )

            target_pcode = pcode

            def resolve_sampled(
                r: dict[str, str], _m: str = match_mode, _p: str = target_pcode
            ) -> str | None:
                if _m == "municipality":
                    return f"{_p}0000"
                if _m == "symmetric_address":
                    return resolver.resolve(r["samp_addr"], _p) or resolver.resolve(
                        r["samp_name"], _p
                    )
                return resolver.resolve(r["samp_name"], _p)

            q_matched = 0
            u_matched = 0
            local_insp: dict[tuple[date, str, Storage], list[int]] = defaultdict(lambda: [0, 0])
            local_log: Counter[tuple[date, str, str, Storage]] = Counter()
            for r in q_food:
                if r["samp_prov"] and resolver.resolve_province(r["samp_prov"]) not in (
                    None,
                    pcode,
                ):
                    continue
                storage = map_storage(r["category"], r["food"])
                if storage is None:
                    continue
                samp = resolve_sampled(r)
                if samp is not None and samp in cities and samp[:2] == target_pcode:
                    q_matched += 1
                    local_insp[meta.notice_date, samp, storage][0] += 1
                    orig = resolver.resolve(r["prod_addr"], None) or resolver.resolve(
                        r["prod_name"], None
                    )
                    if orig is not None and orig in cities and orig != samp:
                        local_log[meta.notice_date, orig, samp, storage] += 1
            for r in u_food:
                storage = map_storage(r["category"], r["food"])
                if storage is None:
                    continue
                samp = resolve_sampled(r)
                if samp is not None and samp in cities and samp[:2] == target_pcode:
                    u_matched += 1
                    local_insp[meta.notice_date, samp, storage][0] += 1
                    local_insp[meta.notice_date, samp, storage][1] += 1
                    orig = resolver.resolve(r["prod_addr"], None) or resolver.resolve(
                        r["prod_name"], None
                    )
                    if orig is not None and orig in cities and orig != samp:
                        local_log[meta.notice_date, orig, samp, storage] += 1

            q_rate = q_matched / len(q_food) if q_food else 0.0
            u_rate = u_matched / len(u_food) if u_food else q_rate
            if q_matched < 10 or (u_food and abs(q_rate - u_rate) > 0.25):
                continue

            for key, (n_cnt, k_cnt) in local_insp.items():
                inspection_counts[key][0] += n_cnt
                inspection_counts[key][1] += k_cnt
            logistics_counts.update(local_log)
            pm = prov_match_stats[meta.agency]
            pm[0] += len(q_food)
            pm[1] += q_matched
            pm[2] += len(u_food)
            pm[3] += u_matched
            inspection_urls.add(meta.gov_url)
            inspection_urls.add(meta.mirror_url)
            inspection_agencies.add(meta.agency)
            notice_records.append(
                {
                    "role": "inspection_target",
                    "agency": meta.agency,
                    "title": meta.title,
                    "notice_date": meta.notice_date.isoformat(),
                    "gov_url": meta.gov_url,
                    "mirror_url": meta.mirror_url,
                    "match_mode": match_mode,
                    "qualified_rows": len(q_food),
                    "qualified_matched": q_matched,
                    "unqualified_rows": len(u_food),
                    "unqualified_matched": u_matched,
                    "qualified_city_match_rate": round(q_rate, 4),
                    "unqualified_city_match_rate": round(u_rate, 4),
                    "xlsx_sha256": sha256s,
                }
            )

        accepted_provs: set[str] = set()
        for agency, (qt, qm, ut, um) in prov_match_stats.items():
            qr = qm / qt if qt else 0.0
            ur = um / ut if ut else qr
            if qm >= 10 and abs(qr - ur) <= 0.25:
                accepted_provs.add(agency)
        kept_notices = [
            n
            for n in notice_records
            if n["role"] != "inspection_target" or n["agency"] in accepted_provs
        ]
        if len(accepted_provs) < len(prov_match_stats):
            rejected_ag = set(prov_match_stats) - accepted_provs
            rejected_codes = {resolver.prov_code_by_name[a] for a in rejected_ag}
            inspection_counts = defaultdict(
                lambda: [0, 0],
                {k: v for k, v in inspection_counts.items() if k[1][:2] not in rejected_codes},
            )
            inspection_urls = {u for n in kept_notices for u in (n["gov_url"], n["mirror_url"])}
            inspection_agencies = set(accepted_provs)

        external_events: list[ActiveEvent] = []
        event_urls: set[str] = set()
        for meta in event_candidates:
            if meta.gov_url in inspection_urls or meta.mirror_url in inspection_urls:
                continue
            if meta.agency in inspection_agencies:
                continue
            _, unqual_atts = _classify_attachments(meta.attachments)
            u_rows = []
            sha256s = {}
            failed = False
            for url, _ in unqual_atts:
                try:
                    raw = http.get_bytes(url, suffix=".xlsx")
                except httpx.HTTPError:
                    failed = True
                    break
                sha256s[url] = hashlib.sha256(raw).hexdigest()
                u_rows.extend(_parse_sheet_rows(raw))
            if failed or not u_rows:
                continue
            pcode = resolver.prov_code_by_name.get(meta.agency)
            evs = _build_events_from_unqualified(meta, u_rows, resolver, cities, pcode)
            if not evs:
                continue
            external_events.extend(evs)
            event_urls.add(meta.gov_url)
            event_urls.add(meta.mirror_url)
            kept_notices.append(
                {
                    "role": "external_event",
                    "agency": meta.agency,
                    "title": meta.title,
                    "notice_date": meta.notice_date.isoformat(),
                    "gov_url": meta.gov_url,
                    "mirror_url": meta.mirror_url,
                    "event_count": len(evs),
                    "unqualified_rows": len(u_rows),
                    "xlsx_sha256": sha256s,
                }
            )

        news_events = _load_existing_news_events(cities, inspection_urls)
        external_events.extend(news_events)
        for ev in news_events:
            for src in ev.media_sources:
                event_urls.add(src.url)

        overlap = inspection_urls & event_urls
        if overlap:
            raise RuntimeError(f"Source leakage detected: {sorted(overlap)[:5]}")

        inspections = [
            InspectionRecord(
                inspection_date=d,
                adcode=code,
                storage=storage,
                sample_count=n_cnt,
                fail_count=k_cnt,
                source="official_amr_2026",
            )
            for (d, code, storage), (n_cnt, k_cnt) in sorted(inspection_counts.items())
            if n_cnt > 0
        ]
        logistics = [
            LogisticsFlowRecord(
                origin_adcode=orig,
                target_adcode=dst,
                storage=storage,
                volume_tons=float(cnt),
                observed_date=obs_date,
            )
            for (obs_date, orig, dst, storage), cnt in sorted(logistics_counts.items())
            if orig != dst and cnt > 0
        ]

        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "inspections.jsonl").write_text(
            "\n".join(r.model_dump_json() for r in inspections) + "\n",
            encoding="utf-8",
        )
        (out_dir / "events.jsonl").write_text(
            "\n".join(e.model_dump_json() for e in external_events) + "\n",
            encoding="utf-8",
        )
        (out_dir / "logistics.jsonl").write_text(
            "\n".join(rec.model_dump_json() for rec in logistics) + "\n",
            encoding="utf-8",
        )

        prov_summary: dict[str, dict[str, Any]] = {}
        for agency in sorted(accepted_provs):
            qt, qm, ut, um = prov_match_stats[agency]
            qr = round(qm / qt, 4) if qt else 0.0
            ur = round(um / ut, 4) if ut else qr
            prov_summary[agency] = {
                "qualified_rows": qt,
                "qualified_matched": qm,
                "qualified_city_match_rate": qr,
                "unqualified_rows": ut,
                "unqualified_matched": um,
                "unqualified_city_match_rate": ur,
                "match_rate_diff": round(abs(qr - ur), 4),
            }

        total_samples = sum(r.sample_count for r in inspections)
        total_fails = sum(r.fail_count for r in inspections)
        insp_dates = sorted({r.inspection_date.isoformat() for r in inspections})
        manifest: dict[str, Any] = {
            "schema_version": "1.0",
            "data_origin": "official_chinese_amr_2026_notices_via_foodmate_mirror",
            "synthetic": False,
            "target_notice_count": sum(1 for n in kept_notices if n["role"] == "inspection_target"),
            "external_event_notice_count": sum(
                1 for n in kept_notices if n["role"] == "external_event"
            ),
            "news_event_count": len(news_events),
            "inspection_record_count": len(inspections),
            "total_samples": total_samples,
            "total_fails": total_fails,
            "base_rate": round(total_fails / total_samples, 5) if total_samples else 0.0,
            "unique_inspection_cities": len({r.adcode for r in inspections}),
            "unique_inspection_dates": len(insp_dates),
            "inspection_date_range": [insp_dates[0], insp_dates[-1]] if insp_dates else [],
            "event_count": len(external_events),
            "logistics_edge_count": len(logistics),
            "logistics_total_batches": int(sum(rec.volume_tons for rec in logistics)),
            "source_overlap_count": len(overlap),
            "province_match_rates": prov_summary,
            "notices": kept_notices,
        }
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return manifest
    finally:
        http.close()


def main() -> None:
    cli = argparse.ArgumentParser(description="Fetch real official 2026 AMR inspection data")
    cli.add_argument("--max-pages", type=int, default=20)
    cli.add_argument("--out-dir", type=Path, default=ROOT / "data_ref/real_inspections")
    cli.add_argument("--cache-dir", type=Path, default=ROOT / ".recordings/real_inspections/raw")
    args = cli.parse_args()
    manifest = build_dataset(
        max_pages=args.max_pages,
        out_dir=args.out_dir.resolve(),
        cache_dir=args.cache_dir.resolve(),
    )
    summary = {k: v for k, v in manifest.items() if k != "notices"}
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
