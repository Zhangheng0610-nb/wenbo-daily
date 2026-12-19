#!/usr/bin/env python3
"""Generate editorial weekly and monthly reports from existing daily issues."""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build import parse_digest, parse_md
from automation.periodic_reports import (
    _period_bounds, apply_editorial, build_periodic_html, build_periodic_model, load_editorial,
)
from automation.validate_periodic_reports import check_editorial


def load_daily_reports():
    reports = []
    for path in sorted((ROOT / "content" / "日报").glob("????-??-??.md")):
        data = parse_md(path)
        if data.get("date"):
            reports.append(data)
    return reports


def save_json(model, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def guard_period(period_type, key, today):
    start, end = _period_bounds(period_type, key)
    if period_type == "weekly" and (end.weekday() != 6 or end > today):
        raise ValueError("周报只允许以已到达的北京时间周日为截止日")
    if period_type == "monthly" and end >= today:
        raise ValueError("公开月报只允许已结束的自然月；未结束月份只能本地预览")
    return start, end


def main(argv=None):
    ap = argparse.ArgumentParser()
    modes = ap.add_mutually_exclusive_group(required=True)
    modes.add_argument("--weekly", metavar="YYYY-MM-DD", help="生成周报模型")
    modes.add_argument("--monthly", metavar="YYYY-MM", help="生成已结束月份的月报")
    modes.add_argument("--monthly-preview", metavar="YYYY-MM", help="生成本地月报预览")
    ap.add_argument("--allow-partial", action="store_true", help="显式允许已到截止日的周期发布部分覆盖回顾")
    ap.add_argument("--inspect", action="store_true", help="仅输出模型供编写 editorial layer；不写任何文件")
    args = ap.parse_args(argv)
    preview = bool(args.monthly_preview)
    if preview and args.allow_partial:
        ap.error("本地月报预览不能用于公开部分覆盖回顾")
    kind = "weekly" if args.weekly else "monthly"
    key = args.weekly or args.monthly or args.monthly_preview
    if kind == "monthly" and not re.fullmatch(r"\d{4}-\d{2}", key):
        ap.error("月份必须是 YYYY-MM")
    try:
        if not preview:
            guard_period(kind, key, _today())
        source_path = ROOT / "content" / "日报" / (f"weekly-{key}.md" if kind == "weekly" else f"月报-{key}.md")
        existing = parse_digest(source_path, kind) if kind == "weekly" and source_path.exists() else None
        model = build_periodic_model(
            load_daily_reports(), kind, key, existing=existing, preview=preview, allow_partial=args.allow_partial,
        )
    except ValueError as exc:
        ap.error(str(exc))

    if args.inspect:
        print(json.dumps(model, ensure_ascii=False, indent=2))
        return 0

    metrics = model["metrics"]
    if not preview:
        if not metrics["coveredDays"]:
            raise SystemExit("没有真实同期日报；停止生成公开周期报告")
        if not metrics["coverageComplete"] and not args.allow_partial:
            missing = metrics["expectedDays"] - metrics["coveredDays"]
            raise SystemExit(f"拒绝生成完整周期报告：缺少 {missing} 天日报；如确需公开阶段回顾，请显式使用 --allow-partial")

    editorial = load_editorial(ROOT, kind, key, preview=preview)
    errors = check_editorial(model, editorial, kind, key, preview)
    if errors:
        raise SystemExit(f"周期编辑层未通过校验 content/报告/{kind}-{key}-editorial.json：\n" + "\n".join(errors))
    model = apply_editorial(model, editorial)
    report_dir = ROOT / "content" / "报告"
    if preview:
        data_path = save_json(model, report_dir / f"monthly-{key}-preview.json")
        html_path = ROOT / "reports" / f"monthly-{key}-preview.html"
        html_path.write_text(build_periodic_html(model), encoding="utf-8")
        print(f"monthly preview model: {data_path}")
        print(f"monthly preview HTML: {html_path}")
        return 0
    data_path = save_json(model, report_dir / f"{kind}-{key}.json")
    if kind == "weekly":
        start, end = model["periodStart"], model["periodEnd"]
        title = f"# 📰 文博资讯周报 | {start[:4]}年{int(start[5:7])}月{int(start[8:10])}日 — {int(end[5:7])}月{int(end[8:10])}日"
    else:
        title = f"# 📚 文博资讯月报 | {key[:4]}年{int(key[5:])}月"
    if kind == "monthly" or not source_path.exists():
        source_path.write_text(
            f"{title}\n\n<!-- 周期报告组件：页面数据见 content/报告/ -->\n\n"
            f"*数据周期：{model['periodStart']}—{model['periodEnd']}*\n",
            encoding="utf-8",
        )
    print(f"{kind} model: {data_path}")
    print(f"{kind} source: {source_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
