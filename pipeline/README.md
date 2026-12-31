# SafeBasket 离线后端

以下命令在仓库的 `pipeline/` 下运行。需要 uv，`uv sync` 会创建 `.venv` 并安装锁定的 Python 3.12 依赖。没有常驻数据库、Web 服务或模型下载。

```sh
cd pipeline
uv sync --locked
uv run safebasket run --simulation
uv run safebasket run --dry-run
uv run safebasket run --skip-llm
# 在 pipeline/.env 中填写 DEEPSEEK_API_KEY 后启用在线抓取与计费调用
uv run --env-file .env safebasket run
```

- `--simulation` 固定在北京时间 2026-12-29 14:00，仅加载 `src/safebasket/harbin.json` 中的虚构案例和 `health_tip.json` 中的样例小贴士，默认写到 `../dist/demo/`，不读取或写入正式状态。不要把演示产物当作真实事件发布。
- `--dry-run` 不联网、不更新目标目录，在临时目录执行计算和全量输出校验。`--skip-llm` 不采集，但应用人工纠偏、按北京时间重算并保存状态，更新算法或参数后用它即可，无需重新抓取。运行状态沿用上次采集的结果，但距上次完整成功超过 24 小时会标为 `degraded_llm`。未配置密钥也走离线降级。
- 默认 `--ref-dir ../data_ref --state-dir ../.state --out-dir ../web/public/data`。在线运行可用 `--lookback-hours` 指定 24 至 504 之间 24 的倍数，超过 5 天按 5 天分段检索，自动模式距上次完整成功超过 12 小时补采 48 小时。单机请串行运行，同一目录只允许一个写入者。
- `DEEPSEEK_MODEL` 默认 `deepseek-flash`，结构化抽取关闭思考模式，避免推理占用 8000 token 输出预算。每次 HTTP 尝试都消耗 `MAX_LLM_CALLS_PER_RUN`（默认不限），相邻请求至少间隔 4.01 秒。`MAX_DAILY_COST_CNY` 默认不限，用量按北京时间归零。按每百万输入/输出 token 2/8 元估算，先按字节预留，返回用量后结算。重试失败仍扣预留额。正文抓取失败时回退 [DeepSeek Fetch](https://api-docs.deepseek.com/zh-cn/guides/fetch/)，按每次成功 0.005 元计入同一预算。**这是应用估算，不是服务商账单硬上限**；更换模型、调整价格、进程崩溃或丢失状态会影响估算。

## 模块

| 模块 | 职责 |
| --- | --- |
| `cli.py` | 命令行参数，以及 `run`、`calibrate`、`backtest` 三个子命令 |
| `pipeline.py` | 串联采集、抽取、计算和发布 |
| `reference.py` | 加载并校验 `data_ref/` 中的参考数据 |
| `recording.py` | 录制在线运行，离线回放 |
| `ingest/` | 新闻检索、正文下载、DeepSeek Fetch 回退和限速 |
| `extract/` | 预筛、模型抽取和原文核验 |
| `state/` | 事件归并和运行状态 |
| `model/` | 物流扩散、风险曲线、校准和回测，不访问网络 |
| `publish/` | 生成并校验静态数据 |
| `contracts/` | 各阶段共用的数据类型 |

各阶段互不引用，只共享 `contracts/`，由 import-linter 检查。

## 文档

- [风险模型](../docs/model.md)：假设、校准、回测和局限
- [新闻抽取与评估](../docs/extraction.md)：食材识别、事件归并、录制和回放
- [数据契约与运维](../docs/operations.md)：产物格式、状态文件、人工修正和自动部署
