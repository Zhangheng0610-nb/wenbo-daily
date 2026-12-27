"""Shared static product shell, freshness evidence and RSS. No network I/O."""
from pathlib import Path
from html import escape
from urllib.parse import urlsplit
import hashlib
import json
import re
import xml.etree.ElementTree as ET

ORIGIN = 'https://zhangheng666.top'
NAV = [('index.html', '资讯'), ('command-center/', '行业观察'), ('jobs.html', '机会'), ('archive.html', '档案'), ('search.html', '搜索'), ('reading.html', '收藏')]
CATALOGUE_PAGES = {
    'jobs.html': ('opportunities-page', 'opportunities.css'),
    'intern.html': ('opportunities-page', 'opportunities.css'),
    'archive.html': ('archive-page', 'archive.css'),
}


def job_id(item):
    """Stable across reorder, status changes and editorial notes."""
    identity = '|'.join(str(item.get(k, '')).strip() for k in
                        ('institution', 'position', 'link_url', 'deadline'))
    return 'job-' + hashlib.sha256(identity.encode()).hexdigest()[:14]


def safe_url(value):
    value = str(value or '').strip()
    if any(ord(c) < 32 for c in value):
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ('http', 'https') and parsed.hostname:
            return value
        if parsed.scheme == 'mailto' and '@' in parsed.path:
            return value
    except ValueError:
        pass
    return ''


# The analytical dashboards keep their own calibrated chart/contrast palette.
# Reading destinations share one local preference across all paths.
FIXED_CHART_PAGES = {'command-center/index.html', 'heatmap.html', 'digital-trends.html'}
PALETTES = (('navy', '深蓝灰'), ('ink', '黑白灰'), ('paper', '暖纸色'), ('wine', '绛红灰'))


def palette_control():
    choices = ''.join(
        f'<button type="button" data-palette="{key}" aria-pressed="{str(key == "navy").lower()}">'
        f'<span class="palette-swatch" aria-hidden="true"></span>{name}</button>'
        for key, name in PALETTES
    )
    return ('<details class="site-palette" hidden><summary aria-label="选择网站配色">配色</summary>'
            '<div class="site-palette__panel" aria-label="网站配色">'
            '<p>主题配色</p>' + choices +
            '<small>本浏览器记住选择 · 跟随系统明暗</small></div></details>')


def catalogue_header(prefix, path, active):
    links = ''.join(
        f'<a href="{prefix}{url}"'
        + (f' aria-current="{"page" if path == url else "location"}"' if url == active else '')
        + f'>{label}</a>'
        for url, label in NAV if url != 'search.html'
    )
    name_tag = 'h1' if path == 'index.html' else 'span'
    return f'''<header class="site-header" data-product-shell>
  <div class="site-header__inner">
    <a class="skip-link" href="#product-main">跳到正文</a>
    <a class="site-brand" href="{prefix}index.html">
      <{name_tag} class="site-brand__name">文博日报</{name_tag}>
      <span class="site-brand__subtitle">博物馆 · 考古 · 文化遗产</span>
    </a>
    <nav class="site-nav" aria-label="主要栏目">{links}</nav>
    <a class="site-header__search" href="{prefix}search.html"><span aria-hidden="true"></span>搜索</a>
    <details class="site-menu">
      <summary>栏目</summary>
      <nav aria-label="移动端栏目">{links}</nav>
    </details>
    {palette_control()}
  </div>
</header>'''


def decorate(html, path):
    assets = Path(__file__).resolve().parents[1] / 'assets'

    def css_version(name):
        return hashlib.sha256((assets / name).read_bytes().replace(b'\r\n', b'\n')).hexdigest()[:12]

    asset_version = css_version('product.css')
    catalogue = CATALOGUE_PAGES.get(path)
    if path.startswith('reports/'):
        catalogue = ('report-page', 'report.css')
    elif path == 'index.html' and '<main class="home-main"' in html:
        catalogue = ('home-page', 'home.css')
    prefix = '../' * (len(Path(path).parts) - 1)
    themed = path not in FIXED_CHART_PAGES
    palette_head = ''
    if themed:
        # Version both assets, and initialise in the head before body paint.
        for name, attr in (('palette.css', 'href'), ('palette.js', 'src')):
            href = f'{prefix}assets/{name}'
            versioned = f'{href}?v={css_version(name)}'
            if attr == 'href':
                html = re.sub(r'<link rel="stylesheet" href="' + re.escape(href) + r'(?:\?v=[0-9a-f]+)?">', '', html)
                palette_head += f'<link rel="stylesheet" href="{versioned}">'
            else:
                html = re.sub(r'<script src="' + re.escape(href) + r'(?:\?v=[0-9a-f]+)?"></script>', '', html)
                palette_head += f'<script src="{versioned}"></script>'
    active = 'archive.html' if path.startswith('reports/') else path
    if path == 'intern.html':
        active = 'jobs.html'
    if path in ('heatmap.html', 'digital-trends.html'):
        active = 'command-center/'
    if path == 'command-center/index.html':
        active = 'command-center/'

    if catalogue:
        page_class, page_css = catalogue
        html = _catalogue_body(html, page_class)
        style_links = []
        for name in ('catalogue.css', page_css):
            href = f'{prefix}assets/{name}'
            html = re.sub(r'<link rel="stylesheet" href="' + re.escape(href) + r'(?:\?v=[0-9a-f]+)?">', '', html)
            style_links.append(f'<link rel="stylesheet" href="{href}?v={css_version(name)}">')
        nav = catalogue_header(prefix, path, active)
    else:
        links = ''.join(f'<a href="{prefix}{url}"' + (' aria-current="page"' if active == url else '') + f'>{label}</a>' for url, label in NAV)
        nav = f'<div class="product-bar" data-product-shell><a class="skip-link" href="#product-main">跳到正文</a><a class="product-brand" href="{prefix}index.html">文博<span>DAILY</span></a><nav aria-label="全站导航">{links}</nav>{palette_control() if themed else ""}</div>'

    if 'data-product-shell' in html:
        html = re.sub(r'(href="(?:\.\./)*assets/product\.css)(?:\?v=[0-9a-f]+)?(")',
                      lambda match: match[1] + '?v=' + asset_version + match[2], html)
        if catalogue:
            html = re.sub(r'<(header|div)\b[^>]*\bdata-product-shell[^>]*>.*?</\1>',
                          lambda _: nav, html, count=1, flags=re.S)
            return html.replace('</head>', ''.join(style_links) + palette_head + '</head>', 1)
        html = re.sub(r'<details class="site-palette"[^>]*>.*?</details>', '', html, count=1, flags=re.S)
        html = re.sub(r'<nav aria-label="全站导航">.*?</nav>',
                      lambda match: '<nav aria-label="全站导航">' + links + '</nav>' + (palette_control() if themed else ''),
                      html, count=1, flags=re.S)
        return html.replace('</head>', palette_head + '</head>', 1)
    head = f'<link rel="stylesheet" href="{prefix}assets/product.css?v={asset_version}"><script src="{prefix}assets/product.js" defer></script><script src="{prefix}assets/reader.js" defer></script><link rel="alternate" type="application/rss+xml" title="每日文博资讯" href="{prefix}feed.xml">'
    canonical = ORIGIN + ('/' if path == 'index.html' else '/' + path)
    if 'rel="canonical"' not in html:
        head += f'<link rel="canonical" href="{canonical}">'
    if 'name="description"' not in html:
        title = re.search(r'<title>(.*?)</title>', html, re.S)
        head += '<meta name="description" content="' + escape(re.sub('<[^>]+>', '', title[1]) if title else '文博资讯与行业机会', quote=True) + '">'
    html = html.replace('</head>', head + '\n' + (''.join(style_links) if catalogue else '') + palette_head + '</head>', 1)
    html = re.sub(r'<body([^>]*)>', lambda m: '<body' + m[1] + '>' + nav, html, count=1)
    # An existing main retains its layout and receives the skip target.
    if '<main' in html:
        html = re.sub(r'<main([^>]*)>', lambda m: '<main' + m[1] + ' tabindex="-1" id="product-main">', html, count=1)
    else:
        html = html.replace(nav, nav + '<main id="product-main" tabindex="-1">', 1)
        html = html.replace('<footer>', '</main><footer>', 1) if '<footer>' in html else html.replace('</body>', '</main></body>')
    html = html.replace('<body>', '<body class="product-page">', 1)
    return html


def _catalogue_body(html, page_class):
    def add_classes(body):
        attributes = body[1]
        match = re.search(r'\bclass=(["\'])(.*?)\1', attributes)
        classes = match[2].split() if match else []
        for name in ('product-page', 'catalogue-page', page_class):
            if name not in classes:
                classes.append(name)
        class_attr = 'class="' + ' '.join(classes) + '"'
        if match:
            attributes = attributes[:match.start()] + class_attr + attributes[match.end():]
        else:
            attributes += ' ' + class_attr
        return '<body' + attributes + '>'

    return re.sub(r'<body\b([^>]*)>', add_classes, html, count=1)


def finish_site(root, reports):
    root = Path(root)
    from automation.reader_product import write_reader_product
    write_reader_product(root, reports)
    latest = max((r['date'] for r in reports), default='')
    from automation.ingestion_health import write_health
    write_health(root, latest)
    monitoring = root / 'content' / '监测' / (latest + '.json')
    payload = json.loads(monitoring.read_text(encoding='utf-8')) if monitoring.exists() else {}
    coverage = payload.get('coverage', [])
    live = payload.get('mode') == 'operational' and payload.get('runType') == 'live'
    complete = sum(c.get('status') in ('success', 'no_update') for c in coverage) if live else 0
    status = {'latestReport': latest, 'monitoringDate': payload.get('date'),
              'operational': live, 'completeSources': complete, 'expectedSources': 6,
              'coverage': [{'sourceId': c.get('sourceId'), 'status': c.get('status'), 'checkedAt': c.get('checkedAt')} for c in coverage]}
    (root / 'site-status.json').write_text(json.dumps(status, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    pages = list(root.glob('*.html')) + list((root / 'reports').glob('*.html')) + list((root / 'command-center').glob('*.html'))
    for page in pages:
        relative = page.relative_to(root).as_posix()
        html = page.read_text(encoding='utf-8')
        if relative == 'index.html':
            evidence = (
                f'<aside class="freshness" data-report-date="{latest}">'
                f'<strong>最近发布：{latest}</strong>'
                f'<span data-freshness-message>固定信源 {latest} 巡检 {complete}/6'
                + ('' if live else ' · 当日检查未记录')
                + '</span><a href="data-health.html">查看采集与更新记录</a></aside>'
            ) if latest else ''
            html = html.replace('<!-- homepage:freshness -->', evidence, 1)
        page.write_text(decorate(html, relative), encoding='utf-8')
    rss = ET.Element('rss', version='2.0')
    channel = ET.SubElement(rss, 'channel')
    for k, v in [('title', '每日文博资讯'), ('link', ORIGIN), ('description', '文博、考古、博物馆与文化遗产精选。事实以链接原文为准。'), ('language', 'zh-CN')]:
        ET.SubElement(channel, k).text = v
    for report in sorted(reports, key=lambda r: r['date'], reverse=True)[:30]:
        item = ET.SubElement(channel, 'item')
        link = ORIGIN + '/reports/' + report['date'] + '.html'
        ET.SubElement(item, 'title').text = '文博日报 · ' + report['date']
        ET.SubElement(item, 'link').text = link
        ET.SubElement(item, 'guid', isPermaLink='true').text = link
        entries = report.get('ordered_items') or report['domestic'] + report['international']
        ET.SubElement(item, 'description').text = '\n'.join(row['title'] for row in entries)
        # No invented publication time: the date is part of the title; pubDate is omitted.
    ET.indent(rss)
    (root / 'feed.xml').write_bytes(ET.tostring(rss, encoding='utf-8', xml_declaration=True))
    print(f'Product shell: {len(pages)} pages; RSS and source coverage written.')
