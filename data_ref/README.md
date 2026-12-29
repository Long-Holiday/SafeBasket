# 后端参考数据

- `cities_340.json`：按 [DataV 行政区划](https://datav.aliyun.com/portal/school/atlas/area_selector) 的 `https://geo.datav.aliyun.com/areas_v3/bound/{省码}_full.json` 和全国文件提取 `adcode`、名称和 `center`（经度、纬度，度）。不含行政边界。取内地 333 个地级单位、4 个直辖市和湖北省直管的仙桃、潜江、天门。340 是项目覆盖范围，不是全国全部行政单位数量。拼音由 pypinyin 生成并作部分多音字纠正。
- `county_names.json` 取自 `yescallop/areacodes` 的 `data/2025.txt`（民政部年度区划代码整理，CC0，原文件 SHA-256 为 `73520f533c8e3f1aadb3bb55166656a491fb1e7703b2e2172e5694ec8845bab0`）。去掉城市表自身及以 00 结尾的上级单位，按前四位加 00 匹配城市，直辖市按前两位加 0000 匹配。只保留所属城市在表内且全国唯一的 2,749 个县级全名。新闻提到同名县区时，需另有地级市证据。
- `population` 单位为人，采用 2020 年七普口径，来自中文维基百科贡献者汇编的[中华人民共和国城市人口排名](https://zh.wikipedia.org/wiki/中华人民共和国城市人口排名)“地区人口”列及各盟、州、地区同名条目中的普查段落（如[伊犁哈萨克自治州](https://zh.wikipedia.org/wiki/伊犁哈萨克自治州)仅计州直属县市，塔城和阿勒泰另计）。将数字去除千分位后按城市匹配；统计口径可能包含托管差异，不宜直接累加作为全国总人口。维基百科资料按 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 署名，原页面历史可查贡献者。以上为二手参考资料，不是官方实时行政区划或抽检数据。
- `hub` 为建模假设（31 个省级中心及 14 个补充枢纽），**不是国家骨干冷链物流基地认定名单**。`cold_chain_graph.json` 为 4,266 条合成有向边，不是实际订单或运输轨迹。图中 `km` 为估算公里数，`days` 为含装卸的运输天数。近邻、枢纽干线、省内辐射三层取并集；强连通性在启动时校验。更新城市表后在 `pipeline/` 运行 `uv run python scripts/build_cold_chain_graph.py` 重建。
- `food_params.yaml` 采用设计文档的启发式参数，没有经过抽检样本拟合。缺少实测分省净调出率时使用中性系数 1.0；获得可核验数据后，可通过 `outbound` 下的食材键及两位省码字符串指定 `[0.5,1.6]` 的倍率。半衰期、延迟、寿命单位均为天。
- `rss_queries.yaml` 含六组检索词和标题降噪正则。`manual_overrides.yaml` 默认不注入任何事件。示例事件只存在于 `pipeline/src/safebasket/harbin.json`，不会进入在线计算。
