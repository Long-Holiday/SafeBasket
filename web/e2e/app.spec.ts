import AxeBuilder from "@axe-core/playwright";
import { type APIRequestContext, expect, type Page, test } from "@playwright/test";
import { verdict } from "@/features/today/verdict";
import { boardSchema, type CityRisk, citySchema, eventsSchema, timelineSchema, TODAY } from "@/shared/contract/risk";
import { BANDS, bandOf } from "@/shared/contract/wording";
import { monthDay } from "@/shared/lib/date";

const styleUrl = "https://mapstyle.qpic.cn/fileupdate/jsauto/style";

async function published(request: APIRequestContext, adcode: string): Promise<CityRisk> {
  return citySchema.parse(await (await request.get(`/data/cities/${adcode}.json`)).json());
}

function topFood({ series }: CityRisk): string {
  const [food] = Object.keys(series);
  if (!food) throw new Error("No published food");
  return food;
}

const trendOf = (page: Page, food: string) => page.getByRole("slider", { name: new RegExp(`${food}风险走势`) });

function reading({ series, dates }: CityRisk, food: string, day = TODAY): string {
  const score = series[food]?.scores[day] ?? Number.NaN;
  const label = day === TODAY ? "今天" : monthDay(dates[day] ?? "");
  return `${label}，风险指数 ${score}，${BANDS[bandOf(score)].label}`;
}

async function openWithMap(page: Page, adcode = "140100") {
  await page.route(styleUrl, (route) => route.fulfill({
    headers: { "Access-Control-Allow-Origin": "*" },
    json: {},
  }));
  await page.addInitScript((styleUrl) => {
    class LatLng {
      constructor(public lat: number, public lng: number) {}
    }
    class BaseMap extends EventTarget {
      constructor(private element: HTMLElement) {
        super();
        element.addEventListener("click", () => {
          this.dispatchEvent(Object.assign(new Event("click"), { latLng: new LatLng(45.81, 126.51) }));
        });
        fetch(styleUrl).then(() => this.dispatchEvent(new Event("tilesloaded")));
      }
      on = this.addEventListener;
      off = this.removeEventListener;
      once(type: string, listener: EventListener) { this.on(type, listener, { once: true }); }
      fitBounds() { this.element.dataset.view = "全国"; }
      setCenter({ lat, lng }: LatLng) { this.element.dataset.view = `${lat},${lng}`; }
      setZoom() {}
      projectToContainer({ lat, lng }: LatLng) { return { x: (lng - 73) * 5, y: (54 - lat) * 5 }; }
      destroy() {}
    }
    Object.assign(window, { TMap: { Map: BaseMap, LatLng, LatLngBounds: class {} } });
  }, styleUrl);
  await page.goto(`/?city=${adcode}`);
  await page.getByRole("heading", { name: "全国正在发生什么" }).scrollIntoViewIfNeeded();
  const map = page.getByRole("region", { name: /风险地图/ });
  await expect(map).toHaveAttribute("aria-busy", "false");
  await page.getByRole("heading", { name: "问题企业" }).scrollIntoViewIfNeeded();
  await expect(page.getByRole("region", { name: /问题企业地图/ })).toHaveAttribute("aria-busy", "false");
  return map;
}

for (const adcode of ["140100", "100000"]) test(`适老化硬约束：AAA 对比度、字号、点击区域、无横向滚动（${adcode}）`, async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openWithMap(page, adcode);
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa"])
    .options({ rules: { "color-contrast-enhanced": { enabled: true } } })
    .analyze();
  expect(violations.map((v) => [v.id, v.nodes.map((n) => n.html.slice(0, 120))])).toEqual([]);

  const offenders = await page.evaluate(() => {
    const found: string[] = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const { parentElement: owner, textContent } = walker.currentNode;
      if (!owner || !textContent?.trim() || !owner.getClientRects().length) continue;
      if (parseFloat(getComputedStyle(owner).fontSize) < 16) found.push(`字号 ${textContent}`);
    }
    for (const control of document.querySelectorAll("button, a, summary")) {
      const { height } = control.getBoundingClientRect();
      if (height && height < 48) found.push(`点击区域 ${control.textContent}`);
    }
    if (document.documentElement.scrollWidth > document.documentElement.clientWidth) found.push("横向滚动");
    return found;
  });
  expect(offenders).toEqual([]);
});

for (const adcode of ["140100", "100000"]) test(`320px 小屏放大字号并展开所有折叠内容后不横向滚动（${adcode}）`, async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await openWithMap(page, adcode);
  await page.getByRole("button", { name: "放大字号" }).click();
  const overflow = await page.evaluate(() => {
    for (const details of document.querySelectorAll("details")) details.open = true;
    return document.documentElement.scrollWidth - document.documentElement.clientWidth;
  });
  expect(overflow).toBe(0);
});

test("点击城市区块在本地判定所属城市，只请求对应城市数据并更新走势", async ({ page, request, baseURL }) => {
  const harbin = await published(request, "230100");
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const foreign: string[] = [];
  const cities: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin !== baseURL) foreign.push(request.url());
    if (url.pathname.startsWith("/data/cities/")) cities.push(url.pathname);
  });
  const map = await openWithMap(page);
  const range = page.getByRole("group", { name: "风险地图范围", exact: true });
  await range.getByRole("button", { name: "太原周边" }).click();
  await expect(map).toHaveAttribute("data-view", "37.857014,112.549248");
  await range.getByRole("button", { name: "全国", exact: true }).click();
  await expect(map).toHaveAttribute("data-view", "全国");
  await map.click();
  await expect(page).toHaveURL(/city=230100/);
  await expect(page.getByRole("slider", { name: /冻猪肉风险走势/ })).toHaveAttribute("aria-valuetext", reading(harbin, "冻猪肉"));
  expect(cities).toEqual(["/data/cities/140100.json", "/data/cities/230100.json"]);
  expect(new Set(foreign)).toEqual(new Set([styleUrl]));
  expect(errors).toEqual([]);
});

test("站点允许抓取和收录，数据不可用时首屏仍显示免责声明", async ({ page, request }) => {
  const robots = await request.get("/robots.txt");
  expect((await robots.text()).trim()).toBe("User-agent: *\nAllow: /");
  const meta = await request.get("/data/meta.json");
  expect(meta.headers()).not.toHaveProperty("x-robots-tag");
  await page.route("**/data/**", (route) => route.abort());
  await page.goto("/?city=140100");
  await expect(page.locator('head meta[name="robots"]')).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "数据没加载出来" })).toBeVisible();
  const disclaimer = page.getByRole("banner").getByText(
    "个人学习工具，数据汇总自公开新闻报道，风险曲线为算法推演结果，仅供参考，不构成官方食品安全预警。所有代码已经开源。",
  );
  await expect(disclaimer).toBeInViewport({ ratio: 1 });
});

test("未配置 Key 或 SDK 不可用时，排行仍可用且不触发 CSP", async ({ page }) => {
  await page.route("https://map.qq.com/api/gljs?*", (route) => route.abort());
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.text().includes("Content Security Policy")) errors.push(message.text());
  });
  await page.goto("/?city=140100");
  await page.getByRole("heading", { name: "全国正在发生什么" }).scrollIntoViewIfNeeded();
  await expect(page.getByText(/未配置腾讯地图 Key|腾讯地图加载失败/)).toBeVisible();
  await page.getByRole("button", { name: /哈尔滨.*黑龙江/ }).click();
  await expect(page.getByRole("button", { name: "看哈尔滨的买菜建议" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("家人打开链接后可换地区，下次直接回到所选地区", async ({ page, request }) => {
  const harbin = await published(request, "230100");
  await page.goto("/?city=140100");
  await expect(page.getByRole("status").first()).toContainText("模拟演示数据");
  await page.getByRole("button", { name: /太原.*换地区/ }).click();
  await page.getByRole("searchbox", { name: /输入城市名/ }).fill("heb");
  await page.getByRole("searchbox", { name: /输入城市名/ }).press("Enter");
  await expect(page).toHaveURL(/city=230100/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(verdict(harbin.daily_advice).join(""));
  await page.goto("/");
  await expect(page.getByRole("button", { name: /哈尔滨.*换地区/ })).toBeVisible();
});

test("从城市逐级放大到全省、全国汇总，再从汇总进入城市", async ({ page, request }) => {
  const timeline = timelineSchema.parse(await (await request.get("/data/timeline.json")).json());
  const highest = (region: string, food: string) =>
    Math.max(...Object.entries(timeline.scores[food] ?? {})
      .filter(([adcode]) => adcode.startsWith(region))
      .map(([, scores]) => scores[TODAY] ?? 0));
  const chart = page.getByRole("slider", { name: /冻猪肉风险走势/ });
  await page.goto("/?city=140100");
  await page.getByRole("button", { name: "看山西全省" }).click();
  await expect(page).toHaveURL(/city=140000/);
  await page.getByRole("button", { name: /^冻猪肉\s*\d/ }).click();
  await expect(chart).toHaveAttribute("aria-valuetext", new RegExp(`风险指数 ${highest("14", "冻猪肉")}，`));
  await page.getByRole("button", { name: "看全国" }).click();
  await expect(page).toHaveURL(/city=100000/);
  await page.getByRole("button", { name: /^冻猪肉\s*\d/ }).click();
  await expect(chart).toHaveAttribute("aria-valuetext", new RegExp(`风险指数 ${highest("", "冻猪肉")}，`));
  await page.reload();
  await expect(page.getByRole("button", { name: /全国.*换地区/ })).toBeVisible();
  await page.getByRole("region", { name: /冻猪肉分数最高的城市/ }).getByRole("button", { name: /^哈尔滨/ }).click();
  await expect(page).toHaveURL(/city=230100/);
});

test("走势图可用键盘逐日查看，地图可查看事件与波及城市", async ({ page, request }) => {
  const taiyuan = await published(request, "140100");
  const { events } = eventsSchema.parse(await (await request.get("/data/events.json")).json());
  const reach = events.find(({ title }) => title.startsWith("哈尔滨大型冷库"))?.reach.length;
  await openWithMap(page);
  const food = topFood(taiyuan);
  const chart = trendOf(page, food);
  await chart.focus();
  await chart.press("ArrowRight");
  await expect(chart).toHaveAttribute("aria-valuetext", reading(taiyuan, food, TODAY + 1));
  await page.getByRole("button", { name: new RegExp(`哈尔滨大型冷库.*波及 ${reach} 城`) }).click();
  await page.getByRole("button", { name: /长春.*报道点名/ }).click();
  await page.getByRole("button", { name: "看长春的买菜建议" }).click();
  await expect(page).toHaveURL(/city=220100/);
});

test("健康小贴士附论文链接和就医提醒", async ({ page }) => {
  const tip = page.getByRole("region", { name: "健康小贴士" });
  await page.goto("/?city=140100");
  await expect(tip.getByRole("link", { name: /论文依据/ })).toHaveAttribute(
    "href",
    /^https:\/\/pubmed\.ncbi\.nlm\.nih\.gov\/\d+\/$/,
  );
  await expect(tip).toContainText("不能代替医生的建议");
  await expect(page.locator("main > section").last()).toHaveAccessibleName("健康小贴士");
});

test.describe(() => {
  test.use({ serviceWorkers: "block" });

  test("健康小贴士缺失时隐藏版块，不影响其他内容", async ({ page }) => {
    await page.route("**/data/health_tip.json*", (route) => route.fulfill({ status: 404 }));
    const missing = page.waitForResponse("**/data/health_tip.json*");
    await page.goto("/?city=140100");
    await missing;
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByRole("region", { name: "健康小贴士" })).toHaveCount(0);
  });
});

test("没有风险信号的城市不列食材，并说明不等于检测合格", async ({ page, request }) => {
  const summary: { cities: Record<string, { top_food: string | null }> } = await (
    await request.get("/data/summary.json")
  ).json();
  const quiet = Object.entries(summary.cities).find(([, { top_food }]) => top_food === null)?.[0];
  await page.goto(`/?city=${quiet}`);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("今天没有明显风险信号");
  await expect(page.getByText("没有报道不等于检测合格")).toBeVisible();
  await expect(page.getByRole("slider", { name: /风险走势/ })).toHaveCount(0);
});

test("断网后仍能打开上次的城市并说明数据来自缓存", async ({ page, context, request }) => {
  const food = topFood(await published(request, "140100"));
  await page.goto("/?city=140100");
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await context.setOffline(true);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(trendOf(page, food)).toBeVisible();
});

test("问题企业按城市标在地图上，可按食品查找，地点不明的单独列出", async ({ page }) => {
  await openWithMap(page);
  const companies = page.getByRole("region", { name: "问题企业", exact: true });
  await companies.scrollIntoViewIfNeeded();
  const map = companies.getByRole("region", { name: /问题企业地图/ });
  await expect(map).toHaveAttribute("aria-busy", "false");
  await map.click();
  await expect(companies.getByRole("status")).toHaveText("哈尔滨：1 家");
  await expect(companies.getByRole("heading", { level: 3 })).toHaveText(["模拟海味食品有限公司"]);
  await companies.getByRole("button", { name: "返回全国" }).click();
  await companies.getByRole("button", { name: "地点不明的 1 家" }).click();
  await expect(companies.getByRole("heading", { level: 3 })).toHaveText(["模拟城区惠民生鲜超市"]);
  await companies.getByRole("button", { name: "返回全国" }).click();
  await companies.getByRole("searchbox").fill("芒果");
  await expect(companies.getByRole("heading", { level: 3 })).toHaveText(["模拟城区惠民生鲜超市"]);
  await companies.getByRole("searchbox").fill("没有这家店");
  await expect(companies.getByRole("status")).toContainText("不代表检测合格");
});

test("市监局通告标明是否计入指数并列出点名企业", async ({ page }) => {
  await page.goto("/?city=140100");
  const notices = page.getByRole("region", { name: "官方市监局通告" });
  await expect(notices.getByText("未写抽检日期，不计入风险指数")).toBeVisible();
  await notices.getByText("点名 2 家").click();
  await expect(notices.getByText(/模拟海味食品有限公司/)).toBeVisible();
});

test.describe("通告很多时", () => {
  test.use({ serviceWorkers: "block" });

  test("市监局通告版块高度不随通告条数增长", async ({ page, request }) => {
    const board = boardSchema.parse(await (await request.get("/data/board.json")).json());
    const heightWith = async (count: number) => {
      const notices = Array.from({ length: count }, (_, index) =>
        board.notices.map((notice) => ({
          ...notice,
          source: { ...notice.source, url: `${notice.source.url}?copy=${index}` },
        })),
      ).flat();
      await page.route("**/data/board.json*", (route) => route.fulfill({ json: { ...board, notices } }));
      await page.goto("/?city=140100");
      const section = page.getByRole("region", { name: "官方市监局通告" });
      await expect(section.getByRole("heading", { level: 3 })).toHaveCount(notices.length);
      return section.evaluate((element) => element.getBoundingClientRect().height);
    };
    expect(await heightWith(20)).toBe(await heightWith(10));
  });
});
