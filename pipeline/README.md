# SafeBasket 离线后端

在仓库的 `pipeline/` 下运行。需要 uv，`uv sync` 会创建 `.venv` 并安装锁定的 Python 3.12 依赖。没有常驻数据库、Web 服务或模型下载。

```sh
cd pipeline
uv sync --locked
uv run safebasket run --simulation
uv run safebasket run --dry-run
uv run safebasket run --skip-llm
# 在 pipeline/.env 中填写 DEEPSEEK_API_KEY 后启用在线抓取与计费调用
uv run --env-file .env safebasket run
```

- `--simulation` 固定在北京时间 2026-12-29 14:00，仅加载 `src/safebasket/harbin.json` 中的虚构案例，默认写到 `../dist/demo/`，不读取或写入正式状态。不要把演示产物当作真实事件发布。
- `--dry-run` 不联网、不更新目标目录，在临时目录执行计算和全量输出校验。`--skip-llm` 不采集，但应用人工纠偏、按北京时间重算并保存状态。未配置密钥也走离线降级。
- 默认 `--ref-dir ../data_ref --state-dir ../.state --out-dir ../web/public/data`。在线运行可覆盖 `--lookback-hours 24` 或 `48`，自动模式距上次完整成功超过 12 小时补采 48 小时。单机请串行运行，同一目录只允许一个写入者。
- `DEEPSEEK_MODEL` 默认 `deepseek-flash`，结构化抽取关闭思考模式，避免推理占用 700 token 输出预算。每次 HTTP 尝试都消耗 `MAX_LLM_CALLS_PER_RUN`（默认及上限 40），相邻请求至少间隔 4.01 秒。`MAX_DAILY_COST_CNY` 默认 2，按北京时间归零。按每百万输入/输出 token 2/8 元估算，先按字节预留，返回用量后结算。重试失败仍扣预留额。**这是应用估算，不是服务商账单硬上限**；更换模型、调整价格、进程崩溃或丢失状态会影响估算。

## 数据契约与运维

`meta.json` 指向本批次，`summary.json` 包含 340 城概览，`cities/{adcode}.json` 包含 5 类食材从 D−14 到 D+14 的 29 个日点。读取时核对三个文件的 `data_version`（UTC 精确到秒），不同则重新获取。生成后先全量校验，再逐文件替换，最后更新 `meta.json`；整批原子上线应由静态托管层完成。

`pipeline_status` 为 `healthy`、`degraded_ingest`、`degraded_llm` 或 `simulation`。调用方必须展示非健康提示。低分或零分仅表示已收录事件的模型信号弱，**不代表检测合格或购买安全**。`peak_7d_score` 包含今天至 D+7；`trend_7d` 对比 D+7 与今天，相差至少 5 分才标记升降。分值达到 10 的当日、未来和部分历史拐点带归因；`propagation_by_category` 区分同一事件在不同食材上的路径。只把 `explicit_destination` 解读为报道提及目的地，中转节点和时间始终是估算。展示新闻标题、摘要时使用纯文本，不渲染为 HTML。

`.state/` 下 `events_active.json` 保存聚合事件，`url_seen.json` 保存规范化链接摘要及到期日，`run_meta.json` 保存成功时间、失败数及预算，`pending.json` 保存中断的候选新闻（最多 600 条，下一轮重新预筛，超过 72 小时不再送审）。仅空目录视为冷启动，损坏的状态会阻止覆盖发布。事件满 60 天后，仅在当前所有城市所有品类的单事件贡献都低于 1 分时移除。

`data_ref/manual_overrides.yaml` 支持 `suppress_event_ids` 和 `add_events`。后者每项采用 `contracts/event.py` 的 `Report`：按 `harbin.json` 的事件字段去掉 `is_valid_food_safety_alert`、`event_type`、`reject_reason`，补上 `media_sources: [{media: 媒体名, published_at: 'YYYY-MM-DD', url: https://...}]`。人工数据需填写正确的省、市、区划码；线上抽取会按省市名纠正代码。补录后会进快照，撤下请使用事件 ID 屏蔽。被屏蔽的 ID 不等于永久屏蔽所有后续不同标题的报道。

`.github/workflows/pipeline-6h.yml` 在默认分支定时或手动运行，需要 Actions 写仓库权限、允许更新 `state-snapshot` 分支以及 `DEEPSEEK_API_KEY` Secret。单提交快照用 `--force-with-lease` 防覆盖，定期备份事件文件。`safebasket-data` Artifact 是供前端/部署作业消费的**数据目录内容**，不执行 Cloudflare 部署。未配置密钥时不要把空快照的输出作为实时预警上线。

## 数学假设与验证

- 按 `docs/ARCHITECTURE.md` §4.1 正文：L1 仅本地；L2 限 180 公里直连；L3 按跳数分层松弛，保留三跳内最优路径；L4 无跳数上限，用负对数亲和度跑 Dijkstra。点名流向超出跳数限制时用全图估算到达时间。不同食材、起点和层级分开缓存。
- Gamma 到达响应按**均值**而非中位数参数化；Weibull 生存函数与查封半衰期分别建模流通寿命和清查。`log1p` / `expm1` 计算 Noisy-OR；按对数贡献用最大余数法分配整数百分比，避免总和偏离 100%。
- 这是基于公开报道的相对信号，并非对真实货物流向的观测，未经过流行病学概率校准。转载量、媒体选择偏差、事件间相关性都会改变分数。历史曲线是以当前已知信息回算，不是当时已发布的预测。正式校准需保留逐期快照，按首次曝光时间滚动验证，不可使用未来通报回填当时特征。

```sh
uv run python scripts/build_cold_chain_graph.py
uv run ruff check && uv run ruff format --check
uv run mypy && uv run lint-imports
uv run pytest -q
```
