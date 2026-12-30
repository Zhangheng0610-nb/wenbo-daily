"""The official RSS bridge is a discovery source, not proof of publication."""
from datetime import date
import unittest
from unittest.mock import patch
from xml.sax.saxutils import escape
from automation import daily_discovery as D

TITLE = 'Raknehaugen lå ikke alene: Georadar viser spor etter flere ukjente gravhauger'
URL = 'https://www.niku.no/2026/12/raknehaugen-la-ikke-alene-georadar-viser-spor-etter-flere-ukjente-gravhauger/'
SPEC = next(s for s in D.SOURCE_SCANS if s['sourceId'] == 'niku-news-rss')
START, END = date(2026, 12, 24), date(2026, 12, 30)

def item(title, url, published=None):
    stamp = '' if published is None else f'<pubDate>{escape(published)}</pubDate>'
    return f'<item><title>{escape(title)}</title><link>{escape(url)}</link>{stamp}</item>'

def feed(*items):
    return '<rss version="2.0"><channel><title>NIKU</title>' + ''.join(items) + '</channel></rss>'

class OfficialRssTests(unittest.TestCase):
    def scan(self, xml):
        with patch.object(D, 'fetch', return_value=xml):
            return D.scan_page(SPEC, START, END)

    def test_actual_title_enters_verification_queue_without_evidence_promotion(self):
        status, rows = self.scan(feed(item(TITLE, URL, 'Mon, 28 Dec 2026 08:46:04 +0000')))
        self.assertEqual(status['status'], 'checked')
        self.assertEqual(rows[0]['publishedDate'], '2026-12-28')
        self.assertEqual(rows[0]['publicationDateBasis'], 'source_listing')
        self.assertNotIn('articleVerified', rows[0])
        events = D.aggregate_event_candidates(rows)
        result = D.evaluate_candidate_pool(END, events, previous_rejections=[])['records'][0]
        self.assertEqual(result['candidateDisposition'], 'needs_verification')
        self.assertEqual(result['evidenceTierAtDiscovery'], 'C')
        self.assertEqual(result['evidenceQueueClass'], 'priority')
        self.assertGreaterEqual(result['editorialPriorityScore'], 70)

    def test_each_item_date_is_independent_and_only_first_party_links_are_scanned(self):
        status, rows = self.scan(feed(
            item(TITLE, URL, 'Mon, 28 Dec 2026 08:46:04 +0000'),
            item('Old result', 'https://www.niku.no/2026/12/old/', 'Mon, 14 Dec 2026 10:00:00 +0000'),
            item('Future result', 'https://www.niku.no/2026/12/future/', 'Thu, 31 Dec 2026 10:00:00 +0000'),
            item('Undated result', 'https://www.niku.no/2026/12/28/undated/'),
            item('Offsite', 'https://niku.no.example.test/news/', 'Mon, 28 Dec 2026 10:00:00 +0000'),
        ))
        self.assertEqual([r['url'] for r in rows], [URL])
        self.assertEqual(status['linksSeen'], 4)
        self.assertEqual(status['outsideWindow'], 2)
        self.assertEqual(status['undatedLinks'], 1)

    def test_empty_or_invalid_feed_is_not_success(self):
        for xml in (feed(), '<html>challenge</html>', '<rss>'):
            status, rows = self.scan(xml)
            self.assertEqual(status['status'], 'parse_failed')
            self.assertFalse(rows)

    def test_old_dated_feed_is_checked_without_inventing_updates(self):
        status, rows = self.scan(feed(item(TITLE, URL, 'Mon, 14 Dec 2026 10:00:00 +0000')))
        self.assertEqual(status['status'], 'checked')
        self.assertEqual(status['outsideWindow'], 1)
        self.assertFalse(rows)

    def test_subject_and_action_both_required_and_scope_bounded(self):
        for record in (
            {'title': 'Kurs om georadar og ukjente gravhauger', 'url': URL},
            {'title': 'Georadar viser spor etter en moderne vannledning', 'url': URL},
            {'title': TITLE, 'url': 'https://example.test/news'},
        ):
            self.assertFalse(D.niku_native_signals(record))
        self.assertEqual(D.niku_native_signals({'title': TITLE, 'url': URL}),
                         {'archaeological_new_knowledge', 'digital_heritage_practice'})

if __name__ == '__main__':
    unittest.main()
