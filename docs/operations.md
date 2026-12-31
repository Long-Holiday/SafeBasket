# 数据契约与运维

命令和相对路径以 `pipeline/` 为当前目录。

产物目录包含 `meta.json`、`summary.json`、`cities/{adcode}.json`、`timeline.json`（各食材有风险城市的 29 天分数，按波及城市数排序）、`events.json`（全国活跃事件及其波及城市）、`board.json`（问题企业名单和官方市监局通告）和 `health_tip.json`（最新一条健康小贴士，尚未生成时 `tip` 为 `null`）。

`meta.json` 指向本批次，`summary.json` 包含 340 城概览，`cities/{adcode}.json` 仅包含对该城市有风险信号的食材，按今日分数降序，每种从 D−14 到 D+14 共 29 个日点，没有信号时为空。读取时核对三个文件的 `data_version`（UTC 精确到秒），不同则重新获取。生成后先全量校验，再逐文件替换，最后更新 `meta.json`；整批原子上线应由静态托管层完成。

`pipeline_status` 为 `healthy`、`degraded_ingest`、`degraded_llm` 或 `simulation`。`degraded_notice` 非空时调用方必须展示；`degraded_ingest` 只作运行记录，不带提示。低分或零分仅表示已收录事件的模型信号弱，**不代表检测合格或购买安全**。`peak_7d_score` 包含今天至 D+7；`trend_7d` 对比 D+7 与今天，相差至少 5 分才标记升降。分值达到 5 的当日、未来和部分历史拐点带归因；`mostly_residual` 为真表示该事件当日信号以残余为主，展示时必须说明不代表批次仍在售；`propagation_by_food` 区分同一事件在不同食材上的路径。只把 `explicit_destination` 解读为报道提及目的地，中转节点和时间始终是估算。展示新闻标题、摘要时使用纯文本，不渲染为 HTML。

`.state/` 下 `events_active.json` 保存聚合事件，`url_seen.json` 保存规范化链接摘要及到期日，`run_meta.json` 保存成功时间、失败数及预算，`health_tips.json` 保存最近 120 条健康小贴士，用于避免重复，`notices.json` 保存近 30 天的市监局通告，`companies.json` 缓存企业搜索结果（有结果的 30 天后重查，没有的 3 天后重查），`pending.json` 保存中断或抽取失败的候选新闻（最多 600 条，下一轮重新预筛，超过 72 小时且超出本轮回看窗口的不再送审）。仅空目录视为冷启动，损坏的状态会阻止覆盖发布。事件满 60 天后，仅在当前所有城市所有食材的单事件贡献都低于 1 分时移除。

问题企业名单由两部分组成：活跃事件中点名的企业，以及市监局通告中点名的企业；事件失效或通告超过 30 天后自动移出。含“某”“一家”等无法辨认的名称和个人姓名不列入。每次运行最多为 12 家企业调用一次 DeepSeek 搜索（每次 0.005 元，与抽取共用预算），补充不合格食品、代表食品和所在地址：搜索摘要会把表格的不同列拼在一起，所以企业、食品和不合格结论必须出现在同一句话里才采用，且只取近 45 天的网页；不合格问题不在同一句的留空。

企业在地图上只标到城市，依次依据：名称中写明的市县、搜索到的地址、名称中的县市简称（店铺只认与通告同省的）、名称或地址写明的省份（归到省会）。仍无法判断时归到发出通告的市场监督管理局所在城市，省局归到省会，总局归到北京；只见于新闻事件的归到事件发生城市，全国性事件归到北京。发布机关也无法对应到城市的企业不列入名单，并在日志中告警。

每次在线运行在新闻抽取之后生成一条健康小贴士，与抽取共用预算。模型先按轮换的生活领域给出选题和检索词，程序到 PubMed 检索 2005 年以来的综述、荟萃分析和临床指南（排除撤稿），模型再依据摘要改写。所引论文必须来自检索结果，英文引文必须能在摘要中逐字找到，文案中的阿拉伯数字必须在摘要中出现，否则与新闻抽取一样带着原因让模型修正一次，仍不合格就换下一个选题。这些检查不能保证中文转述完全准确，因此页面同时展示论文链接和就医提醒。整批选题都不成立时同样反馈原因换一批。仍然失败或预算用尽时沿用上一条，不影响 `pipeline_status`。

`data_ref/manual_overrides.yaml` 支持 `suppress_event_ids` 和 `add_events`。后者每项采用 `contracts/event.py` 的 `Report`：按 `harbin.json` 的事件字段去掉 `is_valid_food_safety_alert`、`event_type`、`reject_reason`，补上 `media_sources: [{media: 媒体名, published_at: 'YYYY-MM-DD', url: https://...}]`。人工数据需填写正确的省、市、区划码；线上抽取会按省市名纠正代码。补录后会进快照，撤下请使用事件 ID 屏蔽。被屏蔽的 ID 不等于永久屏蔽所有后续不同标题的报道。

`.github/workflows/pipeline-6h.yml` 在默认分支定时或手动运行，需要 Actions 写仓库权限、允许更新 `state-snapshot` 分支以及 `DEEPSEEK_API_KEY` Secret。单提交快照用 `--force-with-lease` 防覆盖，定期备份事件文件。`safebasket-data` Artifact 是供部署作业消费的**数据目录内容**。

`deploy` 作业用该 Artifact 构建前端并发布到 Cloudflare Pages 项目 `safebasket`，模拟数据或零事件数据会被拒绝。需要 Secret `CLOUDFLARE_API_TOKEN`（Cloudflare Pages 编辑权限）和 Variable `CLOUDFLARE_ACCOUNT_ID`、`VITE_TENCENT_MAP_KEY`。项目不存在时自动创建。未配置地图 Key 时页面不显示底图。
