---
name: exploratory-analysis
description: 用户要求全面分析原始数据、探索全部授权数据、发现规律或业务表未体现的异常时，先读取本指南再查表、写 SQL。单项指标查询无需使用。
---

先确认分析时段。若用户只说“权限内原始数据，全面分析”，当前问题和历史都没有日期，直接问“希望覆盖哪个时段？如果要查全部历史，请提供最早采集日期。”等用户补充后再取数。不要用今年或去年代替未知的全部历史。

## 确定范围

- “权限内全部设备”用 `scope={"all_authorized":true}`。保持用户指定的对象和时间，查询全部历史时从已知的采集起点覆盖至本轮基准时间，不擅自缩小范围。用户要求使用脚本时，用 execute_python 分析实际查询结果。
- 先确认原始点位及对照指标的授权和含义。没有原始数据权限时说明限制。业务表不可见时，不断言其中没有某项指标。

## 全量概览

用户只要求全面探索时，一次完成总量、状态、分时段采集差异和数值波动概览。默认用下方四条聚合 SQL、一次 Python，随后写最终回答。不要额外拉取全年明细或循环深挖。用户另有具体指标时按需求替换统计项。独立查询尽量同一轮提交。

明细量未知时先在库内聚合，不用 LIMIT 抽样代替全量。选适合问题的统计量。点位质量可从这两条查询开始，每条独立调用，共用相同范围。

```sql
SELECT COUNT(*) AS n FROM {{raw_data}}
```

```sql
SELECT workshop, productionLine, equipment, point, status, COUNT(*) AS n
FROM {{raw_data}}
GROUP BY workshop, productionLine, equipment, point, status
```

根据分组查采集量差异或异常集中时段。分组行数不等于记录量，要对 n 求和。按目录区分异常状态与数据回退，不能据此推断设备故障。采样周期未知时不把数量差异定性为漏采。需要数值分布时先按 describe_tables 的状态定义筛选正常记录，再在库内按点位、单位分别聚合 CAST(rawData AS DOUBLE)。

按时间复核时，先估算分组数 × 窗口数。全年优先按月 `INTERVAL(1n)`，短时段可换成 `INTERVAL(1d)`、`INTERVAL(1h)` 或 `INTERVAL(10m)`。窗口起点用 `_wstart`，不用 DATE_FORMAT，不把 INTERVAL 放进 SELECT，也不与 GROUP BY 混用。

```sql
SELECT workshop, productionLine, equipment, point, _wstart AS bucket, COUNT(*) AS n
FROM {{raw_data}}
PARTITION BY workshop, productionLine, equipment, point INTERVAL(1n)
```

用第四条查询在库内算正常数值的波动。先用 describe_tables 核对状态码和数值类型。下例假定 1 代表正常、数值类型为 DOUBLE，按当前目录替换。忽略非数值，不跨不同点位或单位比较标准差。没有相应字段或有效数值时省略这一项，在报告中说明。

```sql
SELECT workshop, productionLine, equipment, point, COUNT(*) AS n,
       AVG(CAST(rawData AS DOUBLE)) AS avg_val,
       STDDEV(CAST(rawData AS DOUBLE)) AS sd
FROM {{raw_data}}
WHERE status = 1 AND dataType = 'DOUBLE'
GROUP BY workshop, productionLine, equipment, point
```

结果超限先减少分组或改用更粗的时间粒度。需要分段时，按不重叠的左闭右开区间覆盖原范围，注意本轮累计额度。合并均值用总和除以总有效数，不平均各段均值。不能分段等价计算的指标说明局限。

## 一次脚本完成核对和分析

以下假定四次查询依次为 Q1 至 Q4，按实际编号和列名替换。总数为零时直接说明范围内无记录。用同一窗口各点位记录量的最大差异定位值得复核的时段，只比较实际有记录的点位。

```python
total = int(load('Q1')['n'].iloc[0])
df = load('Q2')
counts = df.groupby('status', dropna=False)['n'].sum()
points = df.groupby('point')['n'].sum()
keys = ['workshop', 'productionLine', 'equipment', 'point']
by_status = df.pivot_table(index=keys, columns='status', values='n',
                           aggfunc='sum', fill_value=0, observed=True)
ranges = {str(k): [int(v.min()), int(v.max())] for k, v in by_status.items()}
windows = load('Q3')
span = windows.groupby('bucket')['n'].agg(['min', 'max'])
spread = (span['max'] - span['min']).nlargest(3)
numeric = load('Q4')
stats = numeric[numeric['n'] > 1].groupby('point')['sd'].agg(['min', 'max']).dropna()
variation = {str(k): [float(row['min']), float(row['max'])] for k, row in stats.head(10).iterrows()}
report({'总记录数': total, '分组总数匹配': int(counts.sum()) == int(windows['n'].sum()) == total,
        '设备点位组合数': int(len(by_status)),
        '每种状态在各组合的计数范围_最小最大': ranges,
        '窗口内最大与最小采集量之差前3': {str(k): int(v) for k, v in spread.items()},
        '按点位编码统计的采集量示例': {str(k): int(v) for k, v in points.head(10).items()},
        '正常数值记录量': int(numeric['n'].sum()),
        '同点位各设备标准差范围示例': variation,
        '按状态计数': {str(k): int(v) for k, v in counts.items()}})
```

每次脚本独立，以一次 report({...}) 结束。时间戳先转为 ISO 字符串。只返回紧凑的结论和少量代表项，用字符串键，数值和布尔值用 int、float、bool 转成原生类型。报告过大时压缩输出，保留计算范围。不要反复提交同一失败请求。

## 交付

概览的分组总数核对通过后，下一条消息直接给用户报告，不再调用工具。仅当核对失败或用户指定的指标尚未计算时再补查。

标明实际覆盖的设备、点位、时间和记录量。优先给出有数字依据、从汇总表看不出的发现。声称与业务表不一致前，核对同范围、粒度和单位的业务数据。范围不完整、总数不符或仅做局部复核时明确说明。

- 计数最小值等于最大值时，各组合并列，不列高发设备。Top N 不能证明独占第一，比较比例还需同口径分母。
- 只陈述脚本已验证的差异。状态异常、数据回退和数值波动本身无法证明隐性故障、通信中断或磨损。缺少诊断依据时只建议如何进一步验证，不下故障或稳定性结论。
