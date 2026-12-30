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
- `--dry-run` 不联网、不更新目标目录，在临时目录执行计算和全量输出校验。`--skip-llm` 不采集，但应用人工纠偏、按北京时间重算并保存状态，更新算法或参数后用它即可，无需重新抓取。运行状态沿用上次采集的结果，但距上次完整成功超过 24 小时会标为 `degraded_llm`。未配置密钥也走离线降级。
- 默认 `--ref-dir ../data_ref --state-dir ../.state --out-dir ../web/public/data`。在线运行可用 `--lookback-hours` 指定 24 至 504 之间 24 的倍数，超过 5 天按 5 天分段检索，自动模式距上次完整成功超过 12 小时补采 48 小时。单机请串行运行，同一目录只允许一个写入者。
- `DEEPSEEK_MODEL` 默认 `deepseek-flash`，结构化抽取关闭思考模式，避免推理占用 8000 token 输出预算。每次 HTTP 尝试都消耗 `MAX_LLM_CALLS_PER_RUN`（默认不限），相邻请求至少间隔 4.01 秒。`MAX_DAILY_COST_CNY` 默认不限，用量按北京时间归零。按每百万输入/输出 token 2/8 元估算，先按字节预留，返回用量后结算。重试失败仍扣预留额。**这是应用估算，不是服务商账单硬上限**；更换模型、调整价格、进程崩溃或丢失状态会影响估算。

## 真实样本录制与离线评估

```sh
uv run --env-file .env safebasket run --record ../.recordings/new-batch --lookback-hours 48
uv run safebasket run --replay ../.recordings/new-batch
uv run safebasket run --replay ../.recordings/new-batch --dry-run
```

首次录制使用新目录。默认从空状态开始，在线输出存入 `online/`。录制目录已加入 Git 忽略清单。成功解析的 RSS 原文在 `rss/`，`inputs.json` 保存批次时间与起始状态，`enriched.jsonl` 保存主稿及实际抽取的正文或摘要，`llm.jsonl` 按请求顺序保存消息、原始 JSON 响应及用量，包括拒绝和纠错。只记录 HTTP 消息体。网页原文压缩存入 `pages/`，`pages.jsonl` 记录对应网址。普通在线运行也会按同样格式自动存档到 `.recordings/runs/<UTC 时间>/`（可用 `--archive-dir` 改位置），可直接用 `--replay` 离线重放；存档不会自动清理。`reports.json` 是归并前的抽取基线。

回放按录制时间重新解析 RSS、聚类、校验已有模型回答，使用当前参考表、人工修正和模型参数，输出到 `replay/`。回放始终离线，缺少模型响应会中断送审并返回 `degraded_llm`，正文、标题、来源或发布日期不一致会报错。改提示词或换模型后，用 `--reextract <目录>` 以存档正文重新调用模型，不重新抓取新闻，输出到 `reextract/`。回放日志中的 token 是复用的历史用量。

按新闻原文制作 `review.json` 数组后，可执行下列评估。每项填写送审稿的 `source`（规范化 URL）、`origin_adcode`、`incident_date`、`primary_food` 及 `destinations`（已证实的目的地代码数组）。`primary_food` 填食材规范名。拒绝样本的城市、日期和食材填 `null`，目的地填 `[]`。缺少原始回答的样本标记 `submitted: false`。目录可包含多个按日期录制的子批次，标签按 URL 唯一。

```sh
uv run python scripts/evaluate_recordings.py ../.recordings/new-batch
```

评估按新闻逐篇比较收录精确率、召回率和错误来源。`exact_fields` 要求事件城市、日期、主食材和明确流向全部一致。食安事件是否收录与市场流通风险分开判断，原文明确整批受控且未流入市场时保留事件，跳过市场风险传播。

日期归一化参考 Chang 与 Manning 的 SUTime（LREC 2012，ACL Anthology L12-1122），事件字段的原文核验参考 Li 等的文档级论元抽取研究（NAACL 2021，DOI 10.18653/v1/2021.naacl-main.69）。跨稿归并结合时间、地点和参与实体，参考 Bugert 等的跨语料事件共指研究（Computational Linguistics 2021，DOI 10.1162/coli_a_00407）。同城、食材重叠且相隔不超过 7 天的报道，若点名同一企业，或同类危害下来源相同、涉案量相同、按词语稀有度加权的文字相似，或危害标签不同但标题高度相似，则连成一组合并为一个事件；整组时间跨度不超过 7 天，批号冲突时不合并。流向城市由模型提名并经原文核验，再由规则扫描全文补充收货、采购及外地封存的城市；可能流向、常年销路、引用的旧案和只写到省份的不计入。同组报道首篇不成立时最多续读三篇。本项目用本地规则核验中文报道，按独立新闻窗口检查误报和漏报。

## 食材识别与归并

食材名称不设固定清单，由模型从新闻中逐一提取，每项含规范名 `name`、原文写法 `mention` 和储运条件 `storage`。每次提取都会附上活跃事件及本轮已提取的食材名 `known_foods`，别名和俗称沿用已有名称，同名食材合并并沿用已有储运条件。原文找不到的食材会被丢弃，“蔬菜”“水产”等统称不作为食材名。

抽检通报点名多家互不相关的店铺时，模型把首家写入主字段，其余逐家写入 `other_findings`，抽取后拆成各自独立的事件，标题、摘要、严重度和供应链级别互不沿用。原文中归属不同店铺的食材若被合并到同一条，或拆出的条目没有写明自己的食材，该回答会被打回重抽。归并时，来自同一篇报道且食材不重叠的事件不会合并。

预测参数不按食材单独设置，由 `storage` 对应到 `food_params.yaml` 的六类储运参数：`chilled` 冷鲜、`frozen` 冷冻、`perishable` 短保、`durable` 耐储、`live` 鲜活水产、`ambient` 常温。校准用的抽检与物流记录同样以 `storage` 标注。

## 数据契约与运维

产物目录包含 `meta.json`、`summary.json`、`cities/{adcode}.json`、`timeline.json`（各食材有风险城市的 29 天分数，按波及城市数排序）和 `events.json`（全国活跃事件及其波及城市）。

`meta.json` 指向本批次，`summary.json` 包含 340 城概览，`cities/{adcode}.json` 仅包含对该城市有风险信号的食材，按今日分数降序，每种从 D−14 到 D+14 共 29 个日点，没有信号时为空。读取时核对三个文件的 `data_version`（UTC 精确到秒），不同则重新获取。生成后先全量校验，再逐文件替换，最后更新 `meta.json`；整批原子上线应由静态托管层完成。

`pipeline_status` 为 `healthy`、`degraded_ingest`、`degraded_llm` 或 `simulation`。调用方必须展示非健康提示。低分或零分仅表示已收录事件的模型信号弱，**不代表检测合格或购买安全**。`peak_7d_score` 包含今天至 D+7；`trend_7d` 对比 D+7 与今天，相差至少 5 分才标记升降。分值达到 5 的当日、未来和部分历史拐点带归因；`propagation_by_food` 区分同一事件在不同食材上的路径。只把 `explicit_destination` 解读为报道提及目的地，中转节点和时间始终是估算。展示新闻标题、摘要时使用纯文本，不渲染为 HTML。

`.state/` 下 `events_active.json` 保存聚合事件，`url_seen.json` 保存规范化链接摘要及到期日，`run_meta.json` 保存成功时间、失败数及预算，`pending.json` 保存中断或抽取失败的候选新闻（最多 600 条，下一轮重新预筛，超过 72 小时且超出本轮回看窗口的不再送审）。仅空目录视为冷启动，损坏的状态会阻止覆盖发布。事件满 60 天后，仅在当前所有城市所有食材的单事件贡献都低于 1 分时移除。

`data_ref/manual_overrides.yaml` 支持 `suppress_event_ids` 和 `add_events`。后者每项采用 `contracts/event.py` 的 `Report`：按 `harbin.json` 的事件字段去掉 `is_valid_food_safety_alert`、`event_type`、`reject_reason`，补上 `media_sources: [{media: 媒体名, published_at: 'YYYY-MM-DD', url: https://...}]`。人工数据需填写正确的省、市、区划码；线上抽取会按省市名纠正代码。补录后会进快照，撤下请使用事件 ID 屏蔽。被屏蔽的 ID 不等于永久屏蔽所有后续不同标题的报道。

`.github/workflows/pipeline-6h.yml` 在默认分支定时或手动运行，需要 Actions 写仓库权限、允许更新 `state-snapshot` 分支以及 `DEEPSEEK_API_KEY` Secret。单提交快照用 `--force-with-lease` 防覆盖，定期备份事件文件。`safebasket-data` Artifact 是供前端/部署作业消费的**数据目录内容**，不执行 Cloudflare 部署。未配置密钥时不要把空快照的输出作为实时预警上线。

## 数学假设、校准与验证

- **多路径守恒流扩散**（替代单最短路径 Dijkstra）：结合引力模型（Wilson 1971，DOI `10.1068/a030001`）与无参数辐射模型（Simini 等，*Nature* 2012，DOI `10.1038/nature10856`）构建先验流量，按目的地进口占比与本地留存率 `local_retention` 构造子随机转移矩阵 $Q$（参考 Ercsey-Ravasz 等，*PLoS ONE* 2012，DOI `10.1371/journal.pone.0037810`；Balster & Friedrich，*Transp. Res. Part E* 2019，DOI `10.1016/j.tre.2018.03.002`）。多跳吸收马尔可夫链累积多路径抵达概率、均值运输时间与路径方差（参考 Brockmann & Helbing，*Science* 2013，DOI `10.1126/science.1245200`；Iannelli 等，*Phys. Rev. E* 2017，DOI `10.1103/PhysRevE.95.012313`），并保留受跳数约束的主导路径用于 `path_cities` 解释。扩散权重在守恒流命中概率之上施加凹幂次指数（`diffusion_exponent`）与规模/严重度弹性系数（`spill_volume_exp`、`severity_spill_multiplier`），避免大规模高危事件在周边节点被过度稀释；L3/L4 已确认外地目的地还会沿 L2 规则做一次近邻二次分销扩散（禁止回溯并按 Noisy-OR 合并重复节点）。L1 仅本地；L2 限 250 公里直连；L3 限 3 跳；L4 最多 8 跳早停。
- **涉案量不明的取档**：原文没有可核验的吨数时，数据仍记为不明，计算强度、曝光前积累、查封衰减与扩散时按供应链级别取下限：L1 不足 100 公斤，L2 为 100 公斤至 10 吨，L3、L4 为 10 至 100 吨；报道写明更大规模时以报道为准，已核验的吨数始终优先。该映射是假设，未经实测校准。
- **更新卷积脉冲响应与新闻报道规模特征**：采用 12 点 Gauss-Legendre 求积计算到达时间（受跳数与路径方差调节形状的 Gamma 分布）与货架期（Weibull 生存函数）的卷积积分（参考 Horn & Friedrich，*J. R. Soc. Interface* 2019，DOI `10.1098/rsif.2018.0624`）。考虑到新闻曝光/抽检通常滞后于实际涉事流转，模型在 `incident_date` 之前引入随供应链层级与涉案量伸缩的连续曝光前积累窗口 $[-W_{\text{pre}}, 0]$（`pre_exposure_days`、`pre_exposure_volume_exp`、`pre_exposure_gain`），以 6 点 Gauss-Legendre 积分与当日批次做有界 Noisy-OR 叠加，再叠加随涉案量伸缩的查封/召回半衰期截断（`seizure_volume_exp`）。事件初始强度融合严重度、涉案量 `volume_scale`、软上限 `soft_cap` 与新闻报道规模对数信号 `media_log_signal`（综合去重后的媒体权重、同媒后续报道折减及跨日持续报道加成，防止单源刷量虚高），其弹性系数可在校准时由极大似然估计学习（`media_hazard_weight`）。`log1p` / `expm1` 计算 Leaky Noisy-OR（Diez，*UAI* 1993）；按对数贡献用最大余数法分配整数百分比。
- **EM 去混叠双时间尺度经验贝叶斯与后验校准**：无校准产物时，`meta.calibration_status` 为 `uncalibrated`，输出仅为相对风险信号；接入真实抽检记录与历史物流 O-D 数据后，可运行 `safebasket calibrate`（全国→省→市三级 Beta-Binomial 经验贝叶斯收缩，Morris 1983，DOI `10.1080/01621459.1983.10477920`；结合训练折内滚动选优的双时间尺度时间衰减 `baseline_half_life_days` 与双起点竞争风险 EM 去混叠；对 `event_hazard_scale >= 0` 施加零中心正则化与 BIC 复杂度守卫，仅在跨度 ≥240 天且不合格数 ≥30 时拟合季节谐波；直连边覆盖率低于 80% 时自动切换为多跳出向可达 KL 校准且设置最小 Dirichlet 先验质量防稀疏边过拟合；有效信息充足时执行时间分块 3 折 OOF 单调 Beta 校准，Kull 等，*AISTATS* 2017，PMLR 54:623–631）。使用严格因果 `as_of_events` 与按 `observed_date` 过滤的滚动原点交叉验证（Tashman，*IJF* 2000，DOI `10.1016/S0169-2070(00)00065-0`）计算严格适当评分规则：Log-Loss、Brier Score、Murphy 分解（Murphy 1973，DOI `10.1175/1520-0450(1973)012<0595:ANVPOT>2.0.CO;2`；Gneiting & Raftery 2007，DOI `10.1198/016214506000001437`）、BSS、ECE、ROC-AUC、PR-AUC 与 Top-10% 抽检提升倍数。

```sh
uv run safebasket calibrate --events events.json --inspections inspections.jsonl --logistics flows.jsonl --out calibration.json
uv run safebasket backtest --events events.json --inspections inspections.jsonl --logistics flows.jsonl --folds 4
uv run safebasket run --calibration calibration.json --skip-llm
uv run python scripts/fetch_real_inspections.py --max-pages 20
uv run python scripts/benchmark_risk_model.py --folds 4
uv run python scripts/benchmark_risk_model.py --synthetic
uv run python scripts/build_cold_chain_graph.py
uv run ruff check && uv run ruff format --check
uv run mypy && uv run lint-imports
uv run pytest -q
```

### 2026 年公开抽检回测

`benchmark_risk_model.py --folds 4` 按通告日期（非采样日期）将 54 个日期分成 5 块，首块预热，逐块向前验证。68 份目标通告共 116,705 批，测试部分为 104,165 批、950 批不合格。传统模型只用省、市、储运类别、省×储运类别，编码器只拟合训练期。逻辑回归和梯度提升按合格与不合格批次数加权，随机森林按总批次数拟合组内不合格率。Top 10% 按测试批次合并排序，边界同分按批次数比例分配。

| 模型 | Log-loss ↓ | Brier ↓ | ROC-AUC ↑ | PR-AUC ↑ | Top 10% 提升倍数 ↑ |
| --- | ---: | ---: | ---: | ---: | ---: |
| 迭代前校准模型（`01ee7d7`） | 0.048847 | 0.008971 | 0.7237 | 0.02715 | 3.147 |
| 当前校准模型 | 0.048841 | 0.008971 | 0.7237 | 0.02715 | 3.147 |
| 当前校准模型含物流 | 0.048846 | 0.008971 | 0.7240 | 0.02703 | 3.147 |
| 逻辑回归 | 0.049131 | 0.009017 | 0.7263 | 0.02432 | 3.210 |
| 随机森林 | 0.052130 | 0.009193 | 0.6968 | 0.02376 | 3.202 |
| 梯度提升 | 0.049840 | 0.009121 | 0.7139 | 0.02483 | 3.430 |
| 物理扩散特征 + GBDT | 0.050064 | 0.009208 | 0.7175 | 0.02507 | 3.365 |
| 物理特征 GBDT 与校准模型等权融合 | 0.049157 | 0.009041 | 0.7275 | 0.02647 | 3.413 |
| LightGBM | 0.049097 | 0.009001 | 0.7247 | 0.02522 | 3.493 |
| 物理扩散特征 + LightGBM | 0.049208 | 0.009003 | 0.7151 | 0.02475 | 3.224 |
| 物理特征 LightGBM 与校准模型等权融合 | 0.048770 | 0.008974 | 0.7266 | 0.02632 | 3.295 |
| CatBoost | 0.050852 | 0.009285 | 0.6910 | 0.02151 | 2.090 |
| 物理扩散特征 + CatBoost | 0.050953 | 0.009296 | 0.6903 | 0.02018 | 2.149 |
| 物理特征 CatBoost 与校准模型等权融合 | 0.049314 | 0.009060 | 0.7225 | 0.02701 | 3.182 |

`physics_gbdt` 在原 GBDT 的特征中加入截至对应通告日已公开事件的物理扩散强度。该特征用固定物流参数计算，不拟合抽检标签。`physics_gbdt_blend` 将其预测值与当折校准模型等权平均。融合提升了相对校准模型的 ROC-AUC 和前 10% 筛查效果，但未超过纯 GBDT 的前 10% 提升倍数，且四折中有三折 Log-loss 劣于校准模型。仅用于离线对照，不替换公众风险指数或校准概率。抽检对象不是随机抽取的全部在售食品，结果不能解释为消费者购买风险。

LightGBM 4.7.0 复用 GBDT 的训练折编码和批次权重，固定 80 轮、学习率 0.05、树深 3、最多 7 个叶子、L2 系数 2，不使用测试折选轮数。`lightgbm` 的前 10% 预计覆盖 34.93% 的不合格批次，略高于普通 GBDT 的 34.30%；`physics_lightgbm` 加入物理特征后该指标反而下降。`physics_lightgbm_blend` 的整体 Log-loss 较低，但仅在第 1、4 折优于当前校准模型，Brier 和 PR-AUC 未改善。这三种方案仅参与回测，未更换默认筛查或公众评分模型。

CatBoost 1.2.10 使用原生类别特征和 Ordered boosting，固定 80 轮、学习率 0.05、树深 4、种子 42。仅在训练折内按合格和不合格批次数展开并打乱索引，使类别统计反映批次数而非聚合行数。上表使用 `boost_from_average=True`，以各折训练集不合格率初始化。首轮默认初始化时，纯模型、物理特征模型和等权融合的 Log-loss 分别为 0.054223、0.054496、0.050673。切换初始化后 Log-loss 降低，但融合模型前 10% 覆盖率从 32.48% 降到 31.82%，两者均未超过纯 LightGBM。两轮使用同一组测试日期，属于探索性对比，不改变默认排序或公众评分。

`uv run python scripts/rank_inspections.py 2026-12-30` 输出已抽检过的「城市 × 储运类别」组合的融合名次、校准模型名次和历史批次数，同分同名次。只使用指定日期之前的抽检标签和截至指定日的事件；候选行仅用于预测，不进入训练和评价。未覆盖的城市不能据此判断为低风险。

半衰期选择的验证城市如果未出现在训练期，回退到训练期的省级或全国先验，不继承完整样本的统计量。Beta 校准参考 [TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) 的扩展窗口做法，按不同通告日期分四块，首块预热，其后三块只用更早的抽检标签拟合。日期不等间隔，各块并不代表相同的天数。更新模型后请重新生成校准文件。

相对 `01ee7d7`，按 43 个测试通告日期整组配对重采样（NumPy `default_rng(42)`，20,000 次），平均 Log-loss 差为 −0.00000576，探索性 95% 百分位区间 [−0.00002328, +0.00000809]。不同日期可能相关，且该数据曾用于模型选择，不能视为独立验证。另试过将自适应权重与 30 天半衰期权重等权混合，整体 Log-loss 0.048800，但最后一折由 0.046446 升至 0.046477、整体 Top 10% 提升倍数降到 3.062，未采用。

### 持续出货和加工链

在 `data_ref/manual_overrides.yaml` 的 `add_events` 或导入的 `Report` 中可提供 `distribution_plan`。只在人工核实出货区间及相关产品确实涉及该事件后填写，不根据“长期经营”“发往加工厂”自行推断产品、比例和流向。程序核验时间、地点和来源关联，不核验报道正文。以下仅为字段示例，假设原事件只有一种原料，已点名太原，`media_sources` 含以下来源且发布日期不早于最后一次出货：

```yaml
distribution_plan:
  source_url: https://example.org/verified-lot
  release: {first: 2026-12-01, last: 2026-12-07}
  stages:
    - location: {province: 山西省, city: 太原市, adcode: '140100'}
      output: {name: 冻分割肉, mention: 冻分割肉, storage: frozen}
      release: {first: 2026-12-10, last: 2026-12-11}
      fraction: 0.6
      level: L2
      destinations: []
```

- 无 `stages` 时仅计算持续出货。每个区间含首尾，最多 366 天。将总量按天均分，叠加各天运输到达与货架期响应，不再额外增加推测的曝光前窗口。缺少计划则使用原模型。
- 最多 8 次串行加工。加工地点必须是上一环节的本地或明确流向，出货不得早于上一环节最后出货日。`fraction` 是上一环节转入下一环节的份额，不是污染概率。例如先转入 60%、再加工其中 50%，原料、一次加工品、二次加工品分别分配 40%、30%、30% 的权重。各产品按各自出货地、储运类别和流通层级重新计算，不自动继承原料查封状态。模型不估计加热灭活或加工后的实际污染浓度。
- 计划仅在证据公开后可用于回测。当前真实集没有经核实的 `distribution_plan`，因此上表不验证连续出货或加工链的实际预测精度。见 `tests/test_distribution.py` 的合成场景、份额守恒及预测与回测一致性检查。

### 查封衰减敏感性

`uv run python scripts/check_seizure_sensitivity.py evt_20261212_230100_509ec8e49b57 2026-12-16` 单独回放哈尔滨屠宰事件的一条报道，窗口为 12 月 2–30 日。固定路线、货架期等参数，对比逐市证据、统一衰减和无衰减，不叠加可能重复的其他报道。输出是单事件相对信号，不是概率或已确认流向；0.05 仅为对照阈值。默认策略与旧策略下峰值达到阈值的均为 33 个建模城市。当前抽检目标集没有哈尔滨、临沂、日照三市记录，不能据此拟合个案修正系数。

- 参考 [21 CFR § 7.42(b)(3)](https://www.law.cornell.edu/cfr/text/21/7.42) 区分召回通知与收货方实际处置。只对报道点名的外销地单独判断，不用源头查封替代该地处置。未获确认时仍按运输和货架期衰减；本地和推测流向保留原假设。该规则是建模假设，不是对召回效果的实测。
- 在 `data_ref/manual_overrides.yaml` 的 `add_events` 或导入的 `Report` 中，人工核实处置覆盖相应批次后，可用 `destination_control_sources` 指定「六位目的地代码 → 对应 `media_sources` 的 URL」。从该来源的公开日开始衰减。默认留空；仅封存部分库存、要求召回或报道未明确范围时不填写。程序校验地点和来源关联，不核实原文内容。
- 0–100 分反映事件信号，抽检概率只写入独立的校准字段。储运类别没有训练基线时不发布该类概率。抽检模型估计的事件权重为零也不会抹掉事件分数。官方召回和批次信息优先于模型分数。
