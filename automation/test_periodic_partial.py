"""Regression tests for the next Sunday/first-of-month publication lanes."""
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from automation import generate_periodic_reports as generator
from automation import validate_periodic_reports as validator
from automation.periodic_reports import _item_card, build_periodic_html, build_periodic_model


def fixtures():
    return [
        {
            "date": day,
            "domestic": [
                {
                    "number": i, "id": f"item{i}", "title": f"测试消息 {i}",
                    "summary": "资料核验。",
                    "sources": [{"name": "新华社", "url": f"https://www.news.cn/test-{i}.html"}],
                }
                for i in range(1, 7)
            ],
        }
        for day in ("2026-12-09", "2026-12-19", "2027-01-01")
    ]


def editorial_for(model):
    keys = [row["key"] for row in model["items"]]
    first = keys[:2]
    count = 3 if model["type"] == "weekly" else 5
    return {
        "schema": "periodic-editorial-v1",
        "type": model["type"], "periodKey": model["periodKey"],
        "editorialStatus": "final",
        "oneLiner": "仅比较本期有原文的编辑样本。",
        "oneLinerSupportItemKeys": first,
        "highlights": [
            {"itemKey": key, "whyImportant": "来源比对用于测试。", "periodRelevance": "本期记录。",
             "impactLevel": "medium", "supportItemKeys": [key]}
            for key in keys[:count]
        ],
        "comparisonInsight": {"text": "覆盖不完整，不比较事件总量。"},
        "digitalInsight": {"text": "从样本查找数字文博的实际应用。", "supportItemKeys": first},
    }


class PartialPeriods(unittest.TestCase):
    def public_lanes(self, kind, key, today, covered):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            root = Path(tmp)
            for folder in ("content/日报", "content/报告", "reports"):
                (root / folder).mkdir(parents=True)
            rows = fixtures()
            path = root / f"content/报告/{kind}-{key}.json"
            args = [f"--{kind}", key]
            with patch.object(generator, "ROOT", root), patch.object(generator, "_today", return_value=today), patch.object(generator, "load_daily_reports", return_value=rows):
                self.assertEqual(generator.main(args + ["--inspect"]), 0)
                self.assertFalse(path.exists())
                with self.assertRaisesRegex(SystemExit, "缺少"):
                    generator.main(args)
                with self.assertRaisesRegex(SystemExit, "missing editorial"):
                    generator.main(args + ["--allow-partial"])
                inspected = build_periodic_model(rows, kind, key, allow_partial=True)
                editorial = editorial_for(inspected)
                ep = root / f"content/报告/{kind}-{key}-editorial.json"
                ep.write_text(json.dumps(editorial), encoding="utf-8")
                self.assertEqual(generator.main(args + ["--allow-partial"]), 0)
            model = json.loads(path.read_text())
            self.assertEqual(model["coverageMode"], "partial")
            self.assertFalse(model["preview"])
            self.assertEqual(model["metrics"]["coveredDays"], covered)
            self.assertFalse(model["metrics"]["coverageComplete"])
            self.assertFalse(model["comparison"].get("comparable", False))
            self.assertNotIn("2027-01-01", {item["date"] for item in model["items"]})
            html = build_periodic_html(model)
            self.assertIn("部分覆盖", html)
            self.assertNotIn("本地预览", html)
            html_path = root / "reports/verified.html"
            html_path.write_text(html)
            for issue_day in {item["date"] for item in model["items"]}:
                (root / f"reports/{issue_day}.html").write_text("verified fixture")
            with patch.object(validator, "ROOT", root), patch.object(validator, "load_daily", return_value=rows):
                self.assertEqual(validator.validate(kind, key, path, html_path), [])
                html_path.write_text(html.replace("部分覆盖：", "本地预览："))
                self.assertIn("public partial coverage", " ".join(validator.validate(kind, key, path, html_path)))
            return model

    def test_periodic_source_display_does_not_claim_daily_source_absent(self):
        # Real December 22 source types, plus empty and blocked-only controls.
        c_url = "https://manhattanda.org/d-a-bragg-announces-return-of-24-antiquities-to-the-people-of-six-countries/"
        a_url = "https://www.iccrom.org/news/african-heritage-artisans-mark-milestone-iccrom%E2%80%99s-transformative-capacity-building-programme"
        blocked_url = "https://www.toutiao.com/test-periodic-secret"
        source_lists = [
            [{"name": "Manhattan DA", "url": c_url}],
            [],
            [{"name": "ICCROM", "url": a_url}],
            [{"name": "Blocked source", "url": blocked_url}],
        ]
        rows = [{"date": "2026-12-22", "international": [
            {"id": f"item{i}", "title": f"Source display {i}", "sources": sources}
            for i, sources in enumerate(source_lists, 1)
        ]}]
        for kind, key in [("weekly", "2026-12-27"), ("monthly", "2026-12")]:
            with self.subTest(kind=kind):
                model = build_periodic_model(rows, kind, key, allow_partial=True)
                self.assertEqual(model["metrics"]["publishedEvents"], 4)
                self.assertEqual(model["metrics"]["coveredDays"], 1)
                self.assertEqual([len(item["sources"]) for item in model["items"]], [0, 0, 1, 0])
                self.assertEqual(len(model["evidence"]), 1)
                self.assertEqual(model["evidence"][0]["sources"][0]["url"], a_url)
                self.assertNotIn(blocked_url, json.dumps(model))
                for item in model["items"]:
                    card = _item_card(item)
                    self.assertIn("对应日报" if not item["sources"] else "证据：", card)
                    self.assertNotIn("暂无可回溯原始来源", card)
                    self.assertNotIn(c_url, card)
                    self.assertNotIn(blocked_url, card)
                    if item["sources"]:
                        self.assertIn(a_url, card)
                        self.assertNotIn("本期未列出原始来源直链", card)
                    else:
                        self.assertIn("本期未列出原始来源直链", card)

    def test_next_sunday_uses_only_actual_daily_issues(self):
        self.public_lanes("weekly", "2026-12-20", date(2026, 12, 20), 1)

    def test_january_first_uses_only_past_month(self):
        self.public_lanes("monthly", "2026-12", date(2027, 1, 1), 2)

    def test_future_and_zero_days_rejected(self):
        with self.assertRaisesRegex(ValueError, "周日"):
            generator.guard_period("weekly", "2026-12-20", date(2026, 12, 19))
        with self.assertRaisesRegex(ValueError, "已结束"):
            generator.guard_period("monthly", "2026-12", date(2026, 12, 31))
        with patch.object(generator, "_today", return_value=date(2027, 1, 1)), patch.object(generator, "load_daily_reports", return_value=[]):
            with self.assertRaisesRegex(SystemExit, "没有真实同期日报"):
                generator.main(["--monthly", "2026-12", "--allow-partial"])
