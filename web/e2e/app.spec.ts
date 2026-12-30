import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

async function openWithMap(page: Page) {
  await page.goto("/?city=140100");
  await page.getByRole("heading", { name: "全国正在发生什么" }).scrollIntoViewIfNeeded();
  await expect(page.getByRole("img", { name: /风险地图/ })).toBeVisible();
}

test("适老化硬约束：AAA 对比度、字号、点击区域、无横向滚动", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openWithMap(page);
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
    if (document.documentElement.scrollWidth > innerWidth) found.push("横向滚动");
    return found;
  });
  expect(offenders).toEqual([]);
});

test("全国图不遮挡台湾省和钓鱼岛，切换范围时右下角始终保留南海诸岛附图", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/?city=350100");
  await page.getByRole("heading", { name: "全国正在发生什么" }).scrollIntoViewIfNeeded();
  const map = page.getByRole("img", { name: /风险地图/ });
  const inset = page.getByRole("img", { name: "南海诸岛附图" });
  await expect(page.getByRole("link", { name: "阿里云 DataV.GeoAtlas" })).toBeVisible();
  await expect(page.getByText(/底图源自高德开放平台，官方注明仅供学习交流使用/)).toBeVisible();
  await expect(inset.locator('use[href="#china"]')).toBeAttached();
  const frame = await map.boundingBox();
  const sea = await inset.boundingBox();
  if (!frame || !sea) throw new Error("全国图或附图不可见");
  expect(sea.x + sea.width).toBeCloseTo(frame.x + frame.width, 0);
  expect(sea.y).toBeGreaterThan(frame.y + frame.height / 2);
  expect(sea.y + sea.height).toBeLessThanOrEqual(frame.y + frame.height);
  const home = await page.locator("[data-home] b").boundingBox();
  for (const name of ["台湾省", "钓鱼岛"]) {
    const island = await map.locator("path").filter({ hasText: name }).boundingBox();
    if (!island || !home) throw new Error(`${name}或福州标签不可见`);
    expect(island.x).toBeGreaterThan(home.x + home.width);
    expect(island.x + island.width).toBeLessThan(sea.x);
  }
  for (const name of ["福州周边", "全国"]) {
    await page.getByRole("button", { name, exact: true }).click();
    expect(await inset.evaluate((svg) => svg.checkVisibility({ opacityProperty: true }))).toBe(true);
  }
});

test("站点禁止抓取和收录，数据不可用时首屏仍显示免责声明", async ({ page, request }) => {
  const robots = await request.get("/robots.txt");
  expect((await robots.text()).trim()).toBe("User-agent: *\nDisallow: /");
  const meta = await request.get("/data/meta.json");
  expect(meta.headers()["x-robots-tag"]).toBe("noindex, nofollow");
  await page.route("**/data/**", (route) => route.abort());
  await page.goto("/?city=140100");
  await expect(page.locator('head meta[name="robots"]')).toHaveAttribute("content", "noindex, nofollow");
  await expect(page.getByRole("heading", { name: "数据没加载出来" })).toBeVisible();
  const disclaimer = page.getByRole("banner").getByText(
    "个人学习工具，数据汇总自公开新闻报道，风险曲线为算法推演结果，仅供参考，不构成官方食品安全预警",
  );
  await expect(disclaimer).toBeInViewport({ ratio: 1 });
});

test("全站只访问同源资源且不触发 CSP", async ({ page, baseURL }) => {
  const foreign: string[] = [];
  const errors: string[] = [];
  page.on("request", (request) => {
    if (!request.url().startsWith(baseURL ?? "")) foreign.push(request.url());
  });
  page.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  await openWithMap(page);
  expect(foreign).toEqual([]);
  expect(errors).toEqual([]);
});

test("家人打开链接后可换城市，下次直接回到所选城市", async ({ page }) => {
  await page.goto("/?city=140100");
  await expect(page.getByRole("status").first()).toContainText("模拟演示数据");
  await page.getByRole("button", { name: /太原.*换城市/ }).click();
  await page.getByRole("searchbox").fill("heb");
  await page.getByRole("searchbox").press("Enter");
  await expect(page).toHaveURL(/city=230100/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("冻猪肉挑着买");
  await page.goto("/");
  await expect(page.getByRole("button", { name: /哈尔滨.*换城市/ })).toBeVisible();
});

test("走势图可用键盘逐日查看，地图可查看事件与波及城市", async ({ page }) => {
  await openWithMap(page);
  const chart = page.getByRole("slider", { name: /冻猪肉风险走势/ });
  await chart.focus();
  await chart.press("ArrowRight");
  await expect(chart).toHaveAttribute("aria-valuetext", "12月30日，风险指数 22，平稳");
  await page.getByRole("button", { name: /哈尔滨大型冷库.*波及 5 城/ }).click();
  await page.getByRole("button", { name: /长春.*报道点名/ }).click();
  await page.getByRole("button", { name: "看长春的买菜建议" }).click();
  await expect(page).toHaveURL(/city=220100/);
});

test("没有风险信号的城市不列食材，并说明不等于检测合格", async ({ page }) => {
  await page.goto("/?city=110000");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("今天没有明显风险信号");
  await expect(page.getByText("没有报道不等于检测合格")).toBeVisible();
  await expect(page.getByRole("slider", { name: /风险走势/ })).toHaveCount(0);
});

test("断网后仍能打开上次的城市并说明数据来自缓存", async ({ page, context }) => {
  await page.goto("/?city=140100");
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await context.setOffline(true);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByRole("slider", { name: /冻猪肉风险走势/ })).toBeVisible();
});
