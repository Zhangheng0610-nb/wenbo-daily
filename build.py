#!/usr/bin/env python3
"""
Build HTML reports from Markdown files and rebuild index.html.
Handles daily reports (日报), weekly digests (周报), and monthly digests (月报).
Usage: python build.py
"""
import os, re, glob, json, sys, hashlib
from difflib import SequenceMatcher
from urllib.parse import quote
from datetime import date as _date, datetime, timedelta, timezone
from html import escape

from automation.governance import (
    MAP_SOURCE_PANEL, SOURCE_GROUPS, canonical_url, map_source_id,
    map_source_registry_rows, source_info, source_link_html,
    source_registry_rows, source_stats, recruitment_source_info,
)
from automation.theme_rules import classify_themes
from automation.evidence_audit import audit_for, audit_html, LABELS as AUDIT_LABELS

CN_TZ = timezone(timedelta(hours=8))


def china_today():
    return datetime.now(CN_TZ).date()

if sys.stdout.encoding and sys.stdout.encoding.lower().replace('-', '') != 'utf8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass  # 控制台不支持 UTF-8 时保持默认,不阻断构建

SITE_DIR = os.path.dirname(os.path.abspath(__file__))
REPORTS_DIR = os.path.join(SITE_DIR, 'reports')
# The repository is self-contained. Keep a legacy fallback so the older
# Windows/Claude checkout can still be built while the migration is staged.
PROJECT_DIR = os.path.join(SITE_DIR, 'content') if os.path.isdir(os.path.join(SITE_DIR, 'content')) else os.path.dirname(SITE_DIR)
MD_DIR = os.path.join(PROJECT_DIR, '日报')
JOBS_MD = os.path.join(PROJECT_DIR, '招聘', 'jobs.md')
INTERN_MD = os.path.join(PROJECT_DIR, '招聘', 'intern.md')
MONITOR_DIR = os.path.join(PROJECT_DIR, '监测')

WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

# ───────────────── 热点地图 · 省份归类词表 ─────────────────
# 严格规则:省份词只用"标准短名",单字简称(晋/湘/冀)一律不用(防人名地名撞字);
# "中国/全国/国家/国际"绝不在省份词表(FORBIDDEN 双保险),避免把全国性新闻误标到某省。
DECAY = 0.93          # 热力时间衰减系数(每天)

PROVINCES = ['北京','天津','河北','山西','内蒙古','辽宁','吉林','黑龙江','上海','江苏','浙江',
             '安徽','福建','江西','山东','河南','湖北','湖南','广东','广西','海南','重庆','四川',
             '贵州','云南','西藏','陕西','甘肃','青海','宁夏','新疆','台湾','香港','澳门']
FORBIDDEN = ('中国','全国','国家','国际','中外','内地','大陆')

# 城市→省词典:只收本语料中"无歧义"的地级市/文化名城(≥2字)。
# 多义词一律不收或长词限定:北海(与广西北海撞)→不收;"朝阳"只作辽宁朝阳市(北京朝阳区不收);
# 红山/龙山/花山/阿里/昭陵 跨省多义→不收。收词即写注释说明归因理由。
CITY2PROV = {
    # 河南
    '郑州':'河南','洛阳':'河南','安阳':'河南','开封':'河南','三门峡':'河南','南阳':'河南',
    # 陕西
    '西安':'陕西','咸阳':'陕西','宝鸡':'陕西','榆林':'陕西','延安':'陕西',
    # 四川
    '成都':'四川','广汉':'四川',            # 广汉=三星堆所在
    # 浙江
    '杭州':'浙江','衢州':'浙江','绍兴':'浙江','宁波':'浙江','湖州':'浙江','温州':'浙江','台州':'浙江',
    # 江苏
    '南京':'江苏','苏州':'江苏','无锡':'江苏','扬州':'江苏','常州':'江苏','镇江':'江苏',
    # 安徽
    '马鞍山':'安徽',   # 朱然墓所在
    # 湖北
    '武汉':'湖北','随州':'湖北','荆州':'湖北','宜昌':'湖北','襄阳':'湖北',
    # 湖南
    '长沙':'湖南','益阳':'湖南','株洲':'湖南','岳阳':'湖南',
    # 江西
    '南昌':'江西','景德镇':'江西','赣州':'江西','九江':'江西','鹰潭':'江西',
    # 山东
    '济南':'山东','青岛':'山东','曲阜':'山东','滕州':'山东','日照':'山东','菏泽':'山东','淄博':'山东',   # 淄博=陶瓷琉璃博物馆
    # 辽宁
    '沈阳':'辽宁','大连':'辽宁','朝阳':'辽宁',   # 辽宁朝阳市(牛河梁);北京朝阳区不通过此词命中
    # 山西
    '太原':'山西','大同':'山西','侯马':'山西','临汾':'山西',
    # 河北
    '石家庄':'河北','保定':'河北','正定':'河北','邯郸':'河北','承德':'河北',   # 避暑山庄所在
    # 黑龙江 / 吉林
    '哈尔滨':'黑龙江','长春':'吉林','集安':'吉林',   # 集安=高句丽
    # 甘肃
    '兰州':'甘肃','天水':'甘肃','敦煌':'甘肃','武威':'甘肃','张掖':'甘肃',
    # 宁夏 / 青海 / 西藏
    '银川':'宁夏','固原':'宁夏','西宁':'青海','拉萨':'西藏','日喀则':'西藏',
    # 新疆
    '乌鲁木齐':'新疆','喀什':'新疆','吐鲁番':'新疆','和田':'新疆',
    # 内蒙古
    '呼和浩特':'内蒙古','赤峰':'内蒙古','呼伦贝尔':'内蒙古','阿拉善':'内蒙古',
    # 云南 / 贵州 / 广西
    '昆明':'云南','大理':'云南','丽江':'云南','保山':'云南',
    '贵阳':'贵州','遵义':'贵州',
    '南宁':'广西','桂林':'广西','合浦':'广西',       # 合浦=海上丝路始发港
    # 广东 / 福建 / 海南
    '广州':'广东','深圳':'广东','佛山':'广东','东莞':'广东','汕头':'广东','惠州':'广东','韶关':'广东',   # 韶关=张九龄墓所在
    '福州':'福建','泉州':'福建','厦门':'福建','漳州':'福建',
    '海口':'海南','三亚':'海南',
}

# 遗址/博物馆→省词典:≥3字、无歧义,把"不带省名但指向明确的地点"归对省。
# 多义词限定长词:故宫不收(误伤香港故宫)→必须"故宫博物院";国博不收(歧义)→用全称。
SITE2PROV = {
    '殷墟':'河南','二里头':'河南','龙门石窟':'河南','巩义':'河南',
    '三星堆':'四川','金沙遗址':'四川','宝墩':'四川','蜀王':'四川',
    '良渚':'浙江','河姆渡':'浙江','上山遗址':'浙江','跨湖桥':'浙江',
    '莫高窟':'甘肃','麦积山':'甘肃','马家窑':'甘肃','悬泉置':'甘肃',
    '秦始皇陵':'陕西','兵马俑':'陕西','石峁':'陕西','半坡遗址':'陕西','法门寺':'陕西',
    '马王堆':'湖南','里耶':'湖南','城头山':'湖南',
    '海昏侯':'江西','紫金城':'江西','朱然墓':'安徽',   # 马鞍山朱然家族墓地
    '云冈石窟':'山西','晋南':'山西','晋北':'山西','晋中':'山西','平遥':'山西','陶寺':'山西','侯马盟书':'山西',
    '曾侯乙':'湖北','盘龙城':'湖北','石家河':'湖北','云梦':'湖北',
    '牛河梁':'辽宁','红山文化':'辽宁','张学良':'辽宁',
    '大足石刻':'重庆','合川':'重庆',
    '布达拉宫':'西藏','大昭寺':'西藏','罗布林卡':'西藏','唐竺古道':'西藏',
    '黑水城':'内蒙古','额济纳':'内蒙古','成吉思汗陵':'内蒙古','辽上京':'内蒙古',
    '大汶口':'山东','城子崖':'山东','孔庙':'山东',
    '中国国家博物馆':'北京','故宫博物院':'北京','首都博物馆':'北京','颐和园':'北京',
    '观复博物馆':'北京','避暑山庄':'河北',   # 观复=马未都北京馆;避暑山庄=承德(河北)
    # ⚠️ 圆明园 2026-08-21 从词表移除:语料中 5 条"圆明园"新闻全是圆明园文物在他省展览(浙博/深圳/福建),
    #    "圆明园"是文物来源地而非事件地;移除后由 杭州/深圳(标题)、浙江(标签)、浙江省博物馆/福建博物院(正文)归位。
    '陕西历史博物馆':'陕西','南京博物院':'江苏','南博':'江苏','河南博物院':'河南','湖北省博物馆':'湖北','浙江省博物馆':'浙江',
    '浙博':'浙江',   # 2026-08-21 加:浙江省博物馆简称(标题层)。修"太平年·天下同宁"大展标题含浙博、正文列出国博/陕历博/南博等出借方→误归北京+浙江双省。标题含"浙博"=主办馆在浙,标题层直接命中,正文出借方列表不再参与;事件地=浙江,出借方≠事件地。
    '上博':'上海','辽博':'辽宁','磁州窑址':'河北',
    '福建博物院':'福建',   # 2026-08-21 加:马首入闽首展地(正文强信号,早于全国性判定)
    '三星堆博物馆':'四川','殷墟博物馆':'河南','良渚博物院':'浙江',
    '故宫博物院香港':'香港',
}

# 全国性关键词:命中即判定为"全国性/行业/政策/科技"主题 → 不归任何省(用户确认不展示)
NATIONAL_KEYWORDS = ('全国','国家文物局','国家文物','中国考古','考古中国','中国文物','中国博物馆',
                     '行业','政策','法规','办法','条例','通知','立法','规划','白皮书','报告','会议',
                     '论坛','标准','数字化','数字','科技','AI','人工智能','大数据','发布','解读',
                     '研讨','纪要','统计','公布','启动','工程','系统','平台','联盟','协会','学会')

# 强政策词(2026-08-21 拆分):标题/标签命中即"全国性政策/通知/规划"→ 不归省,且优先于正文强信号。
# 与 NATIONAL_KEYWORDS(含 数字/科技/AI 等弱词)区分:弱词只拦"正文也无明确馆名的纯科技综述"，
# 不拦"故宫数字文物库""白鹤梁数字建档"这类明确地方事件(正文强信号已先归省)。
# 例:防汛通知/十五五规划/免预约政策/云鸮专项行动 即使正文点名某省机构,本质仍是全国性→不展示。
STRONG_POLICY = ('国家文物局','政策','法规','条例','办法','通知','立法','规划','白皮书','部署',
                 '专项行动','专项核查','印发','行业动态')
# 注意:'国家考古遗址公园'、'国家一级博物馆' 这类含"国家"的也会命中全国性——这是预期的(它们通常
# 是行业性消息,不指向具体事件省份)。若未来发现某条该归省却被全国化,加回该省标签即可。

# 对外交流:事件在境外(或涉外),不归国内任何省 → 归全国性-对外交流(用户确认国际不进地图)
OUTREACH_TAGS = ('对外交流','文物出海','文明互鉴','文明桥梁','国际交流','援外','出海','联展','出境展','国际合作')
OUTREACH_TITLE = ('中吉','中哈','中乌','中埃','中法','中英','中意','中美','中俄','中蒙',
                  '中缅','中柬','中越','中老','中泰','中朝','中尼','中巴','中埃塞','中非')

# ───────────────── 主题体系(2026-08-21 建立) ─────────────────
# 主题筛选器的标准:今后日报标签中的"主题词"统一按这 9 类打(未雨绸缪,未来做 地区×主题×时间 三维检索)。
# 省份摘要页(heatmap.html 点省)按此归一化统计"主要主题";建三维检索时前端/后端直接复用。
# 键 = 归一化大类名;值 = 该类的标准词 + 历史同义词(AI 历史标签自动归一化)。
# ⚠️ 地名/遗址名(浙江/三星堆/姑蔑)不是主题,标签里照旧单独打,供省份归类用(SITE2PROV/CITY2PROV)。
# 主题判定由 automation.theme_rules 统一维护。这里保留这段注释，提醒
# 生成日报和生成行业地图必须使用同一套保守口径，避免同一条新闻在两处
# 出现不同归类。

CSS = """<style>
  :root {
    --bg: #f5f0eb; --card: #fff; --text: #2c2416; --muted: #8b7355;
    --accent: #8b4513; --tag-bg: #f0e6d3; --border: #e0d5c1;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #1a1815; --card: #252320; --text: #e8e0d0; --muted: #9b8b7a;
      --accent: #d4a76a; --tag-bg: #2a2520; --border: #3a3530;
    }
  }
  * { margin:0; padding:0; box-sizing:border-box; }
  html { scroll-behavior: smooth; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.85;
    padding: 16px; max-width: 720px; margin: 0 auto; font-size: 16px;
  }
  header {
    text-align: center; padding: 20px 0 16px;
    border-bottom: 2px solid var(--accent); margin-bottom: 20px;
  }
  header h1 { font-size: 1.3em; }
  header .meta { color: var(--muted); font-size: .88em; margin-top: 6px; }
  header a { color: var(--accent); }
  h2.section {
    font-size: 1.1em; color: var(--accent); margin: 28px 0 14px;
    padding-bottom: 8px; border-bottom: 1px solid var(--border);
  }
  h3 { font-size: 1.02em; margin: 20px 0 8px; }
  p { margin: 8px 0; }
  a { color: var(--accent); word-break: break-all; }
  a:visited { color: var(--muted); }
  a:focus-visible, button:focus-visible, input:focus-visible, summary:focus-visible {
    outline: 3px solid var(--accent); outline-offset: 3px;
  }
  blockquote {
    border-left: 3px solid var(--accent); padding: 6px 14px;
    margin: 10px 0; background: var(--tag-bg); border-radius: 0 6px 6px 0;
    color: var(--muted); font-size: .95em;
  }
  .news-img {
    max-width: 100%; border-radius: 8px; margin: 4px 0;
    border: 1px solid var(--border);
  }
  .tag {
    display: inline-block; font-size: .72em; padding: 2px 8px;
    border-radius: 10px; margin-right: 4px; margin-bottom: 6px;
    font-weight: 600; letter-spacing: .02em;
	    background: var(--tag-bg); color: var(--muted);
  }
  .tag-考古 { background: #fce4d6; color: #a0522d; }
  .tag-博物馆 { background: #dbe9f5; color: #2c5f8a; }
  .tag-展览 { background: #e8dbf0; color: #6b3a8b; }
  .tag-文物追索 { background: #fde0dc; color: #b03a2e; }
  .tag-科技 { background: #ccfbf1; color: #0d6b5e; }
  .tag-文化遗产 { background: #d9f0d1; color: #3d6b2e; }
  .tag-国际 { background: #fef3c7; color: #8b6914; }
	  .tag-世界遗产 { background: #fde8c8; color: #92400e; }
	  .tag-政策 { background: #e2e8f0; color: #475569; }
	  .tag-数字化 { background: #dbeafe; color: #1e40af; }
	  .tag-文物保护 { background: #ffe4d6; color: #9a3412; }
	  .tag-文物修复 { background: #fce7f3; color: #9d174d; }
  a.tag { text-decoration: none; }
  @media (prefers-color-scheme: dark) {
    .tag-考古 { background: #3d2010; color: #e8a87c; }
    .tag-博物馆 { background: #1a2d3d; color: #7ab8e0; }
    .tag-展览 { background: #2a1a3d; color: #b88ada; }
    .tag-文物追索 { background: #3d1a16; color: #e8786e; }
    .tag-科技 { background: #0d332e; color: #5eeadb; }
    .tag-文化遗产 { background: #1a3316; color: #7cc46e; }
    .tag-国际 { background: #3d3010; color: #e8c84a; }
	    .tag-世界遗产 { background: #3d2808; color: #fbbf24; }
	    .tag-政策 { background: #1e293b; color: #94a3b8; }
	    .tag-数字化 { background: #1e3a5f; color: #93c5fd; }
	    .tag-文物保护 { background: #3d2010; color: #f97316; }
	    .tag-文物修复 { background: #3d1028; color: #f472b6; }
  }
  .toc {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 18px; margin: 0 0 20px;
  }
  .toc summary {
    font-size: 1em; color: var(--accent); cursor: pointer;
    padding: 4px 0; user-select: none;
  }
  .toc ol {
    margin: 10px 0 0 20px; font-size: .92em; line-height: 2;
  }
  .toc ol a {
    color: var(--text); text-decoration: none;
    border-bottom: 1px dotted var(--border);
  }
  .toc ol a:hover { color: var(--accent); }
  hr { border: none; border-top: 1px solid var(--border); margin: 24px 0; }
  table { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: .85em; }
  td, th { border: 1px solid var(--border); padding: 7px 10px; }
  strong { color: var(--accent); }
  .top10-table { width: 100%; border-collapse: collapse; margin: 16px 0; font-size: .88em; }
  .top10-table thead th {
    background: var(--accent); color: #fff; padding: 10px 12px;
    text-align: left; font-weight: 600; border: none;
  }
  .top10-table tbody td {
    padding: 10px 12px; border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  .top10-table tbody tr:hover { background: var(--tag-bg); }
  .top10-table .rank {
    font-weight: 700; font-size: 1.15em; color: var(--accent);
    text-align: center; width: 36px;
  }
  .top10-table .news-title { font-weight: 600; }
  .top10-table .date {
    color: var(--muted); font-size: .82em; white-space: nowrap;
    width: 60px;
  }
  .top10-table .sig { color: var(--muted); font-size: .85em; line-height: 1.5; }
  footer {
    text-align: center; padding: 28px 0 16px;
    color: var(--muted); font-size: .78em;
    border-top: 1px solid var(--border); margin-top: 24px;
  }
  footer a { color: var(--accent); }
  #back-to-top {
    position: fixed; bottom: 24px; right: 24px; z-index: 999;
    width: 44px; height: 44px; border-radius: 50%;
    background: var(--accent); color: #fff; border: none;
    font-size: 1.3em; cursor: pointer; opacity: 0;
    transition: opacity .25s; display: flex;
    align-items: center; justify-content: center;
    box-shadow: 0 2px 8px rgba(0,0,0,.2);
  }
  #back-to-top.show { opacity: .85; }
  #back-to-top:hover { opacity: 1; }
  #reading-progress {
    position: fixed; top: 0; left: 0; height: 3px; z-index: 999;
    background: var(--accent); width: 0%; transition: width .1s;
  }
  .nav-prev-next {
    display: flex; justify-content: space-between; gap: 12px;
    margin: 20px 0; flex-wrap: wrap;
  }
  .nav-prev-next a {
    flex: 1; min-width: 120px; padding: 10px 14px;
    border: 1px solid var(--border); border-radius: 8px;
    text-decoration: none; color: var(--text);
    background: var(--card); font-size: .88em;
    transition: border-color .15s;
  }
  .nav-prev-next a:hover { border-color: var(--accent); }
  .nav-prev-next a.next { text-align: right; }
  .nav-prev-next a .nav-label { color: var(--muted); font-size: .8em; }
  .share-row { text-align: center; margin: 20px 0 8px; }
  #share-btn {
    background: var(--card); color: var(--accent);
    border: 1px solid var(--border); border-radius: 20px;
    padding: 8px 24px; font-size: .88em; cursor: pointer;
    font-family: inherit;
  }
  #share-btn:hover { border-color: var(--accent); }
  .share-tip { display: block; color: var(--muted); font-size: .75em; margin-top: 6px; opacity: .7; }
  .quality-banner {
    background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--accent);
    border-radius: 10px; padding: 12px 14px; margin: 14px 0 20px; font-size: .88em;
  }
  .quality-banner.legacy { border-left-color: #b45309; }
  .quality-banner strong { color: var(--text); }
  .quality-banner summary, .digest-sources summary {
    cursor: pointer; user-select: none; list-style: none;
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
  }
  .quality-banner summary::-webkit-details-marker, .digest-sources summary::-webkit-details-marker { display: none; }
  .quality-banner summary::after, .digest-sources summary::after {
    content: '＋'; color: var(--muted); font-size: 1.1em; flex: 0 0 auto;
  }
  .quality-banner[open] summary::after, .digest-sources[open] summary::after { content: '−'; }
  .source-summary { color: var(--muted); font-size: .9em; text-align: right; }
  .source-chip { display: inline-block; margin: 2px 5px 4px 0; padding: 2px 7px;
    border-radius: 10px; font-size: .76em; border: 1px solid var(--border); }
  .source-chip b { font-size: .82em; margin-right: 2px; }
  .source-chip a { text-decoration: none; word-break: normal; }
  .source-a { background: #e8f5e9; color: #216e39; }
  .source-b { background: #fff7ed; color: #9a3412; }
  .source-c { background: #fef2f2; color: #b91c1c; }
  @media (prefers-color-scheme: dark) {
    .source-a { background: #16351f; color: #86efac; }
    .source-b { background: #3b2516; color: #fdba74; }
    .source-c { background: #3f1d1d; color: #fca5a5; }
  }
  .source-note { color: var(--muted); font-size: .78em; margin-top: 4px; }
  .digest-sources { background: var(--tag-bg); border-radius: 10px; padding: 12px 14px; margin: 22px 0 18px; }
  .digest-sources summary { font-weight: 600; color: var(--accent); }
  .digest-sources summary + p { margin-top: 10px; }
  .digest-sources h3 { margin: 0 0 6px; font-size: .98em; }
  .digest-sources li { margin: 3px 0; font-size: .86em; }
  .digest-evidence-title { font-weight: 600; }
  .status-badge { display: inline-block; padding: 2px 7px; border-radius: 9px; font-size: .72em; font-weight: 600; }
  .status-open { color: #216e39; background: #e8f5e9; }
  .status-closed { color: #991b1b; background: #fee2e2; }
  .status-check { color: #92400e; background: #fef3c7; }
  @media (prefers-color-scheme: dark) {
    .status-open { color: #86efac; background: #16351f; }
    .status-closed { color: #fca5a5; background: #3f1d1d; }
    .status-check { color: #fcd34d; background: #3b2a12; }
  }
</style>"""


# ───────────────── 热点地图 · 省份归类 ─────────────────
# 逐级降置信:标题 > 标签 > 正文遗址 > 正文省份 > 全国性/对外交流。
# 低置信字段永不覆盖高置信字段的命中。所有归属构建时打印 WARN 供人工抽检。

def _scan(text, use_city=True, use_site=True):
    """返回 text 中出现的省份短名,按在文中的首次出现位置排序(去重)。"""
    occ = []
    # 省份短名直接匹配;FORBIDDEN 双保险(即使词表未来被改,全国性词也绝不落省)
    for p in PROVINCES:
        if p in FORBIDDEN:
            continue
        i = text.find(p)
        if i >= 0:
            occ.append((i, p))
    # 城市/遗址长词在后追加,不覆盖已有省份
    pool = []
    if use_city:
        pool += list(CITY2PROV.items())
    if use_site:
        pool += list(SITE2PROV.items())
    found = {p for _, p in occ}
    for kw, p in pool:
        i = text.find(kw)
        if i >= 0 and p not in found:
            occ.append((i, p))
            found.add(p)
    occ.sort()
    return [p for _, p in occ]


def _title_event_destination(title):
    """Prefer a host venue or explicit destination over an object's origin."""
    institution_aliases = {
        '国博': '北京', '上博': '上海', '南博': '江苏', '浙博': '浙江', '辽博': '辽宁',
        '故宫博物院': '北京', '首都博物馆': '北京', '陕西历史博物馆': '陕西',
        '河南博物院': '河南', '湖北省博物馆': '湖北', '浙江省博物馆': '浙江',
        '福建博物院': '福建', '山东博物馆': '山东',
    }
    prefix = title[:22]
    for name, province in institution_aliases.items():
        if name == '国博':
            if re.search(r'(?<![全中])国博', prefix):
                return province
        elif name in prefix:
            return province
    terms = [(p, p) for p in PROVINCES]
    terms += list(CITY2PROV.items())
    # A destination verb followed by a place is stronger than a subject's
    # place of origin: "马王堆帛画亮相上海" belongs primarily to Shanghai.
    verbs = ('亮相', '登陆', '落地', '巡展至', '巡展到', '赴', '入驻', '移师')
    hits = []
    for term, province in sorted(terms, key=lambda x: len(x[0]), reverse=True):
        for verb in verbs:
            match = re.search(re.escape(verb) + r'[^，。；：—]{0,8}' + re.escape(term), title)
            if match:
                hits.append((match.start(), province))
        match = re.search(re.escape(term) + r'[^，。；：—]{0,6}(?:开幕|开展|启幕|开放|举行)', title)
        if match:
            hits.append((match.start(), province))
    if hits:
        hits.sort()
        return hits[-1][1]
    return ''


def _is_outreach(item, title, tags):
    """事件在境外/涉外的对外交流 → 不归国内省。"""
    if any(t in (item.get('tags') or []) for t in OUTREACH_TAGS):
        return True
    if any(k in title for k in OUTREACH_TITLE):
        return True
    return False


def _is_national(title, tags):
    """全国性/行业/政策/科技主题 → 不归省。"""
    if any(k in title for k in NATIONAL_KEYWORDS):
        return True
    if any(t in (tags or []) for t in NATIONAL_KEYWORDS):
        return True
    return False


def attribute_item(item):
    """为单条新闻判定省份归属。

    返回 {'provinces': [短名...], 'tier': str}。
    tier: title/tags/site/body/national/outreach/unassigned
    """
    title = item['title']
    tags = item.get('tags') or []
    tags_txt = ' '.join(tags)
    body = item.get('body', '')

    # 1) 标题命中(最高置信,含城市/遗址)
    destination = _title_event_destination(title)
    th = _scan(title)
    if th or destination:
        if destination:
            th = [destination] + [p for p in th if p != destination]
        return {'provinces': th, 'tier': 'title'}

    # 2) 标签命中(AI 编辑写在标签里的省份,如"姑蔑·浙江")
    gh = _scan(tags_txt)
    if gh:
        return {'provinces': gh, 'tier': 'tags'}

    # 3) 对外交流:标题/标签无省、事件在境外 → 不归省(用户确认国际不进地图)
    if _is_outreach(item, title, tags):
        return {'provinces': [], 'tier': 'outreach'}

    # 4) 强政策词(标题/标签命中,如"国家文物局发布…通知""…规划印发")→ 不归省
    #    优先于正文强信号:政策通知即使正文点名某省机构,本质仍是全国性(用户确认政策不展示)
    if any(k in title for k in STRONG_POLICY) or any(t in (tags or []) for t in STRONG_POLICY):
        return {'provinces': [], 'tier': 'national'}

    # 5) 正文"强信号"遗址/馆名(≥3字无歧义,如"福建博物院""殷墟")→ 优先于弱科技词:
    #    正文点名明确遗址/馆 = 明确地方事件,即使标题/标签带"数字化"等词也不该归全国性
    #    (2026-08-21:解决"马首入闽"因标签含'数字化'被误判为全国性而不展示)
    sh_site = _scan(body, use_city=False, use_site=True)
    if sh_site:
        return {'provinces': sh_site[:2], 'tier': 'site'}

    # 6) 弱科技词(数字/科技/AI 等,此时正文无明确馆名 = 纯科技综述)→ 不归省
    if _is_national(title, tags):
        return {'provinces': [], 'tier': 'national'}

    # 7) 正文城市/省名信号(置信度低于遗址/馆名)
    sh = _scan(body)
    if sh:
        return {'provinces': sh[:2], 'tier': 'body'}

    return {'provinces': [], 'tier': 'unassigned'}


def theme_of(tags, title=''):
    """把日报/历史监测标签归一为统一的、保守的主题 facets。"""
    return classify_themes(title=title, tags=tags)


HEATMAP_VERSION = 3
LOCATION_CONFIDENCE = {
    'title': 0.96, 'tags': 0.90, 'site': 0.78, 'body': 0.58,
    'national': 0.85, 'outreach': 0.85, 'unassigned': 0.0,
}


def _source_grade(item):
    """Return executable source governance for a report item."""
    rows = []
    for source in item.get('sources') or []:
        info = source_info(source.get('url', ''))
        rows.append({
            'name': source.get('name') or info.get('host') or '原文',
            'url': canonical_url(source.get('url', '')),
            'host': info.get('host', ''),
            'tier': info.get('tier', 'C'),
            'blocked': bool(info.get('blocked')),
            'sourceId': source.get('sourceId') or map_source_id(source.get('url', '')),
        })
    tiers = {row['tier'] for row in rows}
    best = 'A' if 'A' in tiers else ('B' if 'B' in tiers else 'C')
    blocked = any(row['blocked'] for row in rows)
    return {
        'tier': best,
        'blocked': blocked,
        'eligible': bool(rows) and best in ('A', 'B') and not blocked,
        'sources': rows,
    }


def _impact_score(item):
    """Transparent editorial impact rubric, independent from title emoji."""
    text = ' '.join([item.get('title', ''), ' '.join(item.get('tags') or [])])
    score = 48
    if any(k in text for k in ('讲座', '报名', '征集', '招募', '预告', '文创上新', '打卡')):
        score = 34
    if any(k in text for k in ('展览', '特展', '开馆', '博物馆', '遗址公园')):
        score = max(score, 56)
    if any(k in text for k in ('数字化', '人工智能', 'AI', '保护工程', '修复', '科技保护')):
        score = max(score, 66)
    discovery_text = ' '.join([
        item.get('title', ''), item.get('summary', ''), item.get('description', ''),
    ])
    discovery_patterns = (
        r'(?:新发现|发现|发掘出土|清理).{0,28}(?:遗址|墓葬|墓地|古墓|遗物|文物|遗存)',
        r'出土.{0,20}(?:文物|器物|遗物|遗存)',
    )
    if any(re.search(pattern, discovery_text) for pattern in discovery_patterns):
        score = max(score, 76)
    elif any(k in text for k in ('考古', '遗址', '墓葬', '石窟')):
        # Ordinary survey/inspection work remains below the “important
        # archaeological discovery” tier.
        score = max(score, 56)
    if any(k in text for k in ('返还', '追索', '被盗', '失窃', '损毁', '火灾', '盗掘', '文物安全')):
        score = max(score, 84)
    # A national ministry instrument is an industry-level policy event even
    # when its title does not contain the generic word “国家”.  The generator
    # records the scope/theme evidence; this keeps rebuild-time scoring aligned
    # with the fixed-source scanner without naming any one regulation.
    if (
        item.get('scope') == 'national'
        and any(k in text for k in ('政策行业', '办法', '条例', '规章', '规范', '规定', '规程', '部令'))
        and any(k in text for k in ('文化和旅游部', '国家文物局', '国务院', '国家级'))
    ):
        score = max(score, 90)
    if any(k in text for k in ('国家文物局', '条例', '立法', '规划', '国家标准', '世界遗产名录',
                               '全国十大考古新发现', '重大考古发现', '一级文物')):
        score = max(score, 90)
    # Keep routine training, lectures, recruitment/call-for-submission and
    # similar public-program items at the rubric's lower level.  Specific
    # policy/standards/major-special-program context is exempt so a meaningful
    # sector intervention is not downgraded just because it contains “培训”.
    routine_terms = ('培训班', '培训会', '讲座', '报名', '征集', '招募', '预告', '常规宣传',
                     '文创上新', '打卡', '研学')
    routine_exceptions = ('重大', '重要', '国家级', '全国性', '专项', '制度', '行业制度', '行业培训',
                          '行业标准', '行业治理', '标准', '政策实施', '政策培训', '改革',
                          '成果发布', '学术', '部令', '条例', '办法', '规章')
    semantic_text = ' '.join([
        item.get('title', ''), item.get('summary', ''), item.get('description', ''),
    ])
    if any(term in item.get('title', '') for term in routine_terms) and not any(
        term in semantic_text for term in routine_exceptions
    ):
        score = min(score, 45)
    return min(score, 100)


def _impact_label(score):
    if score >= 88:
        return '重大'
    if score >= 74:
        return '重要'
    if score >= 58:
        return '关注'
    return '一般'


def _event_norm(title):
    text = re.sub(r'^[🔥\s]+', '', title or '').lower()
    for phrase in ('今日', '正式', '首次', '最新', '持续', '再度', '集中', '重磅', '即将',
                   '开幕', '开展', '亮相', '发布', '公布', '启动', '启幕', '落幕'):
        text = text.replace(phrase, '')
    return re.sub(r'[^0-9a-z\u4e00-\u9fff]+', '', text)


def _trigrams(text):
    if len(text) < 3:
        return {text} if text else set()
    return {text[i:i + 3] for i in range(len(text) - 2)}


def _same_event(candidate, event):
    if candidate.get('primaryProvince', '') != event.get('primaryProvince', ''):
        return False
    cthemes = set(candidate.get('themes') or [])
    ethemes = set(event.get('themes') or [])
    if cthemes and ethemes and not cthemes.intersection(ethemes):
        return False
    cdate = _date.fromisoformat(candidate['date'])
    edate = _date.fromisoformat(event['lastDate'])
    if abs((cdate - edate).days) > 45:
        return False
    left, right = candidate['_norm'], event['_norm']
    if min(len(left), len(right)) >= 10 and (left in right or right in left):
        return True
    ratio = SequenceMatcher(None, left, right).ratio()
    if ratio >= 0.58:
        return True
    a, b = _trigrams(left), _trigrams(right)
    jaccard = len(a & b) / max(1, len(a | b))
    return jaccard >= 0.36


def _candidate(rdate, item, att, grade, scope='province'):
    provinces = att.get('provinces') or []
    display_title = re.sub(r'^[🔥\s]+', '', item.get('title', '')).strip()
    return {
        'date': rdate,
        'itemId': item.get('id', ''),
        'title': display_title,
        '_norm': _event_norm(display_title),
        'url': f"reports/{rdate}.html#{item.get('id', '')}",
        'primaryProvince': provinces[0] if provinces else '',
        'relatedProvinces': provinces[1:] if len(provinces) > 1 else [],
        'locationTier': att.get('tier', 'unassigned'),
        'locationConfidence': LOCATION_CONFIDENCE.get(att.get('tier'), 0.0),
        'themes': theme_of(item.get('tags', []), item.get('title', '')),
        'tags': item.get('tags', []),
        'impact': _impact_score(item),
        'sourceTier': grade['tier'],
        'sources': grade['sources'],
        'scope': scope,
    }


def _cluster_events(candidates):
    """Conservatively merge follow-up reports into independently scored events."""
    events = []
    for cand in sorted(candidates, key=lambda x: (x['date'], x['title'])):
        match = None
        for event in reversed(events):
            if _same_event(cand, event):
                match = event
                break
        report = {
            'date': cand['date'], 'title': cand['title'], 'url': cand['url'],
            'sourceTier': cand['sourceTier'],
            'sources': cand['sources'],
        }
        if match is None:
            events.append({
                '_norm': cand['_norm'], '_seed': cand['_norm'],
                'title': cand['title'], 'firstDate': cand['date'], 'lastDate': cand['date'],
                'primaryProvince': cand['primaryProvince'],
                'relatedProvinces': list(cand['relatedProvinces']),
                'locationTier': cand['locationTier'],
                'locationConfidence': cand['locationConfidence'],
                'themes': list(cand['themes']), 'tags': list(cand['tags']),
                'impact': cand['impact'], 'scope': cand['scope'],
                'reports': [report],
            })
            continue
        match['firstDate'] = min(match['firstDate'], cand['date'])
        match['lastDate'] = max(match['lastDate'], cand['date'])
        if cand['impact'] > match['impact'] or (cand['impact'] == match['impact'] and cand['date'] >= match['lastDate']):
            match['title'] = cand['title']
            match['_norm'] = cand['_norm']
        match['impact'] = max(match['impact'], cand['impact'])
        match['locationConfidence'] = max(match['locationConfidence'], cand['locationConfidence'])
        for province in cand['relatedProvinces']:
            if province != match['primaryProvince'] and province not in match['relatedProvinces']:
                match['relatedProvinces'].append(province)
        for theme in cand['themes']:
            if theme not in match['themes']:
                match['themes'].append(theme)
        for tag in cand['tags']:
            if tag not in match['tags']:
                match['tags'].append(tag)
        match['reports'].append(report)

    for event in events:
        source_map = {}
        for report in event['reports']:
            for source in report['sources']:
                key = source.get('host') or source.get('url')
                source_map[key] = source
        sources = list(source_map.values())
        tiers = {source['tier'] for source in sources}
        tier = 'A' if 'A' in tiers else ('B' if 'B' in tiers else 'C')
        source_count = len(source_map)
        event['eventId'] = 'evt-' + hashlib.sha1(
            (event['scope'] + '|' + event['primaryProvince'] + '|' + event['_seed']).encode('utf-8')
        ).hexdigest()[:10]
        event['sourceTier'] = tier
        event['sourceCount'] = source_count
        event['reportCount'] = len(event['reports'])
        event['evidence'] = 100 if tier == 'A' else 72
        event['breadth'] = min(100, 40 + max(0, source_count - 1) * 25)
        event['impactLabel'] = _impact_label(event['impact'])
        # For a national-scope record, an explicit policy facet is the more
        # informative primary label than the institution it regulates.  Keep
        # all facets unchanged; this only prevents a nationwide instrument
        # from being presented as an ordinary museum activity.
        event['primaryTheme'] = (
            '政策行业' if event['scope'] == 'national' and '政策行业' in event['themes']
            else event['themes'][0] if event['themes'] else '其他'
        )
        event['sources'] = sources
        event['reports'].sort(key=lambda x: x['date'], reverse=True)
        del event['_norm']
        del event['_seed']
    events.sort(key=lambda x: (x['lastDate'], x['impact'], x['sourceCount']), reverse=True)
    return events


def load_monitoring_corpus():
    """Load the map corpus without consulting the editorial daily reports."""
    corpus = {
        'records': [], 'coverage': [], 'dailyFiles': [],
        'baseline': {'period': {'start': '', 'end': ''}, 'recordCount': 0,
                     'coverageComplete': False, 'note': ''},
    }
    baseline_path = os.path.join(MONITOR_DIR, 'baseline.json')
    if os.path.isfile(baseline_path):
        with open(baseline_path, encoding='utf-8') as f:
            baseline = json.load(f)
        records = baseline.get('records') or []
        for record in records:
            row = dict(record)
            row.setdefault('origin', 'legacy-daily-selection')
            corpus['records'].append(row)
        corpus['baseline'] = {
            'period': baseline.get('period') or {'start': '', 'end': ''},
            'recordCount': len(records),
            'coverageComplete': bool(baseline.get('coverageComplete')),
            'note': baseline.get('note', ''),
        }

    pattern = os.path.join(MONITOR_DIR, '????-??-??.json')
    for path in sorted(glob.glob(pattern)):
        with open(path, encoding='utf-8') as f:
            daily = json.load(f)
        file_date = os.path.splitext(os.path.basename(path))[0]
        corpus['dailyFiles'].append(file_date)
        daily_mode = daily.get('mode') or daily.get('monitoringMode') or ''
        if daily_mode not in {'archive-backfill', 'operational'}:
            item_origins = {item.get('origin') for item in (daily.get('items') or [])}
            daily_mode = 'archive-backfill' if 'archive-backfill' in item_origins else 'unknown'
        for coverage in daily.get('coverage') or []:
            row = dict(coverage)
            row['date'] = daily.get('date') or file_date
            row.setdefault('mode', daily_mode)
            corpus['coverage'].append(row)
        for record in daily.get('items') or []:
            row = dict(record)
            row.setdefault('date', daily.get('date') or file_date)
            row.setdefault('origin', daily_mode if daily_mode in {
                'archive-backfill', 'fixed-panel-monitoring'
            } else 'fixed-panel-monitoring')
            corpus['records'].append(row)

    # Coverage is keyed by source and observation date.  Keep the newest
    # observation; if timestamps tie, prefer the more conservative status.
    coverage_status_rank = {'no_update': 1, 'success': 2, 'partial': 3, 'failed': 4}
    unique_coverage = {}
    for row in corpus['coverage']:
        key = (row.get('date', ''), row.get('sourceId', ''))
        old = unique_coverage.get(key)
        if old is None:
            unique_coverage[key] = row
            continue
        old_checked = old.get('checkedAt', '') or ''
        new_checked = row.get('checkedAt', '') or ''
        if new_checked > old_checked or (
            new_checked == old_checked and
            coverage_status_rank.get(row.get('status', ''), 0) >
            coverage_status_rank.get(old.get('status', ''), 0)
        ):
            unique_coverage[key] = row
    corpus['coverage'] = sorted(
        unique_coverage.values(),
        key=lambda row: (row.get('date', ''), row.get('sourceId', ''))
    )

    # A source URL is an immutable observation key.  If a manual correction
    # creates a duplicate, keep the newest copy rather than double-counting it.
    unique = {}
    for record in corpus['records']:
        sources = record.get('sources') or []
        key_url = canonical_url(sources[0].get('url', '')) if sources else ''
        key = key_url or record.get('recordId') or (
            record.get('date', '') + '|' + record.get('title', '')
        )
        unique[key] = record
    corpus['records'] = sorted(unique.values(), key=lambda row: (
        row.get('date', ''), row.get('title', '')
    ))
    corpus['baseline']['recordCount'] = sum(
        1 for row in corpus['records'] if row.get('origin') == 'legacy-daily-selection'
    )
    return corpus


def _monitor_candidate(record, grade):
    """Convert an independent monitoring record to the event-cluster schema."""
    display_title = re.sub(r'^[🔥\s]+', '', record.get('title', '')).strip()
    scope = record.get('scope', 'province')
    primary = record.get('primaryProvince', '') if scope == 'province' else ''
    # Recompute legacy monitoring themes so old broad tags cannot keep a
    # systematic false positive such as “古文字展”→“考古”.
    themes = theme_of(record.get('tags', []), record.get('title', ''))
    confidence = record.get('locationConfidence')
    location_tier = record.get('locationTier', 'unassigned')
    if not isinstance(confidence, (int, float)):
        confidence = LOCATION_CONFIDENCE.get(location_tier, 0.0)
    impact = record.get('impact')
    if not isinstance(impact, (int, float)):
        impact = _impact_score(record)
    sources = grade['sources']
    return {
        'date': record.get('date', ''),
        'itemId': record.get('recordId', ''),
        'title': display_title,
        '_norm': _event_norm(display_title),
        'url': sources[0]['url'] if sources else '',
        'primaryProvince': primary,
        'relatedProvinces': list(record.get('relatedProvinces') or []),
        'locationTier': location_tier,
        'locationConfidence': confidence,
        'themes': themes,
        'tags': list(record.get('tags') or []),
        'impact': min(max(float(impact), 0), 100),
        'sourceTier': grade['tier'],
        'sources': sources,
        'scope': scope,
    }


def build_heatmap_data(corpus):
    """Build the map exclusively from the fixed-panel monitoring corpus."""
    dates = sorted({r.get('date', '') for r in corpus['records'] if r.get('date')})
    coverage_dates = sorted({r.get('date', '') for r in corpus['coverage'] if r.get('date')})
    baseline_end = (corpus.get('baseline', {}).get('period') or {}).get('end', '')
    all_dates = sorted(set(dates + coverage_dates + ([baseline_end] if baseline_end else [])))
    as_of = all_dates[-1] if all_dates else ''
    audit = []
    provincial_candidates, national_candidates, international_candidates = [], [], []
    excluded_non_panel = unassigned = 0
    source_records = {source_id: 0 for source_id in MAP_SOURCE_PANEL}
    provenance_records = {
        'legacy-daily-selection': 0,
        'archive-backfill': 0,
        'fixed-panel-monitoring': 0,
    }
    other_provenance_records = {}
    analysis_provenance_records = {
        'archive-backfill': 0,
        'fixed-panel-monitoring': 0,
    }

    for record in corpus['records']:
        origin = record.get('origin', 'unknown')
        if origin in provenance_records:
            provenance_records[origin] += 1
        else:
            other_provenance_records[origin] = other_provenance_records.get(origin, 0) + 1
        # The legacy daily-selection corpus is retained for audit and evidence
        # provenance only. Its editorial selection bias must not affect map
        # scoring, event clustering, or regional comparisons.
        if origin == 'legacy-daily-selection':
            continue
        rdate = record.get('date', '')
        record_id = record.get('recordId', '')
        title = record.get('title', '')
        panel_sources = []
        for source in record.get('sources') or []:
            actual_id = map_source_id(source.get('url', ''))
            declared_id = source.get('sourceId') or actual_id
            if actual_id and declared_id == actual_id:
                row = dict(source)
                row['sourceId'] = actual_id
                panel_sources.append(row)
                source_records[actual_id] += 1
        grade = _source_grade({'sources': panel_sources})
        if not panel_sources or not grade['eligible']:
            excluded_non_panel += 1
            audit.append(('non-panel', rdate, record_id, title, '-', record.get('locationTier', 'unassigned')))
            continue
        if origin in analysis_provenance_records:
            analysis_provenance_records[origin] += 1
        scope = record.get('scope', 'province')
        candidate = _monitor_candidate(record, grade)
        if scope == 'province' and record.get('primaryProvince'):
            provincial_candidates.append(candidate)
            provinces = [record.get('primaryProvince')] + list(record.get('relatedProvinces') or [])
            audit.append(('included', rdate, record_id, title, '/'.join(provinces), candidate['locationTier']))
        elif scope == 'national':
            national_candidates.append(candidate)
            audit.append(('national', rdate, record_id, title, '-', candidate['locationTier']))
        elif scope == 'international':
            international_candidates.append(candidate)
            audit.append(('international', rdate, record_id, title, '-', candidate['locationTier']))
        else:
            unassigned += 1
            audit.append(('unassigned', rdate, record_id, title, '-', candidate['locationTier']))

    events = _cluster_events(provincial_candidates)
    national_events = _cluster_events(national_candidates)
    international_events = _cluster_events(international_candidates)
    good_statuses = {'success', 'no_update'}
    coverage_statuses = {'success': 0, 'no_update': 0, 'partial': 0, 'failed': 0}
    coverage_by_date = {}
    coverage_by_mode = {}
    for row in corpus['coverage']:
        status = row.get('status', '')
        if status in coverage_statuses:
            coverage_statuses[status] += 1
        coverage_by_date.setdefault(row.get('date', ''), {})[row.get('sourceId', '')] = status
        mode = row.get('mode', 'unknown')
        mode_stats = coverage_by_mode.setdefault(mode, {'checks': 0, 'good': 0, 'dates': set()})
        mode_stats['checks'] += 1
        mode_stats['dates'].add(row.get('date', ''))
        if status in good_statuses:
            mode_stats['good'] += 1
    complete_coverage_days = sum(
        1 for day in coverage_by_date.values()
        if all(day.get(source_id) in good_statuses for source_id in MAP_SOURCE_PANEL)
    )
    coverage_by_mode = {
        mode: {'checks': values['checks'], 'good': values['good'],
               'days': len({day for day in values['dates'] if day})}
        for mode, values in coverage_by_mode.items()
    }
    mode_dates = {}
    for row in corpus['coverage']:
        mode_dates.setdefault(row.get('mode', 'unknown'), set()).add(row.get('date', ''))
    mode_dates = {
        mode: sorted(day for day in dates if day)
        for mode, dates in mode_dates.items()
    }
    legacy_records = provenance_records['legacy-daily-selection']
    archive_records = provenance_records['archive-backfill']
    operational_records = provenance_records['fixed-panel-monitoring']
    operational_record_types = {'live': 0, 'replay': 0, 'unknown': 0}
    for record in corpus['records']:
        if record.get('origin') != 'fixed-panel-monitoring':
            continue
        run_type = record.get('runType') or 'unknown'
        operational_record_types[run_type] = operational_record_types.get(run_type, 0) + 1
    operational_coverage_by_run_type = {}
    for row in corpus['coverage']:
        if row.get('mode') != 'operational':
            continue
        run_type = row.get('runType') or 'unknown'
        bucket = operational_coverage_by_run_type.setdefault(run_type, {'checks': 0, 'good': 0, 'dates': set()})
        bucket['checks'] += 1
        bucket['dates'].add(row.get('date', ''))
        if row.get('status') in good_statuses:
            bucket['good'] += 1
    operational_coverage_by_run_type = {
        run_type: {'checks': value['checks'], 'good': value['good'], 'days': len({d for d in value['dates'] if d})}
        for run_type, value in operational_coverage_by_run_type.items()
    }
    stats = {
        'totalMonitoredRecords': len(corpus['records']),
        'includedProvincialRecords': len(provincial_candidates),
        'provincialEvents': len(events),
        'nationalEvents': len(national_events),
        'internationalEvents': len(international_events),
        'legacyBaselineRecords': legacy_records,
        'archiveBackfillRecords': archive_records,
        'fixedPanelMonitoringRecords': operational_records,
        'operationalRecords': operational_records,
        'operationalRecordTypes': operational_record_types,
        'provenanceRecords': provenance_records,
        'otherProvenanceRecords': other_provenance_records,
        'provenanceReconciled': sum(provenance_records.values()) + sum(other_provenance_records.values()) == len(corpus['records']),
        'analysisRecords': sum(analysis_provenance_records.values()),
        'analysisProvenanceRecords': analysis_provenance_records,
        'excludedNonPanel': excluded_non_panel,
        'unassigned': unassigned,
        'panelSourceCount': len(MAP_SOURCE_PANEL),
        'coverageDays': len(set(coverage_dates)),
        'completeCoverageDays': complete_coverage_days,
        'successfulSourceChecks': sum(1 for row in corpus['coverage'] if row.get('status') in good_statuses),
        'coverageStatuses': coverage_statuses,
        'coverageByMode': coverage_by_mode,
        'archiveBackfillCoverageChecks': coverage_by_mode.get('archive-backfill', {}).get('checks', 0),
        'operationalCoverageChecks': coverage_by_mode.get('operational', {}).get('checks', 0),
        'archiveBackfillCoverageDays': coverage_by_mode.get('archive-backfill', {}).get('days', 0),
        'operationalCoverageDays': coverage_by_mode.get('operational', {}).get('days', 0),
        'operationalCoverageByRunType': operational_coverage_by_run_type,
        'liveOperationalCoverageChecks': operational_coverage_by_run_type.get('live', {}).get('checks', 0),
        'liveOperationalCoverageDays': operational_coverage_by_run_type.get('live', {}).get('days', 0),
        'replayOperationalCoverageChecks': operational_coverage_by_run_type.get('replay', {}).get('checks', 0),
        'replayOperationalCoverageDays': operational_coverage_by_run_type.get('replay', {}).get('days', 0),
        'recordsBySource': source_records,
    }
    samples = [{
        'reason': kind, 'date': rdate, 'title': title, 'tier': tier,
    } for kind, rdate, _iid, title, _provs, tier in audit if kind != 'included'][:24]
    data = {
        'version': HEATMAP_VERSION,
        'generated': as_of,
        'asOf': as_of,
        'start': dates[0] if dates else '',
        'decay': DECAY,
        'methodology': {
            'name': '固定权威信源行业关注指数',
            'weights': {'impact': 35, 'evidence': 30, 'breadth': 20, 'recency': 15},
            'impactRubric': {
                '重大': '国家级政策、世界遗产、重大考古发现、一级文物和文物安全事件',
                '重要': '一般考古发现、文物返还追索、重要保护工程',
                '关注': '数字化、科技保护、重要展览和开馆等行业项目',
                '一般': '讲座、报名、征集、常规宣传和一般活动',
            },
            'sourceGate': '仅固定权威信源池原文进入指数；日报编辑选择不影响收录',
            'corpus': '每日先完整巡检固定信源，再从候选中精选日报',
            'geography': '主要发生地计分，关联地区仅展示，不重复分摊',
            'comparability': '按所选时间窗的信源日覆盖率判断是否适合地区横向比较',
        },
        'coverage': {
            'panel': map_source_registry_rows(),
            'checks': corpus['coverage'],
            'monitoringStart': coverage_dates[0] if coverage_dates else '',
            'archiveBackfillStart': (mode_dates.get('archive-backfill') or [''])[0],
            'operationalStart': (mode_dates.get('operational') or [''])[0],
            'baseline': corpus['baseline'],
        },
        'stats': stats,
        'events': events,
        'nationalEvents': national_events,
        'internationalEvents': international_events,
        'auditSamples': samples,
    }
    return data, audit


def _audit_print(audit):
    """Print quality-gate and attribution diagnostics for every build."""
    included = sum(1 for a in audit if a[0] == 'included')
    national = sum(1 for a in audit if a[0] == 'national')
    non_panel = sum(1 for a in audit if a[0] == 'non-panel')
    unassigned = sum(1 for a in audit if a[0] == 'unassigned')
    print(f'[HEATMAP V3] 纳入 {included} 条 | 全国性 {national} 条 | 非固定池隔离 {non_panel} 条 | 地理待核 {unassigned} 条')
    print('[HEATMAP V3] 抽检重点(低置信地域/多地区/被隔离):')
    shown = 0
    for kind, rdate, iid, title, provs, tier in audit:
        if kind in ('non-panel', 'unassigned') or tier in ('site', 'body') or '/' in provs:
            print(f'  [{kind}/{tier}] {rdate} #{iid} {title[:36]} → {provs}')
            shown += 1
            if shown >= 36:
                print('  ... 其余记录已写入 heatmap-data.json 审计摘要')
                break


def build_heatmap_html():
    """Generate the evidence-gated industry attention map."""
    return '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>文博行业关注地图 | 每日文博资讯</title>
<meta name="description" content="基于权威公开报道、独立事件与可解释指标生成的中国文博行业关注地图。">
<link rel="canonical" href="https://zhangheng666.top/heatmap.html">
<meta property="og:title" content="文博行业关注地图 | 每日文博资讯">
<meta property="og:description" content="从地区、事件、来源与趋势四个维度观察中国文博行业动态。">
<style>
  :root {
    --bg:#f4f1eb; --card:#fffdf9; --text:#28231d; --muted:#786f64;
    --border:#ded7ca; --accent:#8a4b27; --accent-soft:#f2e6da; --tag:#eee8de;
    --good:#2f6b4f; --warn:#a15c16; --bad:#a33b34; --shadow:0 12px 36px rgba(75,55,35,.08);
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#171513; --card:#23201d; --text:#eee8df; --muted:#aaa095; --border:#3a342e; --accent:#d5a06f; --accent-soft:#392a20; --tag:#302b26; --good:#86c7a6; --warn:#e3ac69; --bad:#ef928b; --shadow:none; }
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html { scroll-behavior:smooth; }
  body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.65; }
  button,select { font:inherit; }
  button:focus-visible,select:focus-visible,a:focus-visible { outline:3px solid var(--accent); outline-offset:3px; }
  a { color:var(--accent); }
  .wrap { max-width:1120px; margin:0 auto; padding:0 22px 54px; }
  header { padding:30px 0 20px; }
  .back { display:inline-block; margin-bottom:14px; color:var(--accent); text-decoration:none; font-size:.86em; }
  h1 { font-size:clamp(1.55rem,3vw,2.15rem); letter-spacing:-.02em; }
  .meta { margin-top:12px; color:var(--muted); font-size:.8em; }
  .method-strip { display:flex; flex-wrap:wrap; gap:8px 18px; margin:0 0 18px; padding:12px 15px; border:1px solid var(--border); border-radius:12px; background:var(--card); color:var(--muted); font-size:.78em; }
  .method-strip strong { color:var(--text); }
  .mobile-guide { display:none; }
  .toolbar { display:flex; align-items:center; justify-content:space-between; gap:14px; flex-wrap:wrap; margin-bottom:16px; }
  .win-tabs { display:flex; gap:7px; flex-wrap:wrap; }
  .win-tab { padding:7px 15px; border:1px solid var(--border); border-radius:999px; color:var(--text); background:var(--card); cursor:pointer; }
  .win-tab.active { color:#fff; border-color:var(--accent); background:var(--accent); }
  .theme-control { display:flex; align-items:center; gap:8px; color:var(--muted); font-size:.84em; }
  .theme-control select { max-width:170px; padding:7px 30px 7px 10px; border:1px solid var(--border); border-radius:9px; background:var(--card); color:var(--text); }
  .stats { display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin-bottom:16px; }
  .stat { padding:14px 15px; background:var(--card); border:1px solid var(--border); border-radius:12px; box-shadow:var(--shadow); }
  .stat strong { display:block; font-size:1.45em; line-height:1.15; color:var(--accent); }
  .stat span { display:block; margin-top:5px; color:var(--muted); font-size:.76em; }
  .workspace { display:grid; grid-template-columns:minmax(0,1.55fr) minmax(330px,.85fr); gap:16px; align-items:start; }
  .panel { background:var(--card); border:1px solid var(--border); border-radius:16px; box-shadow:var(--shadow); overflow:hidden; }
  .panel-head { display:flex; justify-content:space-between; align-items:baseline; gap:12px; padding:15px 17px 0; }
  .panel-head h2 { font-size:1em; }
  .panel-head span { color:var(--muted); font-size:.75em; }
  #map { width:100%; height:520px; }
  .map-note { padding:0 17px 15px; color:var(--muted); font-size:.74em; }
  .rank-scroll { max-height:500px; overflow:auto; padding:8px 10px 12px; }
  table { width:100%; border-collapse:collapse; font-size:.79em; }
  th { position:sticky; top:0; z-index:2; padding:8px 7px; color:var(--muted); background:var(--card); text-align:right; font-weight:500; border-bottom:1px solid var(--border); }
  th:nth-child(2) { text-align:left; }
  td { padding:9px 7px; text-align:right; border-bottom:1px solid var(--border); white-space:nowrap; }
  td:nth-child(2) { text-align:left; }
  .province-btn { border:0; background:none; color:var(--text); cursor:pointer; font-weight:650; }
  .province-btn:hover { color:var(--accent); }
  .rank { color:var(--muted); }
  .index { color:var(--accent); font-weight:750; }
  .trend-up { color:var(--good); } .trend-down { color:var(--bad); } .trend-flat { color:var(--muted); }
  .detail { display:none; margin-top:16px; padding:20px; background:var(--card); border:1px solid var(--border); border-radius:16px; box-shadow:var(--shadow); }
  .detail.show { display:block; }
  .detail-head { display:flex; align-items:flex-start; gap:12px; flex-wrap:wrap; }
  .detail-title { font-size:1.28em; }
  .detail-metrics { color:var(--muted); font-size:.82em; }
  .detail-close { margin-left:auto; border:1px solid var(--border); border-radius:8px; padding:5px 9px; color:var(--muted); background:transparent; cursor:pointer; }
  .event-list { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin-top:14px; }
  .event { padding:14px; border:1px solid var(--border); border-radius:12px; background:color-mix(in srgb,var(--card) 88%,var(--tag)); }
  .event h3 { font-size:.92em; line-height:1.5; }
  .event h3 a { color:var(--text); text-decoration:none; }
  .event h3 a:hover { color:var(--accent); }
  .badges { display:flex; gap:5px; flex-wrap:wrap; margin:8px 0 6px; }
  .badge { display:inline-block; padding:2px 7px; border-radius:999px; background:var(--tag); color:var(--muted); font-size:.68em; }
  .badge.a { color:var(--good); } .badge.b { color:var(--warn); } .badge.impact { color:var(--accent); }
  .event-meta { color:var(--muted); font-size:.72em; }
  .source-row { margin-top:6px; color:var(--muted); font-size:.7em; }
  .source-row a { margin-right:7px; text-decoration:none; }
  .followups { margin-top:8px; color:var(--muted); font-size:.73em; }
  .followups summary { cursor:pointer; }
  .followups a { display:block; margin-top:5px; text-decoration:none; }
  .secondary-grid { display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-top:16px; }
  details.box { background:var(--card); border:1px solid var(--border); border-radius:14px; padding:14px 16px; }
  details.box > summary { cursor:pointer; font-weight:700; }
  .scope-list { margin-top:10px; }
  .scope-item { padding:9px 0; border-bottom:1px dashed var(--border); }
  .scope-item:last-child { border-bottom:0; }
  .scope-item a { color:var(--text); text-decoration:none; font-size:.86em; }
  .scope-item span { display:block; color:var(--muted); font-size:.7em; }
  .quality { margin-top:16px; padding:16px; border:1px solid var(--border); border-left:4px solid var(--good); border-radius:12px; background:var(--card); }
  .quality[data-state="partial"] { border-left-color:var(--warn); }
  .quality[data-state="insufficient"] { border-left-color:var(--bad); }
  .quality h2 { font-size:.95em; }
  .quality p { margin-top:6px; color:var(--muted); font-size:.78em; }
  .quality strong { color:var(--text); }
  .coverage-grid { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:12px; }
  .coverage-cell { padding:10px; border:1px solid var(--border); border-radius:9px; background:var(--tag); }
  .coverage-cell strong { display:block; font-size:1.15em; }
  .coverage-cell span { color:var(--muted); font-size:.7em; }
  .panel-details { margin-top:10px; color:var(--muted); font-size:.76em; }
  .panel-details summary { cursor:pointer; color:var(--text); font-weight:650; }
  .panel-source { display:flex; justify-content:space-between; gap:10px; padding:7px 0; border-bottom:1px dashed var(--border); }
  .panel-source:last-child { border-bottom:0; }
  .panel-source small { color:var(--muted); }
  .formula { margin-top:10px; padding:10px 12px; border-radius:9px; background:var(--tag); color:var(--muted); font-size:.75em; }
  .err { padding:34px 18px; color:var(--muted); text-align:center; }
  footer { margin-top:24px; padding:22px 0; color:var(--muted); text-align:center; font-size:.75em; border-top:1px solid var(--border); }
  @media (max-width:850px) {
    .workspace { grid-template-columns:1fr; }
    .map-panel { order:1; } .rank-panel { order:2; }
    .rank-scroll { max-height:360px; }
    #map { height:430px; }
  }
  @media (max-width:620px) {
    .wrap { padding:0 14px 40px; }
    header { padding-top:20px; }
    header .meta,.method-strip,.stats { display:none; }
    .mobile-guide { display:block; margin:-2px 0 9px; padding:10px 13px; border:1px solid var(--border); border-left:3px solid var(--accent); border-radius:10px; background:var(--card); font-size:.8em; }
    .mobile-guide strong { color:var(--text); }
    .mobile-guide p { color:var(--muted); line-height:1.5; }
    .mobile-guide p + p { margin-top:2px; }
    .event-list,.secondary-grid { grid-template-columns:1fr; }
    .coverage-grid { grid-template-columns:repeat(2,1fr); }
    .toolbar { align-items:flex-start; margin-bottom:9px; }
    .theme-control { width:100%; justify-content:space-between; }
    .theme-control select { flex:1; max-width:none; }
    #map { height:370px; }
    .map-note { display:none; }
    .rank-scroll { max-height:300px; }
    th:nth-child(5),td:nth-child(5) { display:none; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <a class="back" href="./">← 返回首页</a>
    <h1>文博行业关注地图</h1>
    <p class="meta" id="meta">正在读取事件索引…</p>
  </header>
  <div class="method-strip">
    <span><strong>做法</strong> 先查全来源，再制作日报</span>
    <span><strong>来源</strong> 固定 6 个全国权威平台</span>
    <span><strong>地区</strong> 一件事只归到主要发生地</span>
    <span><strong>提醒</strong> 反映报道关注，不等同实际活动总量</span>
  </div>
  <section class="mobile-guide" aria-label="地图阅读提示">
    <p>颜色越深，表示权威来源近期关注更集中；点击省份查看事项。</p>
    <p id="mobile-guide-status">资料积累中，仅作线索参考。</p>
  </section>
  <div class="toolbar">
    <div class="win-tabs" aria-label="时间范围">
      <button class="win-tab" data-days="7">近7天</button>
      <button class="win-tab active" data-days="30">近30天</button>
      <button class="win-tab" data-days="90">近90天</button>
    </div>
    <label class="theme-control">主题
      <select id="theme"><option value="">全部主题</option></select>
    </label>
  </div>
  <section class="stats" aria-label="当前窗口概况">
    <div class="stat"><strong id="s-events">—</strong><span>本期重点事项</span></div>
    <div class="stat"><strong id="s-provinces">—</strong><span>涉及地区</span></div>
    <div class="stat"><strong id="s-a">—</strong><span>本期收录来源</span></div>
    <div class="stat"><strong id="s-reports">—</strong><span>收录信息</span></div>
  </section>
  <section class="workspace">
    <div class="panel map-panel">
      <div class="panel-head"><h2>地区关注度分布</h2><span>本页最高值为 100</span></div>
      <div id="map"><div class="err" id="map-fallback">地图加载中…</div></div>
      <p class="map-note">颜色越深，固定信源对该地区的报道越集中。</p>
    </div>
    <div class="panel rank-panel">
      <div class="panel-head"><h2>地区关注度排序</h2><span id="rank-note">正在核对资料完整度</span></div>
      <div class="rank-scroll">
        <table>
          <thead><tr><th>#</th><th>地区</th><th>关注度</th><th>事项</th><th>来源</th><th>趋势</th></tr></thead>
          <tbody id="ranking"></tbody>
        </table>
      </div>
    </div>
  </section>
  <section class="detail" id="detail" aria-live="polite">
    <div class="detail-head">
      <div><h2 class="detail-title" id="d-name"></h2><p class="detail-metrics" id="d-metrics"></p></div>
      <button class="detail-close" id="d-close" aria-label="关闭地区详情">关闭</button>
    </div>
    <div class="event-list" id="d-events"></div>
  </section>
  <section class="secondary-grid">
    <details class="box"><summary>全国性政策与对外合作 <span id="national-count"></span></summary><div class="scope-list" id="national-list"></div></details>
    <details class="box"><summary>国际文博观察 <span id="international-count"></span></summary><div class="scope-list" id="international-list"></div></details>
  </section>
  <section class="quality" id="quality" data-state="insufficient">
    <h2>本页数据说明</h2>
    <p id="coverage-status">正在核对本页资料是否足够用于地区比较…</p>
    <div class="coverage-grid">
      <div class="coverage-cell"><strong id="c-coverage">—</strong><span>本窗口正式运行覆盖</span></div>
      <div class="coverage-cell"><strong id="c-days">—</strong><span>正式完整检查日</span></div>
      <div class="coverage-cell"><strong id="c-sources">—</strong><span>追踪的权威来源</span></div>
      <div class="coverage-cell"><strong id="c-window">—</strong><span>查看范围</span></div>
    </div>
    <details class="panel-details"><summary>查看我们每天检查哪些来源</summary><div id="panel-list"></div></details>
    <p id="quality-text">正在计算信源与地域质量…</p>
    <div class="formula"><strong>关注度如何计算：</strong>事情的重要程度占 35%，来源可靠程度占 30%，是否有不同来源印证占 20%，发布时间新近程度占 15%。同一件事的后续报道会合并计算；只收录本页列出的固定权威来源。</div>
    <div class="formula"><strong>重要性分档：</strong>重大＝国家级政策、世界遗产、重大考古、一级文物或文物安全；重要＝一般考古、文物返还追索或重要保护工程；关注＝数字化、科技保护、重要展览或开馆；一般＝讲座、报名、征集和常规活动。分档由标题与标签规则触发，可在<a href="sources.html">信源与方法</a>复核。</div>
  </section>
  <footer><a href="index.html">每日文博资讯</a> ｜ <a href="sources.html">信源与方法</a> ｜ 数据与算法均可追溯至原始报道</footer>
</div>
<script src="lib/wenbo-analysis.js"></script>
<script src="lib/echarts.min.js"></script>
<script>
var SHORT2GEO = {
  '北京':'北京市','天津':'天津市','河北':'河北省','山西':'山西省','内蒙古':'内蒙古自治区',
  '辽宁':'辽宁省','吉林':'吉林省','黑龙江':'黑龙江省','上海':'上海市','江苏':'江苏省',
  '浙江':'浙江省','安徽':'安徽省','福建':'福建省','江西':'江西省','山东':'山东省',
  '河南':'河南省','湖北':'湖北省','湖南':'湖南省','广东':'广东省','广西':'广西壮族自治区',
  '海南':'海南省','重庆':'重庆市','四川':'四川省','贵州':'贵州省','云南':'云南省',
  '西藏':'西藏自治区','陕西':'陕西省','甘肃':'甘肃省','青海':'青海省','宁夏':'宁夏回族自治区',
  '新疆':'新疆维吾尔自治区','台湾':'台湾省','香港':'香港特别行政区','澳门':'澳门特别行政区'
};
var GEO2SHORT = {};
for (var s in SHORT2GEO) GEO2SHORT[SHORT2GEO[s]] = s;
var RAW=null, VIEW=[], PREVIOUS=[], chart=null, MAP_READY=false, CUR_COVERAGE=null, PREVIOUS_COVERAGE=null;
var CUR_WINDOW={label:'近30天',days:30}, CUR_THEME='';
var AS_OF_UTC=0, AS_OF_STR='';
function parseUTC(s) {
  var a = s.split('-');
  return Date.UTC(+a[0], +a[1] - 1, +a[2]);
}
function isDark() { return window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches; }
function palette() {
  var dark = isDark();
  return {
    colors: dark ? ['#342d27','#65503d','#9a6743','#ce7046','#ef8b63'] : ['#eee8df','#e5c5aa','#d79568','#bd633d','#884226'],
    empty: dark ? '#292622' : '#ebe7df', border: dark ? '#4a443e' : '#fffdf9',
    tooltipBg: dark ? '#22222a' : '#ffffff',
    tooltipText: dark ? '#eee' : '#333', label: dark ? '#c9c0b6' : '#5f554b'
  };
}
function eventScore(event) {
  return window.WenboAnalysis.eventScore(event, RAW.asOf, RAW.decay);
}
function eventInRange(event, days, previous) {
  return window.WenboAnalysis.eventInRange(event, RAW.asOf, days, previous);
}
function computeView(days, previous) {
  return window.WenboAnalysis.provinceRows(RAW.events||[], {
    asOf:RAW.asOf, decay:RAW.decay, days:days, previous:previous, theme:CUR_THEME
  });
}
function findProvince(name) {
  for (var i=0;i<VIEW.length;i++) if (VIEW[i].name===name) return VIEW[i];
  return null;
}
function badge(text, cls) {
  var span=document.createElement('span'); span.className='badge '+(cls||''); span.textContent=text; return span;
}
function eventCard(entry) {
  var event=entry.event, article=document.createElement('article'); article.className='event';
  var h=document.createElement('h3'), link=document.createElement('a'); link.href=event.reports[0].url; link.textContent=event.title;
  h.appendChild(link); article.appendChild(h);
  var badges=document.createElement('div'); badges.className='badges';
  badges.appendChild(badge('事项级别：'+event.impactLabel,'impact'));
  badges.appendChild(badge('来源已核对','a'));
  badges.appendChild(badge(event.primaryTheme));
  badges.appendChild(badge('指数 '+entry.score.toFixed(0)));
  article.appendChild(badges);
  var meta=document.createElement('p'); meta.className='event-meta';
  meta.textContent=event.lastDate+' · '+event.sourceCount+' 个不同来源 · 地点明确度 '+Math.round(event.locationConfidence*100)+'%'+(event.relatedProvinces.length?' · 关联 '+event.relatedProvinces.join('、'): '');
  article.appendChild(meta);
  var sourceRow=document.createElement('p'); sourceRow.className='source-row'; sourceRow.appendChild(document.createTextNode('来源：'));
  event.sources.slice(0,4).forEach(function(source){var a=document.createElement('a');a.href=source.url;a.target='_blank';a.rel='noopener';a.textContent=source.name+'（'+source.tier+'）';sourceRow.appendChild(a);});
  article.appendChild(sourceRow);
  if (event.reports.length>1) {
    var details=document.createElement('details'); details.className='followups';
    var summary=document.createElement('summary'); summary.textContent='查看 '+event.reports.length+' 条连续报道'; details.appendChild(summary);
    event.reports.forEach(function(report){ var a=document.createElement('a'); a.href=report.url; a.textContent=report.date+'｜'+report.title; details.appendChild(a); });
    article.appendChild(details);
  }
  return article;
}
function showDetail(name) {
  var row=findProvince(name), box=document.getElementById('detail');
  if(!row){box.classList.remove('show');return;}
  document.getElementById('d-name').textContent=row.name+'｜地区关注度 '+row.index.toFixed(0);
  document.getElementById('d-metrics').textContent=row.eventCount+' 件重点事项 · '+row.reportCount+' 条收录信息 · '+row.evidenceCount+' 条已核对来源 · 平均地点明确度 '+Math.round(row.confidence*100)+'%';
  var list=document.getElementById('d-events'); list.innerHTML=''; row.events.forEach(function(entry){list.appendChild(eventCard(entry));});
  box.classList.add('show'); box.scrollIntoView({behavior:'smooth',block:'nearest'});
}
function trendFor(row) {
  var span=document.createElement('span');
  if(!CUR_COVERAGE||!CUR_COVERAGE.ready||!PREVIOUS_COVERAGE||!PREVIOUS_COVERAGE.ready){span.className='trend-flat';span.textContent='样本不足';return span;}
  var archiveDays=RAW.start?Math.floor((AS_OF_UTC-parseUTC(RAW.start))/86400000)+1:0;
  if(archiveDays<CUR_WINDOW.days*2){span.className='trend-flat';span.textContent='基线不足';return span;}
  var old=null; for(var i=0;i<PREVIOUS.length;i++) if(PREVIOUS[i].name===row.name) old=PREVIOUS[i];
  if(!old||old.raw===0){span.className='trend-up';span.textContent='新进入';return span;}
  var change=(row.raw-old.raw)/old.raw*100;
  span.className=Math.abs(change)<5?'trend-flat':(change>0?'trend-up':'trend-down');
  span.textContent=(change>0?'↑ ':change<0?'↓ ':'')+Math.abs(change).toFixed(0)+'%'; return span;
}
function renderRanking() {
  var body=document.getElementById('ranking'); body.innerHTML='';
  if(!VIEW.length){var tr=document.createElement('tr'),td=document.createElement('td');td.colSpan=6;td.className='err';td.textContent='当前筛选下暂无合格地域事件。';tr.appendChild(td);body.appendChild(tr);return;}
  VIEW.forEach(function(row,i){
    var tr=document.createElement('tr');
    [String(i+1),'',row.index.toFixed(0),String(row.eventCount),String(row.evidenceCount),''].forEach(function(text,idx){var td=document.createElement('td');td.textContent=text;if(idx===0)td.className='rank';if(idx===2)td.className='index';tr.appendChild(td);});
    var btn=document.createElement('button');btn.className='province-btn';btn.textContent=row.name;btn.onclick=function(){showDetail(row.name);};tr.children[1].appendChild(btn);tr.children[5].appendChild(trendFor(row));body.appendChild(tr);
  });
}
var lastMapTapName='', lastMapTapAt=0;
function openProvinceNews(name) {
  var row=findProvince(name);
  if(!row||!row.events.length||!row.events[0].event.reports.length) return;
  var url=row.events[0].event.reports[0].url;
  if(url) window.location.href=url;
}
function handleMapTap(name) {
  if(!window.matchMedia || !window.matchMedia('(max-width:620px)').matches){showDetail(name);return;}
  var now=Date.now();
  if(lastMapTapName===name && now-lastMapTapAt<5000){lastMapTapName='';openProvinceNews(name);return;}
  lastMapTapName=name;lastMapTapAt=now;showDetail(name);
  var hint=document.getElementById('mobile-guide-status');
  if(hint) hint.textContent='已显示 '+name+' 的事项；再次点击打开最新原文。';
}
function renderMap() {
  if(!window.echarts||!MAP_READY){
    document.getElementById('map-fallback').textContent='地图组件暂时不可用，可使用地区排名查看全部数据。';
    return;
  }
  var p=palette(),el=document.getElementById('map');if(chart)chart.dispose();chart=echarts.init(el);
  var data=VIEW.map(function(row){return{name:SHORT2GEO[row.name]||row.name,value:+row.index.toFixed(1),events:row.eventCount,evidence:row.evidenceCount};});
  chart.setOption({
    tooltip:{trigger:'item',backgroundColor:p.tooltipBg,borderColor:p.border,textStyle:{color:p.tooltipText,fontSize:13},formatter:function(params){var row=findProvince(GEO2SHORT[params.name]||params.name);return row?'<b>'+row.name+'</b><br/>地区关注度：'+row.index.toFixed(0)+'<br/>重点事项：'+row.eventCount+'<br/>已核对来源：'+row.evidenceCount:'<b>'+params.name+'</b><br/>当前筛选下暂无收录信息';}},
    visualMap:{min:0,max:100,left:14,bottom:8,text:['高','低'],calculable:false,inRange:{color:p.colors},textStyle:{color:p.label}},
    series:[{type:'map',map:'china',roam:false,selectedMode:false,data:data,label:{show:false},itemStyle:{areaColor:p.empty,borderColor:p.border,borderWidth:.8},emphasis:{label:{show:true,color:p.tooltipText,fontWeight:700},itemStyle:{areaColor:p.colors[p.colors.length-1]}}}]
  });
  chart.off('click');chart.on('click',function(params){if(params&&params.name)handleMapTap(GEO2SHORT[params.name]||params.name);});
}
function renderStats() {
  var events=VIEW.reduce(function(n,x){return n+x.eventCount;},0),reports=VIEW.reduce(function(n,x){return n+x.reportCount;},0),sources={};
  VIEW.forEach(function(row){row.events.forEach(function(entry){(entry.event.sources||[]).forEach(function(source){if(source.sourceId)sources[source.sourceId]=true;});});});
  document.getElementById('s-events').textContent=events;document.getElementById('s-provinces').textContent=VIEW.length;document.getElementById('s-a').textContent=Object.keys(sources).length;document.getElementById('s-reports').textContent=reports;
}
function renderScope(events,id,countId) {
  var list=(events||[]).filter(function(e){return eventInRange(e,CUR_WINDOW.days,false)&&(CUR_THEME?(e.themes||[]).indexOf(CUR_THEME)!==-1:true);}).slice(0,12);
  document.getElementById(countId).textContent='（'+list.length+'）';var box=document.getElementById(id);box.innerHTML='';
  if(!list.length){box.textContent='当前筛选下暂无合格事件。';return;}
  list.forEach(function(event){var div=document.createElement('div');div.className='scope-item';var a=document.createElement('a');a.href=event.reports[0].url;a.textContent=event.title;var span=document.createElement('span');span.textContent=event.lastDate+' · '+event.sourceTier+'级证据 · '+event.primaryTheme;div.appendChild(a);div.appendChild(span);box.appendChild(div);});
}
function coverageForWindow(days, previous) {
  var coverage=window.WenboAnalysis.coverageForWindow(RAW.coverage, RAW.asOf, days, previous, 'operational', 'live');
  coverage.sourceGood={};
  coverage.rows.forEach(function(row){coverage.sourceGood[row.id]=row.good;});
  coverage.ready=coverage.state==='ready';
  return coverage;
}
function renderCoverage() {
  CUR_COVERAGE=coverageForWindow(CUR_WINDOW.days,false);PREVIOUS_COVERAGE=coverageForWindow(CUR_WINDOW.days,true);var c=CUR_COVERAGE,quality=document.getElementById('quality');quality.setAttribute('data-state',c.state);
  document.getElementById('c-coverage').textContent=(c.rate*100).toFixed(1)+'%';document.getElementById('c-days').textContent=c.completeDays+'/'+CUR_WINDOW.days;document.getElementById('c-sources').textContent=c.panel.length;document.getElementById('c-window').textContent=CUR_WINDOW.label;
  var status=document.getElementById('coverage-status');
  if(c.ready)status.innerHTML='<strong>资料已足够：</strong>当前范围内，可以比较这些权威来源对不同地区的相对关注；但它不等同于各地真实文博活动总量。';
  else if(c.successful)status.innerHTML='<strong>资料仍在积累：</strong>当前正式运行已完成 '+c.successful+'/'+c.planned+' 次有效来源检查；历史回放与回溯不计入此覆盖率。地图可供浏览，但暂不适合拿来比较不同地区。';
  else status.innerHTML='<strong>资料刚开始积累：</strong>从下一次自动更新起，网站会每天检查固定的权威来源。当前展示的是从旧日报整理出的历史资料，只供了解，不用于比较不同地区。';
  var mobileGuide=document.getElementById('mobile-guide-status');
  if(c.ready)mobileGuide.textContent='资料较充分，可用地图比较近期报道关注。';
  else mobileGuide.textContent='资料积累中，仅作行业线索参考。';
  document.getElementById('rank-note').textContent=c.ready?'资料充足｜点击查看来源':'资料积累中｜暂不比较地区';
  var list=document.getElementById('panel-list');list.innerHTML='';c.panel.forEach(function(source){
    var row=document.createElement('div');row.className='panel-source';var left=document.createElement('span'),link=document.createElement('a');link.href=(source.entryUrls||[])[0]||'#';link.target='_blank';link.rel='noopener';link.textContent=source.name;left.appendChild(link);var role=document.createElement('small');role.textContent=' · '+source.role;left.appendChild(role);var right=document.createElement('small');right.textContent='已检查 '+(c.sourceGood[source.id]||0)+'/'+CUR_WINDOW.days+' 天';row.appendChild(left);row.appendChild(right);list.appendChild(row);
  });
}
function renderQuality() {
  var s=RAW.stats,b=(RAW.coverage&&RAW.coverage.baseline)||{};
  var types=s.operationalRecordTypes||{};
  document.getElementById('quality-text').innerHTML='样本共 <strong>'+s.totalMonitoredRecords+'</strong> 条：旧日报迁移 '+s.legacyBaselineRecords+' 条、历史回溯 '+s.archiveBackfillRecords+' 条、固定面板 '+s.fixedPanelMonitoringRecords+' 条（正式实时 '+(types.live||0)+' 条，历史回放 '+(types.replay||0)+' 条）。其中 '+s.includedProvincialRecords+' 条有明确主要发生地，合并为 '+s.provincialEvents+' 件地区事项。';

}
function updateMeta() {
  var label=CUR_THEME?' · '+CUR_THEME:'',quality=CUR_COVERAGE&&CUR_COVERAGE.ready?'资料充足':'资料积累中';document.getElementById('meta').textContent=CUR_WINDOW.label+label+' · 数据截至 '+AS_OF_STR+' · '+quality+' · 本页最高关注度显示为 100';
}
function refresh() {
  if(!RAW)return;VIEW=computeView(CUR_WINDOW.days,false);PREVIOUS=computeView(CUR_WINDOW.days,true);
  renderCoverage();renderStats();renderRanking();renderMap();renderScope(RAW.nationalEvents,'national-list','national-count');renderScope(RAW.internationalEvents,'international-list','international-count');renderQuality();updateMeta();
  document.getElementById('detail').classList.remove('show');
}
document.querySelectorAll('.win-tab').forEach(function(btn){
  btn.addEventListener('click', function(){
    CUR_WINDOW={label:btn.textContent,days:parseInt(btn.getAttribute('data-days'),10)};
    document.querySelectorAll('.win-tab').forEach(function(x){x.classList.toggle('active',x===btn);});refresh();
  });
});
document.getElementById('theme').addEventListener('change',function(){CUR_THEME=this.value;refresh();});
document.getElementById('d-close').addEventListener('click',function(){document.getElementById('detail').classList.remove('show');});
window.addEventListener('resize',function(){if(chart)chart.resize();});
if (window.matchMedia) {
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', function(){ renderMap(); });
}
fetch('lib/china.json').then(function(r){
  return r.ok ? r.json() : Promise.reject();
}).then(function(geo){
  geo.features=geo.features.filter(function(f){return f.properties&&f.properties.name;});echarts.registerMap('china',geo);MAP_READY=true;if(RAW)renderMap();
}).catch(function(){
  document.getElementById('map-fallback').textContent='地图数据加载失败，可使用地区排名查看全部数据。';
});
fetch('heatmap-data.json',{cache:'no-store'}).then(function(r){
  return r.ok ? r.json() : Promise.reject();
}).then(function(d){
  if(!d||d.version<3||!Array.isArray(d.events)||!d.coverage)throw new Error('schema');
  RAW=d;AS_OF_STR=d.asOf;AS_OF_UTC=d.asOf?parseUTC(d.asOf):0;
  var themes={};d.events.forEach(function(e){(e.themes||[]).forEach(function(t){themes[t]=true;});});
  Object.keys(themes).sort().forEach(function(t){var option=document.createElement('option');option.value=t;option.textContent=t;document.getElementById('theme').appendChild(option);});
  document.getElementById('map-fallback').style.display='none';refresh();
}).catch(function(){
  document.getElementById('meta').textContent='事件索引暂时不可用';document.getElementById('map-fallback').textContent='数据加载失败，请稍后刷新页面重试。';
});
</script>
</body>
</html>'''


DAILY_SECTION_LABELS = {
    'domestic': '🇨🇳 国内要闻',
    'international': '🌏 国际/区域交流',
}


def _daily_display_title(item):
    """Return the public-language title without changing event identity."""
    return str(item.get('displayTitle') or item.get('title') or '')


def _daily_original_title(item):
    """Return the source/canonical title used for provenance and identity."""
    return str(item.get('originalTitle') or item.get('title') or '')


def _daily_render_section(scope):
    """Map raw domestic/regional/international scope to a display bucket."""
    return 'domestic' if scope == 'domestic' else 'international'


def _daily_section_label(scope):
    """Return the single public label used for daily report sections."""
    return DAILY_SECTION_LABELS[_daily_render_section(scope)]


def _classify_daily_section(heading):
    """Classify a level-2 daily heading without depending on one exact label."""
    text = re.sub(r'^[^\u4e00-\u9fffA-Za-z0-9]+', '', heading or '').strip()
    if not text:
        return None
    if any(token in text for token in ('目录', '今日趋势', '趋势总结', '方法说明', '信源与方法', '免责声明')):
        return 'nonnews'
    if any(token in text for token in ('国际', '海外', '区域')) and any(token in text for token in ('要闻', '新闻', '动态', '交流', '观察')):
        return 'international'
    if any(token in text for token in ('国内', '中国')) and any(token in text for token in ('要闻', '新闻', '动态', '观察')):
        return 'domestic'
    return None


def parse_md(filepath):
    """Parse a daily markdown report and return structured data."""
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    data = {
        'title': '', 'date': '', 'weekday': '',
        'domestic': [], 'international': [], 'trends': [],
        'notes': [],  # standalone blockquotes (e.g. 编辑说明) after items
        'date_modified': None,
        'domestic_count': 0, 'international_count': 0,
        'toc_items': [],
        'ordered_items': [],
    }

    lines = content.split('\n')

    # Parse title line: # 🏛️ 每日文博资讯 | 2026年7月11日（周六）
    title_match = re.match(r'# .+?\|\s*(\d{4})年(\d{1,2})月(\d{1,2})日（(.+?)）', lines[0])
    if title_match:
        y, m, d, wd = title_match.groups()
        data['date'] = f'{y}-{int(m):02d}-{int(d):02d}'
        data['weekday'] = wd
        data['title'] = lines[0].lstrip('# ')

    current_section = None
    current_item = None
    body_items = []
    body_index = 0
    toc_items = []
    pending_original_title = None
    pending_display_title = None

    i = 1
    while i < len(lines):
        line = lines[i]
        # Legacy Markdown anchors duplicate the generated heading IDs.
        if re.fullmatch(r'<a\s+id=["\']item\d+["\']\s*>\s*</a>', line.strip()):
            i += 1
            continue

        # Optional machine-readable modification time for a historical
        # editorial correction.  It is deliberately kept out of the visible
        # report body while allowing structured metadata to retain the
        # original publication time.
        date_modified_match = re.match(r'<!--\s*dateModified:\s*(\S+)\s*-->', line.strip())
        if date_modified_match:
            data['date_modified'] = date_modified_match.group(1)
            i += 1
            continue

        title_metadata_match = re.match(
            r'<!--\s*(originalTitle|displayTitle):\s*(.*?)\s*-->$',
            line.strip(),
        )
        if title_metadata_match:
            key, value = title_metadata_match.groups()
            if key == 'originalTitle':
                pending_original_title = value.strip()
            else:
                pending_display_title = value.strip()
            i += 1
            continue

        # Section headers.  A new level-2 section always ends the previous
        # item; otherwise a renamed international section can swallow the
        # next item's source/body into the preceding domestic item.
        if line.startswith('## '):
            heading = line[3:].strip()
            classified = _classify_daily_section(heading)
            if classified in ('domestic', 'international'):
                current_section = classified
            elif '趋势' in heading:
                current_section = 'trends'
            elif '目录' in heading:
                current_section = 'toc'
            else:
                current_section = None
            current_item = None
            i += 1
            continue
        elif line.startswith('# '):
            current_section = None
            current_item = None
            i += 1
            continue

        # An explicit numbered TOC is the editorial order.  Older reports do
        # not have item-level TOCs, so those continue to use body order below.
        toc_match = re.match(r'^\s*(?:[-*]\s*)?(\d+)\.\s+\[(.+?)\]\(#(item\d+)\)', line)
        if toc_match and current_section == 'toc':
            toc_number, toc_title, toc_id = toc_match.groups()
            toc_items.append({
                'id': toc_id,
                'number': int(toc_number),
                'title': toc_title.strip(),
            })
            i += 1
            continue

        # News item header: ### N. title
        item_match = re.match(r'### (\d+)\.\s*(.+)', line)
        if item_match and current_section in ('domestic', 'international'):
            body_index += 1
            title = item_match.group(2).strip()
            title = re.sub(r'\s*\{#[^}]*\}\s*$', '', title)  # strip {#anchor} from title
            display_title = pending_display_title or title
            current_item = {
                # Keep the historical parsed identity for periodic reports;
                # the ordered daily view below supplies display numbering.
                'id': f'item{body_index}',
                'number': body_index,
                'title': display_title,
                'displayTitle': display_title,
                'originalTitle': pending_original_title or title,
                'sources': [],
                'tags': [],
                'body': '',
                'commentary': '',
                'section': current_section,
            }
            pending_original_title = None
            pending_display_title = None
            data[current_section].append(current_item)
            body_items.append(current_item)
            i += 1
            continue

        # Tag line: 🏷️ tag1 · tag2 · tag3
        tag_match = re.match(r'🏷️\s*(.+)', line)
        if tag_match and current_item:
            tags = [t.strip() for t in re.split(r'[·,，、]\s*', tag_match.group(1))]
            current_item['tags'] = [t for t in tags if t]
            i += 1
            if i < len(lines) and lines[i].strip() == '':
                i += 1
            continue

        # Source links line
        src_match = re.findall(r'(?:📎\s*|\|\s*)\[(.+?)\]\((.+?)\)', line)
        if src_match and current_item:
            current_item['sources'] = [{'name': s[0], 'url': s[1]} for s in src_match]
            i += 1
            if i < len(lines) and lines[i].strip() == '':
                i += 1
            continue

        # Image line
        img_match = re.match(r'!\[.*?\]\((.+?)\)', line)
        if img_match and current_item:
            current_item['image'] = img_match.group(1)
            i += 1
            if i < len(lines) and lines[i].strip() == '':
                i += 1
            continue

        # Blockquote: 点评 (within a news item) or standalone note (e.g. 编辑说明
        # after the trends table).
        if line.startswith('> '):
            bq_text = line.lstrip('> ').strip()
            bq_text = re.sub(r'\*\*点评[：:]\*\*\s*', '', bq_text)
            if current_section in ('domestic', 'international') and current_item:
                current_item['commentary'] = bq_text
            else:
                data['notes'].append(bq_text)
            i += 1
            continue

        # Table rows (trends section)
        if line.startswith('|') and current_section == 'trends':
            cells = [c.strip() for c in line.split('|')[1:-1]]
            if cells and not all(c.startswith('-') for c in cells):
                data['trends'].append(cells)
            i += 1
            continue

        # Skip markdown footer metadata
        if line.strip().startswith('*本日报由'):
            i += 1
            continue

        # Body text
        if current_item and line.strip() and not line.startswith('---') and not line.startswith('>'):
            if current_item['body']:
                current_item['body'] += '\n' + line
            else:
                current_item['body'] = line

        i += 1

    data['domestic_count'] = len(data['domestic'])
    data['international_count'] = len(data['international'])

    items_by_id = {item['id']: item for item in body_items}
    if toc_items:
        unused_items = list(body_items)
        ordered_items = []
        for row in toc_items:
            match = next((item for item in unused_items if item['title'] == row['title']), None)
            if match is None:
                match = items_by_id.get(row['id'])
            if match is not None and all(existing is not match for existing in ordered_items):
                ordered_items.append(match)
                unused_items = [item for item in unused_items if item is not match]
        ordered_ids = {item['id'] for item in ordered_items}
        ordered_items.extend(item for item in body_items if item['id'] not in ordered_ids)
    else:
        ordered_items = body_items

    display_items = []
    for display_number, item in enumerate(ordered_items, start=1):
        display_item = dict(item)
        display_item['number'] = display_number
        display_items.append(display_item)

    data['ordered_items'] = display_items
    data['toc_items'] = [
        {'id': item['id'], 'title': _daily_display_title(item)}
        for item in display_items
    ]

    return data


def build_report_html(data, prev_report=None, next_report=None):
    """Generate HTML for a daily report.

    prev_report/next_report: dict with 'date' and 'weekday' or None.
    """
    total = data['domestic_count'] + data['international_count']
    report_source_stats = source_stats([data])
    date_modified = data.get('date_modified') or data['date']
    is_legacy_report = bool(data.get('date')) and data['date'] < '2026-08-28'
    if report_source_stats['C']:
        quality_html = f'''<details class="quality-banner legacy">
  <summary><strong>🧭 来源与核验</strong><span class="source-summary">A级 {report_source_stats['A']} · B级 {report_source_stats['B']} · 待复核 {report_source_stats['C']}</span></summary>
  <p>本期有 {report_source_stats['C']} 个来源待复核。</p>
  <p class="source-note">A级：官方与一手来源；B级：专业媒体。</p>
</details>'''
    else:
        quality_html = ''

    toc_html = '<nav class="reading-tools" aria-label="阅读导航"><a href="#report-toc">本期目录</a><a href="../reading.html">我的收藏</a><a href="#product-main">返回顶部 ↑</a></nav><div class="toc" id="report-toc">\n  <details open>\n    <summary><strong>本期目录</strong></summary>\n    <ol>\n'
    for item in data['toc_items']:
        toc_html += f'      <li><a href="#{item["id"]}">{item["title"]}</a></li>\n'
    toc_html += '    </ol>\n  </details>\n</div>'

    ordered_items = data.get('ordered_items') or data['domestic'] + data['international']
    section_by_id = {
        item.get('id'): section
        for section in ('domestic', 'international')
        for item in data.get(section, [])
    }

    def render_item(item):
        tags_html = ''
        if item.get('tags'):
            for tag in item['tags']:
                cls = 'tag tag-' + escape(tag, quote=True)
                tags_html += f' <a class="{cls}" href="../search.html?q={quote(tag)}">#{escape(tag)}</a>'

        html = f'<article class="daily-story" aria-labelledby="{item["id"]}"><h3 id="{item["id"]}">{item["number"]}. {escape(_daily_display_title(item))}{tags_html}</h3>\n'

        html += audit_html(audit_for(data['date'], item))
        if item['sources']:
            src_parts = [source_link_html(s) for s in item['sources']]
            html += '<p class="source-row">📎 ' + ' '.join(src_parts) + '</p>\n'

        if item.get('image'):
            html += f'<p><img src="{item["image"]}" class="news-img" loading="lazy" alt="配图" onerror="this.style.display=\'none\'"></p>\n'

        if item['body']:
            html += f'<p>{md_inline(item["body"])}</p>\n'

        if item['commentary']:
            html += f'<blockquote><strong>点评：</strong> {md_inline(item["commentary"])}</blockquote>\n'

        return html + '</article>\n\n'

    report_items_html = ''
    last_section = None
    for item in ordered_items:
        raw_section = item.get('section') or section_by_id.get(item.get('id'), 'domestic')
        section = _daily_render_section(raw_section)
        if section != last_section:
            if last_section is not None:
                report_items_html += '\n'
            report_items_html += f'<h2 class="section">{_daily_section_label(section)}</h2>\n\n'
            last_section = section
        report_items_html += render_item(item)

    trends_html = '<h2 class="section">📊 今日趋势总结</h2>\n\n<table>\n'
    for i, row in enumerate(data['trends']):
        tag = 'th' if i == 0 else 'td'
        trends_html += '<tr>' + ''.join(f'<{tag}>{md_inline(c)}</{tag}>' for c in row) + '</tr>\n'
    trends_html += '</table>\n'

    notes_html = ''
    if data.get('notes'):
        notes_html = '\n'
        for note in data['notes']:
            if note.startswith('**编辑说明：** 今日检索受信源更新节奏限制'):
                note = '本期回顾 2026 年夏季发布的成果，原发布日期见各条来源。'
            notes_html += f'<blockquote>{md_inline(note)}</blockquote>\n'

    # Pre-compute prev/next navigation
    if prev_report:
        prev_html = f'''<a class="prev" href="{prev_report['date']}.html">
    <div class="nav-label">← 上一篇</div>
    📅 {prev_report['date']} {prev_report['weekday']}
  </a>'''
    else:
        prev_html = '<a class="prev" style="visibility:hidden"></a>'

    if next_report:
        next_html = f'''<a class="next" href="{next_report['date']}.html">
    <div class="nav-label">下一篇 →</div>
    📅 {next_report['date']} {next_report['weekday']}
  </a>'''
    else:
        next_html = '<a class="next" style="visibility:hidden"></a>'

    nav_html = f'<div class="nav-prev-next">\n  {prev_html}\n  {next_html}\n</div>'

    html = f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>每日文博资讯 | {data['date']}</title>
<meta name="description" content="{data['date']} 每日文博资讯，共 {total} 条（国内 {data['domestic_count']} + 国际/区域 {data['international_count']}）。{data['toc_items'][0]['title'][:60] if data['toc_items'] else ''}">
<meta name="keywords" content="文博,考古,博物馆,文化遗产,文物,每日文博资讯,{data['date']}">
<link rel="canonical" href="https://zhangheng666.top/reports/{data['date']}.html">
<meta property="og:title" content="每日文博资讯 | {data['date']}">
<meta property="og:description" content="{data['date']} 每日文博资讯，共 {total} 条（国内 {data['domestic_count']} + 国际/区域 {data['international_count']}）">
<meta property="og:image" content="https://zhangheng666.top/cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:url" content="https://zhangheng666.top/reports/{data['date']}.html">
<meta property="og:type" content="article">
<meta property="og:site_name" content="每日文博资讯">
<meta name="twitter:card" content="summary_large_image">
<script type="application/ld+json">
{{
  "@context": "https://schema.org",
  "@type": "NewsArticle",
  "headline": "每日文博资讯 | {data['date']}",
  "datePublished": "{data['date']}",
  "dateModified": "{date_modified}",
  "description": "{data['date']} 每日文博资讯，共 {total} 条",
  "url": "https://zhangheng666.top/reports/{data['date']}.html",
  "publisher": {{
    "@type": "Organization",
    "name": "每日文博资讯",
    "url": "https://zhangheng666.top/"
  }}
}}
</script>
{CSS}
</head>
<body>

<header>
  <h1>每日文博资讯</h1>
  <p class="meta">{data['date']} · {data['weekday']} ｜ 共 {total} 条（国内 {data['domestic_count']} + 国际/区域 {data['international_count']}）</p>
  <p class="daily-home"><a href="../index.html">← 全部新闻</a></p>

</header>

<main>

<div class="daily-layout">
<aside class="daily-index" aria-label="本期导航">{toc_html}</aside>
<div class="daily-content">
{report_items_html}
{trends_html}{notes_html}
{quality_html}
</div>
</div>

<hr>



{nav_html}

<div class="share-row">
  <button id="share-btn" aria-label="分享本文">🔗 分享 / 复制链接</button>
  <span class="share-tip">转发给文博同好</span>
</div>

</main>

<footer>
  <p><a href="https://github.com/Zhangheng0610-nb/wenbo-daily" target="_blank">每日文博资讯</a> ｜ 每日早 7:13（北京时间）自动更新 ｜ <a href="../sources.html">信源与方法</a> ｜ <a href="../about.html">关于本站</a></p>
</footer>

<div id="reading-progress"></div>
<button id="back-to-top" aria-label="回到顶部">↑</button>

<script>
window.addEventListener('scroll', function() {{
  var st = window.pageYOffset || document.documentElement.scrollTop;
  var sh = document.documentElement.scrollHeight - document.documentElement.clientHeight;
  var pct = sh > 0 ? (st / sh * 100) : 0;
  document.getElementById('reading-progress').style.width = pct + '%';
  var btn = document.getElementById('back-to-top');
  if (st > 300) btn.classList.add('show'); else btn.classList.remove('show');
}});
document.getElementById('back-to-top').addEventListener('click', function() {{
  window.scrollTo({{top: 0, behavior: 'smooth'}});
}});
document.getElementById('share-btn').addEventListener('click', function() {{
  const url = location.href;
  const title = document.title;
  if (navigator.share) {{
    navigator.share({{title: title, url: url}}).catch(function(){{}});
  }} else if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(title + ' ' + url).then(function() {{
      const b = document.getElementById('share-btn');
      b.textContent = '✅ 链接已复制';
      setTimeout(function() {{ b.textContent = '🔗 分享 / 复制链接'; }}, 2000);
    }});
  }} else {{
    prompt('复制链接：', url);
  }}
}});
</script>

</body>
</html>'''
    return '\n'.join(line.rstrip() for line in html.splitlines()) + '\n'


# ───────────────── 周报 / 月报 解析器 ─────────────────

def parse_digest(filepath, dtype='weekly'):
    """Parse a weekly or monthly digest markdown file.

    dtype: 'weekly' | 'monthly'
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    data = {
        'type': dtype,
        'title': '',
        'label': '',
        'date_range': '',
        'ref_date': '',   # YYYY-MM-DD for sorting/URL
        'overview': '',
        'overview_table': [],
        'items': [],
        'upcoming_title': '',
        'upcoming_table': [],
        'trends': [],
        'rich_sections': [],  # monthly report: arbitrary rich-text sections
        'footer': ''
    }

    lines = content.split('\n')

    # Parse title line
    if dtype == 'weekly':
        # # 📰 文博资讯周报 | 2026年7月6日 — 7月12日
        # Second date may omit year
        title_match = re.match(
            r'# .+?\|\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*[—\-]\s*(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日', lines[0])
        if title_match:
            y1, m1, d1, y2, m2, d2 = title_match.groups()
            if not y2:
                y2 = y1
            data['date_range'] = f'{y1}-{int(m1):02d}-{int(d1):02d} — {y2}-{int(m2):02d}-{int(d2):02d}'
            data['ref_date'] = f'{y2}-{int(m2):02d}-{int(d2):02d}'
            data['label'] = '周报'
    else:
        # # 📚 文博资讯月报 | 2026年7月
        title_match = re.match(r'# .+?\|\s*(\d{4})年(\d{1,2})月', lines[0])
        if title_match:
            y, m = title_match.groups()
            data['date_range'] = f'{y}年{int(m)}月'
            data['ref_date'] = f'{y}-{int(m):02d}-28'  # fallback for sorting
            data['label'] = '月报'

    data['title'] = lines[0].lstrip('# ')

    # Parse sections
    current_section = None
    current_item = None
    current_rich = None
    i = 1
    while i < len(lines):
        line = lines[i]

        # Section headers
        if line.startswith('## 📊') and '概览' in line:
            current_section = 'overview'
            current_item = None; current_rich = None
            i += 1
            continue
        elif line.startswith('## 🔟') or line.startswith('## 🔝') or ('要闻' in line and '##' in line and '趋势' not in line):
            current_section = 'items'
            current_item = None; current_rich = None
            i += 1
            continue
        elif line.startswith('## 🗓️') or line.startswith('## 📅'):
            current_section = 'upcoming'
            current_item = None; current_rich = None
            i += 1
            data['upcoming_title'] = line.lstrip('# ').strip()
            continue
        elif line.startswith('## 📊') and '趋势' in line:
            # Monthly report: trends are rich-text sections, not just tables
            if dtype == 'monthly':
                current_section = 'rich'
                title = line.lstrip('# ').strip()
                title = re.sub(r'\s*\{#.*?\}\s*$', '', title)
                current_rich = {'icon': '📊', 'title': title, 'raw_lines': []}
                data['rich_sections'].append(current_rich)
            else:
                current_section = 'trends'
            current_item = None
            i += 1
            continue

        # Rich sections: 🌍, 💡, 📈, 🏆, 📂, etc.
        # For monthly/weekly reports, every unhandled ## header starts a new rich section
        if dtype in ('monthly', 'weekly') and line.startswith('## ') and not line.startswith('## 📑'):
            # Skip TOC section
            if '目录' in line:
                current_section = 'skip'
                current_item = None; current_rich = None
                i += 1
                continue
            # Start a new rich section (handles section transitions)
            icon_match = re.match(r'##\s+(\S)\s', line)
            icon = icon_match.group(1) if icon_match else '📄'
            title = line.lstrip('# ').strip()
            title = re.sub(r'\s*\{#.*?\}\s*$', '', title)
            current_section = 'rich'
            current_rich = {'icon': icon, 'title': title, 'raw_lines': []}
            data['rich_sections'].append(current_rich)
            current_item = None
            i += 1
            continue
        elif line.startswith('## ') or line.startswith('# '):
            current_section = None
            current_item = None; current_rich = None
            i += 1
            continue

        # Handle rich section content (monthly report)
        if current_section == 'rich' and current_rich is not None:
            current_rich['raw_lines'].append(line)
            i += 1
            continue

        # Item header: ### N. title
        item_match = re.match(r'### (\d+)\.\s*(.+)', line)
        if item_match and current_section == 'items':
            title = item_match.group(2).strip()
            current_item = {
                'id': f'item{item_match.group(1)}',
                'title': title,
                'sources': [],
                'body': '',
                'progress': ''
            }
            data['items'].append(current_item)
            i += 1
            continue

        # Source links (at end of item, after blockquote or body)
        src_match = re.findall(r'(?:📎\s*|\|\s*)\[(.+?)\]\((.+?)\)', line)
        if src_match and current_item:
            current_item['sources'] = [{'name': s[0], 'url': s[1]} for s in src_match]
            i += 1
            if i < len(lines) and lines[i].strip() == '':
                i += 1
            continue

        # Blockquote (本周新进展 / 本月新进展 for digest items)
        if line.startswith('> ') and current_item:
            progress = line.lstrip('> ').strip()
            progress = re.sub(r'\*\*本周新进展[：:]\*\*\s*', '', progress)
            progress = re.sub(r'\*\*本月新进展[：:]\*\*\s*', '', progress)
            current_item['progress'] = progress
            i += 1
            continue

        # Table rows
        if line.startswith('|'):
            cells = [c.strip() for c in line.split('|')[1:-1]]
            if cells and not all(c.startswith('-') for c in cells):
                if current_section == 'overview':
                    data['overview_table'].append(cells)
                elif current_section == 'upcoming':
                    data['upcoming_table'].append(cells)
                elif current_section == 'trends':
                    data['trends'].append(cells)
                elif current_section == 'items' and dtype == 'monthly':
                    # Monthly report top-10 table: | rank | title | date | significance |
                    if len(cells) >= 3 and cells[0].isdigit():
                        rank = cells[0]
                        title = cells[1] if len(cells) > 1 else ''
                        date_info = cells[2] if len(cells) > 2 else ''
                        significance = cells[3] if len(cells) > 3 else ''
                        current_item = {
                            'id': f'item{rank}',
                            'title': title,
                            'sources': [],
                            'body': f'📅 {date_info} ｜ {significance}' if significance else date_info,
                            'progress': ''
                        }
                        data['items'].append(current_item)
            i += 1
            continue

        # Footer
        if line.strip().startswith('*本周报由') or line.strip().startswith('*本月报由'):
            data['footer'] = line.strip().strip('*')
            i += 1
            continue

        # Body text for overview or current item
        if current_section == 'overview' and line.strip() and not line.startswith('---'):
            if data['overview']:
                data['overview'] += '\n' + line.strip()
            else:
                data['overview'] = line.strip()

        elif current_item and current_section == 'items' and line.strip() and not line.startswith('---') and not line.startswith('>'):
            if current_item['body']:
                current_item['body'] += '\n' + line.strip()
            else:
                current_item['body'] = line.strip()

        i += 1

    return data


def md_inline(text):
    """Convert markdown inline formatting to HTML."""
    if not text:
        return text
    text = escape(str(text))
    # **bold**
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    # *italic*
    text = re.sub(r'\*(.+?)\*', r'<em>\1</em>', text)
    # `code`
    text = re.sub(r'`(.+?)`', r'<code>\1</code>', text)
    return text


# ───────────────── 招聘信息 解析器 ─────────────────

def extract_deadline_date(text):
    """Use the final date in a deadline range as the actual closing date."""
    from automation.recruitment_dates import deadline_datetime
    value = deadline_datetime(text)
    return (str(value.year), str(value.month), str(value.day)) if value else None


def extract_deadline_datetime(text):
    """Return an ISO-8601 Beijing deadline, or None when the text is vague.

    Date-only deadlines close at 23:59:59 Beijing time. Chinese prose such as
    “2026年6月18日发布” is deliberately not treated as a deadline because it
    describes the announcement date rather than an application closing time.
    """
    from automation.recruitment_dates import deadline_datetime
    value = deadline_datetime(text)
    return value.isoformat() if value else None

def parse_jobs(filepath):
    """Parse recruitment markdown file and return structured data.

    Returns dict with:
      - update_date: 'YYYY-MM-DD'
      - summary: str (intro paragraph)
      - sections: [{category, icon, items: [{number, institution, position,
          education, location, deadline, link_url, link_text, urgent, days_left}]}]
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        content = f.read()

    data = {
        'update_date': '',
        'summary': '',
        'sections': []
    }

    lines = content.split('\n')

    # Parse title line for update date
    if lines:
        title_match = re.match(
            r'# .+?\|\s*(\d{4})[年-](\d{1,2})[月-](\d{1,2})(?:日)?', lines[0])
        if title_match:
            y, m, d = title_match.groups()
            data['update_date'] = f'{y}-{int(m):02d}-{int(d):02d}'

    # Expiry must be evaluated against today's Beijing date, not the file's
    # update date; otherwise stale listings can look active forever.
    today = china_today().isoformat()

    current_section = None  # dict with category, icon, items
    current_item = None

    for line in lines[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith('---'):
            continue

        # Summary line: > text
        if stripped.startswith('> '):
            prefix = stripped[2:].strip()
            if data['summary']:
                data['summary'] += ' ' + prefix
            else:
                data['summary'] = prefix
            continue

        # Section header: ## 🏛️ 博物馆 etc.
        sec_match = re.match(r'##\s+(.{1,2})\s+(.+)', stripped)
        if sec_match:
            icon = sec_match.group(1)
            category = sec_match.group(2)
            current_section = {'category': category, 'icon': icon, 'items': []}
            data['sections'].append(current_section)
            current_item = None
            continue

        # Drop known editorial badges from the institution name.
        # Application status is calculated from the dated fields below.
        item_match = re.match(
            r'###\s+(\d+)\.\s+(?:【(?:已截止|已结束/需核验|状态待核验)】\s*)?'
            r'(⏰\s*)?(.+?)\s*[—\-]\s*(.+)', stripped
        )
        if item_match:
            number = int(item_match.group(1))
            urgent = bool(item_match.group(2))
            institution = item_match.group(3).strip()
            position = item_match.group(4).strip()

            current_item = {
                'number': number,
                'urgent': urgent,
                'institution': institution,
                'position': position,
                'education': '',
                'location': '',
                'deadline': '',
                'link_url': '',
                'link_text': '招聘公告',
                'days_left': None,
                'deadline_at': None,
                'note': '',
                'status': 'check',
                'links': [],
                'application': '',
                'details': []
            }
            if current_section is None:
                # Default section
                current_section = {'category': '招聘', 'icon': '💼', 'items': []}
                data['sections'].append(current_section)
            current_section['items'].append(current_item)
            continue

        # Field lines: - 🎓 **学历要求**：value
        if current_item:
            field_match = re.match(r'-\s*.+?\*\*(.+?)\*\*\s*[：:]\s*(.+)', stripped)
            if field_match:
                field_name = field_match.group(1).strip()
                field_value = field_match.group(2).strip()

                if '学历' in field_name:
                    current_item['education'] = field_value
                elif '地点' in field_name:
                    current_item['location'] = field_value
                elif '截止' in field_name or '报名时间' in field_name:
                    current_item['deadline'] = field_value
                elif '待遇' in field_name:
                    current_item['note'] = field_value
                elif '投递' in field_name:
                    current_item['application'] = field_value
                continue

            # Link line: - 🔗 [text](url)
            link_match = re.match(r'-\s*🔗\s*\[(.+?)\]\((.+?)\)', stripped)
            if link_match:
                current_item['links'].extend({'name': name, 'url': url} for name, url in re.findall(r'\[([^]]+)\]\(([^)]+)\)', stripped))
                current_item['link_text'] = link_match.group(1)
                current_item['link_url'] = link_match.group(2)
                continue

            if stripped.startswith('- 💡'):
                current_item['details'].append(stripped.removeprefix('- 💡').strip())
                continue

            # Email line: - 📧 投递：email@addr  or  📧 email@addr
            email_match = re.match(r'-\s*📧\s*(?:投递[：:]\s*)?([a-zA-Z0-9._%+-]+@[^\s|]+)', stripped)
            if email_match:
                email = email_match.group(1).strip()
                current_item['link_url'] = f'mailto:{email}'
                current_item['link_text'] = email
                continue

    from automation.recruitment_dates import application_status
    now = datetime.now(CN_TZ)
    for section in data['sections']:
        for item in section['items']:
            status, start, end = application_status(item['deadline'], now)
            item['status'] = status
            item['deadline_at'] = end.isoformat() if end else None
            item['opens_at'] = start.isoformat() if start else None
            item['days_left'] = (end.astimezone(CN_TZ).date() - now.date()).days if end else None
            item['urgent'] = bool(status == 'open' and end - now <= timedelta(days=3))

    # Sort items within each section by deadline (earliest first, no-deadline last)
    for section in data['sections']:
        def sort_key(item):
            if item['status'] == 'open':
                return (0, item['days_left'] if item['days_left'] is not None else 9999)
            if item['status'] == 'upcoming':
                return (1, item['opens_at'])
            if item['status'] == 'check':
                return (2, 9999)
            return (3, item['days_left'] if item['days_left'] is not None else 9999)
        section['items'].sort(key=sort_key)

    return data


def build_jobs_html(data, page_type='jobs'):
    """Generate HTML for the recruitment page (jobs.html) or internship page (intern.html)."""
    total = sum(len(s['items']) for s in data['sections'])
    urgent_count = sum(1 for s in data['sections'] for it in s['items'] if it['urgent'])
    closed_count = sum(1 for s in data['sections'] for it in s['items'] if it.get('status') == 'closed')
    check_count = sum(1 for s in data['sections'] for it in s['items'] if it.get('status') == 'check')
    active_count = sum(1 for s in data['sections'] for it in s['items'] if it.get('status') == 'open')
    is_intern = (page_type == 'intern')
    page_title = '实习与志愿服务' if is_intern else '文博招聘'
    page_url = 'intern.html' if is_intern else 'jobs.html'

    # Build sections
    sections_html = ''
    for sec in data['sections']:
        items_html = ''
        for item in sec['items']:
            # Urgency badge — use specific date, not relative ("今天"/"明天")
            urgent_badge = ''
            if item['urgent'] and item['days_left'] is not None:
                dl = item['deadline']
                dl_match = extract_deadline_date(dl) if dl else None
                if dl_match:
                    m, d = int(dl_match[1]), int(dl_match[2])
                    urgent_badge = f' <span class="closing-badge">{m}月{d}日截止</span>'
                else:
                    urgent_badge = ' <span class="closing-badge">即将截止</span>'

            row_class = ' urgent-row' if item['urgent'] else (' closed-row' if item.get('status') == 'closed' else '')
            if item.get('status') == 'closed':
                status_badge = '<span class="status-badge status-closed">已截止</span>'
            elif item.get('status') == 'open':
                status_badge = '<span class="status-badge status-open">报名期内</span>'
            elif item.get('status') == 'upcoming':
                status_badge = '<span class="status-badge status-check">尚未开始</span>'
            else:
                status_badge = '<span class="status-badge status-check">状态待核验</span>'
            if item.get('link_url', '').startswith(('http://', 'https://')):
                link_info = recruitment_source_info(item['link_url'])
                link_badge = f' <span class="source-note">{link_info["label"]}</span>'
            else:
                link_badge = ''

            # Escape untrusted content before HTML interpolation; links allow only safe schemes.
            from automation.product import safe_url, job_id
            stable_id = job_id(item)
            raw_item = item
            item = dict(item)
            extra = ''.join('<p>' + escape(value) + '</p>' for value in item.get('details', []))
            if item.get('application'):
                extra += '<p>投递方式：' + escape(item['application']) + '</p>'
            more_links = ''.join('<a href="' + escape(safe_url(link['url']), quote=True) + '" target="_blank" rel="noopener noreferrer">' + escape(link['name']) + '</a> ' for link in item.get('links', [])[1:] if safe_url(link['url']))
            for key in ('institution', 'position', 'education', 'location', 'deadline', 'note', 'link_text'):
                item[key] = escape(str(item.get(key, '')))
            item['link_url'] = escape(safe_url(item.get('link_url', '')), quote=True)
            deadline_attr = item.get('deadline_at') or ''
            static_status = item.get('status', 'check')
            from automation.opportunity_evidence import evidence_for, evidence_html
            evidence = evidence_for(raw_item, datetime.now(CN_TZ))
            evidence_markup = evidence_html(evidence)
            items_html += f'''
        <div id="{stable_id}" class="job-item{row_class}" data-evidence-state="{evidence['state']}" data-checked-at="{evidence.get('checkedAt', '')}" data-review-after="{evidence.get('reviewAfter', '')}" data-deadline-at="{deadline_attr}" data-opens-at="{item.get('opens_at') or ''}" data-static-status="{static_status}">
          <div class="job-header">
            <span class="job-number">#{item['number']}</span>
            <span class="job-title">{item['institution']} — {item['position']}</span>
            {status_badge.replace('status-badge ', 'status-badge job-status ', 1)}
            {urgent_badge}
          </div>
          <div class="job-meta">
            <span>🎓 {item['education'] or '见公告'}</span>
            <span>📍 {item['location'] or '见公告'}</span>
            <span class="job-deadline">📅 {item['deadline'] or '见公告'}</span>
            {('<span>💰 ' + item['note'] + '</span>') if item.get('note') else ''}
          </div>
          {evidence_markup}
          <div class="job-details">{extra}</div>
          <div class="job-link">
            {'<a href="' + item['link_url'] + '" target="_blank" rel="noopener">🔗 ' + item['link_text'] + '</a>' + link_badge if item['link_url'] else '<span style="color:var(--muted);font-size:.85em">📧 ' + (item.get("link_text") or "见公告") + '</span>'}
            {more_links}
          </div>
        </div>'''

        sections_html += f'''
    <div class="job-section">
      <h2 class="section">{sec['icon']} {sec['category']} <span class="count-badge">{len(sec['items'])} 岗</span></h2>
      {items_html}
    </div>'''

    # Summary
    summary_html = ''
    if data['summary']:
        summary_html = f'<details class="job-guidance"><summary>收录范围与申请说明</summary><p class="job-summary">{md_inline(data["summary"])}</p></details>'

    html = f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>{page_title} | {data['update_date']}</title>
<meta property="og:title" content="{page_title} | {data['update_date']}">
<meta property="og:description" content="{'文博实习岗位，面向在读学生，共 ' + str(total) + ' 个岗位' if is_intern else '省级以上博物馆、考古院所、高校文博专业招聘信息，共 ' + str(total) + ' 个岗位。即将截止 ' + str(urgent_count) + ' 个。'}">
<meta property="og:image" content="https://zhangheng666.top/cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:url" content="https://zhangheng666.top/{page_url}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="每日文博资讯">
<meta name="twitter:card" content="summary_large_image">
{CSS}
<style>
  .job-summary {{
    background: var(--card); border-left: 3px solid var(--accent);
    padding: 12px 16px; margin: 16px 0; border-radius: 0 8px 8px 0;
    font-size: .9em; color: var(--muted);
  }}
  .job-section {{
    margin: 24px 0;
  }}
  .job-item {{
    background: var(--card); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 16px; margin: 10px 0;
    transition: box-shadow .15s;
  }}
  .job-item:hover {{
    box-shadow: 0 2px 8px rgba(0,0,0,.08);
  }}
  .job-item.urgent-row {{
    border-left: 4px solid #e74c3c;
  }}
  .job-item.closed-row {{ opacity: .62; border-left: 4px solid var(--border); }}
  @media (prefers-color-scheme: dark) {{
    .job-item.urgent-row {{
      border-left-color: #ff6b5b;
    }}
  }}
  .job-header {{
    display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap;
    margin-bottom: 6px;
  }}
  .job-number {{
    color: var(--muted); font-size: .8em; min-width: 24px;
  }}
  .job-title {{
    font-weight: 700; font-size: 1.05em; color: var(--text);
  }}
  .closing-badge {{
    display: inline-block; font-size: .75em; padding: 2px 10px;
    border-radius: 10px; background: #e74c3c; color: #fff;
    font-weight: 600; white-space: nowrap;
  }}
  @media (prefers-color-scheme: dark) {{
    .closing-badge {{
      background: #c0392b;
    }}
  }}
  .job-meta {{
    display: flex; gap: 16px; flex-wrap: wrap; font-size: .85em;
    color: var(--muted); margin: 6px 0;
  }}
  .job-deadline {{
    font-weight: 600;
  }}
  .job-link {{
    margin-top: 4px;
  }}
  .job-link a {{
    font-size: .9em; color: var(--accent); font-weight: 600;
    text-decoration: none;
  }}
  .job-link a:hover {{
    text-decoration: underline;
  }}
  .stats-bar {{
    display: flex; gap: 12px; flex-wrap: wrap; margin: 16px 0;
  }}
  .stat-item {{
    background: var(--card); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 16px; font-size: .85em;
  }}
  .stat-item strong {{ color: var(--accent); }}
</style>
</head>
<body>

<header>
  <h1>{page_title}</h1>
  <p class="meta">{data['update_date']} 更新 ｜ 共 {total} 条{'实习与服务机会' if is_intern else '招聘记录'} ｜ 报名期内 <span id="job-open-count">{active_count}</span> ｜ 已截止 <span id="job-closed-count">{closed_count}</span></p>
  <nav class="opportunity-tabs" aria-label="机会类型"><a href="jobs.html">正式招聘</a><a href="intern.html">实习与志愿服务</a></nav>
</header>

{sections_html}

{summary_html}

<hr>
<p class="source-note">截止时间为北京时间。点击岗位原文查看报名要求与投递方式。</p>

<footer>
  <p><a href="https://github.com/Zhangheng0610-nb/wenbo-daily" target="_blank">每日文博资讯</a> ｜ 招聘栏目 · 每两日更新 ｜ <a href="sources.html">信源与方法</a> ｜ <a href="about.html">关于本站</a></p>
</footer>



</body>
</html>'''
    return '\n'.join(line.rstrip() for line in html.splitlines()) + '\n'


def _render_md_block(lines):
    """Convert a list of raw markdown lines to HTML.
    Handles: paragraphs, ### headers, bullet lists, tables, blockquotes.
    """
    html = ''
    i = 0
    while i < len(lines):
        line = lines[i]

        # Blank line or horizontal rule
        if not line.strip() or line.strip() == '---':
            i += 1
            continue

        # Sub-header: ### Title
        sub_match = re.match(r'###\s+(.+)', line)
        if sub_match:
            title = md_inline(sub_match.group(1).strip())
            # Remove {#anchor}
            title = re.sub(r'\s*\{#.*?\}\s*$', '', title)
            html += f'<h3>{title}</h3>\n'
            i += 1
            continue

        # Table
        if line.startswith('|'):
            table_rows = []
            while i < len(lines) and lines[i].startswith('|'):
                cells = [c.strip() for c in lines[i].split('|')[1:-1]]
                if not all(c.startswith('-') for c in cells):
                    table_rows.append(cells)
                elif table_rows:
                    # separator row — skip but it marks header
                    pass
                i += 1
            if table_rows:
                html += '<table>\n'
                for ri, row in enumerate(table_rows):
                    tag = 'th' if ri == 0 else 'td'
                    html += '<tr>' + ''.join(f'<{tag}>{md_inline(c)}</{tag}>' for c in row) + '</tr>\n'
                html += '</table>\n'
            continue

        # Blockquote
        if line.startswith('> '):
            content = line[2:].strip()
            content = re.sub(r'\*\*点评[：:]\*\*\s*', '', content)
            html += f'<blockquote>{md_inline(content)}</blockquote>\n'
            i += 1
            continue

        # Unordered list
        if re.match(r'^-\s+', line):
            html += '<ul>\n'
            while i < len(lines) and re.match(r'^-\s+', lines[i]):
                item_text = md_inline(re.sub(r'^-\s+', '', lines[i]))
                html += f'<li>{item_text}</li>\n'
                i += 1
            html += '</ul>\n'
            continue

        # Ordered list
        if re.match(r'^\d+\.\s+', line):
            html += '<ol>\n'
            while i < len(lines) and re.match(r'^\d+\.\s+', lines[i]):
                item_text = md_inline(re.sub(r'^\d+\.\s+', '', lines[i]))
                html += f'<li>{item_text}</li>\n'
                i += 1
            html += '</ol>\n'
            continue

        # Regular paragraph — collect consecutive text lines
        para_lines = []
        while i < len(lines) and lines[i].strip() and not lines[i].startswith(('#', '|', '>', '-')) and not re.match(r'^\d+\.\s+', lines[i]):
            para_lines.append(lines[i].strip())
            i += 1
        if para_lines:
            text = ' '.join(para_lines)
            html += f'<p>{md_inline(text)}</p>\n'
            continue

        # Fallback: skip unrecognized lines
        i += 1

    return html


def _compact_title(text):
    return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]', '', (text or '')).lower()


def related_digest_sources(title, daily_reports, context=''):
    """Recover evidence for legacy weekly/monthly summaries from daily items.

    New digest Markdown should carry 📎 links itself. This fallback only links
    an aggregate item when its title clearly matches a daily item title.
    """
    if not title or not daily_reports:
        return []
    target = _compact_title(title)
    context_compact = _compact_title(context)
    if len(target) < 8 and len(context_compact) < 8:
        return []
    if not context_compact:
        # Preserve the established exact-title fallback for older weekly and
        # monthly pages. The contextual matching below is only for the new
        # aggregate weekly headings that carry local paragraph context.
        for report in daily_reports:
            for item in report.get('domestic', []) + report.get('international', []):
                candidate = _compact_title(_daily_original_title(item))
                if not candidate:
                    continue
                shared = target in candidate or candidate in target
                if not shared:
                    shared = len(target[:12]) >= 8 and target[:12] in candidate
                if shared:
                    return (item.get('sources') or [])[:2]
        return []
    matches = []
    for report in daily_reports:
        for item in report.get('domestic', []) + report.get('international', []):
            candidate = _compact_title(_daily_original_title(item))
            if not candidate:
                continue
            shared = target in candidate or candidate in target
            if not shared:
                # Long common prefix is safer than a loose keyword match.
                shared = len(target[:12]) >= 8 and target[:12] in candidate
            if not shared and context_compact:
                # Aggregate weekly headings rarely repeat a daily headline
                # verbatim. Use deterministic four-character evidence
                # fragments from the daily title, and require two fragments
                # for short/noisy titles. This is matching, not an AI claim.
                fragments = {candidate[i:i + 4] for i in range(len(candidate) - 3)}
                hit_count = sum(fragment in context_compact for fragment in fragments)
                shared = hit_count >= (2 if len(candidate) < 12 else 3)
            if shared:
                score = 2 if target and (target in candidate or candidate in target) else 1
                if context_compact:
                    fragments = {candidate[i:i + 4] for i in range(len(candidate) - 3)}
                    score += sum(fragment in context_compact for fragment in fragments)
                matches.append((score, item))
    matches.sort(key=lambda value: value[0], reverse=True)
    # A contextual aggregate is only a safe match when it has the strongest
    # identity evidence.  Previously the best title match could have no
    # publishable source, after which the code fell through to weaker matches
    # from unrelated stories and borrowed their URLs (the 2026-08-23
    # Ma-wang-dui/Sicily error).  If the strongest match is unresolved, keep
    # it unresolved instead of attaching a less certain article's evidence.
    if matches:
        best_score = matches[0][0]
        matches = [match for match in matches if match[0] == best_score]
    sources = []
    seen = set()
    for _score, item in matches[:3]:
        for source in item.get('sources', []):
            # A weekly evidence index must not resurrect a blocked or
            # unapproved historical URL merely because it was attached to an
            # older daily item. Reuse only sources that are still publishable.
            info = source_info(source.get('url', ''))
            if info['blocked'] or info['tier'] not in ('A', 'B'):
                continue
            key = canonical_url(source.get('url', ''))
            if key and key not in seen:
                seen.add(key)
                sources.append(source)
    return sources[:3]


def build_digest_html(data, daily_reports=None):
    """Generate HTML for a weekly or monthly digest."""
    if data.get('layout') == 'periodic-v2':
        from automation.periodic_reports import build_periodic_html
        return build_periodic_html(data)

    dtype = data['type']
    emoji = '📰' if dtype == 'weekly' else '📊'
    monthly_reading_note = ''
    if dtype == 'monthly':
        monthly_reading_note = '''<p class="source-note">本月收录事件回顾与编辑观察。</p>'''

    # Overview
    overview_html = f'<h2 class="section">📊 本期概览</h2>\n'
    if data['overview']:
        overview_html += f'<p>{md_inline(data["overview"])}</p>\n'
    if data['overview_table']:
        overview_html += '<table>\n'
        for i, row in enumerate(data['overview_table']):
            tag = 'th' if i == 0 else 'td'
            overview_html += '<tr>' + ''.join(f'<{tag}>{md_inline(c)}</{tag}>' for c in row) + '</tr>\n'
        overview_html += '</table>\n'

    # Items
    if dtype == 'monthly' and data['items']:
        # Monthly report: render top 10 as a styled ranking table
        items_html = f'<h2 class="section">🔟 事实盘点 · {data["date_range"]}十大文博新闻</h2>\n\n'
        items_html += '<p>本月文博领域重大事件精选，按重要性和影响力综合排序。</p>\n'
        items_html += '<table class="top10-table">\n'
        items_html += '<thead><tr><th>#</th><th>新闻</th><th>日期</th><th>为什么重要</th></tr></thead>\n<tbody>\n'
        for item in data['items']:
            rank = item['id'].replace('item', '')
            # body format: "📅 date | significance"
            body = item.get('body', '')
            date_str = ''
            sig_str = ''
            if '｜' in body:
                parts = body.split('｜', 1)
                date_str = parts[0].replace('📅', '').strip()
                sig_str = parts[1].strip()
            elif '|' in body:
                parts = body.split('|', 1)
                date_str = parts[0].replace('📅', '').strip()
                sig_str = parts[1].strip()
            items_html += f'<tr id="{item["id"]}"><td class="rank">{rank}</td><td class="news-title">{md_inline(item["title"])}</td><td class="date">{date_str}</td><td class="sig">{md_inline(sig_str)}</td></tr>\n'
        items_html += '</tbody>\n</table>\n'
    else:
        # Weekly report: flat item list (only if there are items)
        items_html = ''
        if data['items']:
            items_html = '<h2 class="section">🔟 本期要闻</h2>\n\n'
            for item in data['items']:
                items_html += f'<h3 id="{item["id"]}">{md_inline(item["title"])}</h3>\n'

                if item['body']:
                    items_html += f'<p>{md_inline(item["body"])}</p>\n'

                if item['progress']:
                    items_html += f'<blockquote><strong>{data["label"]}新进展：</strong> {md_inline(item["progress"])}</blockquote>\n'

                if item['sources']:
                    src_parts = []
                    for s in item['sources']:
                        src_parts.append(f'<a href="{s["url"]}" target="_blank" rel="noopener">{s["name"]}</a>')
                    items_html += '<p>📎 ' + ' | '.join(src_parts) + '</p>\n'

                items_html += '<hr>\n\n'

    # Legacy digest files often omitted source links. Recover direct evidence
    # from matching daily items and make any remaining gap visible to readers.
    evidence_targets = list(data.get('items', []))
    if not evidence_targets and data.get('type') == 'weekly':
        # The newer weekly format stores its headline list inside the first
        # rich section (usually “本周重磅”) instead of item records.
        rich_lines = (data.get('rich_sections') or [{}])[0].get('raw_lines', [])
        for line_index, line in enumerate(rich_lines):
            match = re.match(r'###\s+(.+)', line)
            if match:
                next_heading = next(
                    (index for index in range(line_index + 1, len(rich_lines))
                     if rich_lines[index].startswith('### ')),
                    len(rich_lines),
                )
                evidence_targets.append({
                    'title': match.group(1).strip(),
                    'sources': [],
                    'context': '\n'.join(rich_lines[line_index:next_heading]),
                })
    evidence_rows = []
    missing_evidence = 0
    for item in evidence_targets:
        sources = item.get('sources') or related_digest_sources(
            item.get('title', ''), daily_reports or [], item.get('context', '')
        )
        unique = []
        seen = set()
        for source in sources:
            key = canonical_url(source.get('url', ''))
            if key and key not in seen:
                seen.add(key)
                unique.append(source)
        if unique:
            evidence_rows.append('<li><span class="digest-evidence-title">' + md_inline(item.get('title', '')) + '</span><br>' +
                                 ' '.join(source_link_html(s) for s in unique) + '</li>')
        else:
            missing_evidence += 1
            evidence_rows.append('<li><span class="digest-evidence-title">' + md_inline(item.get('title', '')) +
                                  '</span> <span class="status-badge status-check">待补原始来源</span></li>')
    evidence_html = ''
    if evidence_rows:
        warning = f' 仍有 {missing_evidence} 条要闻未能从日报回溯来源。' if missing_evidence else ''
        evidence_state = (f'<span class="status-badge status-check">{missing_evidence} 条待补</span>'
                          if missing_evidence else '<span class="status-badge status-open">全部可回溯</span>')
        evidence_html = (f'<details class="digest-sources">'
                         f'<summary><span>🔎 本期来源与证据索引</span>{evidence_state}</summary>'
                         f'<p class="source-note">优先展示日报中可回溯的原始来源；{warning}</p>'
                         f'<ol>' + ''.join(evidence_rows) + '</ol></details>')

    # Upcoming / forecast
    upcoming_html = ''
    if data['upcoming_table']:
        upcoming_title = data.get('upcoming_title', '🗓️ 下期预告' if dtype == 'weekly' else '🗓️ 下月预告')
        upcoming_html = f'<h2 class="section">{upcoming_title}</h2>\n\n<table>\n'
        for i, row in enumerate(data['upcoming_table']):
            tag = 'th' if i == 0 else 'td'
            upcoming_html += '<tr>' + ''.join(f'<{tag}>{md_inline(c)}</{tag}>' for c in row) + '</tr>\n'
        upcoming_html += '</table>\n'

    # Trends
    trends_html = ''
    if data['trends']:
        trends_html = '<h2 class="section">📊 趋势总结</h2>\n\n<table>\n'
        for i, row in enumerate(data['trends']):
            tag = 'th' if i == 0 else 'td'
            trends_html += '<tr>' + ''.join(f'<{tag}>{md_inline(c)}</{tag}>' for c in row) + '</tr>\n'
        trends_html += '</table>\n'

    # Rich sections (monthly report)
    rich_html = ''
    if data.get('rich_sections'):
        for sec in data['rich_sections']:
            # Title already includes emoji, don't duplicate
            title = f'AI趋势观察 · {sec["title"]}' if dtype == 'monthly' else sec['title']
            rich_html += f'<h2 class="section">{title}</h2>\n\n'
            rich_html += _render_md_block(sec['raw_lines'])
            rich_html += '\n'

    og_label = '文博资讯周报' if dtype == 'weekly' else '文博资讯月报'
    url_slug = f'{dtype}-{data["ref_date"]}'

    # Count display: use items count, or fall back to overview-based text
    item_count = len(data['items'])
    if item_count == 0 and data.get('rich_sections'):
        count_text = '综合周报'
    elif item_count > 0:
        count_text = f'共 {item_count} 条要闻'
    else:
        count_text = ''

    html = f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>{og_label} | {data['date_range']}</title>
<meta property="og:title" content="{og_label} | {data['date_range']}">
<meta property="og:description" content="{data['date_range']} {og_label}{'，' + count_text if count_text else ''}">
<meta property="og:image" content="https://zhangheng666.top/cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:url" content="https://zhangheng666.top/reports/{url_slug}.html">
<meta property="og:type" content="article">
<meta property="og:site_name" content="每日文博资讯">
<meta name="twitter:card" content="summary_large_image">
{CSS}
</head>
<body>

<header>
  <h1>{emoji} {og_label}</h1>
  <p class="meta">{data['date_range']} ｜ {count_text}</p>
  <p style="margin-top:4px;font-size:.85em"><a href="../index.html">← 返回目录</a></p>
</header>

{overview_html}

{monthly_reading_note}

{items_html}

{upcoming_html}

{trends_html}

{rich_html}

{evidence_html}

<hr>

<p><em>{data['footer']}</em></p>

<footer>
  <p><a href="https://github.com/Zhangheng0610-nb/wenbo-daily" target="_blank">每日文博资讯</a> ｜ 每日早 7:13（北京时间）自动更新 ｜ <a href="../sources.html">信源与方法</a></p>
</footer>

</body>
</html>'''
    return html


# ───────────────── 首页构建 ─────────────────

# ───────────────── 精简首页与独立档案页 ─────────────────

def _report_items_in_order(report):
    """Return daily items in the order used by the report's Markdown/TOC."""
    items = report.get('toc_items') or []
    if items:
        return items
    fallback = []
    for section in ('domestic', 'international'):
        fallback.extend(report.get(section) or [])
    return fallback


def _homepage_compact_date_markup(date_range):
    """Keep full report dates on desktop and use a compact, readable mobile form."""
    text = str(date_range or '')
    match = re.fullmatch(
        r'(\d{4})-(\d{2})-(\d{2})\s+—\s+(\d{4})-(\d{2})-(\d{2})',
        text,
    )
    if not match:
        return escape(text)
    short_text = f'{match.group(2)}.{match.group(3)} — {match.group(5)}.{match.group(6)}'
    return (
        f'<span class="compact-date-full">{escape(text)}</span>'
        f'<span class="compact-date-short">{escape(short_text)}</span>'
    )


def _homepage_compact_update_markup(update_date, description):
    """Use a shorter mobile update label without removing its date meaning."""
    full_text = f'{update_date} · {description}'
    match = re.search(r'(\d{4})-(\d{2})-(\d{2})', str(update_date or ''))
    if not match:
        return escape(full_text)
    short_text = f'{match.group(2)}-{match.group(3)} 更新 · {description}'
    return (
        '<span class="compact-meta-full">'
        f'{escape(full_text)}'
        '</span>'
        '<span class="compact-meta-short">'
        f'{escape(short_text)}'
        '</span>'
    )


def _homepage_compact_card(report, href, kicker, description):
    """Build a small homepage card without copying report body text."""
    date_range = str(report.get('date_range') or report.get('date') or '')
    item_count = len(report.get('items') or [])
    count_text = f'{item_count} 条要闻' if item_count else '编辑观察'
    return f'''
<a class="compact-card" href="{escape(href, quote=True)}">
  <span class="compact-kicker">{escape(kicker)}</span>
  <strong>{_homepage_compact_date_markup(date_range)}</strong>
  <span class="compact-meta">{escape(count_text)} · {escape(description)}</span>
</a>'''


def build_homepage(daily_reports, weekly_reports=None, monthly_reports=None, recruitment_data=None, intern_data=None):
    """Build the concise homepage; historical report lists live on archive.html."""
    daily_reports = sorted(daily_reports or [], key=lambda r: r['date'], reverse=True)
    weekly_reports = sorted(weekly_reports or [], key=lambda r: r['ref_date'], reverse=True)
    monthly_reports = sorted(monthly_reports or [], key=lambda r: r['ref_date'], reverse=True)

    latest_daily = daily_reports[0] if daily_reports else None
    latest_date = str(latest_daily.get('date') or '') if latest_daily else ''
    latest_href = f'reports/{latest_date}.html' if latest_daily else 'archive.html'
    latest_domestic = latest_daily.get('domestic_count', 0) if latest_daily else 0
    latest_regional = latest_daily.get('international_count', 0) if latest_daily else 0
    latest_total = latest_domestic + latest_regional
    hero_items = _report_items_in_order(latest_daily) if latest_daily else []
    hero_links = []
    for index, item in enumerate(hero_items):
        item_id = escape(str(item.get('id', '')), quote=True)
        item_title = escape(_daily_display_title(item))
        href = f'reports/{escape(latest_date, quote=True)}.html#{item_id}'
        # Excerpts come from the published report, never generated marketing copy.
        plain_body = re.sub(r'[*_`]', '', str(item.get('body') or ''))
        limit = 110 if index == 0 else 80
        excerpt = escape(plain_body[:limit]) + ('…' if len(plain_body) > limit else '')
        sources = ' / '.join(dict.fromkeys(str(source.get('name', '')) for source in item.get('sources', [])))
        topic = ' · '.join(item.get('tags', [])[:2]) or '文博动向'
        hero_links.append(f'''<article class="edition-story{' edition-lead' if index == 0 else ''}">
  <div class="edition-label"><span>{escape(topic)}</span><span>{index + 1:02d}</span></div>
  <h3><a href="{href}">{item_title}</a></h3>
  <p class="edition-excerpt">{excerpt}</p>
  <div class="edition-footer"><span class="edition-source">{escape(sources)}</span>
  <a class="edition-read" href="{href}" aria-label="阅读与点评：{item_title}">阅读全文 <span aria-hidden="true">↗</span></a></div>
</article>''')
    hero_list = ''.join(hero_links) or '<p class="muted">暂无已发布日报</p>'

    has_jobs = bool(recruitment_data and recruitment_data.get('sections'))
    has_intern = bool(intern_data and intern_data.get('sections'))
    total_jobs = sum(item.get('status') == 'open' for section in recruitment_data['sections'] for item in section['items']) if has_jobs else 0
    total_intern = sum(item.get('status') == 'open' for section in intern_data['sections'] for item in section['items']) if has_intern else 0
    jobs_update = str((recruitment_data or {}).get('update_date') or '暂无更新')
    intern_update = str((intern_data or {}).get('update_date') or '暂无更新')

    compact_cards = []
    if weekly_reports:
        report = weekly_reports[0]
        compact_cards.append(_homepage_compact_card(
            report, f"reports/weekly-{report['ref_date']}.html", '📰 最新周报', '本周重点与变化'))
    else:
        compact_cards.append('''
<div class="compact-card unavailable">
  <span class="compact-kicker">📰 最新周报</span>
  <strong>暂未发布</strong>
  <span class="compact-meta">周报每周更新</span>
</div>''')
    if monthly_reports:
        report = monthly_reports[0]
        compact_cards.append(_homepage_compact_card(
            report, f"reports/monthly-{report['ref_date']}.html", '📊 最新月报', '月度趋势与观察'))
    else:
        compact_cards.append('''
<div class="compact-card unavailable">
  <span class="compact-kicker">📊 最新月报</span>
  <strong>暂未发布</strong>
  <span class="compact-meta">月报每月更新</span>
</div>''')
    compact_cards.append(f'''
<a class="compact-card" href="intern.html?status=open">
  <span class="compact-kicker">🌱 实习机会</span>
  <strong>{total_intern} 条报名期内</strong>
  <span class="compact-meta">{_homepage_compact_update_markup(intern_update, '文博实习')}</span>
</a>''')
    compact_cards.append(f'''
<a class="compact-card" href="jobs.html?status=open">
  <span class="compact-kicker">💼 招聘信息</span>
  <strong>{total_jobs} 条报名期内</strong>
  <span class="compact-meta">{_homepage_compact_update_markup(jobs_update, '文博招聘')}</span>
</a>''')

    index_css = """<style>
  :root { --bg:#f5f0eb; --card:#fff; --text:#2c2416; --muted:#8b7355; --accent:#8b4513; --tag-bg:#f0e6d3; --border:#e0d5c1; }
  @media (prefers-color-scheme: dark) { :root { --bg:#1a1815; --card:#252320; --text:#e8e0d0; --muted:#9b8b7a; --accent:#d4a76a; --tag-bg:#2a2520; --border:#3a3530; } }
  * { margin:0; padding:0; box-sizing:border-box; }
  html { scroll-behavior:smooth; }
  body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--text); line-height:1.7; padding:16px; max-width:720px; margin:0 auto; }
  header { text-align:center; padding:32px 0 20px; border-bottom:2px solid var(--accent); margin-bottom:24px; }
  header h1 { font-size:1.6em; letter-spacing:.05em; }
  header p.sub { color:var(--muted); font-size:.9em; margin-top:4px; }
  .quick-nav { display:flex; flex-wrap:wrap; justify-content:center; gap:8px; margin:-4px 0 18px; }
  .quick-nav a { display:inline-block; padding:5px 11px; border:1px solid var(--border); border-radius:999px; background:var(--card); color:var(--text); text-decoration:none; font-size:.8em; transition:border-color .15s,color .15s,background .15s; }
  .quick-nav a:hover { border-color:var(--accent); color:var(--accent); background:var(--tag-bg); }
  .quick-nav a.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
  .search-wrap { display:flex; gap:8px; margin-bottom:24px; }
  .search-wrap input { flex:1; min-width:0; padding:12px 16px; font-size:.95em; border:1px solid var(--border); border-radius:24px; background:var(--card); color:var(--text); outline:none; -webkit-appearance:none; }
  .search-wrap input:focus { border-color:var(--accent); }
  .search-wrap input::placeholder { color:var(--muted); opacity:.7; }
  .search-submit { flex:0 0 auto; min-width:68px; padding:0 16px; border:1px solid var(--accent); border-radius:24px; background:var(--accent); color:#fff; font:inherit; font-size:.88em; cursor:pointer; }
  .section-header { font-size:1.05em; color:var(--accent); margin:28px 0 12px; padding-bottom:8px; border-bottom:2px solid var(--border); display:flex; align-items:center; gap:8px; }
  .hero { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:20px; box-shadow:0 1px 3px rgba(0,0,0,.06); }
  .hero-heading { display:flex; justify-content:space-between; gap:12px; align-items:baseline; flex-wrap:wrap; }
  .hero-title { color:var(--accent); font-size:1.25em; }
  .badge { display:inline-block; background:var(--accent); color:#fff; font-size:.72em; padding:2px 8px; border-radius:10px; }
  .hero-list { margin:12px 0 10px 1.2em; }
  .hero-list li { padding:3px 0; }
  .hero-list a { color:var(--text); text-decoration:none; }
  .hero-list a:hover { color:var(--accent); }
  .hero-meta, .hero-more, .muted { color:var(--muted); font-size:.86em; }
  .hero-more { display:block; margin-top:2px; }
  .hero-link { display:inline-block; margin-top:10px; color:var(--accent); font-weight:600; text-decoration:none; }
  .compact-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
  .compact-card { min-width:0; display:flex; flex-direction:column; gap:3px; padding:16px; border:1px solid var(--border); border-radius:10px; background:var(--card); color:var(--text); text-decoration:none; box-shadow:0 1px 3px rgba(0,0,0,.04); transition:border-color .15s,transform .15s; }
  .compact-card:hover { border-color:var(--accent); transform:translateY(-1px); }
  .compact-card.unavailable { color:var(--muted); }
  .compact-kicker { color:var(--accent); font-size:.82em; }
  .compact-card strong { font-size:1.05em; font-weight:650; }
  .compact-meta { color:var(--muted); font-size:.8em; overflow-wrap:anywhere; }
  .compact-date-full, .compact-date-short { white-space:nowrap; }
  .compact-date-short, .compact-meta-short { display:none; }
  .archive-summary { margin-top:28px; padding:16px 18px; border:1px solid var(--border); border-radius:10px; background:var(--card); }
  .archive-summary h2 { color:var(--accent); font-size:1.05em; margin-bottom:5px; }
  .archive-stats { color:var(--muted); font-size:.86em; }
  .archive-link { display:inline-block; margin-top:7px; color:var(--accent); font-weight:600; text-decoration:none; }
  footer { text-align:center; padding:32px 0 20px; color:var(--muted); font-size:.8em; border-top:1px solid var(--border); margin-top:24px; }
  footer a { color:var(--accent); }
  a:focus-visible, button:focus-visible, input:focus-visible { outline:3px solid var(--accent); outline-offset:3px; }
  @media (max-width:520px) {
    body { padding:12px; }
    header { padding-top:24px; }
    header h1 { font-size:1.4em; }
    .quick-nav { justify-content:flex-start; }
    .compact-grid { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
    .compact-card { gap:2px; padding:11px 12px; border-radius:9px; min-height:92px; line-height:1.38; }
    .compact-kicker { font-size:.74em; line-height:1.35; }
    .compact-card strong { font-size:.9em; line-height:1.35; }
    .compact-meta { font-size:.72em; line-height:1.38; }
    .compact-date-full, .compact-meta-full { display:none; }
    .compact-date-short, .compact-meta-short { display:inline; }
    .hero { padding:16px; }
  }
</style>"""

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>每日文博资讯 | 文博·考古·博物馆行业日报</title>
<meta name="description" content="每日文博资讯 — 国内外文物博物馆、考古、文化遗产领域每日推送。AI 自动采集编撰，每天早 7:13（北京时间）更新，已有 {len(daily_reports)} 天日报">
<meta name="keywords" content="文博,考古,博物馆,文化遗产,文物,文博资讯,文博日报,每日文博">
<link rel="canonical" href="https://zhangheng666.top/">
<meta property="og:title" content="每日文博资讯">
<meta property="og:description" content="国内外文物博物馆 · 考古 · 文化遗产 · 每日推送">
<meta property="og:image" content="https://zhangheng666.top/cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:url" content="https://zhangheng666.top/">
<meta property="og:type" content="website">
<meta property="og:site_name" content="每日文博资讯">
<meta name="twitter:card" content="summary_large_image">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="文博日报">
<script type="application/ld+json">
{{
  "@context": "https://schema.org",
  "@type": "WebSite",
  "name": "每日文博资讯",
  "url": "https://zhangheng666.top/",
  "description": "国内外文物博物馆、考古、文化遗产领域每日推送",
  "potentialAction": {{
    "@type": "SearchAction",
    "target": "https://zhangheng666.top/search.html?q={{search_term_string}}",
    "query-input": "required name=search_term_string"
  }}
}}
</script>
{index_css}
</head>
<body>
<header class="news-masthead">
  <div><p class="masthead-kicker">博物馆 / 考古 / 文化遗产</p><h1>文博日报</h1></div>
  <a class="masthead-archive" href="archive.html">往期日报 ↗</a>
</header>
<main>
<nav class="quick-nav" aria-label="主要栏目">
  <a class="primary" href="{escape(latest_href, quote=True)}">今日精选</a>
  <a href="archive.html">日报档案</a>
  <a href="command-center/">🛰️ 数字驾驶舱</a>
  <a href="intern.html">实习</a>
  <a href="jobs.html">招聘</a>
</nav>
<form class="search-wrap" action="search.html" method="get" role="search">
  <input type="search" name="q" placeholder="搜索新闻、机构与地点" autocomplete="off" aria-label="搜索新闻" required>
  <button class="search-submit" type="submit">搜索</button>
</form>
<section class="hero" aria-labelledby="today-heading">
  <div class="hero-heading">
    <h2 id="today-heading" class="hero-title">今日精选 · {escape(latest_date or '—')}</h2>
    <span class="badge">最新</span>
  </div>
  <div class="hero-meta">共 {latest_total} 条 · 国内 {latest_domestic} · 区域/国际 {latest_regional}</div>
  <div class="edition-grid">{hero_list}</div>
  <a class="hero-link" href="{escape(latest_href, quote=True)}">连续阅读本期日报 →</a>
</section>
<section aria-labelledby="recent-heading">
  <div class="section-header" id="recent-heading">专题与机会</div>
  <div class="compact-grid">{''.join(compact_cards)}</div>
</section>
<section class="archive-summary" aria-labelledby="archive-heading">
  <h2 id="archive-heading">历史档案</h2>
  <div class="archive-stats">日报 {len(daily_reports)} 天 · 周报 {len(weekly_reports)} 期 · 月报 {len(monthly_reports)} 期</div>
  <a class="archive-link" href="archive.html">浏览全部档案 →</a>
</section>
</main>
<footer>
  <p>由 <a href="https://github.com/Zhangheng0610-nb/wenbo-daily" target="_blank">每日文博资讯</a> 自动生成 ｜ <a href="command-center/">数字驾驶舱</a> ｜ 每日早 7:13（北京时间）更新 ｜ <a href="sources.html">信源与方法</a> ｜ <a href="about.html">关于本站</a></p>
</footer>
</body>
</html>'''


def build_archive(daily_reports, weekly_reports=None, monthly_reports=None):
    """Build the generated archive page with recent entries visible and older entries expandable."""
    daily_reports = sorted(daily_reports or [], key=lambda r: r['date'], reverse=True)
    weekly_reports = sorted(weekly_reports or [], key=lambda r: r['ref_date'], reverse=True)
    monthly_reports = sorted(monthly_reports or [], key=lambda r: r['ref_date'], reverse=True)

    def daily_card(report, latest=False):
        report_date = str(report.get('date', ''))
        total = report.get('domestic_count', 0) + report.get('international_count', 0)
        badge = ' <span class="badge">最新</span>' if latest else ''
        return f'''
<a class="archive-card" data-issue-date="{escape(report_date, quote=True)}" href="reports/{escape(report_date, quote=True)}.html">
  <strong>📅 {escape(report_date)}</strong>{badge}
  <span class="archive-muted">{escape(str(report.get('weekday', '')))} · 共 {total} 条 · 国内 {report.get('domestic_count', 0)} · 区域/国际 {report.get('international_count', 0)}</span>
</a>'''

    def periodic_card(report, kind, icon):
        ref_date = str(report.get('ref_date', ''))
        date_range = str(report.get('date_range') or ref_date)
        item_count = len(report.get('items') or [])
        count_text = f'共 {item_count} 条要闻' if item_count else '综合编辑观察'
        return f'''
<a class="archive-card" data-issue-date="{escape(ref_date, quote=True)}" href="reports/{kind}-{escape(ref_date, quote=True)}.html">
  <strong>{icon} {escape(date_range)}</strong>
  <span class="archive-muted">{escape(count_text)}</span>
</a>'''

    def archive_group(title, entries, visible_count, empty_text):
        if not entries:
            return f'<section class="archive-group"><h2>{title}</h2><p class="empty">{empty_text}</p></section>'
        visible = ''.join(entries[:visible_count])
        older = ''.join(entries[visible_count:])
        older_block = ''
        if older:
            older_block = f'''
<details class="older-group">
  <summary data-expand-text="展开更早记录（{len(entries) - visible_count} 条）">展开更早记录（{len(entries) - visible_count} 条）</summary>
{older}
</details>'''
        return f'<section class="archive-group"><h2>{title} <span>{len(entries)} 条</span></h2>{visible}{older_block}</section>'

    months = sorted({str(r['date'])[:7] for r in daily_reports} | {str(r['ref_date'])[:7] for r in weekly_reports + monthly_reports}, reverse=True)
    month_options = ''.join(f'<option value="{escape(month, quote=True)}">{escape(month)}</option>' for month in months)
    daily_cards = [daily_card(report, i == 0) for i, report in enumerate(daily_reports)]
    weekly_cards = [periodic_card(report, 'weekly', '📰') for report in weekly_reports]
    monthly_cards = [periodic_card(report, 'monthly', '📊') for report in monthly_reports]
    archive_css = """<style>
  :root { --bg:#f5f0eb; --card:#fff; --text:#2c2416; --muted:#8b7355; --accent:#8b4513; --tag-bg:#f0e6d3; --border:#e0d5c1; }
  @media (prefers-color-scheme: dark) { :root { --bg:#1a1815; --card:#252320; --text:#e8e0d0; --muted:#9b8b7a; --accent:#d4a76a; --tag-bg:#2a2520; --border:#3a3530; } }
  * { box-sizing:border-box; }
  body { margin:0 auto; max-width:720px; padding:16px; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif; line-height:1.7; }
  header { padding:30px 0 18px; border-bottom:2px solid var(--accent); text-align:center; }
  h1 { margin:0; font-size:1.55em; }
  header p { margin:6px 0 0; color:var(--muted); font-size:.9em; }
  .back { display:inline-block; margin:18px 0 4px; color:var(--accent); text-decoration:none; }
  .archive-group { margin-top:24px; }
  .archive-group h2 { display:flex; align-items:baseline; gap:8px; margin:0 0 10px; padding-bottom:7px; border-bottom:2px solid var(--border); color:var(--accent); font-size:1.05em; }
  .archive-group h2 span { color:var(--muted); font-size:.72em; font-weight:normal; }
  .archive-card { display:flex; flex-wrap:wrap; gap:4px 10px; align-items:baseline; margin:9px 0; padding:13px 15px; border:1px solid var(--border); border-radius:9px; background:var(--card); color:var(--text); text-decoration:none; }
  .archive-card:hover { border-color:var(--accent); }
  .archive-muted { color:var(--muted); font-size:.84em; }
  .badge { color:#fff; background:var(--accent); border-radius:10px; padding:1px 7px; font-size:.7em; }
  .older-group { margin-top:10px; }
  .older-group summary { cursor:pointer; min-height:44px; display:flex; align-items:center; padding:9px 12px; border:1px dashed var(--border); border-radius:9px; color:var(--accent); background:var(--card); }
  .collapse-floating { display:none; position:fixed; right:max(16px,calc((100vw - 720px) / 2 + 16px)); bottom:18px; z-index:20; min-height:44px; padding:8px 14px; border:1px solid var(--accent); border-radius:999px; background:var(--accent); color:#fff; font:inherit; font-size:.88em; cursor:pointer; box-shadow:0 4px 14px rgba(0,0,0,.22); }
  .collapse-floating.show { display:inline-flex; align-items:center; justify-content:center; }
  .empty { padding:20px 0; color:var(--muted); }
  footer { margin-top:30px; padding:24px 0 12px; border-top:1px solid var(--border); text-align:center; color:var(--muted); font-size:.8em; }
  footer a { color:var(--accent); }
  a:focus-visible, summary:focus-visible { outline:3px solid var(--accent); outline-offset:3px; }
  @media (max-width:520px) { body { padding:12px; } header { padding-top:24px; } h1 { font-size:1.35em; } .archive-card { display:block; } .archive-muted { display:block; margin-top:2px; } .collapse-floating { right:12px; bottom:14px; } }
</style>"""
    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>文博资讯档案 | 每日文博资讯</title>
<meta name="description" content="浏览每日文博资讯全部日报、周报和月报历史档案。">
<link rel="canonical" href="https://zhangheng666.top/archive.html">
{archive_css}
</head>
<body>
<header>
  <h1>往期日报与专题</h1>
  <p>浏览全部日报、周报和月报历史记录</p>
</header>
<main>
  <a class="back" href="index.html">← 返回首页</a>
  <div class="archive-controls"><label for="archive-month">期号月份</label><select id="archive-month"><option value="">全部月份</option>{month_options}</select><a href="search.html">按关键词查新闻 ↗</a><p id="archive-result" role="status" aria-live="polite"></p></div>
  {archive_group('日报', daily_cards, 7, '暂无日报记录')}
  {archive_group('周报', weekly_cards, 1, '暂无周报记录')}
  {archive_group('月报', monthly_cards, 1, '暂无月报记录')}
</main>
<footer>
  <p><a href="index.html">每日文博资讯</a> · <a href="search.html">搜索全部档案</a> · <a href="sources.html">信源与方法</a></p>
</footer>
<script src="assets/archive.js" defer></script>
<button id="collapse-floating" class="collapse-floating" type="button" aria-label="收起当前展开的档案栏目">↑ 收起本栏</button>
<script>
let activeOlderGroup = null;
const collapseFloating = document.getElementById('collapse-floating');

function hideCollapseFloating(group) {{
  if (group && activeOlderGroup !== group) return;
  activeOlderGroup = null;
  collapseFloating.classList.remove('show');
}}

function syncOlderGroup(group) {{
  const summary = group.querySelector('summary');
  if (group.open) {{
    activeOlderGroup = group;
    summary.textContent = '收起本栏';
    collapseFloating.classList.add('show');
  }} else {{
    summary.textContent = summary.getAttribute('data-expand-text') || '展开更早记录';
    hideCollapseFloating(group);
  }}
}}

document.querySelectorAll('.older-group').forEach(group => {{
  group.addEventListener('toggle', () => syncOlderGroup(group));
}});

collapseFloating.addEventListener('click', () => {{
  if (!activeOlderGroup) return;
  activeOlderGroup.open = false;
}});
</script>
</body>
</html>'''


# ───────────────── 搜索结果页 ─────────────────

def build_search_html():
    """Generate the standalone keyword search page.

    The page reads the unified search index in the browser, then flattens
    matching article items into one deduplicated result stream.
    """
    search_css = '''<style>
  .search-head { text-align: left; padding-bottom: 14px; }
  .search-head h1 { font-size: 1.35em; }
  .search-head .back { font-size: .86em; }
  .search-wrap { display: flex; gap: 8px; margin: 18px 0 10px; }
  .search-wrap input { flex: 1; min-width: 0; padding: 11px 14px; border: 1px solid var(--border); border-radius: 24px; background: var(--card); color: var(--text); font: inherit; outline: none; }
  .search-wrap input:focus { border-color: var(--accent); }
  .search-submit { flex: 0 0 auto; padding: 0 16px; border: 1px solid var(--accent); border-radius: 24px; background: var(--accent); color: #fff; font: inherit; font-size: .88em; cursor: pointer; }
  .search-summary { color: var(--muted); font-size: .84em; margin: 12px 0 16px; }
  .search-result { background: var(--card); border: 1px solid var(--border); border-radius: 10px; margin: 0 0 10px; overflow: hidden; }
  .search-result summary { cursor: pointer; list-style: none; padding: 14px 16px; color: var(--text); font-size: 1em; font-weight: 600; line-height: 1.55; }
  .search-result summary::-webkit-details-marker { display: none; }
  .search-result summary::after { content: '＋'; float: right; margin-left: 12px; color: var(--muted); font-size: 1.05em; font-weight: 400; line-height: 1.45; }
  .search-result[open] summary { color: var(--accent); }
  .search-result[open] summary::after { content: '−'; }
  .search-detail { border-top: 1px solid var(--border); padding: 0 16px 14px; }
  .search-meta { color: var(--muted); font-size: .78em; }
  .search-kind { display: inline-block; padding: 2px 7px; margin-right: 6px; border-radius: 9px; background: var(--tag-bg); color: var(--accent); }
  .search-snippet { color: var(--muted); font-size: .86em; line-height: 1.65; margin: 6px 0; }
  .search-source { color: var(--muted); font-size: .78em; margin-top: 8px; }
  .search-source a { margin-right: 8px; }
  .search-open { margin: 10px 0 0; font-size: .82em; }
  .search-open a { text-decoration: none; }
  .search-tag { display: inline-block; margin: 2px 5px 0 0; padding: 1px 6px; border-radius: 8px; background: var(--tag-bg); color: var(--muted); font-size: .72em; }
  mark { background: #f0c040; color: inherit; border-radius: 2px; padding: 0 1px; }
  .search-empty { text-align: center; color: var(--muted); padding: 42px 0; }
  @media (max-width: 520px) {
    .search-wrap { gap: 6px; }
    .search-submit { padding: 0 13px; }
    .search-result summary { padding: 13px 14px; }
    .search-detail { padding: 0 14px 13px; }
  }
</style>'''

    html = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>搜索文博新闻 | 每日文博资讯</title>
<meta name="description" content="搜索每日文博资讯中的考古、博物馆、文物保护、文化遗产和行业新闻。">
<meta property="og:title" content="搜索文博新闻 | 每日文博资讯">
<meta property="og:description" content="从每日文博资讯历史档案中集中检索相关报道。">
<meta property="og:image" content="https://zhangheng666.top/cover.png">
<meta property="og:type" content="website">
<meta property="og:site_name" content="每日文博资讯">
__SEARCH_CSS__
</head>
<body>
<header class="search-head">
  <p><a class="back" href="index.html">← 返回首页</a></p>
  <h1>搜索资讯与机会</h1>
  <p class="meta">按关键词、收录日期或内容类型查找。</p>
</header>

<main>
  <form class="search-wrap" action="search.html" method="get" role="search">
    <input id="query" name="q" type="search" placeholder="输入关键词，例如：国家文物局、考古、数字化" autocomplete="off" aria-label="搜索关键词">
    <label class="search-type">范围<select name="type" id="search-type"><option value="all">全部内容</option><option value="daily">日报</option><option value="opportunities">招聘与实习</option><option value="weekly">周报</option><option value="monthly">月报</option></select></label>
    <label class="search-type">收录起日<input type="date" name="from" id="search-from"></label>
    <label class="search-type">收录止日<input type="date" name="to" id="search-to"></label>
    <label class="search-type">排序<select name="sort" id="search-sort"><option value="latest">最新优先</option><option value="relevance">匹配度优先</option></select></label>
    <button class="search-submit" type="submit">搜索</button>
    <a class="search-reset" href="search.html">重置</a>
  </form>
  <p id="summary" class="search-summary">请输入关键词开始搜索。</p>
  <section id="results" aria-live="polite"><div class="search-empty">正在加载搜索索引…</div></section>
  <button id="search-more" type="button" hidden>显示更多结果</button>
</main>

<footer>
  <p><a href="index.html">每日文博资讯</a> ｜ 每日早 7:13（北京时间）自动更新 ｜ <a href="sources.html">信源与方法</a></p>
</footer>

<script>
const queryInput = document.getElementById('query');
const summary = document.getElementById('summary');
const results = document.getElementById('results');
const typeLabels = {daily: '日报', weekly: '周报', monthly: '月报', jobs: '招聘', intern: '实习'};

function escapeHtml(value) {
  return String(value || '').replace(/[&<>"']/g, function(ch) {
    return {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[ch];
  });
}
function escapeRegExp(value) {
  const slash = String.fromCharCode(92);
  const special = '.^$*+?()[]{}|' + slash;
  return Array.from(value).map(function(ch) { return special.includes(ch) ? slash + ch : ch; }).join('');
}
function cleanText(value) {
  return String(value || '')
    .replace(/<[^>]*>/g, ' ')
    .replace(/!\\[[^\\]]*\\]\\([^)]*\\)/g, ' ')
    .replace(/\\[([^\\]]+)\\]\\([^)]*\\)/g, '$1')
    .replace(/\\*\\*/g, '')
    .replace(/\\s+/g, ' ')
    .trim();
}
function highlight(value, words) {
  const terms=[...new Set(words)].filter(Boolean).sort((a,b)=>b.length-a.length);
  if(!terms.length)return escapeHtml(value);
  const pattern=new RegExp('(' + terms.map(escapeRegExp).join('|') + ')','gi');
  return String(value||'').split(pattern).map((part,index)=>index%2?'<mark>'+escapeHtml(part)+'</mark>':escapeHtml(part)).join('');
}
function compact(value) { return String(value || '').toLowerCase().replace(/[^0-9a-z\\u4e00-\\u9fff]+/g, ''); }
function sourceList(sources) {
  return (Array.isArray(sources) ? sources : []).map(function(source) {
    const item = typeof source === 'string' ? {name: source, url: ''} : source;
    const name = escapeHtml(item.name || '');
    return ['http:', 'https:'].some(scheme => String(item.url || '').startsWith(scheme + '//')) ? '<a href="' + escapeHtml(item.url) + '" target="_blank" rel="noopener">' + name + '</a>' : name;
  }).filter(Boolean).join(' · ');
}
function itemText(item) {
  return [item.title, (item.originalTitle || ''), item.body, item.commentary, (item.progress || ''), (item.tags || []).join(' '), (item.sources || []).map(function(s) { return typeof s === 'string' ? s : s.name; }).join(' ')].join(' ');
}
function queryGroups(rawQuery) {
  return String(rawQuery || '').trim().toLowerCase().split(/\\s+/).filter(Boolean).map(function(chunk) {
    const chars = Array.from(chunk);
    const cjkOnly = chars.length > 0 && chars.every(function(ch) { return /[\\u4e00-\\u9fff]/.test(ch); });
    const grams = cjkOnly && chars.length > 1 ? chars.slice(0, -1).map(function(_, index) {
      return chars.slice(index, index + 2).join('');
    }) : [];
    return {raw: chunk, grams: grams};
  });
}
function groupMatches(lower, group) {
  return lower.includes(group.raw);
}
function matches(text, groups) {
  const lower = String(text || '').toLowerCase();
  return groups.every(function(group) { return groupMatches(lower, group); });
}
function matchScore(text, groups) {
  const lower = String(text || '').toLowerCase();
  return groups.reduce(function(total, group) {
    if (lower.includes(group.raw)) return total + 3;
    if (!group.grams.length) return total;
    return total + group.grams.filter(function(gram) { return lower.includes(gram); }).length;
  }, 0);
}
function snippet(text, words) {
  const clean = cleanText(text);
  if (!clean) return '';
  const lower = clean.toLowerCase();
  const hit = words.map(function(word) { return lower.indexOf(word); }).filter(function(index) { return index >= 0; }).sort(function(a, b) { return a - b; })[0] || 0;
  const start = Math.max(0, hit - 48);
  const end = Math.min(clean.length, start + 180);
  return (start > 0 ? '…' : '') + highlight(clean.slice(start, end), words) + (end < clean.length ? '…' : '');
}
function renderHit(hit, words) {
  const record = hit.record;
  const item = hit.item;
  const title = item ? item.title : record.title;
  const href = record.path + (item && item.id ? '#' + item.id : '');
  const body = item ? (item.body || item.commentary || item.progress || '') : (record.text || '');
  const tags = item && Array.isArray(item.tags) ? item.tags.map(function(tag) { return '<span class="search-tag">#' + escapeHtml(tag) + '</span>'; }).join('') : '';
  const sources = item ? sourceList(item.sources) : '';
  return '<article class="search-result">' +
    '<h2><a href="' + escapeHtml(href) + '">' + highlight(title, words) + '</a></h2>' +
    '<div class="search-detail">' +
      '<div class="search-meta"><span class="search-kind">' + escapeHtml(typeLabels[record.type] || '档案') + '</span>' + escapeHtml(record.date || '') + '</div>' +
      (item && item.auditLabel ? '<p class="evidence-audit">' + escapeHtml(item.auditLabel + '：' + item.auditNote) + '</p>' : '') +
      (body ? '<p class="search-snippet">' + snippet(body, words) + '</p>' : '') +
      (tags ? '<div>' + tags + '</div>' : '') +
      (sources ? '<div class="search-source">来源：' + sources + '</div>' : '') +
      '<p class="search-open"><a href="' + escapeHtml(href) + '">查看完整条目 →</a></p>' +
    '</div>' +
    '</article>';
}
function renderSearch(data, rawQuery) {
  const query = String(rawQuery || '').trim().toLowerCase();
  queryInput.value = rawQuery || '';
  const params = new URLSearchParams(location.search);
  const sort = params.get('sort') === 'relevance' ? 'relevance' : 'latest';
  const validDate = value => /^\\d{4}-\\d{2}-\\d{2}$/.test(value || '') && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0,10) === value;
  const from = validDate(params.get('from')) ? params.get('from') : '';
  const to = validDate(params.get('to')) ? params.get('to') : '';
  document.getElementById('search-sort').value = sort;
  document.getElementById('search-from').value = from;
  document.getElementById('search-to').value = to;
  if (from && to && from > to) {
    summary.textContent = '起日不能晚于止日。';
    results.innerHTML = '<p class="search-empty">请调整收录日期范围。</p>';
    document.getElementById('search-more').hidden = true;
    return;
  }
  const groups = queryGroups(query);
  const words = groups.map(function(group) { return group.raw; });
  const hits = [];
  const seen = new Set();
  const records = (Array.isArray(data) ? data : []).slice().sort(function(a, b) { return String(b.date || '').localeCompare(String(a.date || '')); });
  const requestedKind = params.get('type');
  const kind = ['daily','opportunities','weekly','monthly'].includes(requestedKind) ? requestedKind : 'all';
  document.getElementById('search-type').value = kind;
  records.forEach(function(record) {
    if ((from || to) && (!validDate(record.date) || (from && record.date < from) || (to && record.date > to))) return;
    if(kind !== 'all' && (kind === 'opportunities' ? !['jobs','intern'].includes(record.type) : record.type !== kind)) return;
    const items = Array.isArray(record.items) ? record.items : [];
    if (items.length) {
      items.forEach(function(item) {
        if (!matches(itemText(item), groups)) return;
        const key = record.path + '#' + (item.id || compact(item.title));
        if (seen.has(key)) return;
        seen.add(key);
        const exactTitle = compact([item.title, (item.originalTitle || '')].join(' ')).includes(compact(query));
        hits.push({record: record, item: item, score: (exactTitle ? 1000 : 0) + matchScore(itemText(item), groups)});
      });
    } else if (matches([record.title, record.text].join(' '), groups)) {
      const key = 'page:' + record.path;
      if (!seen.has(key)) {
        seen.add(key);
        hits.push({record: record, item: null, score: matchScore([record.title, record.text].join(' '), groups)});
      }
    }
  });
  hits.sort(function(a, b) { const dateOrder = String(b.record.date || '').localeCompare(String(a.record.date || '')); return sort === 'latest' ? dateOrder || b.score - a.score : b.score - a.score || dateOrder; });
  // 保留不同报告记录：此处按条目地址去重，不推断事件同一性。
  summary.textContent = (query ? '找到 ' : '浏览 ') + hits.length + ' 条 · ' + (sort === 'latest' ? '最新优先' : '匹配度优先');
  let visible = 30;
  const more = document.getElementById('search-more');
  function draw() {
    results.innerHTML = hits.length ? hits.slice(0, visible).map(function(hit) { return renderHit(hit, words); }).join('') : '<div class="search-empty">没有找到匹配条目。试试缩短关键词、扩大日期范围，或<a href="search.html">重置筛选</a>。</div>';
    more.hidden = visible >= hits.length;
    more.textContent = '显示更多结果（已显示 ' + Math.min(visible,hits.length) + ' / ' + hits.length + '）';
  }
  more.onclick = function(){ visible += 30; draw(); };
  draw();
}

const params = new URLSearchParams(location.search);
const initialQuery = params.get('q') || '';
fetch('search-index.json').then(function(response) {
  if (!response.ok) throw new Error('search index unavailable');
  return response.json();
}).then(function(data) {
  try {
    renderSearch(data, initialQuery);
  } catch (error) {
    console.error('Search rendering failed:', error);
    summary.textContent = '搜索功能运行异常，请刷新重试。';
    results.innerHTML = '<div class="search-empty">请刷新页面后重试。</div>';
  }
}).catch(function(error) {
  console.error('Search index loading failed:', error);
  summary.textContent = '搜索索引暂时不可用。';
  results.innerHTML = '<div class="search-empty">请稍后刷新重试。</div>';
});
</script>
</body>
</html>'''
    return html.replace('__SEARCH_CSS__', CSS + search_css)


# ───────────────── sitemap.xml ─────────────────

def build_sitemap(daily_reports, weekly_reports=None, monthly_reports=None):
    """Generate sitemap.xml listing all pages."""
    from datetime import datetime

    base = 'https://zhangheng666.top'
    urls = []

    # Homepage
    urls.append(f'''  <url>
    <loc>{base}/</loc>
    <changefreq>daily</changefreq>
    <priority>1.0</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/search.html</loc>
    <changefreq>weekly</changefreq>
    <priority>0.6</priority>
  </url>''')

    # Jobs & intern pages
    urls.append(f'''  <url>
    <loc>{base}/jobs.html</loc>
    <changefreq>weekly</changefreq>
    <priority>0.6</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/about.html</loc>
    <changefreq>yearly</changefreq>
    <priority>0.3</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/sources.html</loc>
    <changefreq>weekly</changefreq>
    <priority>0.7</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/intern.html</loc>
    <changefreq>weekly</changefreq>
    <priority>0.6</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/heatmap.html</loc>
    <changefreq>daily</changefreq>
    <priority>0.8</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/digital-trends.html</loc>
    <changefreq>daily</changefreq>
    <priority>0.8</priority>
  </url>''')
    urls.append(f'''  <url>
    <loc>{base}/command-center/</loc>
    <changefreq>daily</changefreq>
    <priority>0.8</priority>
  </url>''')

    # Daily reports
    for r in sorted(daily_reports, key=lambda r: r['date'], reverse=True):
        urls.append(f'''  <url>
    <loc>{base}/reports/{r['date']}.html</loc>
    <lastmod>{r['date']}</lastmod>
    <changefreq>monthly</changefreq>
    <priority>0.8</priority>
  </url>''')

    # Weekly reports
    if weekly_reports:
        for r in sorted(weekly_reports, key=lambda r: r['ref_date'], reverse=True):
            urls.append(f'''  <url>
    <loc>{base}/reports/weekly-{r['ref_date']}.html</loc>
    <changefreq>monthly</changefreq>
    <priority>0.7</priority>
  </url>''')

    # Monthly reports
    if monthly_reports:
        for r in sorted(monthly_reports, key=lambda r: r['ref_date'], reverse=True):
            urls.append(f'''  <url>
    <loc>{base}/reports/monthly-{r['ref_date']}.html</loc>
    <changefreq>monthly</changefreq>
    <priority>0.7</priority>
  </url>''')

    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{chr(10).join(urls)}
</urlset>'''
    return xml


# ───────────────── 关于页面 ─────────────────

def build_about_html():
    """Generate the about page."""
    html = f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<script>if(location.protocol==='http:' && location.hostname==='zhangheng666.top')location.replace('https://'+location.host+location.pathname+location.search)</script>
<title>关于本站 | 每日文博资讯</title>
<meta name="description" content="每日文博资讯 — 网站介绍与内容来源">
<link rel="canonical" href="https://zhangheng666.top/about.html">
<meta property="og:title" content="关于本站 | 每日文博资讯">
<meta property="og:description" content="每日文博资讯 — 国内外文物博物馆、考古、文化遗产领域每日推送">
<meta property="og:image" content="https://zhangheng666.top/cover.png">
<meta property="og:url" content="https://zhangheng666.top/about.html">
<meta property="og:type" content="website">
<meta property="og:site_name" content="每日文博资讯">
{CSS}
</head>
<body>
<main>
<header>
  <h1>🏛️ 关于本站</h1>
  <p class="meta">每日文博资讯 · 网站说明</p>
</header>

<h2 class="section">📖 这是什么</h2>
<p>「每日文博资讯」是一个聚焦<strong>文物、博物馆、考古、文化遗产</strong>领域的每日资讯站点，每日精选国内外要闻，附行业点评、原文链接和历史检索。</p>

<h2 class="section">🕐 更新节奏</h2>
<table>
<tr><th>栏目</th><th>更新频率</th></tr>
<tr><td>📅 日报</td><td>每天早 7:13（北京时间）</td></tr>
<tr><td>📰 周报</td><td>每周日</td></tr>
<tr><td>📊 月报</td><td>每月 1 日</td></tr>
<tr><td>💼 招聘 / 🌱 实习</td><td>每两天（偶数日期）</td></tr>
</table>

<h2 class="section">🗞️ 信源说明</h2>
<p>优先采用官方机构、博物馆、国际组织与专业媒体的原文。<a href="sources.html">查看信源与筛选方法</a>。</p>

<h2 class="section">编辑与反馈</h2>
<p>内容由 AI 辅助采集和编撰，每条新闻附原文链接。</p>
<p>日报精选要闻，行业观察追踪报道趋势，招聘与实习提供申请入口。发现错误可在 <a href="https://github.com/Zhangheng0610-nb/wenbo-daily/issues">GitHub 反馈</a>。</p>

<h2 class="section">🔒 隐私</h2>
<p>本站为纯静态网站：<strong>不收集任何个人信息、不使用 Cookie、不接入任何统计或广告脚本</strong>。</p>

<footer>
  <p><a href="https://github.com/Zhangheng0610-nb/wenbo-daily" target="_blank">每日文博资讯</a> ｜ <a href="index.html">返回首页</a></p>
</footer>
</main>
</body>
</html>'''
    return html


def build_sources_html(daily_reports, heat_data=None):
    """Generate a reader-facing source registry and archive audit page."""
    stats = source_stats(daily_reports)
    heat_data = heat_data or {}
    heat_stats = heat_data.get('stats') or {}
    panel_cards = []
    for row in map_source_registry_rows():
        entry = row['entryUrls'][0] if row['entryUrls'] else '#'
        panel_cards.append(f'''<div class="panel-card">
  <h3><a href="{entry}" target="_blank" rel="noopener">{row['name']}</a></h3>
  <p>{row['role']}</p>
  <p class="source-note">监测域名：{'、'.join(row['domains'])}</p>
</div>''')
    tier_cards = []
    for row in source_registry_rows():
        tier = row['tier']
        domains = '、'.join(row['domains'])
        tier_cards.append(f'''<div class="registry-card source-{tier.lower()}">
  <h3>{row['label']}</h3>
  <p>{row['description']}</p>
  <p class="source-note">登记范围：{domains}</p>
</div>''')
    legacy_hosts = sorted(stats['hosts'].items(), key=lambda x: (-x[1], x[0]))
    legacy_lines = []
    for host, count in legacy_hosts:
        if source_info('https://' + host)['tier'] == 'C':
            legacy_lines.append(f'<li>{host}（{count} 次）</li>')
    legacy_html = ''.join(legacy_lines[:24]) or '<li>当前没有待复核来源</li>'
    audit_class = ' legacy' if stats['C'] else ''
    audit_text = ('历史档案中仍存在未登记来源；它们被保留用于完整记录，但不会进入新的自动发布。'
                  if stats['C'] else '当前档案来源均已登记，可按 A/B 级发布门槛继续维护。')
    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>信源与方法 | 每日文博资讯</title>
<meta name="description" content="每日文博资讯的信源分级、内容筛选、去重和核验方法。">
{CSS}
<style>
  .registry-card {{ border: 1px solid var(--border); border-left: 4px solid var(--accent); background: var(--card); border-radius: 10px; padding: 14px; margin: 12px 0; }}
  .registry-card h3 {{ margin: 0 0 5px; }}
  .registry-card.source-c {{ border-left-color: #b91c1c; }}
  .audit-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin: 14px 0; }}
  .audit-cell {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; text-align: center; }}
  .audit-cell strong {{ display: block; font-size: 1.25em; }}
  .panel-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin:12px 0; }}
  .panel-card {{ border:1px solid var(--border); border-radius:10px; padding:13px; background:var(--card); }}
  .panel-card h3 {{ margin:0 0 4px; font-size:1em; }}
  .panel-card p {{ margin:3px 0; }}
  @media (max-width: 520px) {{ .audit-grid {{ grid-template-columns: repeat(2, 1fr); }} .panel-grid {{ grid-template-columns:1fr; }} }}
</style>
</head>
<body>
<main>
<header>
  <h1>🧭 信源与方法</h1>
  <p class="meta">新闻来源与筛选方法</p>
</header>

<div class="quality-banner{audit_class}"><strong>档案审计：</strong>已检查 {len(daily_reports)} 份日报、{stats['total']} 个来源链接；A级 {stats['A']} 个，B级 {stats['B']} 个，待复核 {stats['C']} 个。{audit_text}</div>

<h2 class="section">🛰️ 地图固定信源池</h2>
<p>地图追踪以下六个固定信源；日报同时选取更广泛的国内外来源。</p>
<div class="panel-grid">{''.join(panel_cards)}</div>
<p><a href="data-health.html">查看各信源最近检查记录</a></p>

<h2 class="section">📚 信源分级</h2>
<p>以下是日报和其他栏目使用的更广发布白名单，不等同于地图固定信源池。</p>
{''.join(tier_cards)}

<h2 class="section">💼 招聘与实习来源标签</h2>
<p>招聘来源分为官方、高校与就业平台、主流招聘平台、二手线索。</p>

<h2 class="section">🧪 发布门槛</h2>
<ol>
  <li>搜索引擎只负责发现候选，最终链接必须指向登记来源。</li>
  <li>涉及政策、考古年代、文物数量、归还争议和招聘截止日期，优先使用A级原文。</li>
  <li>B级来源只作专业补充；找不到可核验原文时宁可不发，不为凑数收录。</li>
  <li>同一事件合并报道，有实质新进展时继续跟进。</li>
  <li>事实摘要和编辑判断分开，无法确认的内容标记“待核”，不把推测写成定论。</li>
  <li>地图先完成固定池全量巡检，再生成日报；没有进入日报的合格固定池内容仍保留在监测库。</li>
</ol>

<h2 class="section">🗺️ 地图事项重要性分档</h2>
<p>地图事项按以下规则分档：<strong>重大</strong>包括国家级政策、世界遗产、重大考古、一级文物或文物安全；<strong>重要</strong>包括一般考古、文物返还追索或重要保护工程；<strong>关注</strong>包括数字化、科技保护、重要展览或开馆；讲座、报名、征集和常规活动归为<strong>一般</strong>。</p>

<h2 class="section">📊 当前档案统计</h2>
<div class="audit-grid">
  <div class="audit-cell"><strong>{stats['total']}</strong>来源链接</div>
  <div class="audit-cell"><strong>{stats['A']}</strong>A级来源</div>
  <div class="audit-cell"><strong>{stats['B']}</strong>B级来源</div>
  <div class="audit-cell"><strong>{stats['C']}</strong>待复核</div>
</div>
<p class="source-note">C级：历史档案中的待复核来源。</p>
<ul>{legacy_html}</ul>

<h2 class="section">纠错反馈</h2>
<p>发现错误可在 <a href="https://github.com/Zhangheng0610-nb/wenbo-daily/issues">GitHub 提交反馈</a>。</p>

<footer><p><a href="index.html">返回首页</a> ｜ <a href="about.html">关于本站</a></p></footer>
</main>
</body>
</html>'''


def build_dedup_index(daily_reports, days=30):
    """生成近 days 天日报标题索引(新→旧),供 auto_task 日报去重比对(防重复机制,2026-08-21)。
    只含 日期+id+标题,紧凑格式,单次 read_file 可全读。仅本地使用(.gitignore 排除,不进 public 站点)。
    """
    sorted_r = sorted(daily_reports, key=lambda r: r['date'], reverse=True)[:days]
    out = []
    for r in sorted_r:
        items = [{'id': it['id'], 'title': _daily_original_title(it)} for it in r['domestic'] + r['international']]
        out.append({'date': r['date'], 'items': items})
    path = os.path.join(SITE_DIR, 'dedup-index.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False)  # 紧凑单行,控制体积保证单次 read_file 全读
    n = sum(len(x['items']) for x in out)
    print(f'Dedup index: {path} ({len(out)} 天, {n} 条标题,供 auto_task 去重)')
    return path


# ───────────────── 主流程 ─────────────────

def main():
    os.makedirs(REPORTS_DIR, exist_ok=True)

    md_files = glob.glob(os.path.join(MD_DIR, '*.md'))
    if not md_files:
        print('No markdown files found in', MD_DIR)
        return

    daily_reports = []
    weekly_reports = []
    monthly_reports = []

    for md_path in sorted(md_files):
        fname = os.path.basename(md_path)
        print(f'Building: {fname}')

        # Read first line to detect type (avoids filename encoding issues on Windows)
        with open(md_path, 'r', encoding='utf-8') as f:
            first_line = f.readline().strip()

        # Determine type by title content
        if '周报' in first_line:
            data = parse_digest(md_path, 'weekly')
            if not data['ref_date']:
                print('  SKIP: could not parse weekly date')
                continue
            from automation.periodic_reports import load_periodic_data
            override = load_periodic_data(SITE_DIR, data)
            if override:
                data = override
            weekly_reports.append(data)
            print(f'  -> parsed weekly-{data["ref_date"]}.html')

        elif '月报' in first_line:
            data = parse_digest(md_path, 'monthly')
            if not data['ref_date']:
                print('  SKIP: could not parse monthly date')
                continue
            from automation.periodic_reports import load_periodic_data
            override = load_periodic_data(SITE_DIR, data)
            if override:
                data = override
            monthly_reports.append(data)
            print(f'  -> parsed monthly-{data["ref_date"]}.html')

        else:
            # Daily report - parse first, build HTML later (need prev/next)
            data = parse_md(md_path)
            if not data['date']:
                print(f'  SKIP: could not parse date')
                continue
            print(f'  -> parsed {data["date"]}')
            daily_reports.append(data)

    # Digests are rendered after all daily reports are parsed so legacy
    # summaries can recover matching original sources from the full archive.
    for data in weekly_reports:
        html = build_digest_html(data, daily_reports)
        html_path = os.path.join(REPORTS_DIR, f'weekly-{data["ref_date"]}.html')
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(html)
    for data in monthly_reports:
        html = build_digest_html(data, daily_reports)
        html_path = os.path.join(REPORTS_DIR, f'monthly-{data["ref_date"]}.html')
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(html)

    # Build a unified search index. It covers editorial archives and the two
    # practical job boards, not only daily reports.
    search_data = []
    for r in daily_reports:
        items = []
        for item in r.get('ordered_items') or r['domestic'] + r['international']:
            search_item = {
                'id': item.get('id', ''),
                'number': item.get('number', ''),
                'title': _daily_display_title(item),
                'body': item['body'] or '',
                'commentary': item['commentary'],
                'tags': item.get('tags', []),
                'sources': [{'name': s.get('name', ''), 'url': s.get('url', '')} for s in item.get('sources', [])],
            }
            audit = audit_for(r['date'], item)
            if audit:
                search_item['auditLabel'] = AUDIT_LABELS[audit['status']]
                search_item['auditNote'] = audit['note']
            original_title = _daily_original_title(item)
            if original_title != search_item['title']:
                search_item['originalTitle'] = original_title
            items.append(search_item)
        search_data.append({
            'type': 'daily',
            'path': f"reports/{r['date']}.html",
            'title': r['title'],
            'date': r['date'],
            'weekday': r['weekday'],
            'domestic_count': r['domestic_count'],
            'international_count': r['international_count'],
            'items': items
        })
    for r in weekly_reports + monthly_reports:
        digest_text = ' '.join([r.get('title', ''), r.get('overview', '')])
        digest_text += ' ' + ' '.join(i.get('title', '') + ' ' + i.get('body', '') + ' ' + i.get('progress', '') for i in r.get('items', []))
        digest_text += ' ' + ' '.join(s.get('title', '') + ' ' + ' '.join(s.get('raw_lines', [])) for s in r.get('rich_sections', []))
        if r.get('layout') == 'periodic-v2':
            periodic_rows = []
            for section in r.get('sections', []):
                periodic_rows.append(section.get('title', '') + ' ' + section.get('summary', ''))
                periodic_rows.extend(
                    row.get('title', '') + ' ' + row.get('summary', '') + ' ' + row.get('whyImportant', '')
                    for row in section.get('items', [])
                )
            periodic_rows.extend(
                row.get('title', '') + ' ' + row.get('summary', '') + ' ' + row.get('whyImportant', '')
                for row in r.get('highlights', [])
            )
            digest_text += ' ' + ' '.join(periodic_rows)
        prefix = 'weekly' if r['type'] == 'weekly' else 'monthly'
        search_data.append({
            'type': r['type'],
            'path': f"reports/{prefix}-{r['ref_date']}.html",
            'title': r['title'],
            'date': r['ref_date'],
            'text': digest_text,
            'items': r.get('items', []),
        })

    # The map corpus is independent from the 4–8 editorial daily selections.
    monitoring_corpus = load_monitoring_corpus()
    heat_data, heat_audit = build_heatmap_data(monitoring_corpus)
    heat_path = os.path.join(SITE_DIR, 'heatmap-data.json')
    with open(heat_path, 'w', encoding='utf-8') as f:
        json.dump(heat_data, f, ensure_ascii=False, indent=2)
    st = heat_data['stats']
    print(f'Heatmap data V3: {heat_path} | 固定池 {st["totalMonitoredRecords"]} 条,纳入地域 {st["includedProvincialRecords"]} 条/{st["provincialEvents"]} 个事件,巡检尝试 {st["coverageDays"]} 天/完整 {st["completeCoverageDays"]} 天')
    _audit_print(heat_audit)
    heat_html = build_heatmap_html()
    heat_html_path = os.path.join(SITE_DIR, 'heatmap.html')
    with open(heat_html_path, 'w', encoding='utf-8') as f:
        f.write(heat_html)
    print(f'Heatmap page: {heat_html_path}')

    # Dedup index for auto_task daily anti-repetition (近30天标题,本地使用)
    build_dedup_index(daily_reports)

    # Build daily report HTML with prev/next navigation
    sorted_daily = sorted(daily_reports, key=lambda r: r['date'])
    for i, r in enumerate(sorted_daily):
        prev_r = sorted_daily[i - 1] if i > 0 else None
        next_r = sorted_daily[i + 1] if i < len(sorted_daily) - 1 else None
        html = build_report_html(r, prev_report=prev_r, next_report=next_r)
        html_path = os.path.join(REPORTS_DIR, f"{r['date']}.html")
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(html)
    print(f'Daily reports: {len(sorted_daily)} pages built')

    # Parse recruitment data
    recruitment_data = None
    if os.path.exists(JOBS_MD):
        recruitment_data = parse_jobs(JOBS_MD)
        if recruitment_data and recruitment_data.get('sections'):
            rec_html = build_jobs_html(recruitment_data)
            rec_path = os.path.join(SITE_DIR, 'jobs.html')
            with open(rec_path, 'w', encoding='utf-8') as f:
                f.write(rec_html)
            total = sum(len(s['items']) for s in recruitment_data['sections'])
            print(f'Jobs: {rec_path} ({total} jobs)')
        else:
            print('Jobs: no listings found in', JOBS_MD)
    else:
        print('Jobs: no source file at', JOBS_MD)

    # Parse internship data
    intern_data = None
    if os.path.exists(INTERN_MD):
        intern_data = parse_jobs(INTERN_MD)
        if intern_data and intern_data.get('sections'):
            intern_html = build_jobs_html(intern_data, page_type='intern')
            intern_path = os.path.join(SITE_DIR, 'intern.html')
            with open(intern_path, 'w', encoding='utf-8') as f:
                f.write(intern_html)
            total_intern = sum(len(s['items']) for s in intern_data['sections'])
            print(f'Intern: {intern_path} ({total_intern} internships)')
        else:
            print('Intern: no listings found in', INTERN_MD)
    else:
        print('Intern: no source file at', INTERN_MD)

    def append_job_search_record(data, kind, path):
        if not data:
            return
        from automation.product import job_id
        items = []
        for section in data.get('sections', []):
            for item in section.get('items', []):
                parts = [str(item.get(key, '')) for key in
                         ('education', 'location', 'deadline', 'note', 'application')]
                parts.extend(item.get('details', []))
                items.append({'id': job_id(item),
                              'title': item['institution'] + ' — ' + item['position'],
                              'body': ' · '.join(filter(None, parts)),
                              'tags': [section['category']],
                              'sources': item.get('links', [])})
        search_data.append({'type': kind, 'path': path + '?status=all',
                            'title': '实习与志愿服务' if kind == 'intern' else '文博招聘',
                            'date': data.get('update_date', ''), 'text': '', 'items': items})

    from automation.opportunity_evidence import write_projection
    write_projection(SITE_DIR, [('jobs', recruitment_data), ('intern', intern_data)], datetime.now(CN_TZ))
    append_job_search_record(recruitment_data, 'jobs', 'jobs.html')
    append_job_search_record(intern_data, 'intern', 'intern.html')
    idx_path = os.path.join(SITE_DIR, 'search-index.json')
    with open(idx_path, 'w', encoding='utf-8') as f:
        json.dump(search_data, f, ensure_ascii=False, indent=2)
    print(f'Search index: {idx_path} ({len(search_data)} searchable pages)')

    search_html = build_search_html()
    search_path = os.path.join(SITE_DIR, 'search.html')
    with open(search_path, 'w', encoding='utf-8') as f:
        f.write(search_html)
    print(f'Search page: {search_path}')

    # Build index with all sections
    index_html = build_homepage(daily_reports, weekly_reports, monthly_reports, recruitment_data, intern_data)
    index_path = os.path.join(SITE_DIR, 'index.html')
    with open(index_path, 'w', encoding='utf-8') as f:
        f.write(index_html)
    print(f'Index: {index_path} ({len(daily_reports)} 日报 + {len(weekly_reports)} 周报 + {len(monthly_reports)} 月报 + {"招聘" if recruitment_data else "无招聘"} + {"实习" if intern_data else "无实习"})')

    archive_html = build_archive(daily_reports, weekly_reports, monthly_reports)
    archive_path = os.path.join(SITE_DIR, 'archive.html')
    with open(archive_path, 'w', encoding='utf-8') as f:
        f.write(archive_html)
    print(f'Archive: {archive_path} ({len(daily_reports)} 日报 + {len(weekly_reports)} 周报 + {len(monthly_reports)} 月报)')

    # Build about page
    about_html = build_about_html()
    about_path = os.path.join(SITE_DIR, 'about.html')
    with open(about_path, 'w', encoding='utf-8') as f:
        f.write(about_html)
    print(f'About: {about_path}')

    sources_html = build_sources_html(daily_reports, heat_data)
    sources_path = os.path.join(SITE_DIR, 'sources.html')
    with open(sources_path, 'w', encoding='utf-8') as f:
        f.write(sources_html)
    print(f'Sources: {sources_path}')

    # Build robots.txt
    robots_txt = 'User-agent: *\nAllow: /\n\nSitemap: https://zhangheng666.top/sitemap.xml\n'
    with open(os.path.join(SITE_DIR, 'robots.txt'), 'w', encoding='utf-8') as f:
        f.write(robots_txt)
    print('robots.txt: written')

    # Build sitemap.xml
    sitemap_xml = build_sitemap(daily_reports, weekly_reports, monthly_reports)
    sitemap_path = os.path.join(SITE_DIR, 'sitemap.xml')
    with open(sitemap_path, 'w', encoding='utf-8') as f:
        f.write(sitemap_xml)
    print(f'Sitemap: {sitemap_path} ({len(daily_reports)} daily + {len(weekly_reports)} weekly + {len(monthly_reports)} monthly)')

    # Ordinary builds are intentionally side-effect-free for data collection.
    # The formal daily job runs --incremental explicitly before this page-only
    # rebuild; --build-only remains available for manual page rebuilds.
    import digital_trend
    digital_trend.main(['--build-only'])
    import build_command_center
    build_command_center.main(daily_reports)
    from automation.product import finish_site
    finish_site(SITE_DIR, daily_reports)

    print('\nBuild complete. Run validation before deployment.')


if __name__ == '__main__':
    main()
