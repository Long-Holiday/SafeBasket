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

`pipeline_status` 为 `healthy`、`degraded_ingest`、`degraded_llm` 或 `simulation`。调用方必须展示非健康提示。低分或零分仅表示已收录事件的模型信号弱，**不代表检测合格或购买安全**。`peak_7d_score` 包含今天至 D+7；`trend_7d` 对比 D+7 与今天，相差至少 5 分才标记升降。分值达到 5 的当日、未来和部分历史拐点带归因；`mostly_residual` 为真表示该事件当日信号以残余为主，展示时必须说明不代表批次仍在售；`propagation_by_food` 区分同一事件在不同食材上的路径。只把 `explicit_destination` 解读为报道提及目的地，中转节点和时间始终是估算。展示新闻标题、摘要时使用纯文本，不渲染为 HTML。

`.state/` 下 `events_active.json` 保存聚合事件，`url_seen.json` 保存规范化链接摘要及到期日，`run_meta.json` 保存成功时间、失败数及预算，`pending.json` 保存中断或抽取失败的候选新闻（最多 600 条，下一轮重新预筛，超过 72 小时且超出本轮回看窗口的不再送审）。仅空目录视为冷启动，损坏的状态会阻止覆盖发布。事件满 60 天后，仅在当前所有城市所有食材的单事件贡献都低于 1 分时移除。

`data_ref/manual_overrides.yaml` 支持 `suppress_event_ids` 和 `add_events`。后者每项采用 `contracts/event.py` 的 `Report`：按 `harbin.json` 的事件字段去掉 `is_valid_food_safety_alert`、`event_type`、`reject_reason`，补上 `media_sources: [{media: 媒体名, published_at: 'YYYY-MM-DD', url: https://...}]`。人工数据需填写正确的省、市、区划码；线上抽取会按省市名纠正代码。补录后会进快照，撤下请使用事件 ID 屏蔽。被屏蔽的 ID 不等于永久屏蔽所有后续不同标题的报道。

`.github/workflows/pipeline-6h.yml` 在默认分支定时或手动运行，需要 Actions 写仓库权限、允许更新 `state-snapshot` 分支以及 `DEEPSEEK_API_KEY` Secret。单提交快照用 `--force-with-lease` 防覆盖，定期备份事件文件。`safebasket-data` Artifact 是供部署作业消费的**数据目录内容**。

`deploy` 作业用该 Artifact 构建前端并发布到 Cloudflare Pages 项目 `safebasket`，模拟数据或零事件数据会被拒绝。需要先用 `npx wrangler pages project create safebasket --production-branch main` 建立项目，再配置 Secret `CLOUDFLARE_API_TOKEN`（Cloudflare Pages 编辑权限）和 Variable `CLOUDFLARE_ACCOUNT_ID`、`VITE_TENCENT_MAP_KEY`。未配置 `CLOUDFLARE_ACCOUNT_ID` 时跳过部署，未配置地图 Key 时页面不显示底图。

## 数学假设、校准与验证

- **广义运输成本**：货物从城市 $i$ 运到 $j$ 的成本 $C_{ij}^s=\min_m\{\text{运价}_m+v_s t_m\}$，$m$ 为公路或铁路，$v_s$ 是储运条件 $s$ 的时间价值。冷鲜、短保、鲜活食材只走公路。里程和时间来自 `freight_matrix.json`。
- **目的地约束的最大熵引力模型**（Wilson 1971，DOI `10.1068/a030001`）：$j$ 市外来货源中来自 $i$ 的份额 $\pi_{ij}^s\propto A_i^s\,(C_{ij}^s)^{-\theta_s}e^{\beta_s\mathbf 1[\text{同省}]}$，分母即 $j$ 的供给可达性。供给强度 $A_i^s$ 按「人口与枢纽 → 省 → 城市」分层收缩，先合并六类估计，再估计各类偏离。参数由真实跨城批次的多项似然最大后验估计得到，不使用风险标签，也不是机器学习模型。单个目的地的批次按平方根降权，避免重庆（占 65%）主导结果。
- **进口份额与出口份额分开计算**：进口份额 $q_{ij}=(1-r_j)\pi_{ij}$ 表示 $j$ 市消费者买到 $i$ 地货物的机会，决定暴露强度。出口份额 $p_{ij}=q_{ij}N_j/(r_iN_i+\sum_k q_{ik}N_k)$ 表示 $i$ 地一车货发往 $j$ 的概率，用于折算涉案车次的到达概率，$N$ 为人口，$r$ 为本地留存率。所有目的地的 $p$ 之和小于 1；此前的多跳图把同一车货重复计算，哈尔滨冷鲜之和为 3.58、常温为 6.47。
- **传播范围**：L1 仅本地；L2 推测流向限公路 250 公里内；L3、L4 不限距离，允许报道点名的目的地再按 L2 范围分销一次。直达暴露强度取进口份额的 `diffusion_exponent` 次幂，再乘流通、规模与严重度系数。网络只推算货运可能性，不能据此确认中转或收货。
- **涉案量不明的取档**：原文没有可核验的吨数时，数据仍记为不明，计算强度、曝光前积累、查封衰减与扩散时按供应链级别取下限：L1 不足 100 公斤，L2 为 100 公斤至 10 吨，L3、L4 为 10 至 100 吨；报道写明更大规模时以报道为准，已核验的吨数始终优先。计算强度时，小于 1 的规模系数按 `small_volume_exp`（0.50）次幂放缓折减，大于 1 的不变，避免单店严重事件仅因涉案量小而始终显示“平稳”。该映射是假设，未经实测校准。
- **事件强度与多事件合并**：严重度、涉案量、置信度、储运类别和 `media_log_signal` 决定事件强度，`soft_cap` 将其限制在 0.96 以内。报道按 URL 去重，同媒后续报道折减，跨日持续报道加权。不同事件的信号 $x_e$ 用 Noisy-OR 合并为 $100[1-\prod_e(1-x_e)]$，以 `log1p` / `expm1` 计算，按对数贡献用最大余数法分配整数百分比。事件相关时仍可能高估，报道数量不是新增批次。
- **EM 去混叠双时间尺度经验贝叶斯与后验校准**：无校准产物时，`meta.calibration_status` 为 `uncalibrated`，输出仅为相对风险信号；接入真实抽检记录与历史物流 O-D 数据后，可运行 `safebasket calibrate`（全国→省→市三级 Beta-Binomial 经验贝叶斯收缩，Morris 1983，DOI `10.1080/01621459.1983.10477920`；结合训练折内滚动选优的双时间尺度时间衰减 `baseline_half_life_days` 与双起点竞争风险 EM 去混叠；对 `event_hazard_scale >= 0` 施加零中心正则化与 BIC 复杂度守卫，仅在跨度 ≥240 天且不合格数 ≥30 时拟合季节谐波；提供物流记录时重新估计流向核，回测中只用截止日之前的物流；有效信息充足时执行时间分块 3 折 OOF 单调 Beta 校准，Kull 等，*AISTATS* 2017，PMLR 54:623–631）。使用严格因果 `as_of_events` 与按 `observed_date` 过滤的滚动原点交叉验证（Tashman，*IJF* 2000，DOI `10.1016/S0169-2070(00)00065-0`）计算严格适当评分规则：Log-Loss、Brier Score、Murphy 分解（Murphy 1973，DOI `10.1175/1520-0450(1973)012<0595:ANVPOT>2.0.CO;2`；Gneiting & Raftery 2007，DOI `10.1198/016214506000001437`）、BSS、ECE、ROC-AUC、PR-AUC 与 Top-10% 抽检提升倍数。

```sh
uv run safebasket calibrate --events events.json --inspections inspections.jsonl --logistics flows.jsonl --out calibration.json
uv run safebasket backtest --events events.json --inspections inspections.jsonl --logistics flows.jsonl --folds 4
uv run safebasket run --calibration calibration.json --skip-llm
uv run python scripts/fetch_real_inspections.py --max-pages 20
uv run python scripts/benchmark_risk_model.py --folds 4
uv run python scripts/benchmark_risk_model.py --synthetic
uv run python scripts/build_freight_matrix.py
uv run python scripts/fit_flow_kernels.py
uv run ruff check && uv run ruff format --check
uv run mypy && uv run lint-imports
uv run pytest -q
```

### 城市间流动：有向有效距离和有限转运

借鉴 [Brockmann 与 Helbing（Science, 2013）](https://doi.org/10.1126/science.1245200) 的有效距离思想。原始 114,582 条 OD 记录中，公路里程、时间及铁路时间、费用的正反向值相同，但出货份额 $p_{ij}$ 受供给、目的地人口和本地留存影响，通常不同于 $p_{ji}$。使用这种方向性，不再额外乘城市可达性排名。

- **出货守恒**：对点名城市 $h$，允许转往未点名、非源头的城市 $j$，转移份额 $T_{hj}=g_2 p^{L2}_{hj}$，其中 $g_2$ 沿用 L2 的 `diffusion_gain`（0.55，建模假设）。转出 $p_{ih}T_{hj}$，留在 $h$ 的份额为 $p_{ih}(1-\sum_j T_{hj})$。在筛选展示城市前，转运不增加总车次。点名城市的证据权重不因假设转运而下调，证据权重并不是货量。
- **路径合并**：直达距离为 $-\log p_{ij}$，经 $h$ 的距离为 $-\log p_{ih}-\log T_{hj}$。转运折减已包含在 $T$ 中，不再加固定跳数惩罚。代码直接在份额空间计算 $P_j=\sum_k e^{-D_k}$，不把同批货的不同路径当独立事件。对未点名城市，用总车次乘 $P_j$ 计算一次到达信号 $B$；另将直达暴露和各点名城市证据权重乘 $T_{hj}$ 后的贡献相加得到 $E$。取两类信号较强者（暴露上限 0.95），最后应用流通层级阈值。总量未知时 $B=0$，不虚构车次。
- **到达时间**：有效距离不替代 OSM 运输天数。每次实际建模的转运加一次 L2 分销延迟（默认 0.8 天）。按路径暴露 $E_k$ 与分摊的车次信号 $B P_k/P_j$ 之和归一化，计算全部路径的混合均值、方差及经转运的权重占比。Gamma 模型的跳数取 1 加该占比。`path_cities` 展示权重最高的路线，沿线示意枢纽不参与跳数和转运计算。

`uv run python scripts/check_redistribution.py` 对 21 个点名多城的事件逐个隐藏目的地，共 49 次。只算直达覆盖 11 次，推测城市累计 4,106 个；旧版（`49e968f`）覆盖 16 次、累计 4,552 个；当前模型覆盖 16 次、累计 4,483 个。累计数允许不同试次重复计算同一城市，未被报道点名不等于没有流向。这是小样本流向检查，不是风险准确率，也不能证明发生了二次分销。`tests/test_freight.py` 另以有明确流向的记录检查各中转城市的份额守恒、路径耗时和多路合并顺序无关性。

### 风险指数：按到达和退出划分状态

借鉴 [Kermack 与 McKendrick（1927）](https://doi.org/10.1098/rspa.1927.0118) 按进入状态后的时间描述移出，以及[非指数停留时间模型](https://pmc.ncbi.nlm.nih.gov/articles/PMC6800873/)的思路。这里跟踪的是一条流向上的**相对事件信号**，不是人群、病例或实际库存。货物不会自行复制，不引入人际传播率或再生数。

1. **未到达、可能在售、已退出**。单次出货后经过 $t$ 天，累计到达 $A(t)=F_\Gamma(t)$，可能在售 $I(t)=C(t)\int_0^t f_\Gamma(u)\exp[-((t-u)/\lambda)^\beta]du$。到达分布取决于运输时间、分销延迟、路径方差和跳数。$C$ 为当地处置系数，处置前为 1，此后按半衰期降至储运类别和流通层级指定的下限。三种状态分别为 $1-A,I,A-I$，均非负且和为 1。这里的守恒仅在单条流向内成立，不能把不同城市的指数当吨数相加。
2. **出货时间不确定性**。到达和在售共用相同批次与时间窗口。已知出货区间按日均分；否则在事件前 $W$ 天估计提前出货，对 $A,I$ 分别用 $z+(1-z)(1-e^{-g\log(1+W)\bar z})$ 合并当日响应 $z$ 与提前出货的平均响应 $\bar z$。$W$ 随供应链层级和涉案量变化，$g$ 为 `pre_exposure_gain`。提前出货用 6 点求积；到达卷积用 12 点 Gauss-Legendre 求积，分位数变换 $p=F_\Gamma(t)[1-(1-x)^2]$ 加密晚到部分。
3. **仅从退出部分保留残余**。设 $q$ 为 `persistence` 中严重度份额与流通层级份额之积，按事件日龄衰减（默认半衰期 45 天，事件日前按 0 天），再乘当地处置系数（下限 `controlled_share`）。已核实出货计划令 $q=0$，证实未入市则跳过整个事件。单事件信号为 $x_e=w[I+q(A-I)]$，$w$ 是事件强度、流向权重和加工份额之积。$q$ 是未解决问题的提示权重，不是再次出货的概率。残余占主导时，归因文字会标明不代表仍在售。

原先取在售信号与独立残余下限的较大值，低于下限后货架期变化不再影响分数。现在 $wI\le x_e\le wA$，同样的到达条件下，处置同时降低 $I$ 和 $q$，不会提高指数。新式在两种信号交接期间可能比旧式偏高，不代表现实风险上升。`tests/test_model.py` 检查状态边界、处置时序和对照城市，并用指数货架期的解析解核对卷积；`scripts/check_seizure_sensitivity.py` 用同一事件对照不同处置假设。

**没有城市 × 食材 × 日期的真实风险标签。** 固定物流核时，抽检拟合的货架期、处置速度、报道弹性和事件系数只影响抽检概率，不改变公开分数或归因；重新估计物流流向仍会改变指数。抽检损失、准确率和排序指标只能评价相应的代理任务，不能据此优化或宣称验证了风险指数。严重度映射、残余比例和时间尺度仍是待验证的先验。

### 2026 年公开抽检回测

`uv run python scripts/rank_inspections.py 2026-12-30` 使用 LightGBM 对已有历史抽检的「城市 × 储运类别」排序。`rank` 是抽检优先级，`baseline_rank` 是校准模型的对照名次，不参与排序。同分同名次。只用指定日期之前的抽检标签；未覆盖的城市不能据此判定为低风险。

排序与回测共用 `src/safebasket/model/screening.py`。仅用训练期的省、市、储运类别、省×储运类别建立独热编码，按合格与不合格批次数加权。固定 80 轮、学习率 0.05、树深 3、最多 7 个叶子、L2 系数 2。该配置在已有回测中前 10% 的批次覆盖了约 34.93% 的不合格批次。筛查名次不是消费者购买风险或食用后患病概率，不替代网站事件指数与抽检概率校准。

`uv run python scripts/benchmark_risk_model.py --folds 4` 按通告日期（非采样日期）将 54 个日期分成 5 块，首块预热，逐块向前验证。68 份目标通告共 116,705 批，测试部分为 104,165 批、950 批不合格。Top 10% 按测试批次合并排序，边界同分按批次数比例分配。

| 模型 | Log-loss ↓ | Brier ↓ | ROC-AUC ↑ | PR-AUC ↑ | Top 10% 提升倍数 ↑ |
| --- | ---: | ---: | ---: | ---: | ---: |
| 迭代前校准模型（`01ee7d7`） | 0.048847 | 0.008971 | 0.7237 | 0.02715 | 3.147 |
| 校准模型（合成图，`f4662a8`） | 0.048841 | 0.008971 | 0.7237 | 0.02715 | 3.147 |
| 校准模型（当前流向核） | 0.048841 | 0.008971 | 0.7237 | 0.02715 | 3.147 |
| LightGBM | 0.049097 | 0.009001 | 0.7247 | 0.02522 | 3.493 |

两种流向模型的抽检概率相同，因为校准把事件项的系数压到接近 0：现有事件不能预测这些城市的常规抽检合格率。因此本表不能证明风险指数变准，流向核的改进由下一节检验。

相对 `01ee7d7`，按 43 个测试通告日期整组配对重采样（NumPy `default_rng(42)`，20,000 次），平均 Log-loss 差为 −0.00000576，探索性 95% 百分位区间 [−0.00002328, +0.00000809]。不同日期可能相关，且该数据曾用于模型选择，不能视为独立验证。

### 流向核检验

留出一个目的省，用其余省的批次估计参数，再预测该省每批货的来源城市。数值为平均每批对数似然，越高越好；7 省等权平均。42,066 批，340 个候选城市。

| 模型 | 留出省份 |
| --- | ---: |
| 均匀猜测 | −5.826 |
| 此前的合成图多跳模型 | −5.420 |
| 广义成本幂律 + 同省偏好 | −4.793 |
| 当前模型 | −4.617 |

`data_ref/real_inspections/events.jsonl` 中有 270 个点名目的地的「事件 × 储运类别」组合，来源与上述批次零重叠。真实来源城市在 339 个候选中的平均百分位（AUC）由 0.804 升至 0.834，平均对数似然由 −5.533 升至 −5.285。

- 提升主要来自模型结构。把 OSM 广义成本换成直线距离，留出省份得分相差不到 0.01；OSM 数据主要改善运输天数、铁路可达性和路线说明。
- 降权方式和收缩强度按留出省份得分选定，该得分因此偏乐观。选型时也看过事件集结果，它不是完全未见的检验集。
- 批次只覆盖 7 个目的省，其他省的供给强度主要依赖人口、枢纽和省级收缩。「标称产地」是生产企业所在地，不一定是最后发货地。

半衰期选择的验证城市如果未出现在训练期，回退到训练期的省级或全国先验，不继承完整样本的统计量。Beta 校准参考 [TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) 的扩展窗口做法，按不同通告日期分四块，首块预热，其后三块只用更早的抽检标签拟合。日期不等间隔，各块并不代表相同的天数。更新模型后请重新生成校准文件。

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

`uv run python scripts/check_seizure_sensitivity.py evt_20261212_230100_509ec8e49b57 2026-12-16` 单独回放哈尔滨屠宰事件的一条报道，窗口为 12 月 2–30 日。固定路线、货架期等参数，对比逐市证据、统一衰减和无衰减，不叠加可能重复的其他报道。输出与公开指数使用同一单事件信号，不是概率或已确认流向；0.05 仅为对照阈值。154 个建模城市中，逐市证据、统一衰减和无衰减下峰值达到阈值的分别为 53、53、78 个。逐市证据下，哈尔滨期末信号 0.32704，其中可能在售 0.05042、事件残余 0.27662；不计处置时为 0.52187。旧脚本只统计在售部分，不能直接比较城市数。当前抽检目标集没有哈尔滨、临沂、日照三市记录，不能据此拟合个案修正系数。

- 参考 [21 CFR § 7.42(b)(3)](https://www.law.cornell.edu/cfr/text/21/7.42) 区分召回通知与收货方实际处置。只对报道点名的外销地单独判断，不用源头查封替代该地处置。未获确认时仍按运输和货架期衰减；本地和推测流向保留原假设。该规则是建模假设，不是对召回效果的实测。
- 在 `data_ref/manual_overrides.yaml` 的 `add_events` 或导入的 `Report` 中，人工核实处置覆盖相应批次后，可用 `destination_control_sources` 指定「六位目的地代码 → 对应 `media_sources` 的 URL」。从该来源的公开日开始衰减。默认留空；仅封存部分库存、要求召回或报道未明确范围时不填写。程序校验地点和来源关联，不核实原文内容。
- 0–100 分反映事件信号，抽检概率只写入独立的校准字段。储运类别没有训练基线时不发布该类概率。抽检模型估计的事件权重为零也不会抹掉事件分数。官方召回和批次信息优先于模型分数。
