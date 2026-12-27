"""Regression from immutable 2026-12-27 discovery audit; no network."""
from datetime import date
import unittest
from automation.daily_discovery import (
    canonical_article_identity, historical_published_event_relation,
    is_relevant_record, is_high_value_record, evaluate_candidate_pool,
    select_evidence_upgrade_queue, editorial_priority,
)
from automation.industry_signals import object_action_signals

DAY = date(2026,12,27)

class ObjectActionRecallTests(unittest.TestCase):
    def row(self, title, url='https://www.ncha.gov.cn/art/2026/12/25/art_722_206617.html'):
        return {'title':title,'url':url,'publishedDate':'2026-12-25','eventId':title,
                'duplicateStatus':'unique_event','discoveryReports':[{'title':title,'url':url}]}

    def test_real_failed_samples_must_reach_original_verification(self):
        rows = [
            self.row('子弹库战国帛书（第一卷）回归祖国新闻发布会在京召开'),
            self.row('-国宝重器“拍CT” 湖北曾侯乙建鼓座研究成果发布',
                     'https://www.chinanews.com.cn/cul/2026/12-25/10755003.shtml'),
        ]
        ev = evaluate_candidate_pool(DAY,rows,previous_rejections=[])
        self.assertEqual(len(select_evidence_upgrade_queue(ev['records'])['events']),2)
        for row in ev['records']:
            self.assertTrue(is_relevant_record(row))
            self.assertTrue(is_high_value_record(row))
            self.assertEqual(row['evidenceTierAtDiscovery'],'A')
            self.assertEqual(row['candidateDisposition'],'needs_verification')
            self.assertIn('object_action_requires_original_verification',row['filterReasons'])
            self.assertNotIn('evidenceSources',row)
            self.assertGreaterEqual(row['editorialPriorityScore'],55)
        self.assertEqual(ev['provisionalWouldBeSelected'],[])

    def test_generic_other_object_actions(self):
        for title in ['海外流失古籍正式返还中国','流失简牍成功归国',
                      '馆藏青铜器无损检测成果正式发布',
                      '国宝重器三维复原研究成果公布',
                      '馆藏古代纺织品无损检测首次确认染料成分']:
            with self.subTest(title=title):
                self.assertTrue(object_action_signals(self.row(title)))

    def test_negative_no_new_industry_action(self):
        for title in [
            '青铜器CT扫描方法探析', '馆藏青铜器无损检测实验研究论文发布',
            '博物馆开展文物数字化修复科普讲座',
            '医学CT研究成果发布', '某医院CT设备首次完成校准',
            '文物CT扫描技术介绍', '文物返还研究综述',
            '期待流失古籍归国', '博物馆归还借展文物', '借展文物如期归还', '某馆借展古籍归还原馆', '借用期满后归还古籍', '文物返还争议', '新时代追索返还流失文物工作纪实',
            '文化随笔：文物的流失与归来是国家由弱变强的写照',
            '大展：回归国宝集中亮相',
        ]:
            with self.subTest(title=title):
                self.assertFalse(object_action_signals(self.row(title)))
        historical_loan = self.row('流失古籍正式归国')
        historical_loan['body'] = '该古籍有曾经借展期满归还的历史。'
        self.assertIn('cultural_object_return_action', object_action_signals(historical_loan))
        self.assertFalse(is_relevant_record(self.row('医学CT研究成果发布')))
        self.assertEqual(editorial_priority(self.row('青铜器CT扫描方法探析'),DAY)['score'],0)

    def test_no_bypass_historical_duplicate_or_time_window(self):
        row=self.row('海外流失古籍正式返还中国')
        for change in [{'duplicateStatus':'historical_duplicate'},
                       {'publishedDate':'2026-12-01'}]:
            ev=evaluate_candidate_pool(DAY,[dict(row,**change)],previous_rejections=[])
            self.assertEqual(ev['records'][0]['candidateDisposition'],'rejected')

    def test_separate_national_museum_articles_same_month(self):
        old=self.row('国博调整凤冠分时预约','https://www.chnmuseum.cn/zx/gbxw/202612/t20261221_283892.shtml')
        new=self.row('万里同归——新时代文物追索返还成果展','https://www.chnmuseum.cn/zl/lszl/zdzt/202612/t20261222_283916.shtml')
        self.assertNotEqual(canonical_article_identity(old['url']),canonical_article_identity(new['url']))
        self.assertIsNone(historical_published_event_relation(new,old))
        # A same document in different scheme/host formatting still matches;
        # a numeric article leaf is never excluded merely because it resembles a month.
        self.assertEqual(canonical_article_identity(new['url']),canonical_article_identity(new['url'].replace('https://www.','http://')))
        self.assertIn('article-id',canonical_article_identity('https://example.com/202612.shtml'))

if __name__ == '__main__':
    unittest.main()
