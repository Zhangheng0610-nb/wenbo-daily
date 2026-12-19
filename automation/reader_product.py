"""Reader-facing projections: explicit editorial event identity, dates, and source documents.

Never infer event identity solely from a shared source URL: a digest can contain
several events. Never use the report's issue date as a source publication date.
"""
import json
from pathlib import Path
from datetime import date,timedelta
from html import escape
from automation.evidence_audit import audit_for
from automation.product import safe_url

def reader_events(root,reports):
    root=Path(root)
    if not reports:return []
    cutoff=date.fromisoformat(max(r['date'] for r in reports))-timedelta(days=13)
    groups={}
    for report in sorted(reports,key=lambda r:r['date'],reverse=True):
        if date.fromisoformat(report['date'])<cutoff:continue
        path=root/'content/候选'/f'{report["date"]}.json'
        candidates=json.loads(path.read_text(encoding='utf-8')).get('candidates',[]) if path.exists() else []
        for item in report.get('ordered_items') or report['domestic']+report['international']:
            audit=audit_for(report['date'],item)
            if audit and audit['status']!='supported':continue
            matching=[c for c in candidates if c.get('selectedForDaily') and
                      c.get('dailyItemTitle',c.get('title'))==item['title'] and
                      c.get('dailyItemNumber')==item['number']]
            candidate=matching[0] if len(matching)==1 else {}
            key=candidate.get('eventId') or f'entry-{report["date"]}-{item["id"]}'
            occurrence={'reportDate':report['date'],'url':f'reports/{report["date"]}.html#{item["id"]}',
                        'title':item['title'],'publishedDate':candidate.get('publishedDate'),
                        'newDevelopment':bool(candidate.get('newDevelopment')),
                        'documents':[{'title':s['name'],'url':s['url']} for s in item['sources'] if safe_url(s.get('url'))]}
            if key not in groups:
                groups[key]={'id':key,'title':item['title'],'tags':item.get('tags',[]),
                             'summary':item['body'],'updates':[]}
            groups[key]['updates'].append(occurrence)
    return list(groups.values())

def _previous_edition_events(root, reports, events, latest):
    """Find an earlier issue for display when the reading window has no prior stories."""
    if any(event['updates'][0]['reportDate'] != latest for event in events):
        return []
    current_ids = {event['id'] for event in events}
    for report in sorted(reports, key=lambda report: report['date'], reverse=True):
        if report['date'] == latest:
            continue
        previous = [event for event in reader_events(root, [report]) if event['id'] not in current_ids]
        if previous:
            return previous
    return []


def _reader_entry(event, *, archived, visible):
    update = event['updates'][0]
    report_date = escape(update['reportDate'])
    url = escape(update['url'], quote=True)
    title = escape(event['title'])
    summary = ' '.join((event['summary'] or '').split())
    if len(summary) > 100:
        summary = summary[:100].rstrip('，、；：') + '…'
    excerpt = f'<p class="reader-excerpt">{escape(summary)}</p>' if summary else ''
    topics = escape(' '.join(event['tags']), quote=True)
    labels = event['tags'][:1] + [doc['title'] for doc in update['documents'][:1]]
    metadata = ''.join(f' · {escape(label)}' for label in labels if label)
    history = []
    for occurrence in event['updates']:
        date = escape(occurrence['reportDate'])
        occurrence_url = escape(occurrence['url'], quote=True)
        label = '新进展' if occurrence['newDevelopment'] else '日报记录'
        source_date = occurrence['publishedDate']
        published = f' · 原文 {escape(source_date)}' if source_date and source_date != occurrence['reportDate'] else ''
        history.append(f'<p><a href="{occurrence_url}">{date} · {label}</a>{published}</p>')
        for document in occurrence['documents']:
            source_url = escape(document['url'], quote=True)
            source_title = escape(document['title'])
            history.append(f'<p><a href="{source_url}" target="_blank" rel="noopener noreferrer">{source_title}</a></p>')
    archive_attr = ' data-archive="true"' if archived else ''
    hidden_attr = '' if visible else ' hidden'
    return f'''<article class="reader-entry" data-report-date="{report_date}" data-topics="{topics}"{archive_attr}{hidden_attr}>
  <h3><a href="{url}">{title}</a></h3>
  {excerpt}
  <p class="reader-meta"><time datetime="{report_date}">{report_date}</time>{metadata}</p>
  <div class="home-recent-actions">
    <button class="save-entry" type="button" data-save-id="{escape(event['id'], quote=True)}" data-save-url="{url}" data-save-title="{title}" aria-pressed="false">收藏</button>
    <details class="event-history"><summary>原文与收录记录</summary>{''.join(history)}</details>
  </div>
</article>'''


def _homepage_reader_section(root, reports, events):
    latest = max((report['date'] for report in reports), default='')
    previous = _previous_edition_events(root, reports, events, latest)
    archive_ids = {event['id'] for event in previous}
    heading = '往期新闻' if previous else '近期新闻'
    page_size = 4
    rows = []
    shown = 0
    for event in events + previous:
        visible = event['updates'][0]['reportDate'] != latest and shown < page_size
        if visible:
            shown += 1
        rows.append(_reader_entry(event, archived=event['id'] in archive_ids, visible=visible))
    empty_hidden = ' hidden' if shown else ''
    return f'''<section class="reader-feed" data-latest="{latest}" data-page-size="{page_size}" aria-labelledby="followup-heading">
  <div class="reader-heading"><h2 id="followup-heading">{heading}</h2><a href="archive.html">浏览往期日报 <span aria-hidden="true">→</span></a></div>
  <details class="home-reader-filters" hidden>
    <summary>筛选{heading}</summary>
    <div class="reader-controls">
      <label class="reader-period">范围<select id="reader-period"><option value="earlier">此前新闻</option><option value="all">近两周全部</option></select></label>
      <label class="reader-keyword">关键词<input id="reader-query" type="search" placeholder="机构、地点或事件"></label>
      <label class="reader-filter">主题<select id="reader-topic"><option value="">全部</option><option value="考古">考古</option><option value="博物馆">博物馆</option><option value="文物保护">文物保护</option><option value="政策">政策</option><option value="数字">数字化</option></select></label>
      <button id="reader-reset" type="button">清除筛选</button>
    </div>
    <p id="reader-result" role="status"></p>
  </details>
  <div class="home-recent-list">{''.join(rows)}</div>
  <p class="reader-meta" id="reader-empty"{empty_hidden}>暂无可浏览的往期新闻。</p>
  <button id="reader-more" type="button" hidden>查看更多</button>
</section>'''


def write_reader_product(root, reports):
    root = Path(root)
    events = reader_events(root, reports)
    (root/'reader-events.json').write_text(json.dumps({'schemaVersion':1,'window':'latest-report-minus-13-days','events':events},ensure_ascii=False,separators=(',',':'))+'\n', encoding='utf-8')
    section = _homepage_reader_section(root, reports, events)
    page = root / 'index.html'
    html = page.read_text(encoding='utf-8')
    page.write_text(html.replace('<!-- homepage:recent-news -->', section, 1), encoding='utf-8')
    (root/'reading.html').write_text('''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>我的收藏 | 文博</title></head><body><header><h1>我的收藏</h1><p>保存报道和岗位，方便继续阅读或申请。收藏仅保存在当前浏览器；清除网站数据后会丢失，不会跨设备同步。</p></header><section id="reading-list" aria-label="收藏条目"><p>启用 JavaScript 后可读取此浏览器的收藏。</p></section><p id="save-message" role="status" aria-live="polite"></p><footer><a href="index.html">返回资讯</a> · <a href="jobs.html">查看招聘机会</a></footer></body></html>''', encoding='utf-8')
