# 新闻抽取与评估

命令和相对路径以 `pipeline/` 为当前目录。

## 食材识别与归并

食材名称不设固定清单，由模型从新闻中逐一提取，每项含规范名 `name`、原文写法 `mention` 和储运条件 `storage`。每次提取都会附上活跃事件及本轮已提取的食材名 `known_foods`，别名和俗称沿用已有名称，同名食材合并并沿用已有储运条件。原文找不到的食材会被丢弃，“蔬菜”“水产”等统称不作为食材名。

抽检通报点名多家互不相关的店铺时，模型把首家写入主字段，其余逐家写入 `other_findings`，抽取后拆成各自独立的事件，标题、摘要、严重度和供应链级别互不沿用。原文中归属不同店铺的食材若被合并到同一条，或拆出的条目没有写明自己的食材，该回答会被打回重抽。归并时，来自同一篇报道且食材不重叠的事件不会合并。

预测参数不按食材单独设置，由 `storage` 对应到 `food_params.yaml` 的六类储运参数：`chilled` 冷鲜、`frozen` 冷冻、`perishable` 短保、`durable` 耐储、`live` 鲜活水产、`ambient` 常温。拟合流向用的物流记录同样以 `storage` 标注。

## 真实样本录制与离线评估

```sh
uv run --env-file .env safebasket run --record ../.recordings/new-batch --lookback-hours 48
uv run safebasket run --replay ../.recordings/new-batch
uv run safebasket run --replay ../.recordings/new-batch --dry-run
```

首次录制使用新目录。默认从空状态开始，在线输出存入 `online/`。录制目录已加入 Git 忽略清单。成功解析的 RSS 原文在 `rss/`，`inputs.json` 保存批次时间与起始状态，`enriched.jsonl` 保存主稿及实际抽取的正文或摘要，`llm.jsonl` 按请求顺序保存消息、原始 JSON 响应及用量，包括拒绝和纠错。只记录 HTTP 消息体。网页原文压缩存入 `pages/`，`pages.jsonl` 记录对应网址。MSN 页面靠脚本渲染，改从其公开内容接口读取正文。直接下载失败或提取不到正文时改用 DeepSeek Fetch，只保留成句段落和表格行，仍无正文则使用 RSS 摘要；这类正文只存入 `enriched.jsonl`。普通在线运行也会按同样格式自动存档到 `.recordings/runs/<UTC 时间>/`（可用 `--archive-dir` 改位置），可直接用 `--replay` 离线重放；存档不会自动清理。`reports.json` 是归并前的抽取基线。

回放按录制时间重新解析 RSS、聚类、校验已有模型回答，使用当前参考表、人工修正和模型参数，输出到 `replay/`。回放始终离线，缺少模型响应会中断送审并返回 `degraded_llm`，正文、标题、来源或发布日期不一致会报错。改提示词或换模型后，用 `--reextract <目录>` 以存档正文重新调用模型，不重新抓取新闻，输出到 `reextract/`。回放日志中的 token 是复用的历史用量。

按新闻原文制作 `review.json` 数组后，可执行下列评估。每项填写送审稿的 `source`（规范化 URL）、`origin_adcode`、`incident_date`、`primary_food` 及 `destinations`（已证实的目的地代码数组）。`primary_food` 填食材规范名。拒绝样本的城市、日期和食材填 `null`，目的地填 `[]`。缺少原始回答的样本标记 `submitted: false`。目录可包含多个按日期录制的子批次，标签按 URL 唯一。

```sh
uv run python scripts/evaluate_recordings.py ../.recordings/new-batch
```

评估按新闻逐篇比较收录精确率、召回率和错误来源。`exact_fields` 要求事件城市、日期、主食材和明确流向全部一致。食安事件是否收录与市场流通风险分开判断，原文明确整批受控且未流入市场时保留事件，跳过市场风险传播。

日期归一化参考 Chang 与 Manning 的 SUTime（LREC 2012，ACL Anthology L12-1122），事件字段的原文核验参考 Li 等的文档级论元抽取研究（NAACL 2021，DOI 10.18653/v1/2021.naacl-main.69）。跨稿归并结合时间、地点和参与实体，参考 Bugert 等的跨语料事件共指研究（Computational Linguistics 2021，DOI 10.1162/coli_a_00407）。同城、食材重叠且相隔不超过 7 天的报道，若点名同一企业，或同类危害下来源相同、涉案量相同、按词语稀有度加权的文字相似，或危害标签不同但标题高度相似，则连成一组合并为一个事件；整组时间跨度不超过 7 天，批号冲突时不合并。流向城市由模型提名并经原文核验，再由规则扫描全文补充收货、采购及外地封存的城市；可能流向、常年销路、引用的旧案和只写到省份的不计入。同组报道首篇不成立时最多续读三篇。本项目用本地规则核验中文报道，按独立新闻窗口检查误报和漏报。

## 官方市监局通告

通告来自与指数相同的 Google News 检索结果。规则先找出写明市场监督管理局发布、且有不合格结论的报道，再由模型判断它是否确为近期食品抽检不合格通告并整理要点；服装、日用品等其他商品和只因餐具不合格被点名的店铺由代码排除。发布机关、企业名、食品和问题必须能在原文中找到，概述中的数字必须在原文出现；原文没有逐一对应的食品和问题留空。

写明抽检日期的通告照常经事件抽取计入风险指数；没有写明的只在版块中展示，不生成事件，也不参与计算。
