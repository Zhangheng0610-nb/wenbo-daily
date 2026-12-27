# 2026-12-27 日报漏检复盘

## 实际故障
两条重大文博进展已经被广域发现的直接来源扫描捕获，却被相关性过滤拒绝，没有进入优先原文核验。不是来源不存在，也不是搜索失败。

| 原始记录（12月25日） | 原始来源 | 原状态 | 修复后 |
|---|---|---|---|
| 子弹库战国帛书（第一卷）回归祖国新闻发布会在京召开 | [国家文物局](http://www.ncha.gov.cn/art/2026/12/25/art_722_206617.html) | relevant=false，28分，rejected | 64分，needs_verification，priority |
| 国宝重器“拍CT” 湖北曾侯乙建鼓座研究成果发布 | [中国新闻网](https://www.chinanews.com.cn/cul/2026/12-25/10755003.shtml) | relevant=false，28分，rejected（旧高价值信号不能越过相关性过滤） | 62分，needs_verification，priority |

修复：标题/同一报告正文必须有可识别的文物对象与完成性动作；返还、古文献归国适用原有返还评分，保护数字化成果正式发布适用实质成果评分，不叠加通用技术分。不以来源等级加新闻价值；分类A级原链接也进入原文检索与语义验证，不能凭标题直接发布。论文、综述、科普、研学、借展归还、普通医疗CT、无明确成果的技术介绍均不触发新信号。历史重复、日期窗口、既有范围门槛不变。

另一个独立缺陷：国博CMS的 YYYYMM（202612）目录被误当作文章ID，导致同月两篇不同文章误判历史重复。现只排除合法月份形式的中间路径段，不排除数字文章叶节点。复现URL：
- https://www.chnmuseum.cn/zx/gbxw/202612/t20261221_283892.shtml
- https://www.chnmuseum.cn/zl/lszl/zdzt/202612/t20261222_283916.shtml

## 可复现的离线对照

使用发布版本 `dd2b22ea1aae7e46880142f66f57ef8147a0d050` 和修复版各在独立工作树中执行以下命令。复核采用原始审计记录，不重新采集或覆写历史审计；日期为2026-12-27，按审计中已保留的重复状态重聚合，并重新应用相关性、新闻优先级和候选门槛。

```sh
python3 - <<'PY'
import hashlib, json
from datetime import date
from pathlib import Path
from automation.daily_discovery import (aggregate_event_candidates,
    evaluate_candidate_pool, select_evidence_upgrade_queue)
p = Path("content/发现/2026-12-27.json")
data = p.read_bytes()
print("sha256", hashlib.sha256(data).hexdigest())
raw = json.loads(data)["records"]
events = aggregate_event_candidates(raw)
result = evaluate_candidate_pool(date(2026, 12, 27), events)
queue = select_evidence_upgrade_queue(result["records"])["events"]
print("raw", len(raw), "events", len(events), "summary", result["summary"])
for r in queue:
    print(r["eventId"], r["editorialPriorityScore"], r["title"])
PY
```

原审计 SHA256: `56db020cd6f6a8af95d133cbeb73792779197486824aa78701e966c32446b028`，前后相同。

| 指标 | 修复前 | 修复后 |
|---|---:|---:|
| 原始报告 |1384|1384|
| 聚合事件 |1264|1264|
| 可候选事件|178|184|
| 待核验|153|159|
| 发现时已经具备来源等级条件|25|25|
| 拒绝|895|889|
| 暂缓|191|191|
| 优先核验队列实际选入|19|26|
| 高优先待核|4|4|

原有19个队列eventId全部保留，新增7个均为目标事件：帛书6个标题变体、曾侯乙建鼓座1个，无其他增加项。正常优先队列无数量上限；只有近阈值救援有数量上限。本次重放未发现排挤，仍可能增加开销。现有事件聚合不能稳定合并各种中文近义标题，保留为后续专项改进，不冒险扩大去重规则。此单日回放不是全网召回率估计。

## 原文核验

修复后的两条 A 级直链另做真实在线执行，不将结果写回原审计。用原始记录构造事件，按现有 `resolve_evidence_attempt(event, record, "existing_report")` 读取网页。

| 指标 | 帛书（国家文物局） | 建鼓座（中新网） |
|---|---:|---:|
| retrieved | true | true |
| articleVerified | true | true |
| bodyCharacters | 840 | 3939 |
| eventMatch.matched | true | true |
| eventMatch.score | 100 | 100 |
| actionConflict | false | false |
| evidence_sources_qualified | true | true |

两条语义匹配理由均为 normalized_title_equal，读取原文非空，无抓取错误。该结果证明进入证据核验链，不代表自动通过当天最终选稿、事实摘录、发布日期与行业动作凭证审查。

## 回归与日常验收

```sh
python3 -m unittest automation.test_object_action_recall
python3 -m unittest discover -s automation -p 'test_*.py'
git diff --check
```

实际使用本地 Python 3.12.16 与已有 Node，358项测试全部通过（新增5项）。今后日检应对 A级扫描中具有明确返还或馆藏文物保护成果的标题检查候选和优先核验状态，抽查相关性过滤所拒重大记录；发现变化须核读原文并经既有发布门槛，不能把队列或来源等级直接当发布结果。
