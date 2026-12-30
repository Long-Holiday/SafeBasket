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
- `public/_headers` 声明缓存和内容安全策略，本地预览使用同一份策略。
- `npm run map` 从[阿里云 DataV.GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector)获取当前提供的最新边界，结合 `data_ref/cities_340.json` 重新生成 `src/shared/geo/`，页面离线使用生成的快照。底图源自高德开放平台，官方标注 `areas_v3` 更新于 2021 年 5 月，仅供学习交流使用。
- 台湾省（含钓鱼岛及其附属岛屿）、三沙市和海上界线只投影、不抽稀；右下角南海诸岛附图与主图共用边界，切换范围时保持可见。**该底图没有审图号，公开上线前应换成自然资源部标准地图服务的底图，或完成地图审核。**
