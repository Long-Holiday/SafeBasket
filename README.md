<div align="center">

<img src="web/public/icon.svg" width="88" alt="安心菜篮图标">

# 安心菜篮 SafeBasket

**民以食为天。今天吃什么，先看一眼。**

从公开新闻中提取食品安全事件，结合城市间物流推算 340 城各种食材的风险走势，并附上原因和新闻出处。

[![Checks](https://github.com/Long-Holiday/SafeBasket/actions/workflows/ci-verify.yml/badge.svg)](https://github.com/Long-Holiday/SafeBasket/actions/workflows/ci-verify.yml)
[![Data](https://github.com/Long-Holiday/SafeBasket/actions/workflows/pipeline-6h.yml/badge.svg)](https://github.com/Long-Holiday/SafeBasket/actions/workflows/pipeline-6h.yml)
[![License](https://img.shields.io/github/license/Long-Holiday/SafeBasket?color=0b5a3a)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-6-3178C6?logo=typescript&logoColor=white)

[**在线使用**](https://safebasket.pages.dev) · [快速开始](#快速开始) · [工作原理](#工作原理) · [部署](#部署) · [反馈问题](https://github.com/Long-Holiday/SafeBasket/issues)

<table>
  <tr>
    <td width="50%"><img src="demo/today-caution.png" alt="哈尔滨首页：猪头、猪肉等 6 种食材标为留心"></td>
    <td width="50%"><img src="demo/today-calm.png" alt="北京首页：今天没有明显风险信号"></td>
  </tr>
  <tr>
    <td align="center">有风险信号：哪些食材要挑着买</td>
    <td align="center">没有明显信号：照常挑选</td>
  </tr>
</table>

</div>

> [!IMPORTANT]
> 本项目是个人学习工具，不是官方食品安全预警。分数是由公开报道和物流模型推算的相对风险信号，不是抽检不合格或患病的概率，低分也不代表食品检测合格。请以各地市场监管部门的正式通报为准。

## 为什么做这个

民以食为天。不论什么身份、什么收入，人人都得吃饭，食品安全也就和每个人有关。

可相关消息散落在各地的新闻和通报里，很少有人会天天去翻。看到了，也未必知道和自己所在的城市有没有关系、要留心多久。安心菜篮把这些消息汇总起来，回答一个简单的问题：**在我这里，最近哪些东西该少吃？**

- **自己买菜做饭**：出门前看一眼，知道哪些食材要挑着买、哪些先换一换。
- **吃食堂、下馆子、点外卖**：不进厨房也用得上，点菜时知道最近少点什么。

## 功能

- **一句话结论**：选好城市，就能看到今天哪些食材要留心、预计哪天回落。
- **29 天走势**：每种食材显示过去 14 天、今天和未来 14 天的分数。
- **分数有出处**：列出相关事件、推算的运输路线、处置情况和新闻原文链接。
- **问题企业**：在全国地图上按城市标出被点名的企业和店铺，写明涉及的食品和代表食品，可按企业或食品查找。
- **官方市监局通告**：从新闻中整理市场监督管理局的食品抽检不合格通告；没写抽检日期的不计入风险指数。
- **健康小贴士**：每次更新换一条容易做错的生活习惯，附 PubMed 论文出处。
- **全国地图**：按城市填色，可逐日播放变化，点击城市查看当地走势。
- **方便家人使用**：支持放大字号、深色模式、一键分享，断网时可查看上次的数据。
- **自动更新**：每 6 小时采集新闻、重新计算并发布，无需维护服务器。

### 走势与原因

<img src="demo/forecast.png" alt="猪头在北京的 29 天风险走势，以及事件原因和推算的运输路线">

### 全国风险地图

<img src="demo/nation-map.png" alt="全国城市风险地图、正在关注的事件和今天分数最高的城市">

### 分数怎么看

| 分数 | 等级 | 建议 |
| :---: | :---: | --- |
| 0–29 | 平稳 | 没有明显风险信号，照常挑选、清洗、煮熟 |
| 30–59 | 留心 | 附近有相关事件，买之前先问产地和检疫票据 |
| 60–100 | 暂避 | 风险信号偏强，这几天先换别的食材 |

## 工作原理

```mermaid
flowchart LR
    A[Google News<br>Bing News] --> B[预筛与正文提取]
    B --> C[DeepSeek<br>结构化抽取]
    C --> D[原文核验<br>事件归并]
    D --> E[物流扩散<br>风险计算]
    F[(城市、货运<br>储运参数)] --> E
    E --> G[静态 JSON]
    G --> H[React 前端<br>Cloudflare Pages]
```

1. 大模型从新闻中**抽取事件**，本地规则对照原文核验食材、地点、涉案量和流向，并把同一事件的多篇报道合并。
2. 系统从跨城批次学习不同储运条件下的货源分布和跨省运输成本效应，结合公路、铁路的运输时间，**估计可能的目的地和到达日期**。
3. 系统根据到达、在售、退出三种状态**计算每日风险分数**。转载只调节证据权重，多条由同一模型推测的流向合并时折减，最终得到 0–100 分。

模型假设、参考文献、回测结果和已知局限见[风险模型文档](docs/model.md)。

## 快速开始

需要 [uv](https://docs.astral.sh/uv/) 和 Node.js 22 以上。以下步骤使用内置的虚构案例，不需要任何密钥：

```sh
git clone https://github.com/Long-Holiday/SafeBasket.git
cd SafeBasket/web
npm ci
npm run data
npm run dev
```

### 使用真实新闻

在 `pipeline/.env` 中填写 `DEEPSEEK_API_KEY`，然后运行：

```sh
cd pipeline
uv sync --locked
uv run --env-file .env safebasket run
```

结果写入 `web/public/data/`，前端刷新后即可看到。此命令会产生 DeepSeek API 费用，可用 `MAX_DAILY_COST_CNY` 设置每日估算上限。

### 显示地图底图

复制 `web/.env.example` 为 `web/.env.local`，填入腾讯位置服务的浏览器 Key。未配置时仍可查看排行和事件，详见[前端文档](web/README.md#腾讯地图)。

## 部署

Fork 本仓库并启用 GitHub Actions，在仓库设置中添加以下配置，再手动运行一次 `SafeBasket backend` 工作流。之后每 6 小时自动更新并发布到 Cloudflare Pages。

| 名称 | 类型 | 用途 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | Secret | 新闻结构化抽取、正文抓取回退、企业搜索、生成健康小贴士 |
| `CLOUDFLARE_API_TOKEN` | Secret | 发布页面，需要 Cloudflare Pages 编辑权限 |
| `CLOUDFLARE_ACCOUNT_ID` | Variable | Cloudflare 账户 |
| `VITE_TENCENT_MAP_KEY` | Variable，可选 | 腾讯地图底图 |
| `MAX_DAILY_COST_CNY` | Variable，可选 | 每日抽取与正文抓取费用的估算上限（元） |

前端是纯静态页面，也可以运行 `npm run build`，把 `web/dist/` 上传到其他静态托管。

## 项目结构

```text
SafeBasket
├── pipeline/    Python 后端：采集、抽取、风险模型、数据发布
├── web/         React 前端：城市结论、走势、全国地图
├── data_ref/    城市、货运、抽检等参考数据和模型参数
├── docs/        模型、抽取和运维文档
├── demo/        界面截图
└── .github/     自动检查、定时更新与部署
```

## 文档

- [风险模型](docs/model.md)：假设、拟合、回测和局限
- [新闻抽取与评估](docs/extraction.md)：食材识别、事件归并、录制和回放
- [数据契约与运维](docs/operations.md)：产物格式、状态文件和自动部署
- [后端](pipeline/README.md) · [前端](web/README.md) · [参考数据](data_ref/README.md)

## 参与贡献

欢迎提交 [Issue](https://github.com/Long-Holiday/SafeBasket/issues/new/choose) 和 Pull Request，开发与检查步骤见[贡献指南](CONTRIBUTING.md)。漏报、误报请附上新闻链接。安全漏洞请按[安全策略](SECURITY.md)报告。

## 数据来源与许可

代码以 [MIT](LICENSE) 许可发布。参考数据遵循各自的许可：

- 货运里程与时间：© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)，ODbL
- 城市人口：中文维基百科贡献者，[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- 行政区划：[DataV.GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector)
- 抽检记录：各地市场监管部门的公开通告
- 地图底图：[腾讯位置服务](https://lbs.qq.com/)

完整说明见[参考数据文档](data_ref/README.md)。新闻内容的版权归原媒体所有。
