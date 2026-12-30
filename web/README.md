# 安心菜篮前端

纯静态页面，读取 `public/data/` 下的后端产物，构建结果在 `dist/`，可直接上传到任意静态托管。需要 Node 22 以上和 uv。

```sh
cd web
npm ci
npm run data     # 用后端生成模拟数据，会覆盖 public/data
npm run dev
npm run lint && npm test && npm run build && npm run e2e
```

首次运行 `npm run e2e` 前执行 `npx playwright install chromium-headless-shell`。本机设置了 HTTP 代理时，需把 `localhost` 加入 `no_proxy`。

- `src/shared/contract/risk.ts` 对应 `pipeline/src/safebasket/contracts/output.py`，`npm test` 会用真实后端产物核对两端。
- `src/features/` 下各目录互不引用，只依赖 `src/shared/`，由 ESLint 检查。
- `?city=` 接受城市、省份（如 `370000`）和全国（`100000`）代码。全省、全国汇总由 `src/shared/contract/region.ts` 从 `timeline.json` 和 `events.json` 计算，每种食材逐日取辖区内城市的最高分。
- `public/_headers` 声明缓存和内容安全策略，本地预览使用同一份策略。

## 腾讯地图

在[腾讯位置服务控制台](https://lbs.qq.com/dev/console/application/mine)申请开通 JavaScript API GL 的浏览器 Key，并设置开发和部署域名白名单。复制 `web/.env.example` 为 `web/.env.local`，填入 `VITE_TENCENT_MAP_KEY`，然后重启 `npm run dev`。部署时在 `npm run build` 前提供该变量。浏览器 Key 会随前端发布，不能填入服务端密钥或 SK。

全国区域进入视口附近时才加载 JavaScript API GL，只使用底图、视野和坐标投影。城市色块与事件连线由浏览器本地绘制。未配置 Key 时不请求腾讯服务，仍可查看排行和事件。地图需要联网，部署时应保留 `public/_headers` 中的 CSP 和 SDK 自带的版权与审图信息。

`npm run map` 使用 `data_ref/cities_340.json` 离线生成 `src/shared/geo/cities.json`。

地图按城市区划填色，边界来自 DataV.GeoAtlas（GCJ-02，与腾讯底图一致），经简化后保存在 `src/shared/geo/regions.json`，随地图面板按需加载。更新边界时执行 `npm --prefix tools/atlas ci && node tools/atlas/build.mjs`，也可在命令后附上已下载的 `100000_full_city.json`。只绘制 340 城之间的内部界线，国界、港澳台和南海诸岛以腾讯底图为准。

点击地图时，在本地判断落点所属的城市区划，然后读取本站 `/data/cities/{adcode}.json` 更新走势；落在海面、境外或未收录地区时不响应。不调用逆地理编码或区划查询。底图加载仍受腾讯位置服务配额限制。
