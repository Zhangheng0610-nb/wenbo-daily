"""Auditable broad discovery helpers for the daily editorial report.

The map's fixed six-source monitoring remains separate.  This module records
the wider discovery pass used by the daily editor: source-driven scans,
real query-driven RSS searches, and lightweight event-level deduplication.  It
deliberately does not decide what should be published.
"""
from __future__ import annotations

import argparse
import base64
import email.utils
import hashlib
from html import unescape, escape
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, build_opener
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

if __package__ in (None, ""):
    ROOT = Path(__file__).resolve().parents[1]
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
else:
    ROOT = Path(__file__).resolve().parents[1]

from automation.backfill_monitoring import fetch, links, read_source_response
from automation.news_cards import news_cards
from automation.governance import (
    canonical_publisher_domain,
    canonical_url,
    host_matches,
    publisher_domain_from_name,
    publisher_recovery_hosts,
    source_info,
)

TZ = timezone(timedelta(hours=8))
DISCOVERY_DIR = ROOT / "content" / "发现"
MONITORING_DIR = ROOT / "content" / "监测"
# Search endpoints are public web services and may require the host's normal
# HTTP route.  Fixed-source monitoring keeps its proxy-free opener separately;
# broad discovery must not silently use that network policy.
SEARCH_OPENER = build_opener()
SEARCH_USER_AGENT = "WenboDailyDiscovery/1.1 (+https://zhangheng666.top/)"

# These are repeatable source-driven entry points, not additions to the map
# panel.  A scan can fail independently and must never be recorded as
# ``no_update``.
SOURCE_SCANS = (
    {
        "sourceId": "ncha-wenwu-news",
        "name": "国家文物局文物新闻栏目",
        "kind": "source_scan",
        "scope": "domestic",
        "url": "http://www.ncha.gov.cn/module/jslib/jquery/jpage/dataproxy.jsp?appid=1&webid=1&path=/&columnid=722&unitid=8000&webname=" + quote("国家文物局") + "&permissiontype=0&page=1",
        "domain": "ncha.gov.cn",
    },
    {
        "sourceId": "ncha-policy-news",
        "name": "国家文物局政策/工作动态栏目",
        "kind": "source_scan",
        "scope": "domestic",
        "url": "http://www.ncha.gov.cn/module/jslib/jquery/jpage/dataproxy.jsp?appid=1&webid=1&path=/&columnid=1879&unitid=8000&webname=" + quote("国家文物局") + "&permissiontype=0&page=1",
        "domain": "ncha.gov.cn",
    },
    {
        "sourceId": "xinhua-cultural",
        "name": "新华网文化/文博栏目",
        "kind": "source_scan",
        "scope": "domestic",
        "url": "https://www.news.cn/ci/wb.html",
        "domain": "news.cn",
    },
    {
        "sourceId": "chinanews-cultural",
        "name": "中国新闻网文化栏目",
        "kind": "source_scan",
        "scope": "domestic",
        "url": "https://www.chinanews.com.cn/wy/",
        "domain": "chinanews.com.cn",
    },
    {
        "sourceId": "mct-national-museum",
        "name": "文化和旅游部直属中国国家博物馆栏目",
        "kind": "source_scan",
        "scope": "domestic",
        "url": "https://www.mct.gov.cn/whzx/zsdw/zggjbwg/",
        "domain": "mct.gov.cn",
    },
    {
        "sourceId": "shanxi-museum",
        "name": "山西博物院官网新闻/公告入口",
        "kind": "source_scan",
        "scope": "domestic",
        "url": "https://shanximuseum.com.cn/sx/index/index.html",
        "domain": "shanximuseum.com.cn",
    },
    {
        "sourceId": "unesco-news",
        "name": "UNESCO新闻",
        "kind": "source_scan",
        "scope": "international",
        "url": "https://www.unesco.org/en/newsroom/news",
        "domain": "unesco.org",
    },
    {
        "sourceId": "archaeology-magazine",
        "name": "Archaeology Magazine新闻",
        "kind": "source_scan",
        "scope": "international",
        "url": "https://archaeology.org/news/",
        "domain": "archaeology.org",
    },
    {'sourceId': 'icom-news', 'name': '国际博物馆协会新闻', 'kind': 'source_scan',
     'scope': 'international', 'url': 'https://icom.museum/en/news/', 'domain': 'icom.museum'},
    {'sourceId': 'iccrom-news', 'name': 'ICCROM保护与修复新闻', 'kind': 'source_scan',
     'scope': 'international', 'url': 'https://www.iccrom.org/news-events/news', 'domain': 'iccrom.org'},
    {'sourceId': 'niku-news-rss', 'name': '挪威文化遗产研究所官方新闻 RSS', 'kind': 'source_scan',
     'scope': 'international', 'url': 'https://www.niku.no/feed/', 'domain': 'niku.no', 'format': 'rss'},
)

QUERY_FAMILIES = (
    {"id": "policy-governance", "scope": "domestic", "queries": ("文物 政策 管理办法 通知 施行", "博物馆 管理 政策 文物局", "site:gov.cn 文物 博物馆 政策", "文博 考古 专家 政府特殊津贴", "博物馆 入馆 预约 证件 规则", "博物馆 陈列展览 内容审核 通知")},
    {"id": "archaeology-heritage", "scope": "domestic", "queries": ("考古 新发现 遗址 保护 研究成果", "文物保护 工程 遗产 条例", "site:chinanews.com.cn 考古 遗址 文明", "site:henandaily.cn 考古 文物", "古建筑 修缮 保护工程 文物", "革命文物 烈士墓葬 考古发现", "革命文物 烈士墓 文物保护")},
    {"id": "museum-public-culture", "scope": "domestic", "queries": ("博物馆 开馆 展览 重要馆藏 官方", "博物馆 安全 声明 重大事件", "site:thepaper.cn 博物馆 文物 安全", "site:gov.cn 博物馆 开馆 展览", "博物馆 展览 闭幕 参观人次", "博物馆 国际合作 文物展 数字展示", "site:chinanews.com.cn 博物馆 展览", "博物馆 馆际借展 国际借展 文物", "博物馆 藏品 出境 借展 联展")},
    {"id": "digital-heritage", "scope": "domestic", "queries": ("数字文博 AI 三维 虚拟现实 博物馆", "文物 数字化 数据平台 保护")},
    # Keep Chinese query clauses short.  Search backends commonly treat a
    # long whitespace-separated clause as an AND query; several focused
    # queries preserve recall while the downstream scope/editorial filters
    # remove ordinary awards, routine notices and other noise.
    {"id": "heritage-professionals", "scope": "domestic", "queries": ("文博 特殊津贴", "文博 人才 入选", "考古 专家 名单", "文物专家 公示", "博物馆 人才 任命", "专家 政府 特殊津贴")},
    {"id": "museum-operations", "scope": "domestic", "queries": ("博物馆 入馆", "博物馆 证件 二维码", "博物馆 预约 规则", "博物馆 开放 调整", "博物馆 证件 入馆")},
    {"id": "modern-heritage", "scope": "domestic", "queries": ("烈士墓葬 发现", "革命文物 保护 修缮", "革命遗址 调查", "近现代遗产 保护")},
    {"id": "international-loans", "scope": "international", "queries": ("museum loan exhibition", "museum collection loan", "touring exhibition museum", "museum objects on loan", "major museum loan exhibition", "site:theartnewspaper.com museum loan", "site:smithsonianmag.com museum exhibition")},
    {"id": "local-heritage-governance", "scope": "domestic", "queries": ("文物局 陈列展览 审核", "博物馆 内容审核", "文物局 藏品管理", "地方 博物馆 监管 通知", "site:thepaper.cn 博物馆 陈列展览 审核")},
    {"id": "international-museum-governance", "scope": "international", "queries": ("museum government support", "museum federal funding", "museum governance policy", "public museum administration", "cultural institution government intervention", "museum collection lending policy")},
    {"id": "international-heritage", "scope": "international", "queries": ("museum archaeology cultural heritage", "archaeological discovery heritage site", "heritage protection museum theft", "repatriation museum policy", "digital heritage museum technology", "museum loan exhibition Islamic art", "natural history museum fossil palaeontology exhibition", "museum dinosaur fossil exhibition", "site:polizei.gv.at museum theft", "site:aa.com.tr archaeology heritage")},
    # Wire-service search is deliberately narrow and domain-constrained. The
    # older three-topic Reuters/AP clauses behaved like strict AND queries and
    # missed otherwise relevant museum or archaeology stories. These four
    # queries remain discovery-only; publication still requires the normal
    # evidence resolver and editorial review.
    {"id": "international-wire", "scope": "international", "queries": ("site:reuters.com museum", "site:reuters.com archaeology", "site:apnews.com museum", "site:apnews.com archaeology")},
)

QUERY_BACKENDS = (
    {"id": "bing-news-rss", "name": "Bing News RSS", "base": "https://www.bing.com/news/search", "locale": "zh"},
    {"id": "google-news-rss", "name": "Google News RSS", "base": "https://news.google.com/rss/search", "locale": "en"},
)

# A medium-priority event normally enters the evidence queue at 55 points.
# Keep that production gate intact, but allow a small, auditable rescue lane
# for fresh, substantive events just below it.  This is deliberately bounded
# so evidence work does not become a second broad-discovery pass.
MEDIUM_EVIDENCE_QUEUE_THRESHOLD = 55
NEAR_THRESHOLD_RESCUE_MIN_SCORE = 50
NEAR_THRESHOLD_RESCUE_MAX_SCORE = MEDIUM_EVIDENCE_QUEUE_THRESHOLD - 1
NEAR_THRESHOLD_RESCUE_MAX_ATTEMPTS = 3
NEAR_THRESHOLD_RESCUE_EXCLUDED_REASONS = {
    "primary_freshness",
    "backfill_freshness",
    "general_relevance_only",
    "routine_or_peripheral_activity_penalty",
}
PREVIOUS_EDITORIAL_REJECTION_WINDOW_DAYS = 3

# The generic publisher-domain fallback is intentionally bounded to trusted
# wire and mainstream publishers already classified by source policy. It is a
# recovery path for a known publisher hint, not a new discovery family.
WIRE_PUBLISHER_DOMAINS = (
    "reuters.com", "apnews.com", "washingtonpost.com", "abcnews.go.com",
    "cnn.com", "npr.org", "thehill.com",
)
# Explicitly verified machine-readable publisher navigation.  These are
# discovery endpoints only; an entry must still be fetched and pass the
# ordinary article-level evidence checks before publication.
PUBLISHER_NATIVE_INDEXES = {
    "abcnews.go.com": (
        {
            "type": "sitemap",
            "url": "https://abcnews.go.com/xmap",
            "parser": "xml_sitemap",
            "allowedForAutomatedNavigation": True,
            "maxItems": 64,
        },
        {
            "type": "sitemap",
            "url": "https://abcnews.go.com/xmlLatestStories",
            "parser": "news_sitemap",
            "allowedForAutomatedNavigation": True,
            "maxItems": 1000,
        },
    ),
}
PUBLISHER_SEARCH_SIGNAL_TERMS = frozenset({
    "support", "funding", "grant", "grants", "agency", "agencies", "ties",
    "cooperation", "loan", "loans", "lending", "policy", "governance",
    "threat", "threatens", "threatened", "warning", "warns", "cut", "cuts",
    "work", "working", "stolen", "theft", "discovery", "finds", "research",
})

# Keep the full daily search within the native automation run window while
# retaining a per-request timeout and one audit row per configured query.
DISCOVERY_SEARCH_WORKERS = 32

GENERIC_TITLE_WORDS = {
    "文物", "博物馆", "考古", "文化", "遗址", "发布", "举行", "召开", "相关", "我国", "中国", "国际",
    "正式", "工作", "活动", "项目", "新闻", "报道", "最新", "举行", "开展", "推出", "举办",
}
GENERIC_EVENT_WORDS = {
    "museum", "museums", "archaeology", "archaeological", "heritage", "cultural", "culture", "art",
    "news", "report", "official", "china", "chinese", "international", "new", "found", "finds",
    "discovered", "discovery", "research", "study", "event", "theft", "stolen", "steal", "thieves",
    "from", "with", "before", "in", "the", "of", "and", "to", "a", "an", "on", "for", "buy", "tickets",
    "plundering", "brazen", "daytime", "heist",
}
EVIDENCE_CONTEXT_TERMS = {
    "发布", "公布", "举行", "召开", "开展", "推出", "举办", "正式", "相关", "活动", "工作", "成果", "研究",
    "落幕", "闭幕", "开幕", "开馆", "开放", "展期", "接待访客逾", "万人次", "个半月逾", "万访客",
    "文创商品收入逾", "万元", "official", "source", "news", "report",
}
EVIDENCE_CONTEXT_PATTERNS = re.compile(r"(?:接待|访客|人次|收入|万元|带来|逾|超|展期|文创|落幕|闭幕|开幕|开馆|正式)")
DEVELOPMENT_WORDS = ("正式施行", "正式开幕", "正式开放", "揭牌", "签约", "完成交接", "追回", "落网", "发布结论", "新发现", "新增", "启动发掘", "落地")
EVENT_KIND_TERMS = {
    "policy": ("办法", "条例", "规章", "规划", "施行", "规范", "制度"),
    "archaeology": ("考古", "遗址", "墓", "发掘", "出土", "发现", "研究"),
    "museum": ("博物馆", "展览", "大展", "特展", "开馆", "开幕", "闭幕", "展期", "访客"),
    "security": ("盗窃", "失窃", "抢劫", "安全", "追回", "受损"),
    "heritage": ("世界遗产", "历史文化名城", "文化遗产", "古城", "古村"),
    "cooperation": ("合作", "联合", "签约", "备忘录", "交流"),
}
EVENT_ENTITY_SUFFIXES = (
    "展示馆", "博物馆", "博物院", "纪念馆", "研究所", "考古所", "遗址群", "遗址", "大展", "展览",
    "文物展", "墓地", "古墓", "岩画", "古城", "保护工程", "数据平台", "数据库", "资源库", "项目",
)
EVENT_ACTION_PATTERNS = (
    # Keep explicit public-event actions ahead of contextual words such as
    # “closing” in a protest headline.  The first matching action is the
    # dominant action used by the conservative identity fallback below.
    ("protest", ("protest", "rally", "demonstration", "demonstrators", "march", "抗议", "集会")),
    ("reopening", ("reopen", "reopening", "re-open", "重新开放", "恢复开放")),
    ("closure", ("closure", "closing", "close", "shut down", "shutdown", "closed", "闭馆", "关闭")),
    ("governance", ("governance", "tentative terms", "governance arrangement", "management arrangement", "restructuring", "reach terms", "治理安排", "管理安排")),
    ("funding", ("funding", "funds", "grant", "grants", "budget", "经费", "拨款")),
    ("collection_transfer", ("collection relocation", "relocate collection", "collection transfer", "transfer collection", "藏品转移", "藏品迁移")),
    ("damage_incident", ("damage", "damaged", "vandalism", "vandal", "incident", "受损", "损坏", "破坏")),
    ("investigation", ("investigation", "investigate", "probe", "inquiry", "调查", "调查结果")),
    ("policy", ("管理办法", "实施办法", "保护条例", "条例", "规章", "规划", "规范", "制度", "部令", "内容审核", "内容审查", "核查")),
    ("security", ("盗窃", "失窃", "抢劫", "被盗", "追回", "落网", "安全事件", "安全事故", "stolen", "theft", "heist", "thieves", "plunder", "robbery")),
    ("archaeology", ("考古发掘", "发掘成果", "遗址调查", "考古发现", "新发现", "出土", "研究揭示", "成果公布")),
    ("opening", ("开馆", "开幕", "正式开放", "启用", "落成", "揭牌")),
    ("exhibition", ("展览", "大展", "特展", "展期", "落幕", "闭幕")),
    ("digital_resource", ("数据库", "数据平台", "资源库", "数字资源", "数字化项目")),
    ("cooperation", ("联合考古", "签约", "合作", "备忘录", "交接")),
)
EVENT_ACTION_CONFLICT_PAIRS = {
    frozenset({"closure", "protest"}),
    frozenset({"closure", "reopening"}),
    frozenset({"closure", "governance"}),
    frozenset({"protest", "governance"}),
    frozenset({"protest", "funding"}),
    frozenset({"damage_incident", "investigation"}),
}
MATCH_GENERIC_PHRASES = {
    "文物", "博物馆", "博物院", "考古", "遗址", "遗产", "文化", "保护", "研究", "成果", "发现",
    "考古发现", "新发现", "研究成果", "成果公布", "举办展览", "普通活动", "政策", "办法", "条例", "规划",
    "会议", "召开", "活动", "展览", "大展", "特展", "开馆", "开幕", "闭幕", "展期", "正式施行", "正式开放",
    "古墓", "墓地", "遗址发现古墓", "发现古墓", "遗址发掘", "发掘成果", "发掘成果公布", "考古新发现", "重要遗迹",
    "研究揭示", "研究新认识", "工作动态", "一般活动", "内容审核工作", "政策解读", "会议召开", "工作会议", "看展览", "活动通知", "新闻发布", "情况通报", "通知公告",
    "museum", "museums", "archaeology", "archaeological", "heritage", "cultural", "culture", "research",
    "discovery", "discoveries", "found", "finds", "news", "report", "official", "source",
}
PUBLISHER_SUFFIX_TERMS = (
    "新华社", "新华网", "中新网", "中国新闻网", "央视网", "人民网", "中国一带一路网", "文博资讯", "部门动态",
    "新浪财经", "搜狐", "Sohu", "WestK", "香港01", "星島頭條", "即时新闻", "新闻网", "日报", "新闻", "资讯", "门户网站",
)
HIGH_VALUE_TERMS = (
    "政策", "办法", "条例", "施行", "规范", "改革", "考古", "发掘", "新发现", "遗址", "遗产保护", "保护工程",
    "保护研究", "研究成果", "研究揭示", "成果公布", "揭牌", "合作", "签约", "联合考古", "藏品", "安全", "盗窃", "追回", "调查结论", "总结会", "国家历史文化名城", "历史文化名城",
    "museum policy", "museum theft", "stolen", "repatriation", "archaeological discovery", "archaeologists",
    "heritage protection", "conservation", "excavation", "unearthed", "new discovery", "research findings",
    "标本受损", "展品受损", "藏品损坏", "化石受损", "人为破坏", "游客破坏", "擅自触摸",
)
ROUTINE_TERMS = ("报名", "招募", "研学", "常规讲座", "讲座预告", "市集", "音乐季", "周末活动", "打卡", "优惠", "routine", "workshop", "weekend events")
RELEVANCE_TERMS = (
    "文物", "博物馆", "考古", "遗址", "文化遗产", "世界遗产", "国家历史文化名城", "历史文化名城", "石窟", "古建筑", "古墓", "古迹", "发掘", "出土",
    "展览", "大展", "特展", "临展", "联展", "展期", "藏品", "标本", "保护", "修复", "博物馆", "museum", "archaeology", "heritage", "conservation", "excavation",
)
DIGITAL_HERITAGE_RELEVANCE_TERMS = (
    "文物数字化", "数字文博", "数字考古", "数字采集", "数字修复", "数字博物馆", "遗产数字化",
    "文物数据库", "文物基因库", "三维扫描", "三维建模", "AI文物", "AI考古", "人工智能文物",
    "基因库", "数字新生",
)
DIGITAL_HERITAGE_OBJECT_TERMS = (
    "文物", "古陶瓷", "瓷片", "陶瓷", "博物馆", "博物院", "考古", "遗址", "遗产", "展品", "藏品", "标本", "化石",
)
# Bare "陶瓷" also appears in ordinary manufacturing and quality-control
# stories.  Keep it available as a discovery vocabulary term, but require an
# explicit heritage context before it can satisfy the digital-heritage object
# side of the relevance conjunction.
DIGITAL_HERITAGE_CONTEXT_TERMS = (
    "文物", "古陶瓷", "瓷片", "考古", "遗址", "博物馆", "博物院", "遗产", "展品", "藏品", "出土", "文博",
)
QUERY_FAMILY_RELEVANCE_TERMS = {
    # Query-family terms are a discovery-scope signal only.  They prevent a
    # headline such as a national talent-list announcement from being
    # discarded before editorial review when the headline omits its wenbo
    # discipline; they do not promote the item or bypass evidence checks.
    "archaeology-heritage": ("考古", "遗址", "出土", "发掘", "文物", "古陶瓷", "瓷片", "红山文化", "文化遗产", "古建筑", "文物保护"),
    "digital-heritage": DIGITAL_HERITAGE_RELEVANCE_TERMS + ("文物", "古陶瓷", "瓷片", "博物馆", "考古"),
    "heritage-professionals": ("特殊津贴", "文博人才", "文物专家", "考古专家", "博物馆人才", "文博", "文物", "考古"),
    "museum-operations": ("入馆", "博物馆", "博物院", "预约", "二维码", "证件", "开放", "闭馆", "参观"),
    "modern-heritage": ("革命文物", "革命遗址", "烈士墓", "抗战遗址", "近现代遗产", "红色文物", "红色遗产"),
    "international-loans": ("loan", "lending", "on loan", "touring exhibition", "museum", "louvre", "smithsonian", "collection"),
    "international-museum-governance": ("museum", "museums", "gallery", "cultural institution", "governance", "funding", "grants", "administration", "lending"),
    "international-wire": ("museum", "museums", "archaeology", "archaeological", "heritage site", "cultural heritage", "exhibition", "collection", "artifact", "artefact", "fossil", "palaeontology", "conservation", "excavation", "repatriation", "restitution", "theft", "stolen", "funding", "governance", "institutional independence"),
    "local-heritage-governance": ("文物局", "博物馆", "文物", "考古", "遗产", "展览审核", "内容审核", "藏品管理"),
}

# Editorial importance is deliberately independent from source tier.  These
# rules only prioritize the order in which a human/Codex editor should try to
# upgrade evidence; they do not publish a record or replace the evidence gate.
POLICY_PRIORITY_TERMS = ("办法", "条例", "规章", "规划", "规范", "正式施行", "部令", "制度")
INTERNATIONAL_MUSEUM_GOVERNANCE_TERMS = (
    "governance", "funding", "government support", "federal support", "federal funding", "grants",
    "administration", "government intervention", "institutional independence", "museum policy",
    "collection lending", "lending policy", "cut support", "stop working with",
)
INTERNATIONAL_MUSEUM_ANCHOR_TERMS = (
    "museum", "museums", "gallery", "galleries", "cultural institution", "heritage institution",
    "public museum", "museum collection", "art collection", "national archives", "heritage archive",
)
NATIONAL_POLICY_TERMS = ("国家文物局", "文化和旅游部", "全国范围", "全国博物馆", "国家级")
ARCHAEOLOGY_DISCOVERY_TERMS = ("考古发现", "考古发掘", "发掘成果", "成果公布", "研究揭示", "研究成果", "新发现", "新认识", "出土", "墓地发现", "遗址发现")
MAJOR_DISCOVERY_TERMS = ("重大考古", "重大新发现", "填补", "重要发现", "重大发现")
SECURITY_PRIORITY_TERMS = ("盗窃", "失窃", "抢劫", "文物安全事件", "追回", "落网", "藏品受损")
HERITAGE_GOVERNANCE_SUBJECT_TERMS = (
    "文物安全", "地震安全", "防震", "防灾", "防洪", "消防", "风险管理", "风险治理",
    "博物馆治理", "博物馆监管", "藏品管理", "陈列展览内容审核", "内容审核", "行业规范",
    "文物保护监管", "安全保障",
)
HERITAGE_GOVERNANCE_ACTION_TERMS = (
    "联合", "协同", "部门", "机制", "部署", "监管", "审核", "核查", "整改", "整治",
    "治理", "标准", "规范", "指引", "工作交流", "交流会", "工作会", "专项",
)
NATIONAL_GOVERNANCE_TERMS = ("全国", "国家级", "跨部门", "国家文物局", "文化和旅游部")
MUSEUM_INSTITUTION_TERMS = (
    "博物馆", "博物院", "纪念馆", "美术馆", "自然博物馆", "动物博物馆", "科技馆", "收藏展示机构",
)
COLLECTION_OBJECT_TERMS = (
    "藏品", "馆藏", "展品", "标本", "化石", "遗骸", "文物", "艺术品", "科研标本", "展陈实物",
)
PUBLIC_INCIDENT_TERMS = (
    "受损", "损坏", "破坏", "毁损", "打砸", "踢打", "手抓", "抓取", "拿起", "攀爬", "涂写", "泼洒",
    "擅自触摸", "人为破坏", "游客破坏", "盗窃", "失窃", "抢劫",
)
COLLECTION_ACCOUNTABILITY_TERMS = (
    "管理问题", "受赠文物", "违规调拨", "违规销售", "文物流失", "责任追究", "处理结果",
    "被处理", "获刑", "被判刑", "受贿罪", "开除党籍", "处分",
)
PUBLIC_SALIENCE_LEVELS = {"normal", "cross_media_attention", "sustained_public_attention"}
PUBLIC_SALIENCE_CENTRAL_DOMAINS = (
    "news.cn", "xinhuanet.com", "people.com.cn", "cctv.com", "cnr.cn", "chinanews.com.cn", "gmw.cn",
)
REPATRIATION_TERMS = ("文物返还", "文物追索", "归还", "交接完成")
HERITAGE_RECOGNITION_TERMS = ("世界遗产", "国家历史文化名城", "历史文化名城")
MUSEUM_PROJECT_TERMS = ("重要展览", "大型展览", "大展", "特展", "正式开幕", "正式开放", "闭幕", "开馆")
MUSEUM_SCALE_TERMS = ("访客", "人次", "观众", "参观人数", "展期")
DIGITAL_PRIORITY_TERMS = (
    "数字化", "人工智能", "三维扫描", "三维建模", "数字孪生", "数据库", "数据平台", "智慧博物馆", "虚拟现实", "增强现实",
    "基因库", "数字新生", "数字考古", "文物数字化", "文物数据库", "数字修复", "遗产数字化",
)
COOPERATION_TERMS = ("联合考古", "国际合作", "合作签约", "签约", "合作备忘录", "国际交流")
ROUTINE_PRIORITY_TERMS = ROUTINE_TERMS + ("培训", "开班", "常规会议", "一般会议", "普通活动", "探馆", "参观", "消费体验")
HIGH_LEVEL_REPRESENTATIVE_TERMS = (
    "国家主席", "主席夫人", "国家元首", "政府首脑", "国家领导人", "第一夫人",
    "总统", "总理", "首相", "总统夫人", "首相夫人", "总理夫人", "外国总统", "外国元首", "国王", "王后",
)
FOREIGN_NATIONAL_REPRESENTATIVE_TERMS = ("总统", "总理", "首相", "国王", "王后", "国家元首", "第一夫人")
DIPLOMATIC_CONTEXT_TERMS = (
    "国事访问", "正式访问", "外事访问", "访问期间", "双边", "两国", "人文交流", "文化交流",
    "国际交流", "文物合作", "联合展览", "联合办展", "联展",
)
INTERNATIONAL_LOCATION_TERMS = (
    "埃及", "开罗", "吉尔吉斯", "美国", "英国", "法国", "德国", "意大利", "西班牙", "日本", "韩国",
    "俄罗斯", "乌兹别克", "哈萨克", "伊朗", "伊拉克", "土耳其", "印度", "澳大利亚", "加拿大", "墨西哥",
    "越南", "柬埔寨", "老挝", "泰国", "尼泊尔", "斯里兰卡", "洛杉矶", "纽约", "华盛顿", "伦敦",
    "巴黎", "罗马", "阿姆斯特丹", "维也纳", "悉尼", "旧金山", "海外", "境外",
)
CULTURAL_DIPLOMACY_OBJECT_TERMS = ("国家历史博物馆", "国家博物馆", "国家级博物馆", "国家博物院", "世界遗产", "国家级文化机构")
CULTURAL_DIPLOMACY_SUBSTANCE_TERMS = (
    "展览", "文物", "传统文化", "文明", "文化遗产", "人文交流", "文化交流", "联合展", "联展", "文物合作", "保护", "传承",
)
HIGH_RISK_EVIDENCE_TERMS = (
    "盗窃", "失窃", "抢劫", "被盗", "追回", "落网", "犯罪", "指控", "责任", "非法交易",
    "文物损毁", "重大损毁", "法规", "条例", "办法", "规章", "正式施行", "政策发布",
)


def now_cn() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def parse_date(value: str) -> date | None:
    text = value or ""
    patterns = (
        r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)",
        r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)",
        r"(?<!\d)(20\d{2})年(\d{1,2})月(\d{1,2})日",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        try:
            return date(*(int(part) for part in match.groups()))
        except ValueError:
            continue
    months = {name.lower(): i for i, name in enumerate(("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"), 1)}
    months.update({name[:3]: number for name, number in list(months.items())})
    month_pattern = '|'.join(months)
    patterns = ((rf"\b(\d{{1,2}})\s+({month_pattern})\.?\s+(20\d{{2}})\b", False),
                (rf"\b({month_pattern})\.?\s+(\d{{1,2}}),?\s+(20\d{{2}})\b", True))
    for pattern, month_first in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            day, month = (match[2], match[1]) if month_first else (match[1], match[2])
            try:
                return date(int(match[3]), months[month.lower()], int(day))
            except ValueError:
                pass

    return None


def parse_feed_date(value: str) -> date | None:
    """Parse RSS publication dates without treating an unparseable result as current."""
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        parsed = None
    if parsed is not None:
        return parsed.astimezone(TZ).date() if parsed.tzinfo else parsed.date()
    return parse_date(value)


def actual_query(query: str, start: date, end: date) -> str:
    """Make the requested date window explicit in every real search."""
    return f'{query} after:{start.isoformat()} before:{(end + timedelta(days=1)).isoformat()}'


def search_url(backend: dict, query: str, scope: str = "international") -> str:
    if backend["id"] == "bing-news-rss":
        return backend["base"] + "?" + urlencode({"q": query, "format": "rss"})
    if scope == "domestic":
        params = {"q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans"}
    else:
        params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    return backend["base"] + "?" + urlencode(params)


def web_search_url(backend: dict, query: str) -> str:
    """Return the bounded HTML fallback used when Bing's RSS view is unavailable."""
    if backend["id"] == "bing-news-rss":
        return "https://www.bing.com/search?" + urlencode({"q": query, "form": "QBLH"})
    return search_url(backend, query)


def parse_rss(xml_text: str, *, family: dict, backend: dict, query: str, start: date, end: date) -> tuple[list[dict], int, int]:
    root = ElementTree.fromstring(xml_text)
    records = []
    returned = 0
    undated = 0
    for item in root.findall(".//item"):
        returned += 1
        def value(tag: str) -> str:
            node = item.find(tag)
            return (node.text or "").strip() if node is not None else ""
        title = value("title")
        url = value("link")
        published = parse_feed_date(value("pubDate"))
        if not published:
            undated += 1
            continue
        if not (start <= published <= end):
            continue
        source = item.find("source")
        source_name = (source.text or "").strip() if source is not None else backend["name"]
        source_publisher_url = (source.get("url") or "").strip() if source is not None else ""
        record = {
            "title": title,
            "publishedDate": published.isoformat(),
            "url": url,
            "discoveredVia": backend["id"],
            "discoverySourceType": "query_search",
            "discoveryQuery": query,
            "queryFamily": family["id"],
            "queryBackend": backend["id"],
            "scope": family["scope"],
            "sourceDomain": source_name,
        }
        if source_publisher_url:
            record["sourcePublisherUrl"] = source_publisher_url
        records.append(record)
    return records, returned, undated


class _BingHtmlResultParser(HTMLParser):
    """Read only ordinary Bing result cards; never treats the page as evidence."""

    def __init__(self):
        super().__init__()
        self.current = None
        self.in_title = False
        self.in_link = False
        self.in_caption = False
        self.results = []

    def handle_starttag(self, tag, attrs):
        attrs = {str(key).lower(): value for key, value in attrs}
        classes = str(attrs.get("class") or "").split()
        if tag.lower() == "li" and "b_algo" in classes:
            self.current = {"title": [], "url": "", "snippet": []}
        elif self.current is not None and tag.lower() == "h2":
            self.in_title = True
        elif self.current is not None and tag.lower() == "a" and self.in_title and not self.current["url"]:
            self.current["url"] = str(attrs.get("href") or "").strip()
            self.in_link = True
        elif self.current is not None and tag.lower() == "p":
            self.in_caption = True

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "h2":
            self.in_title = False
            self.in_link = False
        elif tag == "p":
            self.in_caption = False
        elif tag == "li" and self.current is not None:
            title = "".join(self.current["title"]).strip()
            url = self.current["url"]
            if title and url:
                self.results.append({
                    "title": unescape(title),
                    "url": unescape(url),
                    "snippet": unescape("".join(self.current["snippet"])).strip(),
                })
            self.current = None
            self.in_title = self.in_link = self.in_caption = False

    def handle_data(self, data):
        if self.current is None:
            return
        if self.in_title:
            self.current["title"].append(data)
        elif self.in_caption:
            self.current["snippet"].append(data)


def parse_bing_html(html_text: str, *, family: dict, backend: dict, query: str, start: date, end: date, allow_undated: bool = False) -> tuple[list[dict], int, int]:
    parser = _BingHtmlResultParser()
    parser.feed(html_text or "")
    records = []
    undated = 0
    for item in parser.results:
        published = parse_date(item["url"]) or parse_date(item["title"]) or parse_date(item["snippet"])
        if not published:
            undated += 1
            if not allow_undated:
                continue
        if published and not (start <= published <= end):
            continue
        domain = (urlsplit(item["url"]).hostname or "").lower()
        records.append({
            "title": item["title"],
            "publishedDate": published.isoformat() if published else "",
            "url": item["url"],
            "discoveredVia": "bing-news-html-fallback",
            "discoverySourceType": "query_search",
            "discoveryQuery": query,
            "queryFamily": family["id"],
            "queryBackend": backend["id"],
            "scope": family["scope"],
            "sourceDomain": domain,
            "snippet": item["snippet"],
        })
    return records, len(parser.results), undated


def _response_is_xml(content_type: str, payload: bytes) -> bool:
    value = (payload or b"").lstrip()[:512].lower()
    content = (content_type or "").lower()
    return "xml" in content or value.startswith(b"<?xml") or b"<rss" in value or b"<feed" in value


def _execute_one_query(family: dict, backend: dict, base_query: str, start: date, end: date, *, date_filter: bool = True) -> tuple[list[dict], dict]:
    query = actual_query(base_query, start, end) if date_filter else base_query
    audit = {
        "queryFamily": family["id"],
        "scope": family["scope"],
        "backend": backend["id"],
        "actualQuery": query,
        "executedAt": now_cn(),
        "success": False,
        "failure": None,
        "returnedResultCount": 0,
        "acceptedRawCount": 0,
        "undatedResultCount": 0,
        "dateFilterApplied": date_filter,
        "httpStatus": None,
        "contentType": None,
        "responseBytes": 0,
        "finalUrl": None,
        "parserFailureType": None,
    }
    try:
        request = Request(search_url(backend, query, family["scope"]), headers={
            "User-Agent": SEARCH_USER_AGENT,
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        })
        with SEARCH_OPENER.open(request, timeout=8) as response:
            payload = response.read()
        audit["httpStatus"] = getattr(response, "status", None)
        audit["contentType"] = response.headers.get("Content-Type")
        audit["responseBytes"] = len(payload)
        audit["finalUrl"] = response.geturl()
        if _response_is_xml(audit["contentType"], payload):
            found, returned, undated = parse_rss(
                payload.decode("utf-8", errors="replace"), family=family, backend=backend,
                query=query, start=start, end=end
            )
        elif backend["id"] == "bing-news-rss":
            # Bing currently redirects its former RSS view to an HTML page in
            # some regions. Use one bounded web-result fallback for recall;
            # the returned links remain discovery clues and still require the
            # normal evidence resolver before publication.
            fallback_request = Request(web_search_url(backend, query), headers={
                "User-Agent": SEARCH_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,*/*",
            })
            with SEARCH_OPENER.open(fallback_request, timeout=8) as fallback_response:
                fallback_payload = fallback_response.read()
            audit["providerFallback"] = "bing-web-html"
            audit["fallbackHttpStatus"] = getattr(fallback_response, "status", None)
            audit["fallbackContentType"] = fallback_response.headers.get("Content-Type")
            audit["fallbackResponseBytes"] = len(fallback_payload)
            audit["fallbackFinalUrl"] = fallback_response.geturl()
            audit["parserFailureType"] = "non_xml_response"
            parser = _BingHtmlResultParser()
            parser.feed(fallback_payload.decode("utf-8", errors="replace"))
            if not parser.results:
                raise ValueError("Bing HTML fallback contained no result cards")
            found, returned, undated = parse_bing_html(
                fallback_payload.decode("utf-8", errors="replace"), family=family, backend=backend,
                query=query, start=start, end=end
            )
        else:
            audit["parserFailureType"] = "non_xml_response"
            raise ValueError("query provider returned non-XML content")
        audit["success"] = True
        audit["returnedResultCount"] = returned
        audit["acceptedRawCount"] = len(found)
        audit["undatedResultCount"] = undated
        return found, audit
    except Exception as exc:  # each query is independently auditable
        # A transient Bing RSS failure should not prevent the same provider's
        # bounded HTML result path from being attempted.  This is still only
        # discovery: every returned link goes through the normal evidence
        # resolver before it can be published.
        if backend["id"] == "bing-news-rss" and "providerFallback" not in audit:
            audit["primaryFailure"] = f"{type(exc).__name__}: {exc}"
            try:
                fallback_request = Request(web_search_url(backend, query), headers={
                    "User-Agent": SEARCH_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,*/*",
                })
                with SEARCH_OPENER.open(fallback_request, timeout=8) as fallback_response:
                    fallback_payload = fallback_response.read()
                audit["providerFallback"] = "bing-web-html"
                audit["fallbackHttpStatus"] = getattr(fallback_response, "status", None)
                audit["fallbackContentType"] = fallback_response.headers.get("Content-Type")
                audit["fallbackResponseBytes"] = len(fallback_payload)
                audit["fallbackFinalUrl"] = fallback_response.geturl()
                audit["parserFailureType"] = audit["parserFailureType"] or "primary_request_failed"
                parser = _BingHtmlResultParser()
                parser.feed(fallback_payload.decode("utf-8", errors="replace"))
                if not parser.results:
                    raise ValueError("Bing HTML fallback contained no result cards")
                found, returned, undated = parse_bing_html(
                    fallback_payload.decode("utf-8", errors="replace"), family=family, backend=backend,
                    query=query, start=start, end=end
                )
                audit["success"] = True
                audit["failure"] = None
                audit["returnedResultCount"] = returned
                audit["acceptedRawCount"] = len(found)
                audit["undatedResultCount"] = undated
                return found, audit
            except Exception as fallback_exc:
                audit["fallbackFailure"] = f"{type(fallback_exc).__name__}: {fallback_exc}"
        if audit["parserFailureType"] is None:
            message = str(exc).lower()
            audit["parserFailureType"] = "network_timeout" if "timed out" in message or "timeout" in message else "request_or_parse_error"
        audit["failure"] = f"{type(exc).__name__}: {exc}"
        return [], audit


def execute_queries(required_date: date, start: date, end: date) -> tuple[list[dict], list[dict]]:
    """Execute every configured query concurrently, retaining one audit row per query."""
    tasks = [
        (family, backend, base_query)
        for family in QUERY_FAMILIES
        for backend in QUERY_BACKENDS
        for base_query in family["queries"]
    ]
    results = [None] * len(tasks)
    with ThreadPoolExecutor(max_workers=min(DISCOVERY_SEARCH_WORKERS, len(tasks))) as pool:
        futures = {
            pool.submit(_execute_one_query, family, backend, base_query, start, end): index
            for index, (family, backend, base_query) in enumerate(tasks)
        }
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    records = []
    audits = []
    for found, audit in results:
        records.extend(found)
        audits.append(audit)
    return records, audits


def query_audit_status(audits: list[dict] | None) -> str:
    """Summarize provider health without treating failed queries as a clean run."""
    audits = audits or []
    if not audits:
        return "not_replayed"
    successes = sum(bool(row.get("success")) for row in audits)
    if successes == len(audits):
        return "checked"
    return "partial" if successes else "failed"


@lru_cache(maxsize=16384)
def compact(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())


@lru_cache(maxsize=16384)
def meaningful_terms(text: str) -> set[str]:
    terms = set(re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9]+", (text or "").lower()))
    return {term for term in terms if term not in GENERIC_TITLE_WORDS and len(term) >= 2}


@lru_cache(maxsize=16384)
def clean_discovery_title(title: str) -> str:
    """Remove transport/source suffixes before comparing syndicated reports."""
    value = unescape(title or "").replace("\u00a0", " ").strip()
    suffix = "|".join(re.escape(term) for term in PUBLISHER_SUFFIX_TERMS)
    domain = r"(?:[a-z0-9][a-z0-9.-]*\.[a-z]{2,})"
    publisher_label = r"(?:[\u4e00-\u9fff]{2,16}(?:新闻|日报|新闻网|资讯|网|报|网站|部门动态|文博资讯))"
    suffix_pattern = re.compile(
        rf"\s*(?:-|_|[|｜])\s*(?:{suffix}|{domain}|{publisher_label})\s*$",
        re.I,
    )
    previous = None
    while value and value != previous:
        previous = value
        value = suffix_pattern.sub("", value).strip()
    return re.sub(r"^[\s【\[]*(?:新华社|中新网|央视网|媒体报道)[：:）)、 ]*", "", value).strip()


# Workflow phrases describe an action, not an institution or event identity.
MATCH_GENERIC_PHRASES = tuple(MATCH_GENERIC_PHRASES) + (
    '恢复周一闭馆', '陈列展览内容审核工作', '展览生态', '来上海看顶展',
)


def _match_fragment_is_weak(fragment: str) -> bool:
    """Reject topic-only fragments while retaining named entities and places."""
    value = compact(fragment)
    if len(value) < 3:
        return True
    if value in {compact(term) for term in MATCH_GENERIC_PHRASES}:
        return True
    if re.fullmatch(r"[a-z0-9]+", value):
        return value in GENERIC_EVENT_WORDS or len(value) < 4
    generic_chars = set("".join(MATCH_GENERIC_PHRASES))
    # “考古新发现” and “一般展览” are made entirely of generic vocabulary;
    # “元谋人遗址”“塞赫迈特神庙” retain a named/location signal.
    return len(value) <= 8 and all(char in generic_chars for char in value)


@lru_cache(maxsize=16384)
def event_match_terms(text: str) -> set[str]:
    """Create bounded Chinese/Latin anchors for article-level event matching."""
    value = clean_discovery_title(text)
    terms = set()
    for token in re.findall(r"[a-z0-9]+", value.lower()):
        if not _match_fragment_is_weak(token):
            terms.add(token)
    for run in re.findall(r"[\u4e00-\u9fff]+", value):
        if not _match_fragment_is_weak(run) and len(run) <= 48:
            terms.add(run)
        upper = min(8, len(run))
        for size in range(3, upper + 1):
            for start in range(0, len(run) - size + 1):
                fragment = run[start:start + size]
                if not _match_fragment_is_weak(fragment):
                    terms.add(fragment)
    return terms


def action_pattern_matches(pattern: str, text: str) -> bool:
    if re.search(r"[a-zA-Z]", pattern):
        return bool(re.search(r"(?<![a-z])" + re.escape(pattern) + r"(?![a-z])", text, re.I))
    return pattern in text


def named_policy_conflict(current: dict, previous: dict) -> bool:
    def instruments(row):
        title = row.get('representativeTitle') or row.get('title', '')
        return {compact(re.sub(r'[（(]试行[）)]', '', name))
                for name in re.findall(r'《([^》]+)》', title)
                if re.search(r'办法|条例|规定|指南|规划|规程', name)}
    left, right = instruments(current), instruments(previous)
    return bool(left and right and not any(a in b or b in a for a in left for b in right))


@lru_cache(maxsize=16384)
def event_actions(text: str) -> set[str]:
    value = clean_discovery_title(text)
    return {
        action for action, patterns in EVENT_ACTION_PATTERNS
        if any(action_pattern_matches(pattern, value) for pattern in patterns)
    }


@lru_cache(maxsize=16384)
def event_identity_anchor_terms(text: str) -> set[str]:
    """Return event anchors after removing action-only/generic vocabulary.

    An action such as ``close`` is useful evidence when paired with a concrete
    institution or object, but it is not an event identity by itself. Keeping
    it out of the strong-title bucket prevents unrelated institutions with the
    same action from being merged by the article matcher.
    """
    action_terms = {
        compact(pattern)
        for _, patterns in EVENT_ACTION_PATTERNS
        for pattern in patterns
        if compact(pattern)
    }
    generic_terms = {compact(term) for term in GENERIC_EVENT_WORDS if compact(term)}
    generic_terms.update(compact(term) for term in GENERIC_TITLE_WORDS if compact(term))
    # Remove entire generic phrases before generating n-grams: filtering only
    # exact tokens leaves fragments such as “联合考” or “强博物馆陈”.
    value = text
    for phrase in sorted(("国家文物局", "文物局", "联合考古", "神庙遗址",
                          "加强博物馆陈列展览内容审核工作", "加强博物馆陈列展览内容审核"), key=len, reverse=True):
        value = value.replace(phrase, " ")
    anchors = {
        term for term in event_match_terms(value)
        if compact(term) not in action_terms and compact(term) not in generic_terms
    }
    # Preserve named bilateral teams when a headline omits the site name.
    anchors.update(re.findall(r"中[埃吉法英意德美俄肯乌巴秘]联合考古", text))
    # Local implementation of the same workflow is a different event in each
    # jurisdiction; the workflow alone must never bridge Beijing and Shanghai.
    if "陈列展览内容审核" in text:
        from automation.digest_content import REGIONS
        anchors.update(region + "|陈列展览内容审核" for region in REGIONS if region in text)
    return anchors


def publisher_domains(record: dict) -> list[str]:
    """Return publisher hosts separately from RSS/search transport hosts."""
    domains = set()
    publisher_url = str(record.get("sourcePublisherUrl") or "")
    host = canonical_publisher_domain(urlsplit(publisher_url).hostname or "")
    if host and not is_search_wrapper_url(publisher_url):
        domains.add(host)
    source_domain = canonical_publisher_domain(record.get("sourceDomain") or "")
    if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", source_domain) and source_domain not in {"news.google.com", "bing.com"}:
        domains.add(source_domain)
    for value in (
        record.get("sourceDomain"),
        record.get("publisher"),
        record.get("publisherName"),
    ):
        mapped = publisher_domain_from_name(value)
        if mapped:
            domains.add(mapped)
    return sorted(domains)


def publisher_recovery_hosts_for_record(record: dict) -> list[str]:
    """Return explicit recovery hosts for a trusted publisher record."""
    values = (
        record.get("sourcePublisherUrl"),
        record.get("sourceDomain"),
        record.get("publisher"),
        record.get("publisherName"),
        record.get("publisherDomain"),
    )
    hosts = set()
    for value in values:
        mapped = publisher_domain_from_name(value)
        identity = mapped or canonical_publisher_domain(value)
        if identity:
            hosts.update(publisher_recovery_hosts(identity))
    if not hosts:
        for identity in publisher_domains(record):
            hosts.update(publisher_recovery_hosts(identity))
    return sorted(hosts)


def named_site_conflict(current: dict, previous: dict) -> bool:
    """Different explicitly named sites cannot be unified by a shared team."""
    def names(row):
        title = clean_discovery_title(row.get("representativeTitle") or row.get("title", ""))
        result = set()
        for name in re.findall(r"[\u4e00-\u9fff]{2,30}遗址", title):
            name = re.split(r"在|位于|考古队|考古|发现|公布|保护", name)[-1]
            name = re.sub(r"(?:神庙|古城)?遗址$", "", name)
            if len(name) >= 2 and name not in {"重要", "文化", "文物", "全国", "中国"}:
                result.add(name)
        return result
    left, right = names(current), names(previous)
    return bool(left and right and not any(a in b or b in a for a in left for b in right))


def event_match_details(event: dict, result: dict, body: str = "") -> dict:
    """Explain whether an article is about the event, independent of its tier."""
    event_title = clean_discovery_title(event.get("representativeTitle") or event.get("title", ""))
    result_title = clean_discovery_title(result.get("title", ""))
    if named_site_conflict(event, result):
        return {"matched": False, "score": 0, "reasons": ["different_named_site"],
                "eventAnchors": [], "bodyAnchors": [], "actionOverlap": [],
                "actionConflict": True, "eventKindOverlap": []}
    if named_policy_conflict(event, result):
        return {'matched': False, 'score': 0, 'reasons': ['different_named_policy'],
                'eventAnchors': [], 'bodyAnchors': [], 'actionOverlap': [],
                'actionConflict': True, 'eventKindOverlap': []}
    body_text = visible_article_text(body)[:12000]
    event_terms = event_match_terms(event_title)
    result_title_terms = event_match_terms(result_title)
    result_body_terms = event_match_terms(body_text)
    shared_title = event_terms & result_title_terms
    shared_body = event_terms & result_body_terms
    strong_title = sorted(
        event_identity_anchor_terms(event_title) & event_identity_anchor_terms(result_title),
        key=lambda term: (-len(term), term),
    )
    strong_body = sorted(shared_body, key=lambda term: (-len(term), term))
    event_text = " ".join((event_title, str(event.get("summary") or ""), str(event.get("body") or "")))
    result_text = " ".join((result_title, body_text))
    event_action_set = event_actions(event_text)
    result_action_set = event_actions(result_text)
    action_overlap = event_action_set & result_action_set
    action_conflict = bool(event_action_set and result_action_set and not action_overlap)
    kind_overlap = event_kind(event_title) & event_kind(result_text)
    normalized_equal = bool(
        normalized_event_title(event_title)
        and normalized_event_title(event_title) == normalized_event_title(result_title)
    )
    score = 0
    reasons = []
    if normalized_equal:
        score = 100
        reasons.append("normalized_title_equal")
    else:
        if strong_title:
            score += min(60, 28 + len(strong_title) * 7 + min(20, len(strong_title[0]) * 2))
            reasons.append("shared_named_title_anchor")
        if strong_body:
            score += min(24, 12 + len(strong_body) * 3)
            reasons.append("shared_named_body_anchor")
        if action_overlap:
            score += 20
            reasons.append("compatible_event_action")
        elif kind_overlap:
            score += 10
            reasons.append("compatible_event_kind")
    matched = (not action_conflict) and (
        normalized_equal
        or bool(strong_title and action_overlap)
        or bool(kind_overlap and strong_title and any(
            len(name) >= 10 and name in other
            for name, other in ((re.sub(r"(?:召开|举办)$", "", normalized_event_title(event_title)), normalized_event_title(result_title)),
                                (re.sub(r"(?:召开|举办)$", "", normalized_event_title(result_title)), normalized_event_title(event_title)))
        ))
        or bool(len(strong_title) >= 2 and strong_body)
    )
    return {
        "matched": matched,
        "score": min(100, score),
        "reasons": reasons,
        "eventAnchors": strong_title[:8],
        "bodyAnchors": strong_body[:8],
        "actionOverlap": sorted(action_overlap),
        "actionConflict": action_conflict,
        "eventKindOverlap": sorted(kind_overlap),
    }


@lru_cache(maxsize=16384)
def normalized_event_title(title: str) -> str:
    """Normalize a headline for cross-source historical identity checks."""
    value = clean_discovery_title(title)
    value = re.sub(r"(?:\s+|[：:，。、“”‘’「」『』《》（）()【】\[\]—–·•,.;!?！？])", "", value)
    return compact(value)


@lru_cache(maxsize=16384)
def event_kind(title: str) -> set[str]:
    text = clean_discovery_title(title)
    return {kind for kind, terms in EVENT_KIND_TERMS.items() if any(term in text for term in terms)}


@lru_cache(maxsize=16384)
def event_action(text: str) -> str:
    """Return a coarse event action so one entity's different events stay separate."""
    value = text or ""
    for action, patterns in EVENT_ACTION_PATTERNS:
        if any(action_pattern_matches(pattern, value) for pattern in patterns):
            return action
    return ""


def event_action_conflict(current: dict, previous: dict) -> bool:
    """Return whether two records name incompatible actions for one subject."""
    def action_text(record: dict) -> str:
        return " ".join(
            str(record.get(key) or "")
            for key in ("title", "representativeTitle", "summary", "body", "notes")
        )

    current_action = event_action(action_text(current))
    previous_action = event_action(action_text(previous))
    return bool(
        current_action
        and previous_action
        and current_action != previous_action
        and frozenset({current_action, previous_action}) in EVENT_ACTION_CONFLICT_PAIRS
    )


@lru_cache(maxsize=16384)
def event_named_entity(text: str) -> str:
    """Extract a named institution/project/instrument, not a generic topic word."""
    value = clean_discovery_title(text)
    quoted = re.findall(r"《([^》]{2,48})》", value)
    for phrase in quoted:
        phrase = re.sub(r'[（(]试行[）)]$', '', phrase)
        if any(phrase.endswith(suffix) for suffix in EVENT_ENTITY_SUFFIXES) or any(
            phrase.endswith(suffix) for suffix in ("办法", "条例", "规章", "规划", "规范")
        ):
            return compact(phrase)
    candidates = []
    for suffix in EVENT_ENTITY_SUFFIXES:
        for candidate in re.findall(rf"[\u4e00-\u9fff]{{4,40}}{re.escape(suffix)}", value):
            # A body sentence can continue with the host institution, e.g.
            # “成果展示馆在湖南省博物馆开馆”.  Keep the named object before
            # the relation rather than accidentally choosing the host venue.
            candidate = re.split(r"(?:在|于|与|和|并|发布|推出|位于)", candidate, maxsplit=1)[0]
            if len(candidate) >= 4:
                candidates.append(candidate)
    if not candidates:
        return ""
    # Prefer the longest named phrase; this keeps a specific project ahead of
    # a hosting institution such as 湖南省博物馆.
    return compact(max(candidates, key=len))


def has_specific_event_anchor(record: dict) -> bool:
    """Keep generic exact headlines from becoming cross-event identities."""
    title = clean_discovery_title(record.get("representativeTitle") or record.get("title", ""))
    context = " ".join(str(record.get(key) or "") for key in ("summary", "body", "entity", "institution", "location"))
    normalized_title = compact(title)
    generic_titles = {compact(phrase) for phrase in MATCH_GENERIC_PHRASES}
    if normalized_title and normalized_title in generic_titles:
        return False
    if event_named_entity(title) or event_named_entity(context):
        return True
    if re.search(r"[\u4e00-\u9fff]{2,16}(?:管理办法|实施办法|保护条例|条例|办法|规定|规程|规划)", title):
        return True
    return any(not _match_fragment_is_weak(term) for term in event_match_terms(title))


SUBSTANTIVE_DEVELOPMENT_TERMS = (
    "正式施行", "正式公布", "正式开幕", "正式开放", "揭牌", "签约", "完成交接",
    "追回", "落网", "发布结论", "启动发掘", "损害鉴定", "追责", "处罚", "赔偿",
    "新数据库", "数据库上线", "第二阶段", "后续发掘", "阶段性成果",
)

DERIVATIVE_COMMENTARY_TERMS = (
    "律师解读", "专家解读", "专家点评", "学者回应", "怎么看", "是否担责",
    "法律责任", "业内人士表示", "引发热议",
)
COLLECTION_OBJECT_TERMS = ("藏品", "馆藏", "展品", "标本", "化石", "遗骸", "文物", "艺术品")
COLLECTION_INCIDENT_TERMS = (
    "受损", "损坏", "破坏", "毁损", "打砸", "踢打", "抓取", "拿起", "攀爬",
    "涂写", "泼洒", "擅自触摸", "人为破坏", "盗窃", "失窃",
)
PUBLIC_INCIDENT_BEHAVIOR_TERMS = ("游客", "儿童", "孩子", "玩闹", "抓", "踢", "触碰", "拿起", "攀爬", "破坏")


def record_title(record: dict) -> str:
    """Use the event title retained by either report or editorial-pool schemas."""
    return str(record.get("title") or record.get("representativeTitle") or "")


def canonical_article_url(url: str) -> str:
    """Normalize an article URL for identity checks without changing display URLs."""
    normalized = canonical_url(url or "")
    if not normalized or not normalized.lower().startswith(("http://", "https://")):
        return ""
    try:
        parts = urlsplit(normalized)
        host = (parts.hostname or "").lower().rstrip(".")
        if host.startswith("www."):
            host = host[4:]
        if not host:
            return ""
        if parts.port:
            host = f"{host}:{parts.port}"
        path = unquote(parts.path or "/").rstrip("/") or "/"
        # Scheme and fragment are transport details for article identity;
        # canonical_url has already removed known tracking parameters.
        return urlunsplit(("", host, path, parts.query, ""))
    except (TypeError, ValueError):
        return ""


def canonical_article_identity(url: str) -> str:
    """Return a conservative host/path or host/article-id identity."""
    normalized = canonical_article_url(url)
    if not normalized:
        return ""
    parts = urlsplit(normalized)
    host = parts.netloc.lower()
    path = unquote(parts.path or "/").rstrip("/") or "/"
    segments = [part for part in path.split("/") if part]
    for index in range(len(segments) - 1, -1, -1):
        segment = segments[index]
        stem = re.sub(r"\.[a-z0-9]{1,10}$", "", segment, flags=re.I)
        # Numeric article IDs are a cross-publisher convention, but only a
        # standalone long numeric path segment is strong enough to use.
        if re.fullmatch(r"\d{5,}", stem):
            # A YYYYMMDD directory is a publication date, not an article ID.
            # Xinhua uses /YYYYMMDD/<uuid>/c.html for unrelated same-day items.
            if re.fullmatch(r"\d{8}", stem):
                try:
                    date(int(stem[:4]), int(stem[4:6]), int(stem[6:]))
                except ValueError:
                    pass
                else:
                    continue
            # YYYYMM is also a common CMS archive directory (e.g. national
            # museum); classmates in that directory are different articles.
            if index < len(segments) - 1 and re.fullmatch(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])", stem):
                continue
            return f"article-id|{host}|{stem}"
    return f"article-path|{host}|{path}"


def record_source_urls(record: dict) -> list[str]:
    """Collect direct and evidence URLs used by final historical matching."""
    values = []
    for key in ("url", "evidenceUrl", "discoveryUrl"):
        if record.get(key):
            values.append(str(record[key]))
    for key in ("evidenceSources", "sources", "discoveryReports"):
        rows = record.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict):
                for url_key in ("url", "evidenceUrl", "discoveryUrl"):
                    if row.get(url_key):
                        values.append(str(row[url_key]))
    return list(dict.fromkeys(values))


def _contains_any(text: str, terms: tuple[str, ...]) -> set[str]:
    return {term for term in terms if term in text}


def derivative_commentary_relation(current: dict, previous: dict) -> tuple[str, str] | None:
    """Classify analysis of a published incident when no new action occurred."""
    current_text = " ".join(str(current.get(key) or "") for key in ("title", "representativeTitle", "summary", "body", "notes"))
    previous_text = " ".join(str(previous.get(key) or "") for key in ("title", "representativeTitle", "summary", "body", "notes"))
    if not _contains_any(current_text, DERIVATIVE_COMMENTARY_TERMS):
        return None
    if substantive_new_development(current, previous):
        return None
    current_kinds = event_kind(record_title(current) + " " + current_text)
    previous_kinds = event_kind(record_title(previous) + " " + previous_text)
    if not {"museum", "security"}.issubset(current_kinds & previous_kinds):
        return None
    current_objects = _contains_any(current_text, COLLECTION_OBJECT_TERMS)
    previous_objects = _contains_any(previous_text, COLLECTION_OBJECT_TERMS)
    current_incidents = _contains_any(current_text, COLLECTION_INCIDENT_TERMS)
    previous_incidents = _contains_any(previous_text, COLLECTION_INCIDENT_TERMS)
    current_behaviors = bool(_contains_any(current_text, PUBLIC_INCIDENT_BEHAVIOR_TERMS))
    previous_behaviors = bool(_contains_any(previous_text, PUBLIC_INCIDENT_BEHAVIOR_TERMS))
    if not (current_objects & previous_objects and current_incidents & previous_incidents):
        return None
    if not (current_behaviors and previous_behaviors):
        return None
    try:
        distance = abs(date.fromisoformat(current.get("publishedDate", "")) - date.fromisoformat(previous.get("publishedDate", ""))).days
    except (TypeError, ValueError):
        distance = 99
    if distance > 14:
        return None
    return (
        "derivative_commentary",
        "published collection/public incident with commentary but no substantive new action",
    )


def substantive_new_development(current: dict, previous: dict) -> bool:
    """Require an explicit or materially changed action before breaking history."""
    if current.get("substantiveNewDevelopment") is True:
        return True
    if current.get("newDevelopmentEvidence"):
        return True
    current_text = " ".join(str(current.get(key) or "") for key in ("title", "summary", "body", "notes"))
    previous_text = " ".join(str(previous.get(key) or "") for key in ("title", "summary", "body", "notes"))
    current_action = event_action(current_text)
    previous_action = event_action(previous_text)
    if current_action == previous_action or current_action not in {"policy", "opening", "digital_resource", "security", "cooperation"}:
        return False
    if not any(term in current_text for term in SUBSTANTIVE_DEVELOPMENT_TERMS):
        return False
    return True


def event_match_relation(current: dict, previous: dict) -> tuple[str, str] | None:
    """Bridge article-level semantic matching into current-window clustering."""
    if not (has_specific_event_anchor(current) and has_specific_event_anchor(previous)):
        return None
    if event_action_conflict(current, previous):
        return None
    details = event_match_details(current, previous, "")
    if not details.get("matched"):
        return None
    try:
        distance = abs(date.fromisoformat(current.get("publishedDate", "")) - date.fromisoformat(previous.get("publishedDate", ""))).days
    except (TypeError, ValueError):
        distance = 99
    if distance > 14:
        return None
    if substantive_new_development(current, previous):
        return ("new_development", "specific event match with a current development marker")
    return (
        "same_day_duplicate" if distance == 0 else "historical_duplicate",
        "specific event match across title/action variants",
    )


def canonical_event_identity(record: dict) -> str:
    """Build a stable cross-report identity from entity + action + structure.

    Published daily Markdown is the historical authority.  Its body is used
    here so a shortened later headline can still match the same event without
    treating a same-institution, different-action event as a duplicate.
    """
    identity_hint = record.get("canonicalIdentity")
    if identity_hint:
        return str(identity_hint)
    explicit = record.get("canonicalEventId")
    if explicit:
        return str(explicit)
    title = record_title(record)
    context = " ".join(
        str(record.get(key) or "")
        for key in ("summary", "body", "notes", "institution", "publisher", "entity", "eventType", "location")
    )
    # Headline entities are preferred over descriptive phrases in the body
    # (for example “首座以语言资源为主题的展示馆”).
    named = event_named_entity(title) or event_named_entity(context)
    text = " ".join((title, context))
    action = event_action(text)
    if named and action:
        location = compact(str(record.get("location") or ""))
        return "named|" + named + "|" + action + ("|" + location if location else "")
    structured = [record.get("entity", ""), record.get("eventType", ""), record.get("location", "")]
    if any(structured):
        return "structured|" + "|".join(compact(str(bit)) for bit in structured)
    if named:
        return "named|" + named
    return ""


def event_report_relation(current: dict, previous: dict) -> tuple[str, str] | None:
    """Find same-event reports without treating similar subjects as one event."""
    # A source document may be a multi-item digest, not one event.
    if named_site_conflict(current, previous):
        return None
    if named_policy_conflict(current, previous):
        return None
    left_segment = current.get("contentItemId") or current.get("content_item_id")
    right_segment = previous.get("contentItemId") or previous.get("content_item_id")
    current_url = canonical_url(current.get("url") or "")
    previous_url = canonical_url(previous.get("url") or "")
    if current_url == previous_url and left_segment and right_segment and left_segment != right_segment:
        return None
    if current_url and previous_url and current_url == previous_url and left_segment == right_segment:
        return ("same_day_duplicate" if current.get("publishedDate") == previous.get("publishedDate") else "historical_duplicate", "same canonical discovery URL")
    if named_policy_conflict(current, previous):
        return None
    current_identity = canonical_event_identity(current)
    previous_identity = canonical_event_identity(previous)
    if current_identity and current_identity == previous_identity:
        if substantive_new_development(current, previous):
            return ("new_development", "same canonical event identity with a substantive development marker")
        return ("same_day_duplicate" if current.get("publishedDate") == previous.get("publishedDate") else "historical_duplicate", "same canonical event identity")
    # Do not let the broad token fallback undo an explicit action conflict.
    # Shared institution/location words cannot merge closure, protest,
    # governance, reopening, or other materially different developments.
    if event_action_conflict(current, previous):
        return None
    matched_relation = event_match_relation(current, previous)
    if matched_relation:
        return matched_relation
    left = meaningful_terms(clean_discovery_title(current.get("title", "")))
    right = meaningful_terms(clean_discovery_title(previous.get("title", "")))
    shared = left & right
    generic_cjk = set(GENERIC_TITLE_WORDS) | {
        "大展", "展览", "展", "开展", "展在", "政策", "政策解读", "政策措施", "办法", "管理办法", "实施办法", "规划", "十五五", "征求意见", "意见", "公告",
        "会议", "活动", "研究成果", "新发现", "考古发现", "博物馆", "美术馆", "文物", "考古", "遗址", "发现", "成果", "研究", "文化", "遗产", "国际", "中国", "国家",
    }
    anchors = {
        term for term in shared
        if len(term) >= 4
        and term not in GENERIC_EVENT_WORDS
        and not re.fullmatch(r"[a-z0-9.]+", term)
        and not any(generic in term for generic in generic_cjk)
    }
    # A title may shorten a named event, such as "古埃及文明大展" versus
    # "古埃及展". Accept a shared non-generic CJK name fragment while keeping
    # broad words such as 博物馆/政策 out of event identity matching.
    left_cjk = [term for term in left if re.search(r"[\u4e00-\u9fff]", term)]
    right_cjk = [term for term in right if re.search(r"[\u4e00-\u9fff]", term)]
    for lterm in left_cjk:
        for rterm in right_cjk:
            fragment = lterm if len(lterm) <= len(rterm) and lterm in rterm else rterm if rterm in lterm else ""
            if len(fragment) >= 3 and not any(generic in fragment for generic in generic_cjk):
                anchors.add(fragment)
    # Continuous Chinese titles are often not segmented around a shortened
    # exhibition name. A three-character fragment is accepted only when both
    # titles visibly describe an exhibition, avoiding generic policy or
    # archaeology fragments such as 管理办法/址考古.
    left_text = "".join(left_cjk)
    right_text = "".join(right_cjk)
    for size in (3,):
        for start in range(0, len(left_text) - size + 1):
            fragment = left_text[start:start + size]
            if fragment in right_text and not any(generic in fragment for generic in generic_cjk):
                left_pos = left_text.find("展", start, min(len(left_text), start + size + 7))
                right_pos = right_text.find("展")
                if left_pos < 0 or right_pos < 0 or abs(left_pos - start) > 6 or abs(right_pos - right_text.find(fragment)) > 6:
                    continue
                anchors.add(fragment)
                break
    if not anchors or not (event_kind(current.get("title", "")) & event_kind(previous.get("title", ""))):
        return None
    try:
        distance = abs(date.fromisoformat(current.get("publishedDate", "")) - date.fromisoformat(previous.get("publishedDate", ""))).days
    except (TypeError, ValueError):
        distance = 99
    if distance > 2 and len(shared) < 2:
        return None
    if substantive_new_development(current, previous):
        return ("new_development", "shared named event anchor with a current development marker")
    return ("same_day_duplicate" if distance == 0 else "historical_duplicate", "shared named event anchor and event type")


def _dedup_relation_keys(record: dict) -> set[tuple[str, str]]:
    """Build conservative inverted-index keys for duplicate comparison.

    Every relation accepted by ``duplicate_relation`` or
    ``event_report_relation`` has at least one of these anchors in common:
    URL, normalized title, canonical identity, event-match terms, or
    meaningful title terms.  The index only narrows comparisons; the
    existing relation functions remain authoritative, so matching semantics
    do not change.
    """
    keys: set[tuple[str, str]] = set()
    url = canonical_url(record.get("url") or record.get("evidenceUrl") or "")
    if url:
        keys.add(("url", url))
    title = normalized_event_title(record.get("representativeTitle") or record.get("title", ""))
    if title:
        keys.add(("title", title))
    identity = canonical_event_identity(record)
    if identity:
        keys.add(("identity", identity))
    title_text = clean_discovery_title(record.get("representativeTitle") or record.get("title", ""))
    for term in event_match_terms(title_text):
        keys.add(("event-term", term))
    for term in meaningful_terms(title_text):
        keys.add(("meaningful-term", term))
    return keys


def _indexed_relation_candidates(record: dict, rows_by_key: dict[tuple[str, str], dict[int, dict]]) -> list[dict]:
    """Return possible predecessors in their original comparison order."""
    candidates: dict[int, dict] = {}
    for key in _dedup_relation_keys(record):
        candidates.update(rows_by_key.get(key, {}))
    return [candidates[index] for index in sorted(candidates)]


def _index_relation_row(record: dict, order: int, rows_by_key: dict[tuple[str, str], dict[int, dict]]) -> None:
    for key in _dedup_relation_keys(record):
        rows_by_key.setdefault(key, {})[order] = record


def _indexed_group_candidates(record: dict, groups: list[list[dict]], group_index: dict[tuple[str, str], dict[int, None]]) -> list[list[dict]]:
    group_orders: dict[int, None] = {}
    for key in _dedup_relation_keys(record):
        group_orders.update(group_index.get(key, {}))
    return [groups[order] for order in sorted(group_orders)]


def event_id_for(group: list[dict]) -> str:
    identities = {canonical_event_identity(row) for row in group if canonical_event_identity(row)}
    if len(identities) == 1:
        identity = next(iter(identities))
        return "event-" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
    common = None
    for row in group[1:]:
        terms = meaningful_terms(clean_discovery_title(row.get("title", "")))
        common = terms if common is None else common & terms
    if not common:
        common = meaningful_terms(clean_discovery_title(group[0].get("title", "")))
    identity = "|".join(sorted(term for term in common if len(term) >= 4)) or event_key(group[0])
    return "event-" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]


def compact_discovery_report(row: dict) -> dict:
    compacted = {
        key: row.get(key)
        for key in (
            "title", "url", "publishedDate", "discoveredVia", "discoverySourceType",
            "discoverySource", "discoveryQuery", "queryFamily", "sourceDomain",
            "sourcePublisherUrl", "duplicateStatus", "duplicateOrigin", "notes",
            "monitoringRecordId", "monitoringPath", "originalSourceUrl",
            "monitoringScope", "monitoringLocationTier", "monitoringPrimaryProvince",
            "dailyScopeHint", "contentItemId", "isDigestItem", "sourceDocumentTitle",
            "publicationDateBasis", "eventDate", "eventDateStatus", "sourceRegionLabel",
        )
        if row.get(key) is not None
    }
    domains = publisher_domains(row)
    if domains:
        compacted["publisherDomain"] = domains[0] if len(domains) == 1 else domains
    if is_search_wrapper_url(str(row.get("url") or "")):
        compacted["transportUrl"] = row.get("url")
    return compacted


def _radar_daily_scope(item: dict) -> tuple[str, str]:
    """Infer the editorial scope of a radar item without copying map geography."""
    title = str(item.get("title") or "")
    themes = " ".join(str(value) for value in (item.get("themes") or []))
    tags = " ".join(str(value) for value in (item.get("tags") or []))
    text = " ".join((title, themes, tags))
    has_museum_object = any(term in text for term in ("博物馆", "博物院", "文化遗产", "文物", "展览"))
    has_cross_border = any(term in text for term in ("国际交流", "文化交流", "文明交流", "联合展览", "联合办展", "跨国"))
    has_high_level = any(term in text for term in HIGH_LEVEL_REPRESENTATIVE_TERMS)
    if has_cross_border and has_museum_object and has_high_level:
        return "international", "title_and_monitoring_semantics"
    return "domestic", "title_and_monitoring_semantics"


def _has_explicit_foreign_event_location(text: str) -> bool:
    """Detect a foreign place as the event location, not just a mention."""
    places = "|".join(re.escape(term) for term in INTERNATIONAL_LOCATION_TERMS)
    return bool(re.search(
        rf"(?:在|于|位于|将在|将于|赴|前往|举办于)\s*(?:{places})",
        text,
        re.IGNORECASE,
    ))


def infer_editorial_scope(group: list[dict], scopes: list[str], scope_hints: list[str]) -> str:
    """Resolve daily scope from event semantics, never from publisher nationality."""
    text = " ".join(
        str(row.get(key) or "")
        for row in group
        for key in ("title", "summary", "body", "notes", "entity", "institution", "location")
    )
    foreign_location = any(term in text for term in INTERNATIONAL_LOCATION_TERMS)
    country_pair = bool(re.search(r"中(?!国)[\u4e00-\u9fff]{1,4}(?:联合|合作|交流|考古|展览|博物馆|文物|遗产)", text))
    cross_border = any(term in text for term in DIPLOMATIC_CONTEXT_TERMS + ("中外", "联合考古", "跨国")) or country_pair
    wenbo_subject = any(term in text for term in ("博物馆", "博物院", "考古", "文物", "遗产", "展览", "文化"))
    explicit_foreign_location = _has_explicit_foreign_event_location(text)
    if (explicit_foreign_location and wenbo_subject) or (foreign_location and cross_border) or (cross_border and wenbo_subject):
        return "international"
    if "国际" in text and any(term in text for term in ("博物馆", "考古", "文物", "遗产", "展览", "文化")):
        return "international"
    # Keep an explicitly international query family useful for genuinely
    # foreign-language/foreign-location events, while a China-only event
    # remains domestic even when a foreign publisher reported it.
    if scopes.count("international") > len(scopes) / 2 and not re.search(r"(?:中国|china|chinese)", text, re.I):
        return "international"
    if "international" in scope_hints and foreign_location:
        return "international"
    return "domestic"


def fixed_panel_radar_records(required_date: date, payload: dict, monitoring_path: Path | None = None, observation_cutoff: date | None = None) -> tuple[list[dict], dict]:
    """Read one publication day, including evidenced later operational arrivals."""
    path = monitoring_path or (MONITORING_DIR / f"{required_date.isoformat()}.json")
    items = payload.get("items") if isinstance(payload, dict) else []
    seeds = []
    seen_ids = set()
    if not isinstance(items, list):
        items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("date") != required_date.isoformat() or item.get("runType") == "replay" or payload.get("runType") == "replay":
            continue
        origin = item.get("origin")
        if origin != "fixed-panel-monitoring":
            # An operational overlap scan may preserve the original archive
            # identity while recording a real later observation. Don't lose
            # that evidence merely because its origin wasn't renamed.
            observed = str(item.get("observedAt") or "")
            observation_day = str(item.get("observationDate") or "")
            try:
                observed_time = datetime.fromisoformat(observed)
                valid_observation = bool(observed_time.tzinfo) and date.fromisoformat(observation_day) == observed_time.date()
            except ValueError:
                valid_observation = False
            if (not valid_observation or origin != "archive-backfill" or not observation_day
                    or observed[:10] != observation_day
                    or not (required_date.isoformat() < observation_day <= (observation_cutoff or required_date).isoformat())):
                continue
        record_id = str(item.get("recordId") or "").strip()
        if not record_id or record_id in seen_ids:
            continue
        sources = item.get("sources") or []
        source = next((row for row in sources if isinstance(row, dict) and row.get("url")), {})
        original_url = source.get("url", "")
        if not original_url:
            continue
        daily_scope, scope_method = _radar_daily_scope(item)
        themes = [str(value) for value in (item.get("themes") or []) if value]
        tags = [str(value) for value in (item.get("tags") or []) if value]
        seeds.append({
            "title": item.get("title", ""),
            "publishedDate": required_date.isoformat(),
            "url": original_url,
            "discoveredVia": "fixed-panel-radar",
            "discoverySourceType": "fixed_panel_radar",
            "discoverySource": f'{source.get("name") or "固定六源"}固定源监测',
            "sourceDomain": (urlsplit(original_url).hostname or "").lower(),
            "sourcePublisherUrl": original_url,
            "scope": daily_scope,
            "dailyScopeHint": daily_scope,
            "dailyScopeHintMethod": scope_method,
            "monitoringRecordId": record_id,
            "monitoringOrigin": origin,
            "observedAt": item.get("observedAt"),
            "observationDate": item.get("observationDate"),
            "monitoringPath": path.relative_to(ROOT).as_posix() if path.is_absolute() else str(path).replace("\\", "/"),
            "originalSourceUrl": original_url,
            "monitoringScope": item.get("scope"),
            "monitoringLocationTier": item.get("locationTier"),
            "monitoringPrimaryProvince": item.get("primaryProvince"),
            "notes": "固定源语义标签：" + "、".join(dict.fromkeys(themes + tags)),
        })
        seen_ids.add(record_id)
    audit = {
        "status": "scan_success_with_update" if seeds else "scan_success_no_update",
        "runType": payload.get("runType") if isinstance(payload, dict) else None,
        "monitoringPath": path.relative_to(ROOT).as_posix() if path.is_absolute() else str(path).replace("\\", "/"),
        "targetDate": required_date.isoformat(),
        "seedCount": len(seeds),
        "seedRecordIds": [row["monitoringRecordId"] for row in seeds],
        "seeds": [
            {key: row.get(key) for key in ("monitoringRecordId", "title", "originalSourceUrl", "dailyScopeHint")}
            for row in seeds
        ],
    }
    return seeds, audit


def load_fixed_panel_radar(required_date: date) -> tuple[list[dict], dict]:
    """Load the full publication window even if today's scan is absent."""
    records, days = [], []
    for offset in range(7):
        day = required_date - timedelta(days=offset)
        path = MONITORING_DIR / f"{day.isoformat()}.json"
        present = path.exists()
        payload = load_json(path, {})
        extra, detail = fixed_panel_radar_records(day, payload, path, required_date)
        records.extend(extra)
        days.append({'date': day.isoformat(), 'available': present,
                     'seedCount': len(extra), 'runType': payload.get('runType')})
    audit = {
        'status': 'scan_success_with_update' if records else ('scan_success_no_update' if all(d['available'] for d in days) else 'not_available'),
        'targetDate': required_date.isoformat(),
        'monitoringPath': (MONITORING_DIR / f"{required_date.isoformat()}.json").relative_to(ROOT).as_posix(),
        'runType': days[0]['runType'],
        'todayAvailable': days[0]['available'],
        'days': days,
        'seedCount': len(records),
        'seedRecordIds': [r['monitoringRecordId'] for r in records],
        'publicationWindowStart': (required_date - timedelta(days=6)).isoformat(),
        'seeds': [{k: r.get(k) for k in ('monitoringRecordId', 'title', 'originalSourceUrl', 'publishedDate', 'monitoringOrigin', 'observedAt')} for r in records],
    }
    return records, audit


def aggregate_event_candidates(records: list[dict]) -> list[dict]:
    """Collapse current-window reports into event candidates before scoring."""
    groups: list[list[dict]] = []
    group_index: dict[tuple[str, str], dict[int, None]] = {}
    for row in records:
        if row.get("duplicateStatus") == "historical_duplicate":
            continue
        possible_groups = _indexed_group_candidates(row, groups, group_index)
        for group in possible_groups:
            relation = event_report_relation(row, group[0])
            if relation:
                group.append(row)
                break
        else:
            groups.append([row])
            for key in _dedup_relation_keys(row):
                group_index.setdefault(key, {})[len(groups) - 1] = None
    # A report may have been marked historical because it matched an older
    # daily item, while another report for the same event is also present in
    # this replay window. Keep that report only when it matches a current
    # event group; history-only repeats stay out of the candidate pool.
    for row in records:
        if row.get("duplicateStatus") != "historical_duplicate":
            continue
        for group in _indexed_group_candidates(row, groups, group_index):
            if event_report_relation(row, group[0]):
                group.append(row)
                break
    events = []
    used_event_ids = set()
    for group in groups:
        # A group made entirely of already-published/same-day duplicate
        # reports has no new editorial event.  Do not let a second URL keep a
        # historical item alive merely because it was found by another scan.
        if group and all(row.get("duplicateStatus") in {"same_day_duplicate", "historical_duplicate"} for row in group):
            continue
        # Prefer a directly classified A/B URL as representative; otherwise use
        # the most informative title while preserving all discovery reports.
        ranked = sorted(
            group,
            key=lambda row: (
                1 if row.get("newDevelopment") is True else 0,
                1 if source_info(row.get("url", "")).get("tier") in {"A", "B"} else 0,
                row.get("publishedDate") or "",
                len(clean_discovery_title(row.get("title", ""))),
            ),
            reverse=True,
        )
        representative = ranked[0]
        title = clean_discovery_title(representative.get("title", ""))
        dates = [row.get("publishedDate") for row in group if row.get("publishedDate")]
        scopes = [row.get("scope", "domestic") for row in group]
        scope_hints = [row.get("dailyScopeHint") for row in group if row.get("dailyScopeHint")]
        source_domains = sorted({row.get("sourceDomain") for row in group if row.get("sourceDomain")})
        query_families = sorted({row.get("queryFamily") for row in group if row.get("queryFamily")})
        publisher_domain_set = set()
        for row in group:
            publisher_domain_set.update(publisher_domains(row))
        context_parts = []
        for row in group:
            for key in ("summary", "body", "notes"):
                value = str(row.get(key) or "").strip()
                if value and value not in context_parts:
                    context_parts.append(value)
        event_id = event_id_for(group)
        if event_id in used_event_ids:
            # Identity terms can legitimately collide for separate reports
            # such as generic "政策解读" pages. Keep the semantic base ID,
            # but make the collision deterministic from this group's URLs.
            signature = "|".join(sorted(canonical_url(row.get("url") or "") for row in group))
            suffix = hashlib.sha1(signature.encode("utf-8")).hexdigest()[:8]
            event_id = f"{event_id}-{suffix}"
            counter = 2
            while event_id in used_event_ids:
                event_id = f"{event_id_for(group)}-{suffix}-{counter}"
                counter += 1
        used_event_ids.add(event_id)
        event = {
            "eventId": event_id,
            "title": title,
            "representativeTitle": title,
            "url": representative.get("url", ""),
            "publishedDate": representative.get("publishedDate", ""),
            "firstReportedDate": min(dates) if dates else "",
            "latestReportedDate": max(dates) if dates else "",
            # A radar report may carry an explicitly recomputed editorial
            # scope hint.  It is not the monitoring map scope and takes
            # precedence only for that event; ordinary reports retain the
            # existing majority rule.
            "scope": infer_editorial_scope(group, scopes, scope_hints),
            "newDevelopment": any(row.get("newDevelopment") is True for row in group),
            "discoveryReports": [compact_discovery_report(row) for row in group],
            "reportCount": len(group),
            "sourceDomains": source_domains,
            "publisherDomains": sorted(publisher_domain_set),
            "queryFamilies": query_families,
        }
        for key in ("contentItemId", "isDigestItem", "sourceDocumentTitle", "publicationDateBasis", "eventDate", "eventDateStatus", "sourceRegionLabel"):
            if key in representative:
                event[key] = representative[key]
        if context_parts:
            event["notes"] = " ".join(context_parts)
        events.append(event)
        for row in group:
            row["eventId"] = event["eventId"]
    return events


def evidence_upgrade_queries(event: dict) -> list[str]:
    """Build bounded, event-specific searches without using source tier as rank."""
    title = clean_discovery_title(event.get("representativeTitle") or event.get("title", ""))
    terms = [
        term for term in meaningful_terms(title)
        if len(term) >= 3
        and term not in EVIDENCE_CONTEXT_TERMS
        and term not in GENERIC_EVENT_WORDS
        and not EVIDENCE_CONTEXT_PATTERNS.search(term)
        and not re.fullmatch(r"\d+", term)
        and not re.search(r"\d", term)
    ]
    # Prefer named Chinese phrases and keep the anchor small.  Metrics and
    # event verbs make source searches noisy without improving identity
    # matching; parse_rss still applies the requested date window.
    cjk_terms = sorted((term for term in terms if re.search(r"[\u4e00-\u9fff]", term)), key=lambda term: (-len(term), term))
    latin_terms = sorted((term for term in terms if re.fullmatch(r"[a-z][a-z0-9-]{3,}", term)), key=lambda term: (-len(term), term))
    anchor_terms = cjk_terms[:1] if cjk_terms else latin_terms[:3]
    anchor_query = " ".join(anchor_terms)
    suffix = " 官方原文" if event.get("scope") != "international" else " official source"
    queries = [title + suffix]
    if anchor_query and anchor_query not in title:
        queries.append(anchor_query + suffix)
    elif anchor_query:
        queries.append(anchor_query)
    domains = set(event.get("publisherDomains", []))
    for report in event.get("discoveryReports", []):
        domains.update(publisher_domains(report))
    for domain in domains | {
        value for value in event.get("sourceDomains", [])
        if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", str(value or "").lower())
    }:
        if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", str(domain or "").lower()) and domain not in {"news.google.com", "bing.com"}:
            queries.append(f"site:{domain} {anchor_query or title}")
            # A named event plus one concrete fact is often indexed more
            # reliably than the title alone.  Keep this generic: derive the
            # qualifier from the event title instead of baking in a headline.
            qualifiers = re.findall(r"\d+(?:\.\d+)?(?:万|亿|人次|件|种|个月|亿元|万元)", title)
            if anchor_query and qualifiers:
                queries.append(f"site:{domain} {anchor_query} {qualifiers[0]}")
    return list(dict.fromkeys(query for query in queries if query.strip()))


def publisher_search_endpoint(report: dict) -> tuple[str, str] | None:
    """Return a publisher's own search endpoint when it is publicly known.

    Search-engine RSS is useful for recall but often exposes only an opaque
    redirect.  A small, explicit adapter for a publisher's public search
    endpoint lets the resolver retrieve the publisher URL without promoting
    that publisher's whole domain or treating the RSS wrapper as evidence.
    The adapter is keyed by publisher host, never by a headline.
    """
    publisher_url = report.get("sourcePublisherUrl") or ""
    host = (urlsplit(publisher_url).hostname or "").lower()
    if not host and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", str(report.get("sourceDomain") or "").lower()):
        host = str(report["sourceDomain"]).lower()
    if host_matches(host, "chinanews.com.cn") or host_matches(host, "chinanews.com"):
        return "https://sou.chinanews.com.cn/search.do", host
    return None


def publisher_search_anchor(event: dict) -> str:
    """Build a small publisher-search anchor from the event, not a headline rule."""
    title = clean_discovery_title(event.get("representativeTitle") or event.get("title", ""))
    terms = [
        term for term in meaningful_terms(title)
        if term not in EVIDENCE_CONTEXT_TERMS
        and term not in GENERIC_EVENT_WORDS
        and len(term) >= 3
    ]
    named = event_named_entity(title)
    if named:
        return named
    cjk = sorted((term for term in terms if re.search(r"[\u4e00-\u9fff]", term)), key=lambda term: (-len(term), term))
    if cjk:
        return " ".join(cjk[:2])
    latin_in_title = [
        token.casefold() for token in re.findall(r"\b[a-z][a-z0-9'-]{3,}\b", title, flags=re.I)
        if token.casefold() in terms
    ]
    latin = list(dict.fromkeys(latin_in_title))
    proper = [
        token.casefold() for token in re.findall(r"\b[A-Z][a-z0-9'-]{3,}\b", title)
        if token.casefold() in latin
    ]
    # A headline often starts with a prominent political actor and ends with
    # the institution actually being searched.  Prefer the later proper-noun
    # anchors while retaining a generic fallback for headlines without a
    # recognizable institution.  This is deliberately lexical and applies to
    # every trusted publisher, not to one person or one museum.
    entity_proper = proper[1:] if len(proper) > 1 else proper
    signal = [term for term in latin if term in PUBLISHER_SEARCH_SIGNAL_TERMS]
    selected = []
    for term in entity_proper + signal + latin:
        if term not in selected:
            selected.append(term)
        if len(selected) >= 4:
            break
    return " ".join(selected) or title


def publisher_search_queries(event: dict, host: str) -> list[str]:
    """Build at most three bounded, entity-first publisher lookup queries."""
    anchor = publisher_search_anchor(event)
    tokens = [token for token in anchor.split() if token]
    if not tokens:
        return []
    entity = tokens[0]
    supporting = tokens[1:]
    variants = []
    if supporting:
        variants.extend(f"site:{host} {entity} {token}" for token in supporting[:2])
    if len(supporting) >= 2:
        # Bing News sometimes ignores ``site:`` and returns a popular article
        # from the same host.  A bounded publisher-name fallback lets its own
        # source metadata identify the publisher while the URL host check and
        # event screen remain mandatory.
        publisher_hint = host.split(".")[0]
        variants.append(f"{entity} {' '.join(supporting[:2])} {publisher_hint}")
    if not variants:
        variants.append(f"site:{host} {entity}")
    return list(dict.fromkeys(variants))[:3]


def normalize_trusted_publisher_headline(title: str, publisher: str = "") -> str:
    """Remove only an identified publisher suffix from a wrapper headline.

    A final hyphen is not, by itself, a safe delimiter: hyphens are common in
    real headlines.  The suffix is removed only when it starts with the
    trusted publisher display name (including a longer display-name suffix).
    """
    value = unescape(str(title or "")).replace("\u00a0", " ").strip()
    display = " ".join(str(publisher or "").split()).strip()
    labels = []
    if display:
        labels.append(display)
        labels.extend(part.strip() for part in re.split(r"\s+[-|｜]\s+", display) if part.strip())
    for label in sorted(set(labels), key=len, reverse=True):
        suffix = re.compile(
            rf"\s*(?:-|—|–|_|[|｜])\s*{re.escape(label)}(?:\s*(?:-|—|–|_|[|｜]).*)?$",
            re.I,
        )
        value = suffix.sub("", value).strip()
    return value


def trusted_headline_navigation_queries(headline: str, host: str) -> list[str]:
    """Build at most two bounded publisher lookups from a trusted headline."""
    normalized = normalize_trusted_publisher_headline(headline)
    if not normalized or not host:
        return []
    # Keep the full headline as the strongest navigation clue.  The shorter
    # phrase is only a bounded fallback for engines that ignore long quoted
    # strings; it is derived from the headline and is never a discovery query.
    queries = [f'site:{host} "{normalized}"']
    tokens = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]{2,}", normalized)
    stop = {
        "the", "a", "an", "and", "or", "to", "of", "for", "in", "on", "as", "at",
        "with", "from", "by", "is", "are", "was", "were", "this", "that", "how",
    }
    meaningful = [token for token in tokens if token.casefold() not in stop]
    if len(meaningful) >= 3:
        phrase = " ".join(meaningful[:6])
        short = f'site:{host} "{phrase}"'
        if short not in queries:
            queries.append(short)
    return queries[:2]


def _publisher_event_screen(event: dict, result: dict) -> dict:
    """Screen a publisher result before article retrieval.

    Search transport success is not evidence and same-domain relevance is not
    enough.  Require the event's concrete anchors/action relationship before
    allowing a direct URL to reach ``resolve_evidence_attempt``.
    """
    details = event_match_details(event, result, result.get("snippet", ""))
    if details.get("matched"):
        return details
    if alternate_evidence_match_hint(event, result):
        details = dict(details)
        details["retrievalHint"] = True
        details["matched"] = True
        details.setdefault("reasons", []).append("bounded_retrieval_hint")
        return details
    details = dict(details)
    details["matched"] = False
    return details


def _execute_bing_web_publisher_query(family: dict, backend: dict, query: str, start: date, end: date) -> tuple[list[dict], dict]:
    """Run the existing Bing Web HTML path for a publisher recovery query."""
    actual = actual_query(query, start, end)
    audit = {
        "queryFamily": family["id"],
        "scope": family["scope"],
        "backend": "publisher-search-bing-web",
        "actualQuery": actual,
        "executedAt": now_cn(),
        "success": False,
        "failure": None,
        "returnedResultCount": 0,
        "acceptedRawCount": 0,
        "dateFilterApplied": True,
        "provider": "bing-web-html",
    }
    try:
        request = Request(web_search_url(backend, actual), headers={
            "User-Agent": SEARCH_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*",
        })
        with SEARCH_OPENER.open(request, timeout=8) as response:
            payload = response.read()
        audit["httpStatus"] = getattr(response, "status", None)
        audit["contentType"] = response.headers.get("Content-Type")
        audit["responseBytes"] = len(payload)
        audit["finalUrl"] = response.geturl()
        found, returned, undated = parse_bing_html(
            payload.decode("utf-8", errors="replace"), family=family, backend=backend,
            query=actual, start=start, end=end, allow_undated=True,
        )
        audit["success"] = True
        audit["returnedResultCount"] = returned
        audit["acceptedRawCount"] = len(found)
        audit["undatedResultCount"] = undated
        return found, audit
    except Exception as exc:
        audit["failure"] = f"{type(exc).__name__}: {exc}"
        message = str(exc).lower()
        audit["failureType"] = "network_timeout" if "timed out" in message or "timeout" in message else "request_or_parse_error"
        return [], audit


def native_index_endpoints_for_publisher(publisher_identity: str) -> list[dict]:
    """Return only explicitly verified public navigation endpoints."""
    canonical = canonical_publisher_domain(publisher_identity)
    return [dict(endpoint) for endpoint in PUBLISHER_NATIVE_INDEXES.get(canonical, ())]


@lru_cache(maxsize=64)
def _native_index_robots_policy(host: str) -> dict:
    """Fetch one publisher robots file and evaluate this bot's access."""
    host = (host or "").lower().rstrip(".")
    robots_url = f"https://{host}/robots.txt"
    policy = {
        "robotsChecked": False,
        "robotsUrl": robots_url,
        "robotsHttpStatus": None,
        "robotsContentType": None,
        "robotsResponseBytes": 0,
        "robotsAllowed": False,
        "robotsError": None,
    }
    try:
        request = Request(robots_url, headers={
            "User-Agent": SEARCH_USER_AGENT,
            "Accept": "text/plain,text/*;q=0.9,*/*;q=0.1",
        })
        with SEARCH_OPENER.open(request, timeout=8) as response:
            payload = response.read()
        policy["robotsChecked"] = True
        policy["robotsHttpStatus"] = getattr(response, "status", None)
        policy["robotsContentType"] = response.headers.get("Content-Type")
        policy["robotsResponseBytes"] = len(payload)
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(payload.decode("utf-8", errors="replace").splitlines())
        policy["robotsParserSitemaps"] = list(parser.site_maps() or [])
        policy["robotsAllowed"] = True
        policy["_parser"] = parser
    except Exception as exc:
        policy["robotsError"] = f"{type(exc).__name__}: {exc}"
    return policy


def _native_index_allowed(endpoint_url: str) -> dict:
    """Evaluate a native endpoint without using disallowed site search."""
    host = (urlsplit(endpoint_url).hostname or "").lower()
    policy = _native_index_robots_policy(host)
    result = {key: value for key, value in policy.items() if key != "_parser"}
    parser = policy.get("_parser")
    if parser is not None:
        result["robotsAllowed"] = bool(parser.can_fetch(SEARCH_USER_AGENT, endpoint_url))
    return result


def _xml_local_name(tag: str) -> str:
    return str(tag or "").rsplit("}", 1)[-1].lower()


def _xml_text(node, names: tuple[str, ...], *, descendant: bool = False) -> str:
    nodes = node.iter() if descendant else list(node)
    for child in nodes:
        if child is node:
            continue
        if _xml_local_name(child.tag) in names:
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return ""


def parse_native_index_entries(xml_text: str, *, endpoint: dict, start: date, end: date) -> tuple[list[dict], int, int]:
    """Parse sitemap/news-sitemap/RSS entries as navigation records only."""
    root = ElementTree.fromstring(xml_text)
    nodes = []
    for node in root.iter():
        local = _xml_local_name(node.tag)
        if local in {"url", "item", "entry"} and _xml_text(node, ("loc", "link"), descendant=False):
            nodes.append(node)
    entries = []
    undated = 0
    for node in nodes:
        url = _xml_text(node, ("loc",), descendant=False)
        if not url:
            link_nodes = [child for child in node if _xml_local_name(child.tag) == "link"]
            for link in link_nodes:
                url = str(link.attrib.get("href") or "").strip() or "".join(link.itertext()).strip()
                if url:
                    break
        title = _xml_text(node, ("title",), descendant=True)
        published_value = _xml_text(
            node,
            ("publication_date", "pubdate", "published", "updated", "date", "lastmod"),
            descendant=False,
        )
        published = parse_feed_date(published_value) or parse_date(published_value) if published_value else None
        if not published:
            undated += 1
            continue
        if not (start <= published <= end):
            continue
        entries.append({
            "title": unescape(title),
            "publishedDate": published.isoformat(),
            "url": url,
            "nativeIndexType": endpoint.get("type", "native"),
            "nativeIndexUrl": endpoint.get("url", ""),
        })
    return entries, len(nodes), undated


def _native_headline_specific_terms(headline: str) -> set[str]:
    """Extract non-generic proper/named anchors for native-index screening."""
    value = clean_discovery_title(headline)
    proper = [token.casefold() for token in re.findall(r"\b[A-Z][A-Za-z0-9'-]{3,}\b", value)]
    stop = {
        "administration", "federal", "government", "support", "agency", "agencies",
        "president", "presidential", "official", "officials", "national", "state",
    }
    filtered = [token for token in proper if token not in stop]
    # A leading person/actor is often the highest-frequency term in a news
    # headline.  Prefer the later named institution/object when the headline
    # exposes more than one proper-noun anchor, without naming any person or
    # publisher in the rule.
    terms = set(filtered[1:] if len(filtered) > 1 else filtered)
    named = event_named_entity(value)
    if named:
        terms.add(named.casefold())
    return terms


def native_index_event_match(event: dict, trusted_headline: str, candidate: dict) -> dict:
    """Require headline/entity continuity before accepting an index entry."""
    expected = clean_discovery_title(trusted_headline)
    actual = clean_discovery_title(candidate.get("title", ""))
    expected_terms = event_match_terms(expected)
    actual_terms = event_match_terms(actual)
    shared = expected_terms & actual_terms
    ratio = len(shared) / max(1, min(len(expected_terms), len(actual_terms)))
    specific_terms = _native_headline_specific_terms(expected)
    candidate_text = actual.casefold()
    specific_present = bool(specific_terms and any(term in candidate_text for term in specific_terms))
    exact = bool(normalized_event_title(expected) and normalized_event_title(expected) == normalized_event_title(actual))
    event_details = _publisher_event_screen(event, candidate)
    matched = bool(
        exact
        or (specific_present and len(shared) >= 2 and ratio >= 0.45)
        or (specific_present and event_details.get("matched") and event_details.get("actionOverlap"))
    )
    return {
        "matched": matched,
        "exactHeadline": exact,
        "sharedTerms": sorted(shared),
        "specificTerms": sorted(specific_terms),
        "specificAnchorPresent": specific_present,
        "headlineRatio": round(ratio, 3),
        "eventMatch": event_details,
    }


def native_publisher_index_results(
    event: dict,
    report: dict,
    publisher_identity: str,
    normalized_headline: str,
    start: date,
    end: date,
) -> tuple[list[dict], dict]:
    """Find direct publisher URLs through a verified native index only."""
    family = {"id": "evidence-upgrade", "scope": event.get("scope", "domestic")}
    audit = {
        "publisher": report.get("publisher") or report.get("sourceDomain") or publisher_identity,
        "publisherCanonicalDomain": publisher_identity,
        "robotsChecked": False,
        "endpoints": [],
        "entriesParsed": 0,
        "entriesInWindow": 0,
        "matchingCandidates": 0,
        "directUrls": [],
        "directFetchAttempts": 0,
        "directFetchTransportSuccesses": 0,
        "bodyExtracted": 0,
        "semanticMatches": 0,
        "evidenceQualified": 0,
        "outcome": "not_configured",
    }
    endpoints = native_index_endpoints_for_publisher(publisher_identity)
    rows = []
    seen_urls = set()
    for endpoint in endpoints:
        endpoint_audit = {
            "type": endpoint.get("type"),
            "url": endpoint.get("url"),
            "parser": endpoint.get("parser"),
            "allowedForAutomatedNavigation": bool(endpoint.get("allowedForAutomatedNavigation")),
            "robotsAllowed": False,
            "httpStatus": None,
            "contentType": None,
            "responseBytes": 0,
            "entriesParsed": 0,
            "entriesInWindow": 0,
            "matchingCandidates": 0,
            "directUrls": [],
            "fetchResult": "not_attempted",
        }
        if not endpoint_audit["allowedForAutomatedNavigation"]:
            endpoint_audit["fetchResult"] = "metadata_disallowed"
            audit["endpoints"].append(endpoint_audit)
            continue
        robots = _native_index_allowed(endpoint["url"])
        audit["robotsChecked"] = audit["robotsChecked"] or bool(robots.get("robotsChecked"))
        endpoint_audit.update({
            "robotsChecked": robots.get("robotsChecked", False),
            "robotsAllowed": robots.get("robotsAllowed", False),
            "robotsUrl": robots.get("robotsUrl"),
            "robotsHttpStatus": robots.get("robotsHttpStatus"),
            "robotsContentType": robots.get("robotsContentType"),
            "robotsResponseBytes": robots.get("robotsResponseBytes", 0),
        })
        if not robots.get("robotsAllowed"):
            endpoint_audit["fetchResult"] = "robots_disallowed_or_unavailable"
            audit["endpoints"].append(endpoint_audit)
            continue
        try:
            request = Request(endpoint["url"], headers={
                "User-Agent": SEARCH_USER_AGENT,
                "Accept": "application/xml,text/xml,application/rss+xml,text/html,*/*",
            })
            with SEARCH_OPENER.open(request, timeout=8) as response:
                payload = response.read()
            endpoint_audit["httpStatus"] = getattr(response, "status", None)
            endpoint_audit["contentType"] = response.headers.get("Content-Type")
            endpoint_audit["responseBytes"] = len(payload)
            entries, parsed_count, undated = parse_native_index_entries(
                payload.decode("utf-8", errors="replace"), endpoint=endpoint, start=start, end=end
            )
            endpoint_audit["entriesParsed"] = parsed_count
            endpoint_audit["entriesInWindow"] = len(entries)
            endpoint_audit["undatedEntries"] = undated
            endpoint_audit["fetchResult"] = "parsed"
            audit["entriesParsed"] += parsed_count
            audit["entriesInWindow"] += len(entries)
            for entry in entries:
                entry_host = canonical_publisher_domain(urlsplit(entry.get("url", "")).hostname or "")
                if not entry_host or not host_matches(entry_host, publisher_identity):
                    continue
                native_match = native_index_event_match(event, normalized_headline, entry)
                if not native_match.get("matched"):
                    continue
                endpoint_audit["matchingCandidates"] += 1
                audit["matchingCandidates"] += 1
                direct_url = canonical_url(entry["url"])
                if not direct_url or direct_url in seen_urls:
                    continue
                seen_urls.add(direct_url)
                row = dict(entry)
                row.update({
                    "sourceDomain": publisher_identity,
                    "sourcePublisherUrl": f"https://{publisher_identity}",
                    "sourceRelationship": "publisher_native_index",
                    "discoveredVia": "publisher-native-index",
                    "discoverySourceType": "evidence_upgrade",
                    "recoveryStage": "native_index",
                })
                rows.append(row)
                endpoint_audit["directUrls"].append(direct_url)
                audit["directUrls"].append(direct_url)
        except Exception as exc:
            endpoint_audit["fetchResult"] = "fetch_failed"
            endpoint_audit["failure"] = f"{type(exc).__name__}: {exc}"
        audit["endpoints"].append(endpoint_audit)
        if rows:
            break
    audit["outcome"] = (
        "direct_candidate_found" if rows else
        "no_matching_native_entry" if endpoints else
        "not_configured"
    )
    return rows, audit


def generic_publisher_search_results(event: dict, report: dict, start: date, end: date) -> tuple[list[dict], dict | None]:
    """Use bounded publisher lookups and reject same-domain unrelated stories."""
    domains = publisher_domains(report)
    if not domains:
        return [], None
    publisher_identity = domains[0]
    if not any(host_matches(publisher_identity, domain) for domain in WIRE_PUBLISHER_DOMAINS):
        return [], None
    bing = next((backend for backend in QUERY_BACKENDS if backend["id"] == "bing-news-rss"), None)
    if not bing:
        return [], None
    family = {"id": "evidence-upgrade", "scope": event.get("scope", "domestic")}
    recovery_hosts = [
        host for host in publisher_recovery_hosts_for_record(report)
        if any(host_matches(canonical_publisher_domain(host), domain) for domain in WIRE_PUBLISHER_DOMAINS)
    ]
    if not recovery_hosts:
        recovery_hosts = [publisher_identity]
    audits = []
    direct = []
    direct_seen = set()
    raw_results = 0
    rejected = 0
    screening = []
    publisher_display = (
        report.get("publisher")
        or report.get("sourceDomain")
        or report.get("publisherName")
        or publisher_identity
    )
    original_wrapper_title = str(report.get("title") or report.get("headline") or "")
    normalized_headline = normalize_trusted_publisher_headline(original_wrapper_title, publisher_display)
    headline_recovery = {
        "wrappersEligible": 0,
        "originalWrapperTitle": original_wrapper_title,
        "normalizedPublisherHeadline": normalized_headline,
        "normalizedHeadlines": [normalized_headline] if normalized_headline else [],
        "headlineQueriesAttempted": 0,
        "headlineNavigationQueries": [],
        "recoveryHostsTested": [],
        "searchResultsReturned": 0,
        "headlineCandidateMatches": 0,
        "directUrlsFound": [],
        "directFetchAttempts": 0,
        "directFetchSuccess": 0,
        "directFetchTransportSuccesses": 0,
        "bodyExtracted": 0,
        "semanticMatches": 0,
        "evidenceQualified": 0,
        "outcome": "not_eligible",
    }
    native_recovery = {
        "publisher": publisher_display,
        "publisherCanonicalDomain": publisher_identity,
        "robotsChecked": False,
        "endpoints": [],
        "entriesParsed": 0,
        "entriesInWindow": 0,
        "matchingCandidates": 0,
        "directUrls": [],
        "directFetchAttempts": 0,
        "directFetchTransportSuccesses": 0,
        "bodyExtracted": 0,
        "semanticMatches": 0,
        "evidenceQualified": 0,
        "outcome": "not_attempted",
    }

    def consider(found: list[dict], query_audit: dict, searched_host: str, recovery_stage: str = "event_derived") -> None:
        nonlocal rejected
        for result in found:
            transport = result.get("url", "")
            resolved, changed = unwrap_redirect_url(transport)
            resolved_host = canonical_publisher_domain(urlsplit(resolved).hostname or "")
            if not resolved_host or not host_matches(resolved_host, publisher_identity):
                continue
            row = dict(result)
            row["url"] = resolved
            row["sourceDomain"] = publisher_identity
            row["sourcePublisherUrl"] = f"https://{publisher_identity}"
            row["sourceRelationship"] = (
                "publisher_native_index" if recovery_stage == "native_index" else "publisher_recovery"
            )
            if changed:
                row["transportUrl"] = transport
            row["discoveredVia"] = (
                "publisher-native-index" if recovery_stage == "native_index" else "publisher-domain-search"
            )
            row["discoverySourceType"] = "evidence_upgrade"
            row["recoveryStage"] = recovery_stage
            match = _publisher_event_screen(event, row)
            screening.append({
                "query": query_audit.get("actualQuery", ""),
                "title": row.get("title", ""),
                "url": row.get("url", ""),
                "matched": bool(match.get("matched")),
                "score": match.get("score", 0),
                "reasons": match.get("reasons", []),
                "searchedHost": searched_host,
                "recoveryStage": recovery_stage,
            })
            if not match.get("matched"):
                rejected += 1
                continue
            key = canonical_url(row.get("url", ""))
            if key and key not in direct_seen:
                direct_seen.add(key)
                direct.append(row)
                if recovery_stage == "headline_navigation":
                    headline_recovery["headlineCandidateMatches"] += 1
                    headline_recovery["directUrlsFound"].append(row.get("url", ""))

    # A trusted wrapper already carries a publisher-verified navigational
    # clue.  Use it before the broader event-derived variants, but only when
    # the wrapper headline itself passes the existing retrieval screen.
    wrapper_url = str(report.get("url") or "")
    headline_screen = _publisher_event_screen(event, {
        "title": normalized_headline,
        "sourceDomain": publisher_identity,
    }) if normalized_headline else {"matched": False}
    headline_eligible = bool(
        is_search_wrapper_url(wrapper_url)
        and normalized_headline
        and headline_screen.get("matched")
    )
    if headline_eligible:
        headline_recovery["wrappersEligible"] = 1
        headline_recovery["recoveryHostsTested"] = list(recovery_hosts)
        for searched_host in recovery_hosts:
            for variant in trusted_headline_navigation_queries(normalized_headline, searched_host):
                headline_recovery["headlineQueriesAttempted"] += 1
                headline_recovery["headlineNavigationQueries"].append(variant)
                found, audit_row = _execute_one_query(family, bing, variant, start, end)
                audit_row = dict(audit_row or {})
                audit_row["backend"] = "publisher-search-bing-rss"
                audit_row["publisherDomain"] = publisher_identity
                audit_row["searchedHost"] = searched_host
                audit_row["recoveryStage"] = "headline_navigation"
                audit_row["transportSuccess"] = bool(audit_row.get("success"))
                audits.append(audit_row)
                result_count = int(audit_row.get("returnedResultCount") or len(found))
                raw_results += result_count
                headline_recovery["searchResultsReturned"] += result_count
                consider(found, audit_row, searched_host, "headline_navigation")
                if direct:
                    headline_recovery["outcome"] = "headline_navigation_success"
                    break
                # Keep the existing public Bing Web fallback as part of the
                # same bounded headline-navigation attempt.
                web_found, web_audit = _execute_bing_web_publisher_query(
                    family, bing, variant, start, end)
                web_audit["publisherDomain"] = publisher_identity
                web_audit["searchedHost"] = searched_host
                web_audit["recoveryStage"] = "headline_navigation"
                web_audit["transportSuccess"] = bool(web_audit.get("success"))
                audits.append(web_audit)
                web_result_count = int(web_audit.get("returnedResultCount") or len(web_found))
                raw_results += web_result_count
                headline_recovery["searchResultsReturned"] += web_result_count
                consider(web_found, web_audit, searched_host, "headline_navigation")
                if direct:
                    headline_recovery["outcome"] = "headline_navigation_success"
                    break
            if direct:
                break
        if not direct:
            headline_recovery["outcome"] = (
                "headline_navigation_event_mismatch"
                if headline_recovery["searchResultsReturned"]
                else "headline_navigation_no_result"
            )

    if not direct:
        for searched_host in recovery_hosts:
            for variant in publisher_search_queries(event, searched_host):
                found, audit_row = _execute_one_query(family, bing, variant, start, end)
                audit_row = dict(audit_row or {})
                audit_row["backend"] = "publisher-search-bing-rss"
                audit_row["publisherDomain"] = publisher_identity
                audit_row["searchedHost"] = searched_host
                audit_row["recoveryStage"] = "event_derived"
                audit_row["transportSuccess"] = bool(audit_row.get("success"))
                audits.append(audit_row)
                raw_results += int(audit_row.get("returnedResultCount") or len(found))
                consider(found, audit_row, searched_host, "event_derived")
                if direct:
                    break
                # A successful News RSS response can still contain popular
                # unrelated stories.  Use the existing ordinary Bing HTML
                # search once for this bounded variant before trying the next
                # variant.
                web_found, web_audit = _execute_bing_web_publisher_query(
                    family, bing, variant, start, end)
                web_audit["publisherDomain"] = publisher_identity
                web_audit["searchedHost"] = searched_host
                web_audit["recoveryStage"] = "event_derived"
                web_audit["transportSuccess"] = bool(web_audit.get("success"))
                audits.append(web_audit)
                raw_results += int(web_audit.get("returnedResultCount") or len(web_found))
                consider(web_found, web_audit, searched_host, "event_derived")
                if direct:
                    break
            if direct:
                break
    # Only a trusted wrapper with a screened headline may reach the explicit
    # native index registry.  This keeps publisher sitemaps/feed entries a
    # bounded navigation aid rather than a new broad discovery source.
    if not direct and headline_eligible:
        native_rows, native_recovery = native_publisher_index_results(
            event, report, publisher_identity, normalized_headline, start, end
        )
        native_query_audit = {
            "actualQuery": native_recovery.get("endpoints", [{}])[0].get("url", "")
            if native_recovery.get("endpoints") else "publisher-native-index",
            "success": bool(native_rows),
            "backend": "publisher-native-index",
            "publisherDomain": publisher_identity,
            "recoveryStage": "native_index",
        }
        consider(native_rows, native_query_audit, publisher_identity, "native_index")
        if direct:
            native_recovery["outcome"] = "direct_candidate_found"
    transport_success = any(row.get("transportSuccess") for row in audits)
    audit = {
        "queryFamily": "evidence-upgrade",
        "scope": event.get("scope", "domestic"),
        "backend": "publisher-search-bing",
        "publisherDomain": publisher_identity,
        "publisherCanonicalDomain": publisher_identity,
        "publisherRecoveryHosts": recovery_hosts,
        "hostsTested": sorted({row.get("searchedHost") for row in audits if row.get("searchedHost")}),
        "actualQuery": audits[0].get("actualQuery", "") if audits else "",
        "executedAt": now_cn(),
        "success": transport_success,
        "publisherSearchTransportSuccess": transport_success,
        "publisherEventCandidateFound": bool(direct),
        "publisherSearchResultsReturned": raw_results,
        "irrelevantPublisherResultsRejected": rejected,
        "directCandidateUrls": [row.get("url", "") for row in direct],
        "resolvedDirectCount": len(direct),
        "acceptedRawCount": len(direct),
        "queryVariants": audits,
        "resultScreening": screening,
        "trustedHeadlineRecovery": headline_recovery,
        "publisherNativeRecovery": native_recovery,
        "searchOutcome": (
            "direct_candidate_found" if direct else
            "results_but_event_mismatch" if raw_results else
            "no_search_results"
        ),
    }
    if not transport_success:
        audit["failure"] = "publisher search transport failed"
    return direct, audit


def publisher_search_results(event: dict, report: dict, start: date, end: date) -> tuple[list[dict], dict | None]:
    """Query a known publisher search page and return direct article URLs."""
    endpoint = publisher_search_endpoint(report)
    if not endpoint:
        return generic_publisher_search_results(event, report, start, end)
    search_url_base, host = endpoint
    title = clean_discovery_title(event.get("representativeTitle") or event.get("title", ""))
    query_terms = [
        term for term in meaningful_terms(title)
        if term not in EVIDENCE_CONTEXT_TERMS
        and term not in GENERIC_EVENT_WORDS
        and len(term) <= 24
    ]
    named_terms = [
        term for term in query_terms
        if any(term.endswith(suffix) for suffix in EVENT_ENTITY_SUFFIXES)
    ]
    remaining_terms = [term for term in query_terms if term not in named_terms]
    # Prefer two stable named anchors.  Adding every long headline fragment
    # makes publisher search brittle, especially for Chinese pages whose
    # search endpoint already performs its own tokenization.
    anchors = named_terms[:2] or remaining_terms[:2]
    query = " ".join(anchors) or title
    url = search_url_base + "?" + urlencode({"q": query})
    audit = {
        "queryFamily": "evidence-upgrade",
        "scope": event.get("scope", "domestic"),
        "backend": "publisher-search",
        "actualQuery": f"site:{host} {query}",
        "executedAt": now_cn(),
        "success": False,
        "failure": None,
        "returnedResultCount": 0,
        "acceptedRawCount": 0,
        "dateFilterApplied": True,
    }
    try:
        request = Request(url, headers={
            "User-Agent": SEARCH_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*",
        })
        with SEARCH_OPENER.open(request, timeout=8) as response:
            payload = response.read(320_000).decode("utf-8", errors="replace")
        # China News exposes its public search result list as JSON assigned to
        # docArr.  This is a publisher-level result API, not a title-specific
        # exception, and the returned URLs are fetched and matched below.
        match = re.search(r"var\s+docArr\s*=\s*(\[.*?\]);", payload, flags=re.S)
        docs = json.loads(match.group(1)) if match else []
        if not isinstance(docs, list):
            docs = []
        found = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            article_url = unescape(str(doc.get("url") or "")).replace("\\/", "/")
            published = parse_date(str(doc.get("createtime") or ""))
            if not article_url or not published or not (start <= published <= end):
                continue
            snippet = visible_article_text(str(doc.get("content_without_tag") or ""))
            found.append({
                "title": snippet or title,
                "publishedDate": published.isoformat(),
                "url": article_url,
                "discoveredVia": "publisher-search",
                "discoverySourceType": "evidence_upgrade",
                "discoveryQuery": query,
                "queryFamily": "evidence-upgrade",
                "queryBackend": "publisher-search",
                "scope": event.get("scope", "domestic"),
                "sourceDomain": host,
                "sourceRelationship": "publisher_recovery",
            })
        audit["success"] = True
        audit["returnedResultCount"] = len(docs)
        audit["acceptedRawCount"] = len(found)
        return found, audit
    except Exception as exc:
        audit["failure"] = f"{type(exc).__name__}: {exc}"
        return [], audit


class _EvidenceMetaParser(HTMLParser):
    """Collect publisher URLs exposed by ordinary article metadata."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []

    def handle_starttag(self, tag, attrs):
        values = {str(key).lower(): value for key, value in attrs}
        if tag.lower() == "link" and str(values.get("rel", "")).lower() == "canonical":
            value = values.get("href")
        elif tag.lower() == "meta" and str(values.get("property", "")).lower() in {"og:url", "og:see_also"}:
            value = values.get("content")
        elif tag.lower() == "meta" and str(values.get("name", "")).lower() in {"original-source", "source_url", "source-url"}:
            value = values.get("content")
        else:
            value = None
        if value:
            self.urls.append(value.strip())


class _ArticleMetaParser(HTMLParser):
    """Collect the small amount of page metadata needed for article checks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts = []
        self.dates = []
        self.publisher = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        values = {str(key).lower(): value for key, value in attrs}
        if tag.lower() == "title":
            self.in_title = True
            return
        if tag.lower() != "meta":
            return
        key = str(values.get("property") or values.get("name") or "").lower()
        value = str(values.get("content") or "").strip()
        if not value:
            return
        if key in {"article:published_time", "datepublished", "pubdate", "publishdate", "datecreated"}:
            self.dates.append(value)
        elif key in {"og:site_name", "application-name", "publisher", "author"} and not self.publisher:
            self.publisher = value

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title and data.strip():
            self.title_parts.append(data.strip())


def article_metadata(body: str) -> dict:
    parser = _ArticleMetaParser()
    try:
        parser.feed(body or "")
    except Exception:
        return {"title": "", "dates": [], "publisher": ""}
    return {
        "title": unescape(" ".join(parser.title_parts)).strip(),
        "dates": parser.dates,
        "publisher": parser.publisher,
    }


def visible_article_text(body: str) -> str:
    from automation.article_content import article_content
    return article_content(body)[0]


def is_search_wrapper_url(url: str) -> bool:
    host = (urlsplit(url or "").hostname or "").lower()
    return host in {"news.google.com", "www.google.com", "bing.com", "www.bing.com"}


def resolution_failure_type(error: str | None) -> str | None:
    """Keep transport/access failures distinct from a fetched mismatch."""
    if not error:
        return None
    message = str(error).lower()
    if "timed out" in message or "timeout" in message:
        return "network_timeout"
    if "401" in message or "unauthorized" in message:
        return "http_401"
    if "403" in message or "forbidden" in message:
        return "http_403"
    if any(term in message for term in ("captcha", "challenge", "robot check", "verify you are human")):
        return "challenge_page"
    if "empty" in message or "no body" in message:
        return "empty_body"
    return "access_denied" if "denied" in message or "blocked" in message else "resolver_failed"


def article_level_provisional_b(event: dict, result: dict, resolved_url: str, body: str) -> tuple[bool, dict]:
    """Verify an unregistered direct article without promoting its whole domain."""
    info = source_info(resolved_url)
    metadata = article_metadata(body)
    host = (urlsplit(resolved_url or "").hostname or "").lower()
    visible = visible_article_text(body)
    article_result = dict(result)
    article_result["title"] = metadata.get("title") or result.get("title", "")
    matched = bool(host) and not is_search_wrapper_url(resolved_url) and evidence_matches_event(event, article_result, body)
    has_date = bool(result.get("publishedDate")) or any(parse_date(value) for value in metadata.get("dates", [])) or bool(parse_date(resolved_url))
    publisher = metadata.get("publisher") or result.get("sourceDomain") or host
    checks = {
        "articleMatched": matched,
        "hasPublisher": bool(publisher),
        "hasPublishedDate": has_date,
        "bodyCharacters": len(visible),
        "directArticle": bool(host) and not is_search_wrapper_url(resolved_url),
        "blocked": bool(info.get("blocked")),
        "publisher": publisher,
    }
    return bool(
        info.get("tier") == "C"
        and not info.get("blocked")
        and checks["directArticle"]
        and checks["articleMatched"]
        and checks["hasPublisher"]
        and checks["hasPublishedDate"]
        and checks["bodyCharacters"] >= 80
    ), checks


def unwrap_redirect_url(url: str) -> tuple[str, bool]:
    """Extract an embedded publisher URL from common news redirect links."""
    original = url or ""
    parts = urlsplit(original)
    host = (parts.hostname or "").lower()
    if host.endswith("bing.com") and parts.path.lower().endswith("/apiclick.aspx"):
        embedded = parse_qs(parts.query).get("url", [""])[0]
        if embedded:
            return unquote(embedded), True
    # Ordinary Bing Web HTML result cards use a public ``/ck/a`` redirect
    # whose ``u=a1...`` value is URL-safe base64.  This is a transport wrapper,
    # not evidence; decode only a well-formed absolute HTTP(S) target.
    if host.endswith("bing.com") and parts.path.lower().startswith("/ck/a"):
        embedded = parse_qs(parts.query).get("u", [""])[0]
        if embedded.startswith("a1"):
            try:
                encoded = embedded[2:]
                encoded += "=" * (-len(encoded) % 4)
                decoded = base64.urlsafe_b64decode(encoded).decode("utf-8", errors="strict")
            except (ValueError, UnicodeDecodeError, base64.binascii.Error):
                decoded = ""
            if urlsplit(decoded).scheme in {"http", "https"}:
                return decoded, True
    # Some providers use a generic redirect endpoint with a url/u/target
    # parameter. Only accept an absolute HTTP(S) target; arbitrary query text
    # must never become an evidence URL.
    if host.endswith("google.com") or host.endswith("googleusercontent.com"):
        for key in ("url", "u", "target", "dest", "destination"):
            embedded = parse_qs(parts.query).get(key, [""])[0]
            if urlsplit(embedded).scheme in {"http", "https"}:
                return unquote(embedded), True
    return original, False


def metadata_urls(base_url: str, body: str) -> list[str]:
    parser = _EvidenceMetaParser()
    try:
        parser.feed(body or "")
    except Exception:
        return []
    candidates = []
    for value in parser.urls:
        candidate = urljoin(base_url, value)
        if urlsplit(candidate).scheme in {"http", "https"} and candidate not in candidates:
            candidates.append(candidate)
    return candidates


EVIDENCE_FETCH_TIMEOUT_SECONDS = 20
_EVIDENCE_FETCH_CACHE = ContextVar("evidence_fetch_cache", default=None)


@contextmanager
def evidence_fetch_session():
    """Cache source responses only within one evidence pass, including failures."""
    token = _EVIDENCE_FETCH_CACHE.set({})
    try:
        yield
    finally:
        _EVIDENCE_FETCH_CACHE.reset(token)


def resolve_evidence_url(url: str) -> tuple[str, str, str | None]:
    cache = _EVIDENCE_FETCH_CACHE.get()
    if cache is not None and url in cache:
        return cache[url]
    result = _fetch_evidence_url(url)
    if cache is not None and len(cache) < 128:
        cache[url] = result
    return result


def _fetch_evidence_url(url: str) -> tuple[str, str, str | None]:
    """Follow redirects/canonical metadata and retrieve a bounded source sample."""
    url, _ = unwrap_redirect_url(url)
    request = Request(url, headers={"User-Agent": SEARCH_USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"})
    try:
        with SEARCH_OPENER.open(request, timeout=EVIDENCE_FETCH_TIMEOUT_SECONDS) as response:
            resolved = response.geturl() or url
            body = read_source_response(response)
        # A publisher page may explicitly expose the canonical/original URL.
        # Follow only a non-aggregator HTTP(S) metadata target, and keep the
        # first page as a fallback if the metadata target is unavailable.
        for candidate in metadata_urls(resolved, body):
            candidate_host = (urlsplit(candidate).hostname or "").lower()
            if candidate_host.endswith(("news.google.com", "bing.com")) or canonical_url(candidate) == canonical_url(resolved):
                continue
            actual = source_info(candidate)
            if actual.get("blocked"):
                continue
            try:
                follow_request = Request(candidate, headers={"User-Agent": SEARCH_USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"})
                with SEARCH_OPENER.open(follow_request, timeout=EVIDENCE_FETCH_TIMEOUT_SECONDS) as follow_response:
                    followed = follow_response.geturl() or candidate
                    followed_body = read_source_response(follow_response)
                return followed, followed_body, None
            except Exception:
                continue
        return resolved, body, None
    except Exception as exc:
        return url, "", f"{type(exc).__name__}: {exc}"


def evidence_matches_event(event: dict, result: dict, body: str) -> bool:
    return bool(event_match_details(event, result, body).get("matched"))


def alternate_evidence_match_hint(event: dict, result: dict) -> bool:
    """Allow a concrete title variant to reach article retrieval.

    Search results often use a materially different headline from the
    discovery clue.  This is deliberately only a retrieval hint: the fetched
    article still has to pass ``event_match_details`` with its body before it
    can become evidence.
    """
    details = event_match_details(event, result, "")
    if details.get("matched") or details.get("actionConflict"):
        return False
    event_title = clean_discovery_title(event.get("representativeTitle") or event.get("title", ""))
    result_title = clean_discovery_title(result.get("title", ""))
    shared = event_match_terms(event_title) & event_match_terms(result_title)
    # Two concrete anchors are enough to justify one bounded fetch, while
    # avoiding unrelated stories that merely share a topic word or institution.
    return len(shared) >= 2


def resolve_evidence_attempt(event: dict, result: dict, method: str) -> tuple[dict, dict | None]:
    """Resolve one report and return an auditable attempt plus publishable source."""
    input_url = result.get("url", "")
    # Some provider adapters persist a direct publisher target while retaining
    # the original RSS/search transport URL for provenance.  Prefer that
    # navigation hint when it is an ordinary HTTP(S) article URL; it is still
    # only a retrieval hint and must pass the same body-level verification
    # below.  Never treat the hint or wrapper title as evidence by itself.
    resolution_hint = ""
    for key in ("resolvedArticleUrl", "directArticleUrl", "resolvedUrl", "directUrl"):
        candidate = str(result.get(key) or "").strip()
        if urlsplit(candidate).scheme in {"http", "https"} and not is_search_wrapper_url(candidate):
            resolution_hint = candidate
            break
    publisher_domain = (publisher_domains(result) or [(urlsplit(input_url).hostname or "").lower()])[0]
    source_relationship = result.get("sourceRelationship") or (
        "publisher_recovery" if method == "domain_search" and result.get("discoveredVia") in {
            "publisher-domain-search", "publisher-search"
        } else "primary"
    )
    unwrapped_url, unwrapped = unwrap_redirect_url(input_url)
    navigation_url = resolution_hint or unwrapped_url
    attempts = []
    if resolution_hint:
        hinted_actual = source_info(resolution_hint)
        attempts.append({
            "method": "direct_url_hint",
            "inputUrl": input_url,
            "resolvedUrl": resolution_hint,
            "domain": (urlsplit(resolution_hint).hostname or "").lower(),
            "publisherDomain": publisher_domain,
            "sourceRelationship": source_relationship,
            "fetchStatus": "hinted",
            "articleMatched": False,
            "evidenceTier": hinted_actual.get("tier", "C"),
        })
    if unwrapped:
        unwrapped_actual = source_info(unwrapped_url)
        attempts.append({
            "method": "redirect_unwrap",
            "inputUrl": input_url,
            "resolvedUrl": unwrapped_url,
            "domain": (urlsplit(unwrapped_url).hostname or "").lower(),
            "publisherDomain": publisher_domain,
            "sourceRelationship": source_relationship,
            "fetchStatus": "resolved",
            "articleMatched": False,
            "evidenceTier": unwrapped_actual.get("tier", "C"),
        })
    resolved_url, body, resolve_error = resolve_evidence_url(navigation_url)
    if result.get("isDigestItem") and not resolve_error:
        from automation.digest_discovery import digest_records
        parent = dict(result, title=result.get("sourceDocumentTitle", ""), url=input_url)
        segments = digest_records(parent, body)
        segment = next((r for r in segments if r["contentItemId"] == result.get("contentItemId")), None)
        if segment:
            body = '<article><h1>' + escape(segment['title']) + '</h1><p>' + escape(segment['summary']) + '</p></article>'
        else:
            resolve_error = "digest_segment_not_found"
    actual = source_info(resolved_url)
    matched = False
    match_details = {}
    evidence_tier = actual.get("tier", "C")
    verification = {}
    wrapper_page = is_search_wrapper_url(resolved_url)
    if not resolve_error and not actual.get("blocked") and not wrapper_page:
        metadata = article_metadata(body)
        article_result = dict(result)
        article_result["title"] = metadata.get("title") or result.get("title", "")
        match_details = event_match_details(event, article_result, body)
        matched = bool(match_details.get("matched")) and bool(visible_article_text(body))
        if not visible_article_text(body):
            match_details = {**match_details, "matched": False, "bodyMissing": True}
        if actual.get("tier") not in {"A", "B"}:
            provisional, verification = article_level_provisional_b(event, result, resolved_url, body)
            matched = provisional
            if provisional:
                evidence_tier = "provisional_B"
    attempts.append({
        "method": method,
        "inputUrl": input_url,
        "resolvedUrl": resolved_url,
        "domain": (urlsplit(resolved_url).hostname or "").lower(),
        "publisherDomain": publisher_domain,
        "sourceRelationship": source_relationship,
        "fetchStatus": "wrapper" if wrapper_page and not resolve_error else "ok" if not resolve_error else "failed",
            "articleMatched": matched,
            "matchScore": match_details.get("score", 0),
            "matchReasons": match_details.get("reasons", []),
            "evidenceTier": evidence_tier if matched else actual.get("tier", "C"),
    })
    checked = {
        "discoveryUrl": input_url,
        "url": resolved_url,
        "publisherDomain": publisher_domain,
        "sourceRelationship": source_relationship,
        "title": result.get("title", ""),
        "tier": actual.get("tier", "C"),
        "retrieved": not bool(resolve_error) and not wrapper_page,
        "bodyCharacters": len(visible_article_text(body)) if not resolve_error else 0,
        "matched": matched,
        "error": ("search_wrapper" if wrapper_page and not resolve_error else resolve_error),
        "method": method,
    }
    if resolve_error:
        checked["failureClassification"] = resolution_failure_type(resolve_error)
    elif wrapper_page:
        checked["failureClassification"] = "search_wrapper"
    elif not visible_article_text(body):
        checked["failureClassification"] = "empty_body"
    elif not matched:
        checked["failureClassification"] = "article_body_fetched_semantic_mismatch"
    from automation.article_content import article_citations, article_content
    checked["bodyExtractionScope"] = article_content(body)[1] if not resolve_error else "unavailable"
    checked["originalCitationLinks"] = article_citations(body, resolved_url) if not resolve_error else []
    checked["articleVerified"] = bool(matched and evidence_tier in {"A", "B", "provisional_B"})
    checked["articleVerification"] = verification
    checked["eventMatch"] = match_details
    if matched and evidence_tier == "provisional_B":
        checked["tier"] = "provisional_B"
    publishable = None
    if matched:
        publishable = {
            "name": result.get("title", ""),
            "url": resolved_url,
            "tier": evidence_tier,
            "role": "evidence-upgrade",
            "articleVerified": True,
            "publisher": verification.get("publisher") or result.get("sourceDomain") or (urlsplit(resolved_url).hostname or "").lower(),
            "publisherDomain": canonical_publisher_domain(urlsplit(resolved_url).hostname or ""),
            "sourceRelationship": source_relationship,
            "publishedDate": result.get("publishedDate") or "",
            **({"contentItemId": result["contentItemId"], "publicationDateBasis": "digest_publication"} if result.get("isDigestItem") else {}),
        }
    return {"attempts": attempts, "checked": checked}, publishable


def run_evidence_upgrade(required_date: date, events: list[dict]) -> dict:
    with evidence_fetch_session():
        return _run_evidence_upgrade(required_date, events)


def _run_evidence_upgrade(required_date: date, events: list[dict]) -> dict:
    """Actually search, retrieve and assess evidence for queued event candidates."""
    queue = select_evidence_upgrade_queue(events)
    queued = queue["events"]
    attempted = qualified = failed = ambiguous = 0
    upgrade_rows = []
    resolver_discovered = []
    resolver_discovered_urls = set()
    query_jobs = []
    for event in queued:
        family = {"id": "evidence-upgrade", "scope": event.get("scope", "domestic")}
        for base_query in evidence_upgrade_queries(event):
            for backend in QUERY_BACKENDS:
                # Exact source-domain queries get a fallback without date
                # operators. The RSS item dates are still filtered by
                # parse_rss, while this helps engines that ignore or mishandle
                # after:/before: for older indexed source pages.
                query_jobs.append((event["eventId"], family, backend, base_query, not base_query.startswith("site:")))
    query_results = {event_id: [] for event_id in {event["eventId"] for event in queued}}
    with ThreadPoolExecutor(max_workers=min(DISCOVERY_SEARCH_WORKERS, len(query_jobs) or 1)) as pool:
        futures = {
            pool.submit(_execute_one_query, family, backend, base_query, required_date - timedelta(days=6), required_date, date_filter=date_filter): event_id
            for event_id, family, backend, base_query, date_filter in query_jobs
        }
        for future in as_completed(futures):
            event_id = futures[future]
            try:
                found, audit = future.result()
            except Exception as exc:
                found, audit = [], {
                    "queryFamily": "evidence-upgrade",
                    "actualQuery": "",
                    "executedAt": now_cn(),
                    "success": False,
                    "failure": f"{type(exc).__name__}: {exc}",
                    "returnedResultCount": 0,
                    "acceptedRawCount": 0,
                }
            query_results[event_id].append((found, audit))
    for event in queued:
        attempted += 1
        query_audits = []
        checked_sources = []
        resolution_attempts = []
        publishable = []
        had_query_failure = False
        had_resolution_failure = False
        seen_result_urls = set()
        publisher_search_visited = set()

        def collect_resolver_candidate(result: dict, audit: dict) -> None:
            """Return one relevant, unmatched result for a single reflow pass."""
            result_url = canonical_url(result.get("url") or "")
            if not result_url or result_url in resolver_discovered_urls:
                return
            if not is_relevant_record(result):
                return
            resolver_discovered_urls.add(result_url)
            candidate = dict(result)
            candidate.update({
                "discoveredVia": "evidence-resolver",
                "discoverySourceType": "resolver_discovered",
                "resolverParentEventId": event.get("eventId"),
                "resolverDepth": 1,
                "resolverQuery": audit.get("actualQuery", ""),
                "duplicateStatus": "unresolved",
                "newDevelopment": False,
            })
            resolver_discovered.append(candidate)

        def collect_unmatched_direct_result(result: dict, audit: dict, outcome: dict) -> None:
            """Preserve a fetched, relevant article for the single reflow pass."""
            checked = outcome.get("checked", {})
            if checked.get("retrieved") and not checked.get("matched") and checked.get("error") != "search_wrapper":
                collect_resolver_candidate(result, audit)

        def update_headline_recovery_metrics(
            publisher_audit: dict | None, result: dict, outcome: dict, source: dict | None
        ) -> None:
            """Attach direct-fetch facts to headline/native navigation audits."""
            if not publisher_audit:
                return
            stage = result.get("recoveryStage")
            if stage == "headline_navigation":
                metrics = publisher_audit.get("trustedHeadlineRecovery")
            elif stage == "native_index":
                metrics = publisher_audit.get("publisherNativeRecovery")
            else:
                return
            if not isinstance(metrics, dict):
                return
            checked = outcome.get("checked", {})
            metrics["directFetchAttempts"] = int(metrics.get("directFetchAttempts") or 0) + 1
            if checked.get("retrieved"):
                metrics["directFetchTransportSuccesses"] = int(
                    metrics.get("directFetchTransportSuccesses") or 0
                ) + 1
                metrics["directFetchSuccess"] = int(metrics.get("directFetchSuccess") or 0) + 1
            if checked.get("bodyCharacters", 0) > 0:
                metrics["bodyExtracted"] = int(metrics.get("bodyExtracted") or 0) + 1
            if checked.get("matched"):
                metrics["semanticMatches"] = int(metrics.get("semanticMatches") or 0) + 1
            if source:
                metrics["evidenceQualified"] = int(metrics.get("evidenceQualified") or 0) + 1

        # Existing reports are the cheapest and most reliable path to a
        # publisher page.  A report may still contain a Google/Bing wrapper;
        # the resolver audit records that separately instead of discarding it.
        existing_reports = list(event.get("discoveryReports") or [])
        # Some persisted/replayed event rows only retain ``sourceDomains``.
        # Reconstruct a publisher hint from that metadata so a wrapper result
        # can still reach the publisher's own search endpoint.  This is not
        # evidence and does not promote the domain; it only improves lookup.
        known_report_domains = set()
        for report in existing_reports:
            known_report_domains.update(publisher_domains(report))
        for domain in event.get("publisherDomains", []):
            if domain not in known_report_domains:
                existing_reports.append({"sourceDomain": domain, "title": event.get("representativeTitle", "")})
                known_report_domains.add(domain)
        for domain in event.get("sourceDomains", []):
            if domain not in known_report_domains and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", str(domain or "").lower()):
                existing_reports.append({"sourceDomain": domain, "title": event.get("representativeTitle", "")})
                known_report_domains.add(domain)
        for report in existing_reports:
            report_url = canonical_url(report.get("url", ""))
            if report_url and report_url in seen_result_urls:
                continue
            if report_url:
                seen_result_urls.add(report_url)
                method = "existing_report"
                outcome, source = resolve_evidence_attempt(event, report, method)
                resolution_attempts.extend(outcome["attempts"])
                checked_sources.append(outcome["checked"])
                collect_unmatched_direct_result(report, {"actualQuery": "existing discovery report"}, outcome)
                had_resolution_failure = had_resolution_failure or bool(outcome["checked"].get("error"))
                if source:
                    publishable.append(source)
            # Some publishers expose a stable first-party search endpoint even
            # when Google/Bing returns only an opaque redirect.  Use the
            # existing discovery report's publisher identity as the next
            # resolution step; this remains generic and never trusts the
            # search result itself as final evidence.
            publisher_found, publisher_audit = publisher_search_results(
                event, report, required_date - timedelta(days=6), required_date
            )
            publisher_search_visited.update(publisher_domains(report))
            if publisher_audit:
                query_audits.append(publisher_audit)
                had_query_failure = had_query_failure or not publisher_audit.get("success")
            for result in publisher_found:
                result_url = canonical_url(result.get("url", ""))
                if not result_url or result_url in seen_result_urls:
                    continue
                seen_result_urls.add(result_url)
                resolve_method = "native_index" if result.get("recoveryStage") == "native_index" else "domain_search"
                outcome, source = resolve_evidence_attempt(event, result, resolve_method)
                resolution_attempts.extend(outcome["attempts"])
                checked_sources.append(outcome["checked"])
                update_headline_recovery_metrics(publisher_audit, result, outcome, source)
                collect_unmatched_direct_result(result, publisher_audit or {"actualQuery": "publisher domain search"}, outcome)
                had_resolution_failure = had_resolution_failure or bool(outcome["checked"].get("error"))
                if source:
                    publishable.append(source)
        for found, audit in sorted(query_results.get(event["eventId"], []), key=lambda row: (row[1].get("actualQuery", ""), row[1].get("executedAt", ""))):
            query_audits.append(audit)
            had_query_failure = had_query_failure or not audit.get("success")
            for result in found:
                result_url = canonical_url(result.get("url", ""))
                if result_url in seen_result_urls:
                    continue
                seen_result_urls.add(result_url)
                query_text = audit.get("actualQuery", "")
                if query_text.startswith("site:"):
                    method = "domain_search"
                elif "官方原文" in query_text or "official source" in query_text:
                    method = "official_search"
                else:
                    method = "broad_search"
                # A Google/Bing wrapper is a transport record, not an article.
                # If the result also identifies a known publisher, give that
                # publisher's own search adapter one chance before attempting
                # the wrapper itself.  This keeps the resolver generic and
                # prevents the RSS transport domain from becoming evidence.
                result_domains = set(publisher_domains(result))
                publisher_found = []
                if is_search_wrapper_url(result_url) and result_domains - publisher_search_visited:
                    publisher_search_visited.update(result_domains)
                    publisher_found, publisher_audit = publisher_search_results(
                        event, result, required_date - timedelta(days=6), required_date
                    )
                    if publisher_audit:
                        query_audits.append(publisher_audit)
                        had_query_failure = had_query_failure or not publisher_audit.get("success")
                    for direct_result in publisher_found:
                        direct_url = canonical_url(direct_result.get("url", ""))
                        if not direct_url or direct_url in seen_result_urls:
                            continue
                        seen_result_urls.add(direct_url)
                        resolve_method = "native_index" if direct_result.get("recoveryStage") == "native_index" else "domain_search"
                        outcome, source = resolve_evidence_attempt(event, direct_result, resolve_method)
                        resolution_attempts.extend(outcome["attempts"])
                        checked_sources.append(outcome["checked"])
                        update_headline_recovery_metrics(publisher_audit, direct_result, outcome, source)
                        collect_unmatched_direct_result(direct_result, publisher_audit or {"actualQuery": "publisher domain search"}, outcome)
                        had_resolution_failure = had_resolution_failure or bool(outcome["checked"].get("error"))
                        if source:
                            publishable.append(source)
                    if publisher_found:
                        continue
                # RSS searches often return a large page of unrelated stories
                # from the same publisher.  Screen by the event title before
                # opening article pages; this is a recall-preserving guard for
                # retrieval cost, not an evidence qualification decision.
                match_details = event_match_details(event, result, "")
                if not match_details.get("matched"):
                    if alternate_evidence_match_hint(event, result):
                        outcome, source = resolve_evidence_attempt(event, result, "alternate_source")
                        resolution_attempts.extend(outcome["attempts"])
                        checked_sources.append(outcome["checked"])
                        collect_unmatched_direct_result(result, audit, outcome)
                        had_resolution_failure = had_resolution_failure or bool(outcome["checked"].get("error"))
                        if source:
                            publishable.append(source)
                            continue
                    collect_resolver_candidate(result, audit)
                    result_domain = (urlsplit(result.get("url", "")).hostname or "").lower()
                    resolution_attempts.append({
                        "method": method,
                        "inputUrl": result.get("url", ""),
                        "resolvedUrl": result.get("url", ""),
                        "domain": result_domain,
                        "publisherDomain": (publisher_domains(result) or [result_domain])[0],
                        "fetchStatus": "screened_out",
                        "articleMatched": False,
                        "matchScore": match_details.get("score", 0),
                        "matchReasons": match_details.get("reasons", []),
                        "evidenceTier": source_info(result.get("url", "")).get("tier", "C"),
                    })
                    checked_sources.append({
                        "discoveryUrl": result.get("url", ""),
                        "url": result.get("url", ""),
                        "publisherDomain": (publisher_domains(result) or [result_domain])[0],
                        "title": result.get("title", ""),
                        "tier": source_info(result.get("url", "")).get("tier", "C"),
                        "retrieved": False,
                        "matched": False,
                        "error": "title_not_matched_to_event",
                        "failureClassification": "publisher_search_event_mismatch",
                        "eventMatch": match_details,
                        "method": method,
                    })
                    continue
                outcome, source = resolve_evidence_attempt(event, result, method)
                resolution_attempts.extend(outcome["attempts"])
                checked_sources.append(outcome["checked"])
                collect_unmatched_direct_result(result, audit, outcome)
                had_resolution_failure = had_resolution_failure or bool(outcome["checked"].get("error"))
                if source:
                    publishable.append(source)
        unique_sources = {}
        for source in publishable:
            unique_sources[canonical_url(source["url"])] = source
        publishable = list(unique_sources.values())
        event["evidenceUpgradeAttempted"] = True
        event["evidenceUpgradeQueries"] = query_audits
        event["evidenceUpgradeSourcesChecked"] = checked_sources
        event["evidenceResolutionAttempts"] = resolution_attempts
        if publishable and evidence_sources_qualified(event, publishable):
            best = sorted(publishable, key=lambda row: ({"A": 0, "B": 1, "provisional_B": 2}.get(row["tier"], 9), row["url"]))[0]
            event["evidenceSources"] = publishable
            event["evidenceTierAfterUpgrade"] = best["tier"]
            event["evidenceUpgradeResult"] = "qualified"
            event["evidenceFailureReason"] = None
            event["evidenceFailureType"] = None
            event["candidateDisposition"] = "evidence_qualified"
            event["evidenceUpgradeStatus"] = "completed"
            qualified += 1
        else:
            if publishable:
                best = sorted(publishable, key=lambda row: ({"A": 0, "B": 1, "provisional_B": 2}.get(row["tier"], 9), row["url"]))[0]
                event["evidenceSources"] = publishable
                event["evidenceTierAfterUpgrade"] = best["tier"]
            else:
                event["evidenceTierAfterUpgrade"] = "C"
            event["evidenceUpgradeResult"] = "ambiguous" if had_query_failure or had_resolution_failure else "failed"
            if publishable and evidence_claim_risk(event) == "high":
                event["evidenceFailureReason"] = "high_risk_requires_independent_confirmation"
                event["evidenceFailureType"] = "high_risk_requires_independent_confirmation"
            else:
                event["evidenceFailureType"] = classify_evidence_failure(
                    event,
                    checked_sources,
                    had_query_failure=had_query_failure,
                    had_resolution_failure=had_resolution_failure,
                    publishable=publishable,
                )
                event["evidenceFailureReason"] = {
                    "query_failed": "search_query_failed",
                    "resolver_failed": "source_page_retrieval_failed",
                    "blocked_or_low_quality_source": "only_blocked_or_low_quality_sources_found",
                    "event_match_failed": "retrieved_article_did_not_match_event",
                    "article_body_fetched_semantic_mismatch": "retrieved_article_did_not_match_event",
                    "publisher_search_event_mismatch": "publisher_results_did_not_match_event",
                    "network_timeout": "source_page_network_timeout",
                    "http_401": "source_page_returned_http_401",
                    "http_403": "source_page_returned_http_403",
                    "access_denied": "source_page_access_denied",
                    "challenge_page": "source_page_challenge_or_captcha",
                    "empty_body": "source_page_empty_body",
                    "no_reliable_evidence": "no_publishable_matching_A_or_B_source",
                }.get(event["evidenceFailureType"], "search_or_retrieval_incomplete")
            event["evidenceUpgradeStatus"] = event["evidenceUpgradeResult"]
            if event["evidenceUpgradeResult"] == "ambiguous":
                ambiguous += 1
            else:
                failed += 1
        upgrade_rows.append(event)
    return {
        "attempted": attempted,
        "qualified": qualified,
        "failed": failed,
        "ambiguous": ambiguous,
        "events": upgrade_rows,
        "resolverDiscoveredCandidates": resolver_discovered,
        "queue": queue,
    }


def event_key(record: dict) -> str:
    explicit = record.get("canonicalEventId")
    if explicit:
        return str(explicit)
    identity = canonical_event_identity(record)
    if identity:
        return identity
    title = record.get("title", "") or ""
    # Policy documents are often republished by several official or media
    # pages with different prefixes.  Use the named instrument as the event
    # identity, while leaving unrelated policy titles on the normal path.
    policy_match = re.search(r"[\u4e00-\u9fff]{2,16}(?:管理办法|实施办法|保护条例|条例|办法|规定|规程)", title)
    if policy_match:
        return "policy|" + compact(policy_match.group(0))
    bits = [title]
    terms = sorted(meaningful_terms(" ".join(bits)))
    return "|".join(terms[:12])


def duplicate_relation(current: dict, previous: dict) -> tuple[str, str] | None:
    current_url = canonical_url(current.get("url") or current.get("evidenceUrl") or "")
    previous_url = canonical_url(previous.get("url") or previous.get("evidenceUrl") or "")
    left_segment = current.get("contentItemId") or current.get("content_item_id")
    right_segment = previous.get("contentItemId") or previous.get("content_item_id")
    if current_url and current_url == previous_url and left_segment and right_segment and left_segment != right_segment:
        return None
    current_title = normalized_event_title(record_title(current))
    previous_title = normalized_event_title(record_title(previous))
    if current_title and current_title == previous_title and has_specific_event_anchor(current) and has_specific_event_anchor(previous):
        try:
            distance = abs(date.fromisoformat(current.get("publishedDate", "")) - date.fromisoformat(previous.get("publishedDate", ""))).days
        except (TypeError, ValueError):
            distance = 0
        # A normalized exact title is stronger than a URL or source match.
        # Keep the window bounded so a genuinely recurring item can still be
        # reviewed as a new event after a long interval.
        if distance <= 14:
            return ("same_day_duplicate" if distance == 0 else "historical_duplicate", "same normalized title within event window")
    if current_url and previous_url and current_url == previous_url and left_segment == right_segment:
        return ("same_day_duplicate" if current.get("publishedDate") == previous.get("publishedDate") else "historical_duplicate", "same canonical URL")
    if named_site_conflict(current, previous):
        return None
    if event_action_conflict(current, previous):
        # A shared institution or place cannot override an explicit action
        # conflict such as closure versus protest or governance versus closure.
        return None
    current_identity = canonical_event_identity(current)
    previous_identity = canonical_event_identity(previous)
    if current_identity and current_identity == previous_identity:
        if substantive_new_development(current, previous):
            return ("new_development", "same event identity but current record contains a substantive development marker")
        return ("same_day_duplicate" if current.get("publishedDate") == previous.get("publishedDate") else "historical_duplicate", "same event identity")
    matched_relation = event_match_relation(current, previous)
    if matched_relation:
        return matched_relation
    # The token fallback is useful only after both records expose a specific
    # event anchor. Generic titles such as “会议召开” must not become a
    # cross-day identity merely because their token sets are identical.
    if has_specific_event_anchor(current) and has_specific_event_anchor(previous):
        current_key = current_identity or event_key(current)
        previous_key = previous_identity or event_key(previous)
    else:
        current_key = previous_key = ""
    left = meaningful_terms(record_title(current))
    right = meaningful_terms(record_title(previous))
    shared = left & right
    # Similar subject matter is not enough.  Require a substantial overlap
    # plus a shared named anchor, so two different archaeological sites are
    # not silently merged.
    named_shared = {term for term in shared if len(term) >= 4 and term not in GENERIC_EVENT_WORDS}
    close_in_time = False
    try:
        close_in_time = abs(date.fromisoformat(current.get("publishedDate", "")) - date.fromisoformat(previous.get("publishedDate", ""))) <= timedelta(days=1)
    except ValueError:
        pass
    if len(named_shared) >= 2 and (
        len(shared) / max(1, min(len(left), len(right))) >= 0.4 or close_in_time
    ):
        # The high-overlap fallback is intentionally subordinate to the
        # article-level matcher.  Shared English institution/topic tokens are
        # not enough to establish a historical event when no compatible
        # action, named event, or structured identity was found.
        details = event_match_details(current, previous, "")
        if not details.get("matched"):
            return None
        if substantive_new_development(current, previous):
            return ("new_development", "high-overlap event identity with a substantive development marker")
        return ("historical_duplicate", "high-overlap event identity")
    return None


def historical_published_event_relation(current: dict, previous: dict) -> tuple[str, str] | None:
    """Match a publishable event against one formally published daily item."""
    if substantive_new_development(current, previous):
        return None
    from automation.industry_signals import same_restoration_funding
    if same_restoration_funding(current, previous):
        return ("historical_duplicate", "same named museum, restoration funding amount and currency")
    current_urls = [url for url in record_source_urls(current) if not is_search_wrapper_url(url)]
    previous_urls = [url for url in record_source_urls(previous) if not is_search_wrapper_url(url)]
    current_canonical = {canonical_article_url(url) for url in current_urls} - {""}
    previous_canonical = {canonical_article_url(url) for url in previous_urls} - {""}
    if current_canonical & previous_canonical:
        return ("historical_duplicate", "same canonical evidence article")
    current_articles = {canonical_article_identity(url) for url in current_urls} - {""}
    previous_articles = {canonical_article_identity(url) for url in previous_urls} - {""}
    if current_articles & previous_articles:
        return ("historical_duplicate", "same publisher article identity")
    current_row = dict(current)
    previous_row = dict(previous)
    current_row["title"] = record_title(current)
    previous_row["title"] = record_title(previous)
    commentary = derivative_commentary_relation(current_row, previous_row)
    if commentary:
        return commentary
    relation = duplicate_relation(current_row, previous_row)
    if relation and relation[0] in {"same_day_duplicate", "historical_duplicate"}:
        return ("historical_duplicate", relation[1])
    return None


def final_historical_guard(required_date: date, records: list[dict]) -> dict:
    """Apply published-history and derivative-commentary checks after evidence."""
    history = list(reversed(load_history(required_date)))
    retained = []
    excluded = []
    for original in records:
        row = dict(original)
        relation = None
        previous = None
        for candidate in history:
            relation = historical_published_event_relation(row, candidate)
            if relation:
                previous = candidate
                break
        if not relation:
            retained.append(row)
            continue
        status, reason = relation
        row["duplicateStatus"] = status
        row["duplicateReason"] = reason
        row["duplicateOf"] = previous.get("historicalItemId") or previous.get("historicalCanonicalEventId") or previous.get("title")
        row["duplicateOfTitle"] = previous.get("title", "")
        row["newDevelopment"] = False
        row["candidateDisposition"] = "rejected"
        row["evidenceUpgradeStatus"] = row.get("evidenceUpgradeStatus") or "completed"
        row["filterReasons"] = list(row.get("filterReasons") or [])
        row["filterReasons"].append(status)
        if status == "derivative_commentary":
            row["classification"] = "derivative_commentary"
            row["derivedFrom"] = row["duplicateOf"]
        excluded.append(row)
    return {
        "records": retained + excluded,
        "retained": retained,
        "excluded": excluded,
        "audit": {
            "status": "completed",
            "checkedEvents": len(records),
            "retainedEvents": len(retained),
            "historicalDuplicates": sum(row.get("duplicateStatus") == "historical_duplicate" for row in excluded),
            "derivativeCommentary": sum(row.get("duplicateStatus") == "derivative_commentary" for row in excluded),
            "excludedEventIds": [row.get("eventId") for row in excluded if row.get("eventId")],
        },
    }


def refresh_evaluation_views(evaluation: dict) -> None:
    """Rebuild queue/summary views after a final disposition change."""
    records = evaluation.get("records", [])
    pool = [row for row in records if row.get("candidateDisposition") in {"evidence_qualified", "needs_verification"}]
    high_queue = [
        row for row in pool
        if row.get("candidateDisposition") == "needs_verification"
        and row.get("editorialPriorityLabel") == "high"
    ]
    medium_queue = [
        row for row in pool
        if row.get("candidateDisposition") == "needs_verification"
        and row.get("editorialPriorityLabel") == "medium"
        and (
            row.get("editorialPriorityScore", 0) >= MEDIUM_EVIDENCE_QUEUE_THRESHOLD
            or row.get("nearThresholdRescueEligible")
        )
    ]
    high_queue.sort(key=lambda row: row.get("editorialPriorityScore", 0), reverse=True)
    medium_queue.sort(key=lambda row: row.get("editorialPriorityScore", 0), reverse=True)
    provisional = [
        row for row in pool
        if row.get("candidateDisposition") == "evidence_qualified"
        and row.get("freshnessTier") == "primary_0_48h"
        and row.get("editorialPriorityLabel") == "high"
    ]
    evaluation["pool"] = pool
    evaluation["highPriorityEvidenceQueue"] = high_queue
    evaluation["mediumPriorityEvidenceQueue"] = medium_queue
    evaluation["provisionalWouldBeSelected"] = provisional
    summary = evaluation.setdefault("summary", {})
    summary.update({
        "candidateEvaluationPool": len(pool),
        "evidenceQualified": sum(row.get("candidateDisposition") == "evidence_qualified" for row in pool),
        "needsVerification": sum(row.get("candidateDisposition") == "needs_verification" for row in pool),
        "highPriorityCandidates": sum(row.get("editorialPriorityLabel") == "high" for row in pool),
        "highPriorityEvidenceQueue": len(high_queue),
        "highPriorityNeedsVerification": len(high_queue),
        "highPriorityEvidenceQueueEvents": len(high_queue),
        "mediumPriorityEvidenceQueueEvents": len(medium_queue),
        "provisionalWouldBeSelected": len(provisional),
        "rejected": sum(row.get("candidateDisposition") == "rejected" for row in records),
        "deferred": sum(row.get("candidateDisposition") == "deferred" for row in records),
        "dispositionCounts": {
            disposition: sum(row.get("candidateDisposition") == disposition for row in records)
            for disposition in {row.get("candidateDisposition") for row in records}
        },
    })


def build_final_editorial_pool(evaluation: dict, historical_duplicate_count: int = 0, final_guard: dict | None = None) -> dict:
    """Expose one event-level, publishable input for the final editor.

    This is intentionally not the editorial selector.  Codex still decides
    selected/rejected/deferred after reviewing these events.  The pool only
    prevents the old candidate ledger and the evidence-upgrade audit from
    becoming two competing input sets.
    """
    qualified = [
        row for row in evaluation.get("pool", [])
        if row.get("candidateDisposition") == "evidence_qualified"
    ]
    canonical_events = {}
    for row in qualified:
        event_id = row.get("eventId")
        if event_id and event_id not in canonical_events:
            canonical_events[event_id] = row
    event_ids = set(canonical_events)
    fields = (
        "eventId", "title", "representativeTitle", "url", "publishedDate", "scope",
        "candidateDisposition",
        "reportCount", "sourceDomains", "publisherDomains", "freshnessTier", "newDevelopment", "claimRisk",
        "editorialPriorityScore", "editorialPriorityLabel", "editorialReasons",
        "museumCollectionOrPublicIncident", "heritageGovernance", "publicSalience", "independentCoverageCount",
        "evidenceTierAtDiscovery", "evidenceTierAfterUpgrade", "evidenceUpgradeStatus",
        "evidenceUpgradeAttempted", "evidenceUpgradeResult", "evidenceSources",
        "evidenceResolutionAttempts", "discoveryReports",
    )
    result = {
        "status": "pending_editorial_review",
        "rawQualifiedEvents": len(qualified),
        "canonicalUniqueEvents": len(event_ids),
        # Historical duplicates are removed before candidate evaluation. Keep
        # the count here as an explicit upstream exclusion, not as pool rows.
        "historicalDuplicates": historical_duplicate_count,
        "historicalDuplicateDefinition": "unique published-event targets excluded before evidence qualification",
        "editoriallyReviewed": 0,
        "events": [{key: row.get(key) for key in fields} for row in canonical_events.values()],
    }
    if final_guard:
        result["finalHistoricalGuard"] = final_guard
    return result


def reflow_resolver_discovered_candidates(required_date: date, records: list[dict], known_events: list[dict]) -> dict:
    """Normalize resolver discoveries once without recursively upgrading them."""
    if not records:
        return {"records": [], "events": [], "evaluation": {"records": []}}
    history = load_history(required_date)
    # Resolver output can contain many unrelated search results.  Preserve
    # the previous comparison order while narrowing comparisons to rows that
    # share a conservative deduplication anchor; the relation function stays
    # authoritative, so this changes performance without changing decisions.
    relation_index: dict[tuple[str, str], dict[int, dict]] = {}
    for order, previous in enumerate(known_events):
        _index_relation_row(previous, order, relation_index)
    history_order = len(known_events) + len(records)
    for history_index, previous in enumerate(history):
        _index_relation_row(previous, history_order + history_index, relation_index)
    annotated = []
    for record_index, original in enumerate(records):
        row = dict(original)
        relation = None
        matched_previous = None
        predecessors = _indexed_relation_candidates(row, relation_index)
        for previous in predecessors:
            relation = duplicate_relation(row, previous)
            if relation:
                matched_previous = previous
                break
        if relation:
            row["duplicateStatus"], row["duplicateReason"] = relation
            row["duplicateOf"] = (
                matched_previous.get("eventId")
                or matched_previous.get("historicalCanonicalEventId")
                or matched_previous.get("canonicalEventId")
                or matched_previous.get("title")
            )
            row["newDevelopment"] = relation[0] == "new_development"
        annotated.append(row)
        _index_relation_row(row, len(known_events) + record_index, relation_index)
    events = aggregate_event_candidates(annotated)
    evaluation = evaluate_candidate_pool(required_date, events)
    return {"records": annotated, "events": events, "evaluation": evaluation}


def freshness_tier(required_date: date, published_value: str) -> str:
    try:
        age = (required_date - date.fromisoformat(published_value)).days
    except (TypeError, ValueError):
        return "unknown"
    if 0 <= age <= 2:
        return "primary_0_48h"
    if 3 <= age <= 6:
        return "backfill_3_7d"
    return "outside_window"


INTERNATIONAL_WIRE_INSTITUTION_TERMS = (
    "museum", "museums", "gallery", "galleries", "cultural institution", "heritage institution",
)


def international_wire_relevance(record: dict) -> bool:
    """Keep domain-constrained wire discovery focused on substantive wenbo events."""
    text = " ".join(
        str(record.get(key) or "")
        for key in ("title", "summary", "body", "notes", "institution", "publisher", "entity", "location")
    ).lower()
    has_institution = any(term in text for term in INTERNATIONAL_WIRE_INSTITUTION_TERMS)
    has_archaeology = any(term in text for term in ("archaeology", "archaeological", "archaeologist", "archaeologists", "excavation", "unearthed"))
    has_heritage = any(term in text for term in ("heritage site", "cultural heritage", "heritage protection"))
    # An archaeology result need not say “museum”, while a governance/funding
    # result must identify a cultural institution. This prevents generic uses
    # such as a sports event named “Heritage” from entering the wenbo pool.
    return has_institution or has_archaeology or has_heritage


from automation.industry_signals import industry_signals, object_action_signals


def is_relevant_record(record: dict) -> bool:
    if industry_signals(record) or niku_native_signals(record):
        return True
    text = " ".join(str(record.get(key) or "") for key in ("title", "summary", "body", "notes")).lower()
    family_ids = list(record.get("queryFamilies") or [])
    if record.get("queryFamily"):
        family_ids.append(record.get("queryFamily"))
    if "international-wire" in family_ids:
        if international_wire_relevance(record):
            return True
        family_ids = [family_id for family_id in family_ids if family_id != "international-wire"]
        if not family_ids:
            return False
    digital_signal = any(term.lower() in text for term in DIGITAL_HERITAGE_RELEVANCE_TERMS)
    explicit_digital_object = any(
        term.lower() in text for term in DIGITAL_HERITAGE_OBJECT_TERMS if term != "陶瓷"
    )
    ceramic_with_heritage_context = (
        "陶瓷" in text
        and any(term.lower() in text for term in DIGITAL_HERITAGE_CONTEXT_TERMS)
    )
    digital_heritage_context = explicit_digital_object or ceramic_with_heritage_context or "文博" in text
    if digital_signal and digital_heritage_context:
        return True
    if any(term.lower() in text for term in RELEVANCE_TERMS):
        return True
    family_terms = tuple(
        term
        for family_id in family_ids
        for term in QUERY_FAMILY_RELEVANCE_TERMS.get(family_id, ())
    )
    if "digital-heritage" in family_ids and not digital_heritage_context:
        family_terms = tuple(
            term for term in family_terms
            if term.lower() not in {candidate.lower() for candidate in DIGITAL_HERITAGE_RELEVANCE_TERMS}
        )
    if "international-museum-governance" in family_ids:
        return international_museum_governance_relevance(record)
    if any(term.lower() in text for term in family_terms):
        return True
    return False


def international_museum_governance_relevance(record: dict) -> bool:
    """Require a museum/heritage subject; capitalization is not an institution."""
    if "museum_governance_action" in industry_signals(record):
        return True
    text = _editorial_context(record)
    if not any(term in text for term in INTERNATIONAL_MUSEUM_GOVERNANCE_TERMS):
        return False
    anchors = INTERNATIONAL_MUSEUM_ANCHOR_TERMS + ('smithsonian', 'louvre', 'guggenheim', 'rijksmuseum', 'atwater kent building')
    return any(re.search(r'\b' + re.escape(term) + r'\b', text) for term in anchors)


def niku_native_signals(record: dict) -> set[str]:
    """Bounded Norwegian headline recognition; discovery/rank only, never evidence."""
    try:
        host = urlsplit(record.get("url") or "").hostname or ""
    except ValueError:
        return set()
    if not host_matches(host, "niku.no"):
        return set()
    title = str(record.get("representativeTitle") or record.get("title") or "").casefold()
    subject = re.search(r"\b(?:arkeolog\w*|gravhaug\w*|kulturminn\w*|bergkunst\w*|utgravning\w*)\b", title)
    action = re.search(r"\b(?:viser spor|avdekk\w*|påvist|avslør\w*|nye funn|oppdag\w*)\b", title)
    signals = set()
    if subject and action:
        signals.add("archaeological_new_knowledge")
        if re.search(r"\b(?:georadar\w*|3d[- ]skanning\w*|laserskanning\w*)\b", title):
            signals.add("digital_heritage_practice")
    return signals


def international_heritage_signals(record: dict) -> set[str]:
    """Recognize an object plus a professional action, not English buzzwords alone."""
    text = _editorial_context(record)
    signals = niku_native_signals(record)
    heritage_object = bool(re.search(r"\b(?:cultural heritage|documentary heritage|manuscripts?|museums?|historic sites?|archaeolog\w*)\b", text))
    if (heritage_object or "heritage emergency fund" in text) and re.search(
        r"\b(?:emergency fund|emergency (?:response|rescue|preservation)|disaster (?:risk|response|recovery)|climate (?:resilience|challenge))\b", text
    ):
        signals.add("heritage_emergency_response")
    if re.search(r"\b(?:documentary heritage|memory of the world)\b", text) and re.search(r"\b(?:prize|laureates?|award(?:ed)?)\b", text):
        signals.add("documentary_heritage_recognition")
    archaeological_object = re.search(r"\b(?:archaeolog\w*|cave art|rock art|ancient tombs?|ancient settlements?)\b", text)
    if archaeological_object and re.search(r"\b(?:discover(?:s|y|ies|ed|ing)?|excavation|new findings|reveals?|uncover(?:s|ed)?)\b", text):
        signals.add("archaeological_new_knowledge")
    cultural_property = re.search(r"\b(?:arti?facts?|artefacts?|antiquities|bronzes|cultural (?:objects|property)|indigenous (?:artifacts|remains)|ancestral remains)\b", text)
    return_action = re.search(r"\b(?:repatriat(?:e|es|ed|ing)|restitut(?:ed|ion agreement))\b", text) or re.search(
        r"\b(?:completes?|announces?|agrees?|begins?|orders?|approves?)\b.{0,80}\brepatriation\b", text)
    if cultural_property and return_action:
        signals.add('cultural_property_repatriation')
    if heritage_object and re.search(r"\b(?:digiti[sz](?:ation|ing|ed|e)|3d scanning|digital (?:preservation|reconstruction|archive))\b", text):
        signals.add("digital_heritage_practice")
    return signals


def is_high_value_record(record: dict) -> bool:
    if industry_signals(record):
        return True
    text = _editorial_context(record)
    return (
        any(term.lower() in text for term in HIGH_VALUE_TERMS)
        or bool(international_heritage_signals(record))
        or high_level_cultural_diplomacy_signal(record)
        or international_museum_governance_relevance(record)
        or heritage_governance_signal(record)["matched"]
    )


def evidence_claim_risk(record: dict) -> str:
    """Classify claim risk separately from editorial importance."""
    text = " ".join(str(record.get(key) or "") for key in ("title", "summary", "body", "notes")).lower()
    return "high" if any(term.lower() in text for term in HIGH_RISK_EVIDENCE_TERMS) else "ordinary"


def evidence_sources_qualified(record: dict, sources: list[dict]) -> bool:
    """Apply publication evidence rules without turning tier into news value."""
    usable = [source for source in sources if source.get("tier") in {"A", "B", "provisional_B"}]
    if any(source.get("tier") == "A" for source in usable):
        return True
    if evidence_claim_risk(record) == "high":
        b_domains = {
            (urlsplit(source.get("url", "")).hostname or "").lower()
            for source in usable
            if source.get("tier") == "B"
        }
        return len(b_domains) >= 2
    return bool(usable)


def classify_evidence_failure(record: dict, checked_sources: list[dict], *,
                              had_query_failure: bool, had_resolution_failure: bool,
                              publishable: list[dict]) -> str:
    """Classify why an upgrade did not reach the publication gate.

    The category describes the verification state, not the event's editorial
    value.  In particular, a high-value clue can remain ``source_unverified``
    or ``resolver_failed`` and therefore stay in needs_verification.
    """
    if publishable and evidence_claim_risk(record) == "high":
        return "high_risk_requires_independent_confirmation"
    transport_failures = {
        "network_timeout", "http_401", "http_403", "access_denied",
        "challenge_page", "empty_body",
    }
    for source in checked_sources:
        failure = source.get("failureClassification")
        if failure in transport_failures:
            return failure
    if had_query_failure:
        return "query_failed"
    for source in checked_sources:
        if source.get("error") in {"blocked_source", "search_wrapper", "source_unverified"}:
            return "blocked_or_low_quality_source"
        if source.get("failureClassification") == "article_body_fetched_semantic_mismatch":
            return "article_body_fetched_semantic_mismatch"
        if source.get("failureClassification") == "publisher_search_event_mismatch":
            return "publisher_search_event_mismatch"
    if had_resolution_failure:
        return "resolver_failed"
    return "no_reliable_evidence"


def _editorial_context(record: dict) -> str:
    parts = [str(record.get(key) or "") for key in ("title", "summary", "body", "notes", "institution", "publisher", "entity", "eventType", "location")]
    for domain in record.get("sourceDomains", []) if isinstance(record.get("sourceDomains"), list) else [record.get("sourceDomain", "")]:
        if domain:
            parts.append(str(domain))
    if record.get("sourcePublisherUrl"):
        parts.append(str(record["sourcePublisherUrl"]))
    for report in record.get("discoveryReports", []) if isinstance(record.get("discoveryReports"), list) else []:
        if isinstance(report, dict):
            parts.extend(str(report.get(key) or "") for key in ("title", "publisher", "sourceDomain", "publisherDomain"))
    for source in record.get("evidenceSources", []) if isinstance(record.get("evidenceSources"), list) else []:
        if isinstance(source, dict):
            parts.extend(str(source.get(key) or "") for key in ("name", "publisher", "publisherDomain"))
    return " ".join(part for part in parts if part).lower()


def high_level_cultural_diplomacy_signal(record: dict) -> bool:
    """Share the existing diplomacy rule with the routine-activity gate."""
    text = _editorial_context(record)

    def hit(terms):
        return any(term.lower() in text for term in terms)

    high_level_rep = hit(HIGH_LEVEL_REPRESENTATIVE_TERMS)
    foreign_national_rep = hit(FOREIGN_NATIONAL_REPRESENTATIVE_TERMS)
    national_cultural_object = hit(CULTURAL_DIPLOMACY_OBJECT_TERMS)
    museum_object = hit(("博物馆", "博物院", "纪念馆", "世界遗产", "文化遗产"))
    cultural_substance = hit(CULTURAL_DIPLOMACY_SUBSTANCE_TERMS)
    diplomatic_context = hit(DIPLOMATIC_CONTEXT_TERMS) or bool(re.search(r"(?:embassy|使馆|大使馆|外交|mfa|gov\.cn)", text))
    return (
        foreign_national_rep
        and high_level_rep
        and diplomatic_context
        and (national_cultural_object or museum_object)
        and (cultural_substance or (national_cultural_object and hit(("参观", "访问"))))
    )


def museum_collection_or_public_incident(record: dict) -> bool:
    """Recognize a concrete museum collection/public incident by its anchors."""
    text = _editorial_context(record)
    return (
        any(term.lower() in text for term in MUSEUM_INSTITUTION_TERMS)
        and any(term.lower() in text for term in COLLECTION_OBJECT_TERMS)
        and (
            any(term.lower() in text for term in PUBLIC_INCIDENT_TERMS)
            or any(term.lower() in text for term in COLLECTION_ACCOUNTABILITY_TERMS)
        )
    )


def heritage_governance_signal(record: dict) -> dict:
    """Identify substantive heritage governance without rewarding meetings alone."""
    text = _editorial_context(record)
    has_subject = any(term.lower() in text for term in HERITAGE_GOVERNANCE_SUBJECT_TERMS)
    has_action = any(term.lower() in text for term in HERITAGE_GOVERNANCE_ACTION_TERMS)
    has_national_scope = any(term.lower() in text for term in NATIONAL_GOVERNANCE_TERMS)
    substantive = has_subject and has_action
    return {
        "matched": substantive,
        "national": substantive and has_national_scope,
        "hasSubject": has_subject,
        "hasAction": has_action,
        "hasNationalScope": has_national_scope,
    }


def _coverage_domain_family(value: str) -> str:
    text = str(value or "").strip().lower()
    host = (urlsplit(text).hostname or "").lower() if "://" in text else ""
    value = host or text
    value = value.removeprefix("www.").removeprefix("m.")
    aliases = {
        "news.xinhuanet.com": "xinhuanet.com",
        "www.xinhuanet.com": "xinhuanet.com",
        "www.news.cn": "news.cn",
        "society.people.com.cn": "people.com.cn",
        "people.cctv.com": "cctv.com",
    }
    value = aliases.get(value, value)
    if "." in value:
        parts = value.split(".")
        if len(parts) >= 3 and parts[-2:] in (("com", "cn"), ("org", "cn"), ("gov", "cn"), ("co", "uk")):
            return ".".join(parts[-3:])
        return ".".join(parts[-2:])
    return compact(value)


def _coverage_source_type(row: dict, family: str) -> str:
    explicit = str(row.get("sourceClass") or row.get("sourceType") or "").strip().lower()
    if explicit:
        return explicit
    text = " ".join(str(row.get(key) or "") for key in ("name", "publisher", "sourceDomain", "publisherDomain", "url")).lower()
    if any(family == _coverage_domain_family(domain) or family.endswith(domain) for domain in PUBLIC_SALIENCE_CENTRAL_DOMAINS):
        return "central_media"
    if any(term in text for term in ("博物馆", "博物院", "文物局", "考古院", "考古所", "gov.cn", ".edu", ".ac.")):
        return "official_institution"
    if any(term in text for term in ("thepaper", "考古杂志", "艺术新闻", "专业媒体")):
        return "professional_media"
    if any(term in text for term in ("川观", "日报", "新闻网", "地方媒体")):
        return "local_mainstream"
    return "other_publisher"


def _coverage_rows(record: dict) -> list[dict]:
    rows = []
    for key in ("discoveryReports", "evidenceSources"):
        values = record.get(key)
        if isinstance(values, list):
            rows.extend(row for row in values if isinstance(row, dict))
    if rows:
        return rows
    for domain in record.get("publisherDomains", []) if isinstance(record.get("publisherDomains"), list) else []:
        rows.append({"publisherDomain": domain})
    return rows


def public_salience(record: dict) -> dict:
    """Measure independent public attention without rewarding raw repost counts."""
    families = {}
    dates = set()
    source_types = set()
    for row in _coverage_rows(record):
        origin = str(row.get("canonicalPublisherDomain") or row.get("originalPublisherDomain") or "").strip()
        value = origin or row.get("publisherDomain") or row.get("sourceDomain") or row.get("publisher") or row.get("url") or ""
        family = _coverage_domain_family(str(value))
        if not family:
            continue
        families.setdefault(family, row)
        published = parse_date(str(row.get("publishedDate") or row.get("date") or ""))
        if published:
            dates.add(published.isoformat())
        source_types.add(_coverage_source_type(row, family))
    independent = len(families)
    if independent >= 5 or (len(dates) >= 2 and independent >= 2):
        level = "sustained_public_attention"
    elif independent >= 3 and len(source_types) >= 2:
        level = "cross_media_attention"
    else:
        level = "normal"
    return {
        "level": level,
        "independentCoverageCount": independent,
        "publisherDiversity": independent,
        "sourceTypeDiversity": len(source_types),
        "coverageDates": sorted(dates),
        "sourceTypes": sorted(source_types),
        "reason": level if level != "normal" else "limited_or_unconfirmed_independent_coverage",
    }


from automation.daily_scope import daily_scope_rejection


def editorial_priority(record: dict, required_date: date | None = None) -> dict:
    """Score news value before evidence qualification, without using source tier."""
    title = record.get("title", "") or ""
    context_parts = [title]
    for key in ("summary", "body", "notes", "institution", "publisher", "entity", "eventType", "location"):
        if record.get(key):
            context_parts.append(str(record[key]))
    for domain in record.get("sourceDomains", []) if isinstance(record.get("sourceDomains"), list) else [record.get("sourceDomain", "")]:
        if domain:
            context_parts.append(str(domain))
    for report in record.get("discoveryReports", []) if isinstance(record.get("discoveryReports"), list) else []:
        if isinstance(report, dict) and report.get("title"):
            context_parts.append(str(report["title"]))
    text = " ".join(context_parts).lower()
    score = 20
    reasons = []

    def hit(terms):
        return any(term.lower() in text for term in terms)

    international_signals = international_heritage_signals(record)
    policy = hit(POLICY_PRIORITY_TERMS)
    national_policy = policy and hit(NATIONAL_POLICY_TERMS)
    major_discovery = hit(MAJOR_DISCOVERY_TERMS)
    archaeology_discovery = (hit(ARCHAEOLOGY_DISCOVERY_TERMS) and hit(("考古", "遗址", "墓", "文物"))) or "archaeological_new_knowledge" in international_signals or "archaeological_discovery_action" in industry_signals(record)
    security = hit(SECURITY_PRIORITY_TERMS) or "museum_security_event" in industry_signals(record)
    museum_collection_incident = museum_collection_or_public_incident(record)
    object_actions = object_action_signals(record)
    repatriation = hit(REPATRIATION_TERMS) or "cultural_property_repatriation" in international_signals or "cultural_object_return_action" in object_actions
    heritage = hit(HERITAGE_RECOGNITION_TERMS) or "documentary_heritage_recognition" in international_signals
    museum_project = hit(MUSEUM_PROJECT_TERMS)
    digital = hit(DIGITAL_PRIORITY_TERMS) or "digital_heritage_practice" in international_signals
    cooperation = hit(COOPERATION_TERMS)
    museum_governance = international_museum_governance_relevance(record)
    heritage_governance = heritage_governance_signal(record)
    routine = hit(ROUTINE_PRIORITY_TERMS)
    official_diplomatic_source = bool(re.search(r"(?:embassy|使馆|大使馆|外交|mfa|gov\.cn)", text))
    high_level_cultural_diplomacy = high_level_cultural_diplomacy_signal(record)
    salience = public_salience(record)

    if "heritage_emergency_response" in international_signals:
        score += 36
        reasons.append("heritage_emergency_response")
    if national_policy:
        score += 58
        reasons.append("national_or_industry_policy")
    elif policy:
        score += 42
        reasons.append("policy_or_governance_update")
    if major_discovery:
        score += 48
        reasons.append("major_archaeological_or_heritage_discovery_signal")
    elif archaeology_discovery:
        score += 34
        reasons.append("substantive_archaeological_discovery_or_new_knowledge")
    if security:
        score += 43
        reasons.append("museum_or_cultural_property_security_event")
    if museum_collection_incident:
        if not security:
            score += 43
        reasons.append("museum_collection_or_public_incident")
    if repatriation:
        score += 36
        reasons.append("repatriation_or_recovery_update")
    if heritage:
        score += 36
        reasons.append("heritage_recognition_or_world_heritage_update")
    if museum_project:
        score += 28
        reasons.append("significant_museum_or_exhibition_project")
        if hit(MUSEUM_SCALE_TERMS):
            score += 20
            reasons.append("substantive_audience_or_operation_data")
    if "collection_conservation_outcome" in object_actions:
        # A formally reported conservation result is an industry milestone,
        # not merely a mention of technical methods. Use the existing
        # substantive-outcome class and avoid stacking the generic digital bonus.
        score += 34
        reasons.append("substantive_collection_conservation_outcome")
    elif digital:
        score += 24
        reasons.append("substantive_digital_or_technology_project")
    if cooperation:
        score += 20
        reasons.append("meaningful_institutional_or_international_cooperation")
    if museum_governance:
        score += 42
        reasons.append("museum_or_cultural_institution_governance")
    if heritage_governance["matched"]:
        if heritage_governance["national"]:
            score += 42
            reasons.append("national_heritage_safety_or_governance")
        else:
            score += 30
            reasons.append("substantive_heritage_governance")
    if high_level_cultural_diplomacy:
        score += 52
        reasons.append("high_level_cultural_diplomacy")
    salience_eligible = (
        museum_collection_incident or security or policy or archaeology_discovery or repatriation
        or heritage or (museum_project and hit(MUSEUM_SCALE_TERMS)) or digital or object_actions or cooperation or museum_governance
        or heritage_governance["matched"]
    )
    if salience_eligible and salience["level"] == "cross_media_attention":
        score += 10
        reasons.append("cross_media_attention")
    elif salience_eligible and salience["level"] == "sustained_public_attention":
        score += 16
        reasons.append("sustained_public_attention")
    if record.get("newDevelopment") is True:
        score += 12
        reasons.append("new_development")
    if required_date:
        tier = freshness_tier(required_date, record.get("publishedDate"))
        if tier == "primary_0_48h":
            score += 8
            reasons.append("primary_freshness")
        elif tier == "backfill_3_7d":
            score += 2
            reasons.append("backfill_freshness")
    if routine:
        # Routine labels alone do not erase a substantive policy, discovery,
        # security or heritage signal, but they prevent ordinary activities
        # from outranking core industry events merely because they are easy to verify.
        if high_level_cultural_diplomacy:
            penalty = 0
        else:
            penalty = 12 if (national_policy or major_discovery or archaeology_discovery or security or repatriation or heritage) else 30
        score -= penalty
        if penalty:
            reasons.append("routine_or_peripheral_activity_penalty")
    if not reasons:
        reasons.append("general_relevance_only")
    scope_rejection = daily_scope_rejection(record)
    if scope_rejection:
        score = 0
        reasons.append(scope_rejection)
    score = max(0, min(100, score))
    label = "high" if score >= 70 else "medium" if score >= 45 else "low"
    return {
        "score": score,
        "label": label,
        "reasons": reasons,
        "highLevelCulturalDiplomacy": high_level_cultural_diplomacy,
        "museumCollectionOrPublicIncident": museum_collection_incident,
        "heritageGovernance": heritage_governance,
        "publicSalience": salience,
        "independentCoverageCount": salience["independentCoverageCount"],
    }


def evaluate_candidate_pool(
    required_date: date,
    records: list[dict],
    raw_priority_counts: dict | None = None,
    raw_record_count: int | None = None,
    previous_rejections: list[dict] | None = None,
) -> dict:
    """Rank news value first, then apply transparent evidence/editorial gates."""
    evaluated = []
    rejection_guard_rows = []
    rejection_rows = previous_rejections if previous_rejections is not None else load_recent_editorial_rejections(required_date)
    ranked = sorted(
        records,
        key=lambda row: (
            editorial_priority(row, required_date)["score"],
            row.get("publishedDate", ""),
            row.get("title", ""),
        ),
        reverse=True,
    )
    for rank, original in enumerate(ranked, 1):
        record = dict(original)
        priority = editorial_priority(record, required_date)
        tier = freshness_tier(required_date, record.get("publishedDate"))
        reasons = []
        disposition = "candidate"
        if tier == "outside_window":
            reasons.append("outside_window")
            disposition = "rejected"
        if record.get("duplicateStatus") in {"same_day_duplicate", "historical_duplicate"}:
            reasons.append(record["duplicateStatus"])
            disposition = "rejected"
        if not is_relevant_record(record):
            reasons.append("not_wenbo_relevant")
            disposition = "rejected"
        scope_rejection = daily_scope_rejection(record)
        if scope_rejection:
            reasons.append(scope_rejection)
            disposition = "rejected"
        high_value = is_high_value_record(record)
        routine = any(term.lower() in (record.get("title", "") or "").lower() for term in ROUTINE_TERMS)
        if disposition != "rejected" and routine and not high_value:
            reasons.append("routine_or_promotional")
            disposition = "rejected"
        if disposition != "rejected" and tier == "backfill_3_7d" and not high_value:
            reasons.append("backfill_low_priority")
            disposition = "deferred"
        from automation.digest_discovery import is_digest_container
        if disposition != "rejected" and is_digest_container(record):
            reasons.append("multi_event_document_requires_expansion")
            disposition = "deferred"
        previous_rejection = None
        if disposition not in {"rejected", "deferred"}:
            previous_rejection = find_previous_editorial_rejection(
                required_date,
                record,
                previous_rejections=rejection_rows,
            )
            if previous_rejection:
                reasons.append("previous_editorial_rejection")
                disposition = "rejected"
                rejection_guard_rows.append({
                    "eventId": record.get("eventId"),
                    "title": record.get("representativeTitle") or record.get("title", ""),
                    **previous_rejection,
                })
        direct_url = record.get("url", "")
        evidence = source_info(direct_url) if direct_url else {"tier": "C", "blocked": True}
        initial_evidence = [{"url": direct_url, "tier": evidence.get("tier", "C")}] if direct_url else []
        # For these consequential action signals, a direct publisher domain
        # and a listing headline alone are not verified action evidence. Route
        # even A-grade sources through the normal body/semantic verification.
        action_verification = bool(object_action_signals(record))
        if disposition == "candidate" and (action_verification or record.get("isDigestItem") or evidence.get("blocked") or not evidence_sources_qualified(record, initial_evidence)):
            reasons.append("discovery_only_needs_evidence_upgrade")
            if action_verification:
                reasons.append("object_action_requires_original_verification")
            disposition = "needs_verification"
        if disposition == "candidate":
            disposition = "evidence_qualified"
        record["freshnessTier"] = tier
        record["highValueSignal"] = high_value
        record["filterReasons"] = reasons
        record["candidateDisposition"] = disposition
        record["evidenceTierAtDiscovery"] = evidence.get("tier", "C")
        if disposition == "evidence_qualified":
            # Direct A/B evidence is already publishable at discovery time.
            # Keep the same evidence-state contract used by the upgrade
            # executor so a direct fixed-panel radar hit can enter the same
            # final editorial pool without a second, artificial upgrade.
            record["evidenceSources"] = initial_evidence
            record["evidenceTierAfterUpgrade"] = evidence.get("tier", "C")
        record["claimRisk"] = evidence_claim_risk(record)
        record["editorialPriorityScore"] = priority["score"]
        record["editorialPriorityLabel"] = priority["label"]
        record["editorialReasons"] = priority["reasons"]
        record["highLevelCulturalDiplomacy"] = priority["highLevelCulturalDiplomacy"]
        record["museumCollectionOrPublicIncident"] = priority["museumCollectionOrPublicIncident"]
        record["heritageGovernance"] = priority["heritageGovernance"]
        record["publicSalience"] = priority["publicSalience"]
        record["independentCoverageCount"] = priority["independentCoverageCount"]
        record["editorialPriorityRank"] = rank
        record["previousEditorialRejection"] = bool(previous_rejection)
        record["previousEditorialRejectionDate"] = previous_rejection.get("rejectionDate") if previous_rejection else None
        record["previousEditorialRejectionOf"] = previous_rejection.get("rejectionEventId") if previous_rejection else None
        record["previousEditorialRejectionReason"] = previous_rejection.get("rejectionReason") if previous_rejection else None
        record["previousEditorialRejectionLedgerPath"] = previous_rejection.get("rejectionLedgerPath") if previous_rejection else None
        if disposition == "needs_verification":
            record["evidenceQueueClass"] = (
                "near_threshold_rescue"
                if near_threshold_rescue_eligible(record)
                else "priority"
                if record["editorialPriorityLabel"] == "high" or record["editorialPriorityScore"] >= MEDIUM_EVIDENCE_QUEUE_THRESHOLD
                else "not_queued"
            )
            record["nearThresholdRescueEligible"] = near_threshold_rescue_eligible(record)
        else:
            record["evidenceQueueClass"] = "not_eligible"
            record["nearThresholdRescueEligible"] = False
        record["evidenceUpgradeStatus"] = "queued" if disposition == "needs_verification" else "not_needed" if disposition == "evidence_qualified" else "not_eligible"
        evaluated.append(record)
    pool = [r for r in evaluated if r["candidateDisposition"] in {"evidence_qualified", "needs_verification"}]
    high_priority_queue = [
        r for r in pool
        if r["editorialPriorityLabel"] == "high" and r["candidateDisposition"] == "needs_verification"
    ]
    high_priority_queue.sort(key=lambda row: row["editorialPriorityScore"], reverse=True)
    medium_priority_queue = [
        r for r in pool
        if r["candidateDisposition"] == "needs_verification"
        and r["editorialPriorityLabel"] == "medium"
        and (
            r["editorialPriorityScore"] >= MEDIUM_EVIDENCE_QUEUE_THRESHOLD
            or r.get("nearThresholdRescueEligible")
        )
    ]
    medium_priority_queue.sort(key=lambda row: row["editorialPriorityScore"], reverse=True)
    provisional = [
        r for r in pool
        if r["candidateDisposition"] == "evidence_qualified"
        and r["freshnessTier"] == "primary_0_48h"
        and r["editorialPriorityLabel"] == "high"
    ]
    def counts(rows):
        from collections import Counter
        return dict(Counter(r.get("candidateDisposition") for r in rows))
    return {
        "records": evaluated,
        "pool": pool,
        "highPriorityEvidenceQueue": high_priority_queue,
        "mediumPriorityEvidenceQueue": medium_priority_queue,
        "provisionalWouldBeSelected": provisional,
        "summary": {
            "rawRecords": raw_record_count if raw_record_count is not None else len(records),
            "eventCandidateCount": len(records),
            "deduplicatedReports": sum(r.get("reportCount", 1) for r in records),
            "candidateEvaluationPool": len(pool),
            "evidenceQualified": sum(r["candidateDisposition"] == "evidence_qualified" for r in pool),
            "needsVerification": sum(r["candidateDisposition"] == "needs_verification" for r in pool),
            "highPriorityCandidates": sum(r["editorialPriorityLabel"] == "high" for r in pool),
            "highPriorityEvidenceQueue": len(high_priority_queue),
            "highPriorityNeedsVerification": len(high_priority_queue),
            "highPriorityEvidenceQueueEvents": len(high_priority_queue),
            "mediumPriorityEvidenceQueueEvents": len(medium_priority_queue),
            "previousEditorialRejectionCount": len(rejection_guard_rows),
            "evidenceUpgradeAttempted": 0,
            "evidenceUpgradeQualified": 0,
            "evidenceUpgradeFailed": 0,
            "evidenceUpgradeAmbiguous": 0,
            "rejected": sum(r["candidateDisposition"] == "rejected" for r in evaluated),
            "deferred": sum(r["candidateDisposition"] == "deferred" for r in evaluated),
            "provisionalWouldBeSelected": len(provisional),
            "editorialPriorityCounts": {
                "high": sum(r["editorialPriorityLabel"] == "high" for r in evaluated),
                "medium": sum(r["editorialPriorityLabel"] == "medium" for r in evaluated),
                "low": sum(r["editorialPriorityLabel"] == "low" for r in evaluated),
            },
            "eventCandidatePriorityCounts": {
                "high": sum(r["editorialPriorityLabel"] == "high" for r in evaluated),
                "medium": sum(r["editorialPriorityLabel"] == "medium" for r in evaluated),
                "low": sum(r["editorialPriorityLabel"] == "low" for r in evaluated),
            },
            "rawRecordPriorityCounts": raw_priority_counts or {},
            "dispositionCounts": counts(evaluated),
        },
        "previousEditorialRejectionGuard": {
            "windowDays": PREVIOUS_EDITORIAL_REJECTION_WINDOW_DAYS,
            "checkedRecentRejections": len(rejection_rows),
            "blockedEvents": rejection_guard_rows,
        },
    }


def official_rss_cards(page: str, spec: dict):
    """Return only first-party RSS item links and their own stated publication dates."""
    root = ElementTree.fromstring(page)
    if _xml_local_name(root.tag) != "rss":
        raise ValueError("expected publisher RSS document")
    for item in root.findall("./channel/item"):
        title = _xml_text(item, ("title",))
        url = _xml_text(item, ("link",))
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        if not title or parts.scheme != "https" or not host_matches(parts.hostname or "", spec["domain"]) or parts.path in ("", "/", "/feed", "/feed/"):
            continue
        yield title, url, _xml_text(item, ("pubdate",))


def scan_page(spec: dict, start: date, end: date) -> tuple[dict, list[dict]]:
    status = {"sourceId": spec["sourceId"], "name": spec["name"], "scope": spec["scope"], "url": spec["url"], "status": "fetch_failed", "linksSeen": 0, "datedLinks": 0, "outsideWindow": 0, "undatedLinks": 0, "rawResults": 0, "windowResults": 0, "note": ""}
    try:
        page = fetch(spec["url"])
    except Exception as exc:
        status["note"] = str(exc)
        return status, []
    status["status"] = "checked"
    records = []
    rss = spec.get("format") == "rss"
    structured = rss or spec['sourceId'] in ('icom-news', 'iccrom-news')
    try:
        entries = list(official_rss_cards(page, spec)) if rss else (news_cards(page, spec) if structured else [(title, url, title) for title, url in links(page, spec['url'])])
    except (ValueError, ElementTree.ParseError) as exc:
        status["status"] = "parse_failed"
        status["note"] = f"RSS parsing failed: {exc}"
        return status, []
    for anchor_title, url, date_text in entries:
        status["linksSeen"] += 1
        published = parse_feed_date(date_text) if rss else (parse_date(date_text) if structured else (parse_date(url) or parse_date(date_text)))
        if not published:
            status["undatedLinks"] += 1
            continue
        status["datedLinks"] += 1
        if published <= end:
            status['latestPublishedDate'] = max(status.get('latestPublishedDate') or '', published.isoformat())
        status["rawResults"] += 1
        if not (start <= published <= end):
            status["outsideWindow"] += 1
            continue
        record = {
            "title": anchor_title.strip(),
            "publishedDate": published.isoformat(),
            "url": url,
            "discoveredVia": spec["sourceId"],
            "discoverySourceType": "source_scan",
            "scope": spec["scope"],
            "sourceDomain": spec["domain"],
        }
        records.append(record)
    if structured:
        # A listing date is discovery evidence, not article verification.
        for record in records:
            record['publicationDateBasis'] = 'source_listing'
    status["windowResults"] = len(records)
    if not status["datedLinks"]:
        status["status"] = "parse_failed"
        status["note"] = "入口可访问，但未解析到带发布日期的新闻；不能据此判断没有更新，需补查栏目或文章详情。"
    return status, records


def scan_sources(specs: list[dict], start: date, end: date) -> tuple[list[dict], list[dict]]:
    """Bound source concurrency and retain per-source freshness/failure evidence."""
    def scan(spec):
        started, clock = now_cn(), time.monotonic()
        try:
            status, records = scan_page(spec, start, end)
        except Exception as exc:
            status, records = ({"sourceId": spec["sourceId"], "name": spec["name"],
                                "scope": spec["scope"], "url": spec["url"],
                                "status": "parse_failed", "windowResults": 0, "rawResults": 0,
                                "linksSeen": 0, "datedLinks": 0, "outsideWindow": 0, "undatedLinks": 0,
                                "note": f"{type(exc).__name__}: {exc}"}, [])
        status = dict(status, checkedAt=started, completedAt=now_cn(),
                      elapsedSeconds=round(time.monotonic() - clock, 3),
                      windowStart=start.isoformat(), windowEnd=end.isoformat())
        return status, records
    statuses, records = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for status, found in pool.map(scan, specs):
            statuses.append(status)
            records.extend(found)
    return statuses, records


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def load_history(required_date: date) -> list[dict]:
    rows = []
    daily_dir = ROOT / "content" / "日报"
    for path in sorted(daily_dir.glob("????-??-??.md")):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        # The report being replayed is not historical evidence.  Including it
        # here would label a just-discovered item as a historical duplicate of
        # the very report the replay is meant to evaluate.
        if required_date - timedelta(days=30) <= day < required_date:
            try:
                from build import parse_md
                parsed = parse_md(path)
            except Exception:
                continue
            for item_index, item in enumerate(parsed.get("ordered_items") or parsed.get("domestic", []) + parsed.get("international", []), 1):
                row = {
                    "title": item.get("title", ""),
                    "body": item.get("body", ""),
                    "notes": item.get("commentary", ""),
                    "publishedDate": parsed.get("date", ""),
                    "url": (item.get("sources") or [{}])[0].get("url", ""),
                    "historicalSource": "published_daily_markdown",
                    "historicalItemId": f"{day.isoformat()}#item{item_index}",
                }
                identity = canonical_event_identity(row)
                if identity:
                    row["canonicalIdentity"] = identity
                    row["historicalCanonicalEventId"] = "published-" + hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
                rows.append(row)
    return rows


def load_recent_editorial_rejections(
    required_date: date,
    window_days: int = PREVIOUS_EDITORIAL_REJECTION_WINDOW_DAYS,
) -> list[dict]:
    """Load recent explicit editorial rejections without treating them as history.

    Published history answers whether an event has already been reported.  A
    rejection ledger answers a different question: whether the same event was
    recently reviewed and deliberately declined.  Keeping this index separate
    prevents a low-value repeat from re-entering the evidence queue while
    preserving the possibility of a later substantive development.
    """
    if window_days < 1:
        return []
    ledger_dir = ROOT / "content" / "候选"
    lower_bound = required_date - timedelta(days=window_days)
    rows = []
    for path in sorted(ledger_dir.glob("????-??-??.json")):
        try:
            ledger_day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if not lower_bound <= ledger_day < required_date:
            continue
        payload = load_json(path, {})
        if not isinstance(payload, dict):
            continue
        for candidate in payload.get("candidates", []):
            if not isinstance(candidate, dict):
                continue
            decision = candidate.get("finalEditorialDecision") or candidate.get("decision")
            if decision != "rejected":
                continue
            row = dict(candidate)
            row["rejectionDate"] = ledger_day.isoformat()
            row["rejectionLedgerPath"] = str(path.relative_to(ROOT)).replace("\\", "/")
            row["rejectionReason"] = (
                candidate.get("finalEditorialReason")
                or candidate.get("decisionReason")
                or "previous editorial rejection"
            )
            # Candidate ledgers use discoveryUrl while event rows use url.
            row.setdefault("url", candidate.get("discoveryUrl", ""))
            rows.append(row)
    return rows


def previous_editorial_rejection_relation(
    current: dict,
    previous: dict,
) -> tuple[str, str] | None:
    """Return a conservative match to a recent rejected editorial event."""
    if substantive_new_development(current, previous):
        return None
    if current.get("eventId") and previous.get("eventId") and current["eventId"] == previous["eventId"]:
        return ("previous_editorial_rejection", "same stable eventId was recently rejected")
    relation = duplicate_relation(current, previous)
    if relation and relation[0] in {"same_day_duplicate", "historical_duplicate"}:
        return ("previous_editorial_rejection", "same canonical event was recently rejected")
    return None


def find_previous_editorial_rejection(
    required_date: date,
    current: dict,
    previous_rejections: list[dict] | None = None,
    window_days: int = PREVIOUS_EDITORIAL_REJECTION_WINDOW_DAYS,
) -> dict | None:
    """Find the most recent rejected counterpart, if no new development exists."""
    rows = previous_rejections if previous_rejections is not None else load_recent_editorial_rejections(required_date, window_days)
    matches = []
    for previous in rows:
        relation = previous_editorial_rejection_relation(current, previous)
        if relation:
            matches.append((previous.get("rejectionDate", ""), previous, relation))
    if not matches:
        return None
    _, previous, relation = sorted(matches, key=lambda item: item[0], reverse=True)[0]
    return {
        "status": relation[0],
        "reason": relation[1],
        "rejectionDate": previous.get("rejectionDate"),
        "rejectionLedgerPath": previous.get("rejectionLedgerPath"),
        "rejectionEventId": previous.get("eventId"),
        "rejectionTitle": record_title(previous),
        "rejectionReason": previous.get("rejectionReason"),
        "windowDays": window_days,
    }


def near_threshold_rescue_eligible(event: dict) -> bool:
    """Identify a fresh, substantive medium event for the bounded rescue lane."""
    score = event.get("editorialPriorityScore", 0)
    if event.get("candidateDisposition") != "needs_verification":
        return False
    if event.get("editorialPriorityLabel") != "medium":
        return False
    if not isinstance(score, (int, float)) or not NEAR_THRESHOLD_RESCUE_MIN_SCORE <= score <= NEAR_THRESHOLD_RESCUE_MAX_SCORE:
        return False
    if event.get("freshnessTier") != "primary_0_48h":
        return False
    reasons = set(event.get("editorialReasons") or [])
    return bool(reasons - NEAR_THRESHOLD_RESCUE_EXCLUDED_REASONS)


def select_evidence_upgrade_queue(events: list[dict]) -> dict:
    """Build the normal queue plus a small, explicit near-threshold rescue lane."""
    normal = [
        event for event in events
        if event.get("candidateDisposition") == "needs_verification"
        and (event.get("editorialPriorityLabel") == "high" or event.get("editorialPriorityScore", 0) >= MEDIUM_EVIDENCE_QUEUE_THRESHOLD)
    ]
    rescue_eligible = [event for event in events if near_threshold_rescue_eligible(event) and event not in normal]
    rescue_eligible.sort(key=lambda row: (row.get("editorialPriorityScore", 0), row.get("publishedDate", ""), row.get("title", "")), reverse=True)
    rescue = rescue_eligible[:NEAR_THRESHOLD_RESCUE_MAX_ATTEMPTS]
    queued = []
    seen = set()
    for event in normal + rescue:
        event_id = event.get("eventId")
        if event_id in seen:
            continue
        seen.add(event_id)
        event["evidenceQueueClass"] = "near_threshold_rescue" if event in rescue else "priority"
        event["nearThresholdRescueEligible"] = event in rescue_eligible
        event["nearThresholdRescueAttempted"] = event in rescue
        queued.append(event)
    for event in rescue_eligible:
        if event not in rescue:
            event["nearThresholdRescueEligible"] = True
            event["nearThresholdRescueAttempted"] = False
            event["nearThresholdRescueSkipped"] = "daily_rescue_cap"
    return {
        "events": queued,
        "normalCount": len(normal),
        "rescueEligibleCount": len(rescue_eligible),
        "rescueAttemptedCount": len(rescue),
        "rescueSkippedByCap": max(0, len(rescue_eligible) - len(rescue)),
        "rescueCap": NEAR_THRESHOLD_RESCUE_MAX_ATTEMPTS,
        "minScore": NEAR_THRESHOLD_RESCUE_MIN_SCORE,
        "maxScore": NEAR_THRESHOLD_RESCUE_MAX_SCORE,
    }


def build_query_family_summary(report_records: list[dict], query_audits: list[dict], event_candidates: list[dict], evaluated_events: list[dict]) -> dict:
    """Summarize the marginal contribution of each executable query family.

    ``firstDiscoveryEventCount`` is deliberately defined after global event
    aggregation: an event returned by several families is credited once, to
    the first family represented in the audit order.  This keeps family
    results useful for recall review without pretending that overlapping
    search results are independent news items.
    """
    family_order = [family["id"] for family in QUERY_FAMILIES]
    family_order.extend(sorted({a.get("queryFamily") for a in (query_audits or []) if a.get("queryFamily")} - set(family_order)))
    family_rank = {family_id: index for index, family_id in enumerate(family_order)}
    audits_by_family = {family_id: [] for family_id in family_order}
    for audit in query_audits or []:
        family_id = audit.get("queryFamily")
        if family_id in audits_by_family:
            audits_by_family[family_id].append(audit)
    event_family_map = {}
    for event in event_candidates:
        families = {
            report.get("queryFamily")
            for report in event.get("discoveryReports", [])
            if report.get("queryFamily") in family_rank
        }
        if families:
            event_family_map[event.get("eventId")] = families
    event_by_id = {event.get("eventId"): event for event in evaluated_events}
    result = {}
    for family_id in family_order:
        audits = audits_by_family[family_id]
        rows = [row for row in report_records if row.get("queryFamily") == family_id]
        event_ids = {
            row.get("eventId")
            for row in rows
            if row.get("eventId") in event_family_map
        }
        first_seen = {
            event_id
            for event_id in event_ids
            if min(event_family_map[event_id], key=lambda value: family_rank[value]) == family_id
        }
        family_events = [event_by_id[event_id] for event_id in event_ids if event_id in event_by_id]
        dispositions = [event.get("candidateDisposition") for event in family_events]
        result[family_id] = {
            "status": query_audit_status(audits),
            "queriesAttempted": len(audits),
            "queriesSucceeded": sum(bool(audit.get("success")) for audit in audits),
            "queriesFailed": sum(not bool(audit.get("success")) for audit in audits),
            "returnedResults": sum(int(audit.get("returnedResultCount") or 0) for audit in audits),
            "acceptedRawRecords": sum(int(audit.get("acceptedRawCount") or 0) for audit in audits),
            "rawRecords": len(rows),
            "sameDayDuplicateRecords": sum(row.get("duplicateStatus") == "same_day_duplicate" for row in rows),
            "historicalDuplicateRecords": sum(row.get("duplicateStatus") == "historical_duplicate" for row in rows),
            "irrelevantNoiseRecords": sum(not is_relevant_record(row) for row in rows),
            "uniqueEventsTouched": len(event_ids),
            "firstDiscoveryEventCount": len(first_seen),
            "historicalDuplicateEvents": sum(event.get("duplicateStatus") == "historical_duplicate" for event in family_events),
            "evidenceUpgradeCandidates": sum(disposition in {"needs_verification", "evidence_qualified"} for disposition in dispositions),
        }
    return result


def summarize_fixed_panel_radar(radar_audit: dict | None, event_candidates: list[dict], evaluated_events: list[dict]) -> dict:
    """Reconcile same-day fixed-panel radar seeds at event level."""
    base = dict(radar_audit or {})
    base.pop("_records", None)
    seed_rows = base.get("seeds") if isinstance(base.get("seeds"), list) else []
    event_by_id = {row.get("eventId"): row for row in evaluated_events if row.get("eventId")}
    seed_events = []
    for seed in seed_rows:
        record_id = seed.get("monitoringRecordId") if isinstance(seed, dict) else None
        matches = [
            event for event in event_candidates
            if any(report.get("monitoringRecordId") == record_id for report in event.get("discoveryReports", []))
        ]
        if not matches:
            continue
        event = matches[0]
        event_id = event.get("eventId")
        event_reports = event.get("discoveryReports", [])
        already = any(report.get("discoverySourceType") != "fixed_panel_radar" for report in event_reports)
        seed_events.append({
            "monitoringRecordId": record_id,
            "eventId": event_id,
            "title": event.get("representativeTitle") or event.get("title", ""),
            "alreadyDiscovered": already,
            "candidateDisposition": event_by_id.get(event_id, {}).get("candidateDisposition"),
        })
    base.update({
        "seedCount": len(seed_rows),
        "matchedEventCount": len(seed_events),
        "fixedRadarSeeds": len(seed_rows),
        "fixedRadarAlreadyDiscovered": sum(row["alreadyDiscovered"] for row in seed_events),
        "fixedRadarNewToDaily": sum(not row["alreadyDiscovered"] for row in seed_events),
        "fixedRadarEvidenceQualified": sum(row.get("candidateDisposition") == "evidence_qualified" for row in seed_events),
        "fixedRadarSelected": 0,
        "eventMatches": seed_events,
    })
    return base


def build_audit(required_date: date, raw_records: list[dict], scan_statuses: list[dict], query_results: list[dict], query_audits: list[dict] | None = None, perform_evidence_upgrade: bool = False, radar_audit: dict | None = None) -> dict:
    start = required_date - timedelta(days=6)
    history = load_history(required_date)
    combined = []
    radar_records = [
        row for row in (radar_audit or {}).get("_records", [])
        if isinstance(row, dict)
    ]
    seen_urls = set()
    for record in raw_records + query_results + radar_records:
        url = canonical_url(record.get("url") or record.get("discoveryUrl") or "")
        document_key = (url, record.get("contentItemId") or record.get("content_item_id") or "")
        if url and document_key in seen_urls:
            # A monitoring item may already be present in the morning query
            # snapshot. Preserve the radar report as provenance even when
            # its canonical URL is identical; event aggregation will merge
            # the reports into one event candidate.
            if record.get("discoverySourceType") != "fixed_panel_radar":
                continue
            record = dict(record)
            record["duplicateOrigin"] = "same_url_fixed_panel_radar"
        if url:
            seen_urls.add(document_key)
        record = dict(record)
        record.setdefault("discoveredAt", now_cn())
        combined.append(record)
    same_day = historical = developments = 0
    annotated = []
    relation_index: dict[tuple[str, str], dict[int, dict]] = {}
    history_order = len(combined)
    for history_index, previous in enumerate(history):
        _index_relation_row(previous, history_order + history_index, relation_index)
    for record_index, record in enumerate(combined):
        relation = None
        predecessors = _indexed_relation_candidates(record, relation_index)
        # Published history is the authority. A same-batch title variant must
        # not intercept the match and hide the already-published event root.
        predecessors.sort(key=lambda row: row.get("historicalSource") != "published_daily_markdown")
        for previous in predecessors:
            relation = duplicate_relation(record, previous)
            if relation:
                break
        if relation:
            status, reason = relation
            if previous.get("historicalSource") == "published_daily_markdown" and status == "same_day_duplicate":
                status = "historical_duplicate"
            record["duplicateStatus"] = status
            record["duplicateReason"] = reason
            record["duplicateOf"] = (
                previous.get("historicalCanonicalEventId")
                or previous.get("historicalItemId")
                or previous.get("canonicalEventId")
                or previous.get("title")
            )
            record["duplicateOfTitle"] = previous.get("title", "")
            record["newDevelopment"] = status == "new_development"
            if status == "same_day_duplicate":
                same_day += 1
            elif status == "historical_duplicate":
                historical += 1
            elif status == "new_development":
                developments += 1
        else:
            record.setdefault("duplicateStatus", "unique_event")
            record.setdefault("newDevelopment", False)
        annotated.append(record)
        _index_relation_row(record, record_index, relation_index)
    raw_priority_counts = {"high": 0, "medium": 0, "low": 0}
    for row in annotated:
        raw_priority_counts[editorial_priority(row, required_date)["label"]] += 1
    report_records = annotated
    event_candidates = aggregate_event_candidates(report_records)
    evaluation = evaluate_candidate_pool(required_date, event_candidates, raw_priority_counts=raw_priority_counts, raw_record_count=len(report_records))
    if perform_evidence_upgrade:
        upgrade = run_evidence_upgrade(required_date, evaluation["records"])
        evaluation["summary"]["evidenceUpgradeAttempted"] = upgrade["attempted"]
        evaluation["summary"]["evidenceUpgradeQualified"] = upgrade["qualified"]
        evaluation["summary"]["evidenceUpgradeFailed"] = upgrade["failed"]
        evaluation["summary"]["evidenceUpgradeAmbiguous"] = upgrade["ambiguous"]
        evaluation["summary"]["evidenceUpgradeQueue"] = upgrade["queue"]
        evaluation["pool"] = [row for row in evaluation["records"] if row["candidateDisposition"] in {"evidence_qualified", "needs_verification"}]
        evaluation["highPriorityEvidenceQueue"] = [row for row in evaluation["pool"] if row["candidateDisposition"] == "needs_verification" and row["editorialPriorityLabel"] == "high"]
        evaluation["mediumPriorityEvidenceQueue"] = [
            row for row in evaluation["pool"]
            if row["candidateDisposition"] == "needs_verification"
            and row["editorialPriorityLabel"] == "medium"
            and (
                row["editorialPriorityScore"] >= MEDIUM_EVIDENCE_QUEUE_THRESHOLD
                or row.get("nearThresholdRescueEligible")
            )
        ]
        evaluation["highPriorityEvidenceQueue"].sort(key=lambda row: row["editorialPriorityScore"], reverse=True)
        evaluation["mediumPriorityEvidenceQueue"].sort(key=lambda row: row["editorialPriorityScore"], reverse=True)
        evaluation["summary"]["candidateEvaluationPool"] = len(evaluation["pool"])
        evaluation["summary"]["evidenceQualified"] = sum(row["candidateDisposition"] == "evidence_qualified" for row in evaluation["pool"])
        evaluation["summary"]["needsVerification"] = sum(row["candidateDisposition"] == "needs_verification" for row in evaluation["pool"])
        evaluation["summary"]["highPriorityCandidates"] = sum(row["editorialPriorityLabel"] == "high" for row in evaluation["pool"])
        evaluation["summary"]["highPriorityEvidenceQueue"] = len(evaluation["highPriorityEvidenceQueue"])
        evaluation["summary"]["highPriorityNeedsVerification"] = len(evaluation["highPriorityEvidenceQueue"])
        evaluation["summary"]["highPriorityEvidenceQueueEvents"] = len(evaluation["highPriorityEvidenceQueue"])
        evaluation["summary"]["mediumPriorityEvidenceQueueEvents"] = len(evaluation["mediumPriorityEvidenceQueue"])
        evaluation["summary"]["provisionalWouldBeSelected"] = sum(
            row["candidateDisposition"] == "evidence_qualified"
            and row["freshnessTier"] == "primary_0_48h"
            and row["editorialPriorityLabel"] == "high"
            for row in evaluation["pool"]
        )
        evaluation["provisionalWouldBeSelected"] = [
            row for row in evaluation["pool"]
            if row["candidateDisposition"] == "evidence_qualified"
            and row["freshnessTier"] == "primary_0_48h"
            and row["editorialPriorityLabel"] == "high"
        ]
        evaluation["summary"]["dispositionCounts"] = {
            disposition: sum(row.get("candidateDisposition") == disposition for row in evaluation["records"])
            for disposition in {row.get("candidateDisposition") for row in evaluation["records"]}
        }
    evaluated_events = evaluation["records"]
    resolver_reflow = {"records": [], "events": [], "evaluation": {"records": []}}
    if perform_evidence_upgrade:
        resolver_reflow = reflow_resolver_discovered_candidates(
            required_date,
            locals().get("upgrade", {}).get("resolverDiscoveredCandidates", []),
            evaluated_events,
        )
        evaluation["resolverDiscoveredCandidates"] = resolver_reflow["records"]
        evaluation["resolverDiscoveredEvents"] = resolver_reflow["events"]
        evaluation["resolverReflow"] = resolver_reflow["evaluation"]
    final_guard_result = final_historical_guard(required_date, evaluation["records"])
    evaluation["records"] = final_guard_result["records"]
    evaluation["finalHistoricalGuard"] = final_guard_result["audit"]
    refresh_evaluation_views(evaluation)
    evaluated_events = evaluation["records"]
    event_by_id = {row.get("eventId"): row for row in evaluated_events}
    for report in report_records:
        event = event_by_id.get(report.get("eventId"))
        if event:
            report["eventCandidateDisposition"] = event.get("candidateDisposition")
            report["eventEditorialPriorityScore"] = event.get("editorialPriorityScore")
            report["eventEditorialPriorityLabel"] = event.get("editorialPriorityLabel")
    domestic = [row for row in report_records if row.get("scope", "domestic") != "international"]
    international = [row for row in report_records if row.get("scope") == "international"]
    def stats(rows):
        historical = [r for r in rows if r.get("duplicateStatus") == "historical_duplicate"]
        return {
            "rawResults": len(rows),
            "sameDayDuplicateRecords": sum(r.get("duplicateStatus") == "same_day_duplicate" for r in rows),
            "historicalDuplicateRecords": len(historical),
            "historicalDuplicateCanonicalTargets": len({r.get("duplicateOf") for r in historical if r.get("duplicateOf")}),
            "newDevelopmentRecords": sum(r.get("duplicateStatus") == "new_development" for r in rows),
            "deduplicatedResults": sum(r.get("duplicateStatus") in {"unique_event", "new_development"} for r in rows),
        }
    historical_rows = [r for r in report_records if r.get("duplicateStatus") == "historical_duplicate"]
    final_editorial_pool = build_final_editorial_pool(
        evaluation,
        historical_duplicate_count=len({r.get("duplicateOf") for r in historical_rows if r.get("duplicateOf")}),
        final_guard=final_guard_result["audit"],
    )
    query_family_summary = build_query_family_summary(
        report_records,
        query_audits or [],
        event_candidates,
        evaluated_events,
    )
    fixed_panel_radar = summarize_fixed_panel_radar(radar_audit, event_candidates, evaluated_events)
    return {
        "schema": "daily-discovery-v1",
        "date": required_date.isoformat(),
        "windowStart": start.isoformat(),
        "windowEnd": required_date.isoformat(),
        "cutoffTimezone": "Asia/Shanghai",
        "sourceScans": scan_statuses,
        "queryFamilies": [dict(f, queries=list(f["queries"])) for f in QUERY_FAMILIES],
        "queryAuditStatus": query_audit_status(query_audits),
        "queryResults": query_results,
        "queryAudits": query_audits or [],
        "queryFamilySummary": query_family_summary,
        "records": report_records,
        "candidateEvaluation": {
            "summary": evaluation["summary"],
            "finalEditorialPool": final_editorial_pool,
            "finalHistoricalGuard": final_guard_result["audit"],
            "eventCandidates": [
                {
                    "eventId": row.get("eventId"),
                    "representativeTitle": row.get("representativeTitle"),
                    "publishedDate": row.get("publishedDate"),
                    "scope": row.get("scope"),
                    "reportCount": row.get("reportCount"),
                    "queryFamilies": row.get("queryFamilies"),
                    "sourceDomains": row.get("sourceDomains"),
                    "publisherDomains": row.get("publisherDomains"),
                    "discoveryReports": row.get("discoveryReports"),
                    **{key: row.get(key) for key in ("contentItemId", "isDigestItem", "sourceDocumentTitle", "publicationDateBasis", "eventDate", "eventDateStatus", "sourceRegionLabel") if key in row},
                }
                for row in event_candidates
            ],
            "pool": [
                {k: row.get(k) for k in ("eventId", "title", "representativeTitle", "url", "publishedDate", "scope", "reportCount", "sourceDomains", "publisherDomains", "freshnessTier", "candidateDisposition", "claimRisk", "evidenceTierAtDiscovery", "evidenceTierAfterUpgrade", "filterReasons", "editorialPriorityScore", "editorialPriorityLabel", "editorialReasons", "highLevelCulturalDiplomacy", "museumCollectionOrPublicIncident", "publicSalience", "independentCoverageCount", "editorialPriorityRank", "evidenceQueueClass", "nearThresholdRescueEligible", "nearThresholdRescueAttempted", "previousEditorialRejection", "previousEditorialRejectionDate", "previousEditorialRejectionOf", "previousEditorialRejectionReason", "previousEditorialRejectionLedgerPath", "evidenceUpgradeStatus", "evidenceUpgradeAttempted", "evidenceUpgradeResult", "evidenceFailureReason", "evidenceFailureType", "evidenceSources", "evidenceUpgradeQueries", "evidenceUpgradeSourcesChecked", "evidenceResolutionAttempts", "contentItemId", "isDigestItem", "sourceDocumentTitle", "publicationDateBasis", "eventDate", "eventDateStatus", "sourceRegionLabel")}
                for row in evaluation["pool"]
            ],
            "highPriorityEvidenceQueue": [
                {k: row.get(k) for k in ("eventId", "title", "representativeTitle", "url", "publishedDate", "scope", "reportCount", "sourceDomains", "publisherDomains", "editorialPriorityScore", "editorialPriorityLabel", "editorialReasons", "highLevelCulturalDiplomacy", "claimRisk", "evidenceTierAtDiscovery", "evidenceTierAfterUpgrade", "evidenceQueueClass", "nearThresholdRescueEligible", "nearThresholdRescueAttempted", "previousEditorialRejection", "previousEditorialRejectionDate", "previousEditorialRejectionOf", "previousEditorialRejectionReason", "previousEditorialRejectionLedgerPath", "evidenceUpgradeAttempted", "evidenceUpgradeResult", "evidenceFailureReason", "evidenceFailureType", "evidenceSources", "evidenceUpgradeQueries", "evidenceUpgradeSourcesChecked", "evidenceResolutionAttempts", "contentItemId", "isDigestItem", "sourceDocumentTitle", "publicationDateBasis", "eventDate", "eventDateStatus", "sourceRegionLabel")}
                for row in evaluation["highPriorityEvidenceQueue"]
            ],
            "mediumPriorityEvidenceQueue": [
                {k: row.get(k) for k in ("eventId", "title", "representativeTitle", "url", "publishedDate", "scope", "reportCount", "sourceDomains", "publisherDomains", "editorialPriorityScore", "editorialPriorityLabel", "editorialReasons", "highLevelCulturalDiplomacy", "claimRisk", "evidenceTierAtDiscovery", "evidenceTierAfterUpgrade", "evidenceQueueClass", "nearThresholdRescueEligible", "nearThresholdRescueAttempted", "previousEditorialRejection", "previousEditorialRejectionDate", "previousEditorialRejectionOf", "previousEditorialRejectionReason", "previousEditorialRejectionLedgerPath", "evidenceUpgradeAttempted", "evidenceUpgradeResult", "evidenceFailureReason", "evidenceFailureType", "evidenceSources", "evidenceUpgradeQueries", "evidenceUpgradeSourcesChecked", "evidenceResolutionAttempts", "contentItemId", "isDigestItem", "sourceDocumentTitle", "publicationDateBasis", "eventDate", "eventDateStatus", "sourceRegionLabel")}
                for row in evaluation["mediumPriorityEvidenceQueue"]
            ],
            "provisionalWouldBeSelected": [
                {k: row.get(k) for k in ("title", "url", "publishedDate", "scope", "freshnessTier", "candidateDisposition")}
                for row in evaluation["provisionalWouldBeSelected"]
            ],
            "previousEditorialRejectionGuard": evaluation.get("previousEditorialRejectionGuard", {}),
            "evidenceThresholdPolicy": {
                "normalMediumQueueThreshold": MEDIUM_EVIDENCE_QUEUE_THRESHOLD,
                "nearThresholdRescueMinScore": NEAR_THRESHOLD_RESCUE_MIN_SCORE,
                "nearThresholdRescueMaxScore": NEAR_THRESHOLD_RESCUE_MAX_SCORE,
                "nearThresholdRescueCap": NEAR_THRESHOLD_RESCUE_MAX_ATTEMPTS,
                "nearThresholdRescueRule": "fresh primary event with substantive editorial reason; no routine-only rescue",
            },
            "resolverDiscoveredCandidates": [
                {k: row.get(k) for k in ("title", "url", "publishedDate", "sourceDomain", "resolverParentEventId", "resolverDepth", "duplicateStatus", "duplicateOf")}
                for row in evaluation.get("resolverDiscoveredCandidates", [])
            ],
            "resolverDiscoveredEvents": [
                {k: row.get(k) for k in ("eventId", "representativeTitle", "publishedDate", "reportCount", "candidateDisposition", "editorialPriorityScore", "editorialPriorityLabel")}
                for row in evaluation.get("resolverDiscoveredEvents", [])
            ],
            "fixedPanelRadar": fixed_panel_radar,
        },
        "summary": {
            "sourceScansAttempted": len(scan_statuses),
            "sourceScansSucceeded": sum(s.get("status") == "checked" for s in scan_statuses),
            "queriesExecuted": sum(bool(a.get("success")) for a in (query_audits or [])),
            "queriesAttempted": len(query_audits or []),
            "queriesSucceeded": sum(bool(a.get("success")) for a in (query_audits or [])),
            "queriesFailed": sum(not bool(a.get("success")) for a in (query_audits or [])),
            "queryLayerStatus": query_audit_status(query_audits),
            "rawResults": len(report_records),
            "sameDayDuplicateRecords": same_day,
            "historicalDuplicateRecords": historical,
            "historicalDuplicateCanonicalTargets": len({r.get("duplicateOf") for r in historical_rows if r.get("duplicateOf")}),
            "newDevelopmentRecords": developments,
            "deduplicatedResults": sum(r.get("duplicateStatus") in {"unique_event", "new_development"} for r in report_records),
            "candidateEvaluation": evaluation["summary"],
            "resolverDiscoveredCandidates": len(evaluation.get("resolverDiscoveredCandidates", [])),
            "resolverDiscoveredEvents": len(evaluation.get("resolverDiscoveredEvents", [])),
            "queryFamilySummary": query_family_summary,
            "deduplicatedReports": sum(row.get("reportCount", 0) for row in event_candidates),
            "uniqueEvents": len(event_candidates),
            "eventDuplicateReports": sum(max(0, row.get("reportCount", 0) - 1) for row in event_candidates),
            "domestic": stats(domestic),
            "international": stats(international),
            "fixedPanelRadar": fixed_panel_radar,
        },
        "fixedPanelRadar": fixed_panel_radar,
    }


def run(required_date: date, *, window_days: int = 7, query_results: list[dict] | None = None, query_audits: list[dict] | None = None, execute_query_search: bool = True, perform_evidence_upgrade: bool = True, include_fixed_panel_radar: bool = True, write: bool = False, output_path: Path | None = None) -> dict:
    start = required_date - timedelta(days=window_days - 1)
    statuses, raw = scan_sources(SOURCE_SCANS, start, required_date)
    if execute_query_search and query_audits is None:
        searched, audits = execute_queries(required_date, start, required_date)
        query_results = (query_results or []) + searched
        query_audits = audits
    radar_records, radar_audit = load_fixed_panel_radar(required_date) if include_fixed_panel_radar else (
        [], {"status": "not_run", "targetDate": required_date.isoformat(), "seedCount": 0, "seedRecordIds": [], "seeds": []}
    )
    from automation.digest_discovery import expand_batches
    digest_cache = {}
    (raw, query_results, radar_records), digest_audits = expand_batches(
        [raw, query_results or [], radar_records], fetch, document_cache=digest_cache
    ) if execute_query_search else ([raw, query_results or [], radar_records], [])
    radar_audit["_records"] = radar_records
    supply_recovery = {"status": "not_run", "reason": "replay_or_discovery_only"}
    if execute_query_search and perform_evidence_upgrade:
        from automation.supply_recovery import recovery_plan, execute_recovery
        preview = build_audit(required_date, raw, statuses, query_results or [], query_audits or [],
                              perform_evidence_upgrade=False, radar_audit=radar_audit)
        supply_recovery = recovery_plan(preview)
        if supply_recovery["required"]:
            recovered, recovery_audits = execute_recovery(required_date, supply_recovery, QUERY_BACKENDS, _execute_one_query)
            recovered_raw_count = len(recovered)
            (recovered,), recovery_digest_audits = expand_batches([recovered], fetch, document_cache=digest_cache)
            digest_audits.extend(recovery_digest_audits)
            query_results = (query_results or []) + recovered
            query_audits = (query_audits or []) + recovery_audits
            supply_recovery.update(status="completed", queriesAttempted=len(recovery_audits),
                                   queriesSucceeded=sum(bool(a.get("success")) for a in recovery_audits),
                                   rawRecords=recovered_raw_count, expandedRecords=len(recovered), queryAudits=recovery_audits)
            successes = supply_recovery["queriesSucceeded"]
            supply_recovery["status"] = "completed" if successes == len(recovery_audits) else "partial" if successes else "failed"
        else:
            supply_recovery["status"] = "not_needed"
    audit = build_audit(
        required_date,
        raw,
        statuses,
        query_results or [],
        query_audits or [],
        perform_evidence_upgrade=perform_evidence_upgrade,
        radar_audit=radar_audit,
    )
    from automation.supply_recovery import supply_assessment
    supply_recovery.update(supply_assessment(audit.get("candidateEvaluation", {}).get("finalEditorialPool", {}).get("events", [])))
    supply_recovery["qualifiedAfterDefinition"] = "final pool after historical dedup and evidence upgrade; not a causal estimate of supplementary search gains"
    audit["supplyRecovery"] = supply_recovery
    audit["digestExpansion"] = digest_audits
    if supply_recovery.get("queriesAttempted"):
        from automation.supply_recovery import QUERIES as RECOVERY_QUERIES
        audit["queryFamilies"].extend({"id": "supply-recovery-" + scope, "scope": scope,
                                       "queries": list(RECOVERY_QUERIES[scope])}
                                      for scope in supply_recovery["scopes"])
    if write:
        DISCOVERY_DIR.mkdir(parents=True, exist_ok=True)
        (DISCOVERY_DIR / "README.md").write_text(
            "# 日报 broad discovery 审计\n\n此目录只记录日报发现层，不进入 `content/监测/`，也不改变行业关注地图固定六源。未知公众号可以作为 discovery source，但不能直接作为最终 evidence。\n",
            encoding="utf-8",
        )
        target = output_path or (DISCOVERY_DIR / f"{required_date.isoformat()}.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return audit


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run auditable daily broad discovery source scans.")
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--window-days", type=int, default=7)
    parser.add_argument("--query-results", type=Path, help="JSON list of Codex-executed search results")
    parser.add_argument("--no-query-search", action="store_true", help="Skip real RSS query execution (tests/replay only)")
    parser.add_argument("--no-evidence-upgrade", action="store_true", help="Skip evidence upgrade (tests/replay only)")
    parser.add_argument("--output", type=Path, help="Optional audit output path; defaults to content/发现/YYYY-MM-DD.json")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    if args.window_days < 1:
        parser.error("--window-days must be positive")
    query_results = load_json(args.query_results, []) if args.query_results else []
    if not isinstance(query_results, list):
        parser.error("--query-results must contain a JSON list")
    audit = run(args.date, window_days=args.window_days, query_results=query_results, execute_query_search=not args.no_query_search, perform_evidence_upgrade=not args.no_evidence_upgrade, write=args.write, output_path=args.output)
    print(json.dumps(audit["summary"], ensure_ascii=False, indent=2))
    for status in audit["sourceScans"]:
        print(f'{status["sourceId"]}: {status["status"]} raw={status["rawResults"]} window={status["windowResults"]}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
